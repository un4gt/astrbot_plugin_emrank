"""EMRank providers for AstrBot, with optional Dashboard and System One support."""

import asyncio
import json
import time
from importlib.util import find_spec
from typing import NamedTuple

import httpx

from astrbot.api import logger
from astrbot.api.event import filter
from astrbot.api.star import Context, Star
from astrbot.core.provider import entities
from astrbot.core.provider.entities import ProviderType, RerankResult
from astrbot.core.provider.provider import EmbeddingProvider, RerankProvider
from astrbot.core.provider.register import (
    provider_cls_map,
    provider_registry,
    register_provider_adapter,
)
from emrank_oauth_client import Client, Model

PLUGIN = "astrbot_plugin_emrank"
CLIENT = Client("emrank-astrbot")
EMBEDDING = "EMRank Embedding"
RERANK = "EMRank Rerank"
DECISION = "EMRank Decision"
NO_ACTION = "无操作"
HAS_WEB = find_spec("astrbot.api.web") is not None
HAS_DECISION = (
    hasattr(ProviderType, "DECISION")
    and hasattr(entities, "DecisionError")
    and find_spec("astrbot.core.provider.sources.system_one_decision_source")
    is not None
)


class ConfigLogin(NamedTuple):
    handle: str
    url: str
    expires_at: float


if HAS_DECISION:
    from astrbot.core.provider.sources.system_one_decision_source import (
        SystemOneDecisionProvider,
    )

    class DecisionTransport(httpx.AsyncBaseTransport):
        """AstrBot handles question encoding and validation. Rust owns the network."""

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            try:
                result = await CLIENT.systemone(
                    body["model"], body["state"], body["questions"]
                )
            except RuntimeError as exc:
                raise entities.DecisionError(str(exc)) from exc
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
        model = self.provider_config["embedding_model"]
        if self.provider_config.get("emrank_request_dimensions"):
            vectors = await CLIENT.embeddings(model, text, dimensions=self.get_dim())
        else:
            vectors = await CLIENT.embeddings(model, text)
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


def provider_config(model: Model, dimensions: int = 0) -> dict:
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
        config["embedding_dimensions"] = dimensions or model.dimensions
        if dimensions and dimensions != model.dimensions:
            # A knowledge base's saved provider ID must never silently change size.
            config["id"] += f" ({dimensions}D)"
            config["emrank_request_dimensions"] = True
    return config


class EMRankPlugin(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.settings = config if config is not None else {}
        self.manager = context.provider_manager
        self.lock = asyncio.Lock()
        self.pending = None
        self.adapters = {}
        self.kinds = []
        self.watcher = None
        # Reconcile saved models on the first local check.
        self.last_deadline = object()

    def _save_settings(self, **changes):
        if all(self.settings.get(key) == value for key, value in changes.items()):
            return
        self.settings.update(changes)
        if hasattr(self.settings, "save_config"):
            self.settings.save_config()

    async def _cancel_config_login(self):
        pending = getattr(self.context, "_emrank_config_login", None)
        if pending:
            self.context._emrank_config_login = None
            await CLIENT.cancel(pending.handle)
        if self.settings.get("oauth_url"):
            self._save_settings(oauth_url="", oauth_result="登录链接已失效，请重新生成")

    async def _config_login(self):
        # AstrBot saves the form and recreates the plugin on every submission.
        # Context survives reload. The verifier and pending session stay in Rust.
        pending = getattr(self.context, "_emrank_config_login", None)
        action = self.settings.get("oauth_action", NO_ACTION)
        url = self.settings.get("oauth_url", "")
        code = self.settings.get("oauth_code", "")
        valid_link = (
            pending and pending.url == url and time.monotonic() < pending.expires_at
        )
        if action == NO_ACTION and not code:
            if (pending or url) and not valid_link:
                await self._cancel_config_login()
            return

        # Clear the code on disk before any network call, even for invalid input.
        self._save_settings(
            oauth_action=NO_ACTION, oauth_url="", oauth_code="", oauth_result="处理中"
        )
        try:
            if action == "退出登录":
                await self._cancel_config_login()
                revoked = await CLIENT.logout()
                result = (
                    "已退出登录" if revoked else "已清除本地登录，请到 EMRank 确认撤销"
                )
            elif action == "取消登录":
                await self._cancel_config_login()
                result = "已取消本次登录"
            elif action == "生成登录链接" and not code:
                await self._cancel_config_login()
                handle, url = await CLIENT.start()
                self.context._emrank_config_login = ConfigLogin(
                    handle,
                    url,
                    time.monotonic() + 300,
                )
                self._save_settings(
                    oauth_url=url, oauth_result="请打开链接并填入一次性授权码"
                )
                return
            elif (
                action == NO_ACTION
                and valid_link
                and isinstance(code, str)
                and 0 < len(code.strip()) <= 4096
            ):
                self.context._emrank_config_login = None
                await CLIENT.complete(pending.handle, code.strip())
                result = "登录成功"
            else:
                await self._cancel_config_login()
                result = "授权已变更或过期，请重新生成登录链接"
        except RuntimeError:
            await self._cancel_config_login()
            result = "登录操作失败，请检查连接和授权状态后重新生成链接"
        self._save_settings(oauth_result=result)

    async def _pause_model(self, config):
        # Only auto-resume models that the plugin itself paused.
        if config["enable"]:
            paused = {**config, "enable": False, "emrank_paused": True}
            await self.manager.update_provider(config["id"], paused)

    async def initialize(self):
        await self._config_login()
        available = {
            "embedding": (EMBEDDING, ProviderType.EMBEDDING, EMRankEmbedding),
            "reranker": (RERANK, ProviderType.RERANK, EMRankRerank),
        }
        if HAS_DECISION:
            available["decision"] = (DECISION, ProviderType.DECISION, EMRankDecision)
        self.kinds = [kind for kind in available if self.settings.get(kind, True)]
        if any(available[kind][0] in provider_cls_map for kind in self.kinds):
            raise RuntimeError("EMRank 提供商名称冲突，请检查重复安装")
        for kind in self.kinds:
            name, provider_type, cls = available[kind]
            register_provider_adapter(name, "EMRank", provider_type)(cls)
            self.adapters[name] = provider_cls_map[name]
        if HAS_WEB and callable(getattr(self.context, "register_web_api", None)):
            self.context.register_web_api(
                f"/{PLUGIN}/account", self.account, ["POST"], "EMRank 授权与同步"
            )
        else:
            logger.info(
                "EMRank 可在插件配置中生成登录链接，或在终端运行 emrank-provider login"
            )

        # On a cold start AstrBot will load the saved providers itself. On reload
        # the manager is ready (older versions have started the webchat platform).
        platforms = getattr(self.context, "platform_manager", None)
        running = getattr(self.manager, "_mcp_init_task", None) is not None or bool(
            getattr(platforms, "platform_insts", None)
        )
        for config in list(self.manager.providers_config):
            if config.get("managed_by") != PLUGIN or not config["enable"]:
                continue
            if config["type"] not in self.adapters:
                await self._pause_model(config)
            elif running and config["id"] not in self.manager.inst_map:
                await self.manager.load_provider(config)
        if running:
            await self.on_loaded()

    @filter.on_astrbot_loaded()
    async def on_loaded(self):
        if self.watcher is None:
            self.watcher = asyncio.create_task(self._watch_login(), name="emrank-login")

    async def _watch_login(self):
        # The CLI shares the native credential store. status() never contacts EMRank.
        delay = 5
        while True:
            try:
                async with self.lock:
                    pending = getattr(self.context, "_emrank_config_login", None)
                    if pending and time.monotonic() >= pending.expires_at:
                        await self._cancel_config_login()
                    deadline = await CLIENT.status()
                    if deadline != self.last_deadline:
                        await self._reconcile(deadline)
                delay = 5
            except Exception as exc:
                logger.warning(
                    "EMRank 自动同步失败 (%s)，稍后重试。请检查登录状态和模型配置",
                    type(exc).__name__,
                )
                delay = min(delay * 2, 300)
            await asyncio.sleep(delay)

    async def _reconcile(self, deadline):
        try:
            models = await CLIENT.models() if deadline else []
            result = await self.sync(models, logged_out=not deadline)
        except ValueError as exc:
            self._save_settings(sync_result=str(exc))
            raise
        except RuntimeError:
            self._save_settings(sync_result="同步失败，请检查授权和网络连接")
            raise
        status = f"已同步 {len(result['models'])} 个模型" if deadline else "未登录"
        if result["skipped"]:
            status += f"，跳过 {len(result['skipped'])} 个缺少维度的向量模型"
        self._save_settings(sync_result=status)
        self.last_deadline = deadline
        return result

    def _clean_instances(self):
        # Some hosts remove terminated providers from inst_map only.
        for instances in (
            self.manager.embedding_provider_insts,
            self.manager.rerank_provider_insts,
        ):
            instances[:] = [
                inst
                for inst in instances
                if not isinstance(inst, (EMRankEmbedding, EMRankRerank))
                or self.manager.inst_map.get(inst.provider_config["id"]) is inst
            ]

    def _model_selection(self, models: list[Model]):
        selected = {}
        for kind in self.kinds:
            field = f"{kind}_model"
            value = self.settings.get(field, "")
            if not isinstance(value, str):
                raise ValueError(f"{field} 必须是单个模型 ID")
            model_id = value.strip()
            if model_id:
                if not any(m.id == model_id and m.kind == kind for m in models):
                    raise ValueError(f"请检查 {field} 的模型 ID、类型及授权范围")
                selected[kind] = model_id
        dimensions = (
            self.settings.get("embedding_dimensions", 0)
            if "embedding" in self.kinds
            else 0
        )
        if type(dimensions) is not int or not 0 <= dimensions <= 2**32 - 1:
            raise ValueError("向量维度必须为正整数，或填 0 使用默认值")
        if dimensions and "embedding" not in selected:
            raise ValueError("自定义维度时请指定向量模型 ID")
        return selected, dimensions

    async def sync(self, models: list[Model], *, logged_out=False) -> dict:
        selected, dimensions = ({}, 0) if logged_out else self._model_selection(models)
        desired = {}
        skipped = []
        catalog = {model.id for model in models}
        for model in models:
            if model.kind not in self.kinds or (
                model.kind in selected and selected[model.kind] != model.id
            ):
                continue
            if model.kind == "embedding":
                if (
                    dimensions
                    and model.supported_dimensions
                    and dimensions not in model.supported_dimensions
                ):
                    raise ValueError("向量模型不支持指定维度，请检查模型目录")
                if not dimensions and not model.dimensions:
                    skipped.append(model.id)
                    continue
            config = provider_config(model, dimensions)
            desired[config["id"]] = config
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
            enabled = True
            if key not in current:
                await self.manager.create_provider(config)
            else:
                # Respect manual disabling and preserve unrelated user settings.
                merged = {**current[key], **config}
                enabled = merged.pop("emrank_paused", False) or current[key]["enable"]
                merged["enable"] = enabled
                if current[key] != merged:
                    await self.manager.update_provider(key, merged)
                elif enabled and key not in self.manager.inst_map:
                    await self.manager.load_provider(merged)
            if enabled and key not in self.manager.inst_map:
                raise RuntimeError("AstrBot 未能加载 EMRank 提供商，请检查宿主日志")
        for key, config in current.items():
            if config.get("managed_by") != PLUGIN or key in desired:
                continue
            model_id = config.get("embedding_model") or key.removeprefix("EMRank/")
            if model_id in catalog:
                await self._pause_model(config)
            else:
                await self.manager.delete_provider(provider_id=key)
                # 4.11 replaces the saved list without refreshing the manager.
                self.manager.providers_config = self.manager.acm.default_conf[
                    "provider"
                ]
        self._clean_instances()
        return {"models": list(desired), "skipped": skipped}

    async def account(self):
        from astrbot.api.web import request

        data = await request.json()
        if not isinstance(data, dict):
            return {"status": "error", "message": "请求格式无效"}
        async with self.lock:
            try:
                result = await self._account(data)
                return {"status": "ok", "data": {**result, "kinds": self.kinds}}
            except (ValueError, RuntimeError) as exc:
                return {"status": "error", "message": str(exc)}

    async def _account(self, data: dict) -> dict:
        action = data.get("action")
        if action in ("start", "logout"):
            await self._cancel_config_login()
            if self.pending:
                await CLIENT.cancel(self.pending)
                self.pending = None
        if action == "start":
            self.pending, url = await CLIENT.start()
            return {"url": url, "handle": self.pending}
        if action == "logout":
            revoked = await CLIENT.logout()
            await self._reconcile(None)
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
        deadline = await CLIENT.status()
        if action in ("complete", "sync"):
            result = await self._reconcile(deadline)
        elif action == "status":
            result = {
                "models": [
                    c["id"]
                    for c in self.manager.providers_config
                    if c.get("managed_by") == PLUGIN
                    and c["type"] in self.adapters
                    and not c.get("emrank_paused")
                ]
            }
        else:
            raise ValueError("不支持的操作")
        result["deadline"] = deadline
        return result

    async def terminate(self):
        async with self.lock:
            if self.watcher:
                self.watcher.cancel()
                await asyncio.gather(self.watcher, return_exceptions=True)
                self.watcher = None
            if self.pending:
                await CLIENT.cancel(self.pending)
            apis = getattr(self.context, "registered_web_apis", [])
            apis[:] = [item for item in apis if item[1] != self.account]
            classes = tuple(meta.cls_type for meta in self.adapters.values())
            for key, instance in list(self.manager.inst_map.items()):
                if isinstance(instance, classes):
                    await self.manager.terminate_provider(key)
            self._clean_instances()
            for name, meta in self.adapters.items():
                if provider_cls_map.get(name) is meta:
                    del provider_cls_map[name]
                    provider_registry.remove(meta)
            self.adapters.clear()
