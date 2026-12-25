"""EMRank providers and the authenticated AstrBot Dashboard login flow."""

import asyncio
import json

import httpx

from astrbot.api.star import Context, Star
from astrbot.api.web import request
from astrbot.core.provider.entities import DecisionError, ProviderType, RerankResult
from astrbot.core.provider.provider import EmbeddingProvider, RerankProvider
from astrbot.core.provider.register import (
    provider_cls_map,
    provider_registry,
    register_provider_adapter,
)
from astrbot.core.provider.sources.system_one_decision_source import (
    SystemOneDecisionProvider,
)
from emrank_oauth_client import Client, Model

PLUGIN = "astrbot_plugin_emrank"
CLIENT = Client("emrank-astrbot")
EMBEDDING = "EMRank Embedding"
RERANK = "EMRank Rerank"
DECISION = "EMRank Decision"


class DecisionTransport(httpx.AsyncBaseTransport):
    """Retain AstrBot's question encoding and answer validation. Rust owns the network."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        try:
            result = await CLIENT.systemone(
                body["model"], body["state"], body["questions"]
            )
        except RuntimeError as exc:
            raise DecisionError(str(exc)) from exc
        return httpx.Response(200, json=result)


class EMRankDecision(SystemOneDecisionProvider):
    def __init__(self, config, settings):
        # Do not allow a configured HTTP proxy to bypass the native transport.
        native = {
            **config,
            "api_base": "https://emrank.tech/v1",
            "key": "",
            "proxy": "",
        }
        super().__init__(native, settings, transport=DecisionTransport())


class EMRankEmbedding(EmbeddingProvider):
    def __init__(self, config, settings):
        super().__init__(config, settings)
        self.set_model(config["embedding_model"])

    def get_dim(self) -> int:
        return self.provider_config["embedding_dimensions"]

    async def get_embedding(self, text: str) -> list[float]:
        return (await self.get_embeddings([text]))[0]

    async def get_embeddings(self, text: list[str]) -> list[list[float]]:
        vectors = await CLIENT.embeddings(self.provider_config["embedding_model"], text)
        if any(len(vector) != self.get_dim() for vector in vectors):
            raise ValueError(
                "EMRank 向量维度与模型配置不符，请检查知识库索引和模型目录"
            )
        return vectors


class EMRankRerank(RerankProvider):
    def __init__(self, config, settings):
        super().__init__(config, settings)
        self.set_model(config["rerank_model"])

    async def rerank(
        self, query: str, documents: list[str], top_n: int | None = None
    ) -> list[RerankResult]:
        scores = await CLIENT.rerank(
            self.provider_config["rerank_model"], query, documents, top_n
        )
        return [RerankResult(index=i, relevance_score=score) for i, score in scores]


def provider_config(model: Model) -> dict:
    kind, adapter, field = {
        "embedding": ("embedding", EMBEDDING, "embedding_model"),
        "reranker": ("rerank", RERANK, "rerank_model"),
        "decision": ("decision", DECISION, "model"),
    }[model.kind]
    config = {
        "id": f"EMRank/{model.id}",
        "type": adapter,
        "provider_type": kind,
        "provider": "EMRank",
        "enable": True,
        "managed_by": PLUGIN,
        field: model.id,
    }
    if kind == "embedding":
        config["embedding_dimensions"] = model.dimensions
    return config


class EMRankPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        self.manager = context.provider_manager
        self.lock = asyncio.Lock()
        self.pending = None
        self.adapters = {}

    async def initialize(self):
        adapters = [
            (EMBEDDING, ProviderType.EMBEDDING, EMRankEmbedding),
            (RERANK, ProviderType.RERANK, EMRankRerank),
            (DECISION, ProviderType.DECISION, EMRankDecision),
        ]
        if any(name in provider_cls_map for name, _, _ in adapters):
            raise RuntimeError("EMRank 提供商名称冲突，请检查重复安装")
        for name, kind, cls in adapters:
            register_provider_adapter(name, "EMRank", kind)(cls)
            self.adapters[name] = provider_cls_map[name]
        self.context.register_web_api(
            f"/{PLUGIN}/account", self.account, ["POST"], "EMRank 授权与同步"
        )
        # On cold start AstrBot loads persisted providers after initializing plugins.
        # In 4.29/4.30 this task is created at the end of ProviderManager.initialize.
        if self.manager._mcp_init_task is None:
            return
        for config in self.manager.providers_config:
            if (
                config.get("managed_by") == PLUGIN
                and config["enable"]
                and config["id"] not in self.manager.inst_map
            ):
                await self.manager.load_provider(config)

    async def sync(self, models: list[Model]) -> dict:
        skipped = [m.id for m in models if m.kind == "embedding" and not m.dimensions]
        configs = [provider_config(m) for m in models if m.id not in skipped]
        desired = {config["id"]: config for config in configs}
        current = {c["id"]: c for c in self.manager.providers_config}
        for key, config in desired.items():
            if key in current and current[key].get("managed_by") != PLUGIN:
                raise ValueError("模型 ID 已被其他提供商占用，请先处理冲突")
            if key in current and (
                current[key]["provider_type"] != config["provider_type"]
                or current[key].get("embedding_dimensions")
                != config.get("embedding_dimensions")
            ):
                raise ValueError(
                    "模型类型或维度已改变，请检查已有知识库索引后移除旧配置"
                )
        for key, config in desired.items():
            if key not in current:
                await self.manager.create_provider(config)
            else:
                # Respect manual disabling and preserve unrelated user settings.
                merged = {**current[key], **config, "enable": current[key]["enable"]}
                if current[key] != merged:
                    await self.manager.update_provider(key, merged)
                elif merged["enable"] and key not in self.manager.inst_map:
                    await self.manager.load_provider(merged)
            if (
                key not in current or current[key]["enable"]
            ) and key not in self.manager.inst_map:
                raise RuntimeError("AstrBot 未能加载 EMRank 提供商，请检查宿主日志")
        for key, config in current.items():
            if config.get("managed_by") == PLUGIN and key not in desired:
                await self.manager.delete_provider(provider_id=key)
        return {"models": list(desired), "skipped": skipped}

    async def account(self):
        data = await request.json()
        if not isinstance(data, dict):
            return {"status": "error", "message": "请求格式无效"}
        async with self.lock:
            try:
                result = await self._account(data)
                return {"status": "ok", "data": result}
            except (ValueError, RuntimeError) as exc:
                return {"status": "error", "message": str(exc)}

    async def _account(self, data: dict) -> dict:
        action = data.get("action")
        if action in ("start", "logout") and self.pending:
            await CLIENT.cancel(self.pending)
            self.pending = None
        if action == "start":
            self.pending, url = await CLIENT.start()
            return {"url": url, "handle": self.pending}
        if action == "logout":
            revoked = await CLIENT.logout()
            await self.sync([])
            return {"revoked": revoked}
        if action == "complete":
            code = data.get("code")
            if (
                not self.pending
                or data.get("handle") != self.pending
                or not isinstance(code, str)
            ):
                raise ValueError("授权已变更，请重新登录")
            handle, self.pending = self.pending, None
            await CLIENT.complete(handle, code)
        if action in ("complete", "sync"):
            result = await self.sync(await CLIENT.models())
        elif action == "status":
            result = {
                "models": [
                    c["id"]
                    for c in self.manager.providers_config
                    if c.get("managed_by") == PLUGIN
                ]
            }
        else:
            raise ValueError("不支持的操作")
        result["deadline"] = await CLIENT.status()
        return result

    async def terminate(self):
        async with self.lock:
            if self.pending:
                await CLIENT.cancel(self.pending)
            self.context.registered_web_apis[:] = [
                item
                for item in self.context.registered_web_apis
                if item[1] != self.account
            ]
            for key, instance in list(self.manager.inst_map.items()):
                if isinstance(
                    instance, (EMRankEmbedding, EMRankRerank, EMRankDecision)
                ):
                    await self.manager.terminate_provider(key)
            for name, meta in self.adapters.items():
                if provider_cls_map.get(name) is meta:
                    del provider_cls_map[name]
                    provider_registry.remove(meta)
            self.adapters.clear()
