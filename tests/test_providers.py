"""Load the real AstrBot providers with a stand-in for the private OAuth wheel."""

import asyncio
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


class AstrBotProviderTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # AstrBot initializes its data directory on import.
        root = cls.enterClassContext(TemporaryDirectory())
        cls.enterClassContext(patch.dict(os.environ, ASTRBOT_ROOT=root))
        factory = Mock()
        native = SimpleNamespace(Client=factory, Model=SimpleNamespace)
        cls.enterClassContext(patch.dict(sys.modules, emrank_oauth_client=native))
        import main

        factory.assert_called_once_with("emrank-astrbot")
        cls.plugin = main

    def setUp(self):
        from astrbot.core import astrbot_config
        from astrbot.core.provider.manager import ProviderManager
        from astrbot.core.star.context import Context

        self.client = AsyncMock()
        self.enterContext(patch.object(self.plugin, "CLIENT", self.client))
        self.enterContext(patch.dict(astrbot_config, provider=[]))
        config = SimpleNamespace(
            confs={"default": astrbot_config}, default_conf=astrbot_config
        )
        self.manager = ProviderManager(
            config, None, SimpleNamespace(default_persona="")
        )
        self.context = SimpleNamespace(
            provider_manager=self.manager, registered_web_apis=[]
        )
        self.context.register_web_api = Context.register_web_api.__get__(self.context)

    async def load_plugin(self, settings=None):
        plugin = self.plugin.EMRankPlugin(self.context, settings)
        await plugin.initialize()
        self.addAsyncCleanup(plugin.terminate)
        return plugin

    async def test_dashboard_and_provider_registration(self):
        import yaml
        from astrbot.core.config.default import VERSION
        from astrbot.core.star.star_manager import PluginManager
        from packaging.specifiers import SpecifierSet
        from packaging.version import Version

        metadata = PluginManager._load_plugin_metadata(str(Path.cwd()))
        self.assertEqual(metadata.name, self.plugin.PLUGIN)
        # 4.11 reads metadata but doesn't expose the version constraint.
        manifest = yaml.safe_load(Path("metadata.yaml").read_text(encoding="utf-8"))
        supported = SpecifierSet(manifest["astrbot_version"])
        self.assertNotIn("4.10.9", supported)
        self.assertIn("4.11.0", supported)
        self.assertIn(VERSION, supported)
        self.assertTrue(Path("pages/EMRank/index.html").is_file())
        schema = json.loads(Path("_conf_schema.json").read_text(encoding="utf-8"))
        settings = {key: info["default"] for key, info in schema.items()}
        self.assertEqual(
            [settings[k] for k in ("embedding", "reranker", "decision")],
            [True, True, True],
        )
        self.assertEqual(settings["oauth_action"], self.plugin.NO_ACTION)
        self.assertEqual(settings["oauth_code"], "")
        self.assertEqual(settings["embedding_dimensions"], 0)
        self.assertTrue(
            all(
                not settings[f"{kind}_model"]
                for kind in ("embedding", "reranker", "decision")
            )
        )
        plugin = await self.load_plugin(settings)
        self.assertIsNone(plugin.watcher)
        endpoints = [api[0] for api in self.context.registered_web_apis]
        expected = (
            [f"/{metadata.name}/account"]
            if Version(VERSION) >= Version("4.26.0")
            else []
        )
        self.assertEqual(endpoints, expected)
        adapters = {"EMRank Embedding", "EMRank Rerank"}
        if Version(VERSION) >= Version("4.29.4"):
            adapters.add("EMRank Decision")
        self.assertEqual(set(plugin.adapters), adapters)

    async def test_config_login_scrubs_code_before_exchange_across_reloads(self):
        from astrbot.api import AstrBotConfig

        schema = json.loads(Path("_conf_schema.json").read_text(encoding="utf-8"))
        path = Path(os.environ["ASTRBOT_ROOT"]) / "plugin.json"

        def read():
            return AstrBotConfig(config_path=str(path), schema=schema)

        settings = read()
        settings.save_config({"oauth_action": "生成登录链接"})
        self.client.start.return_value = (
            "pending-handle",
            "https://example.invalid/authorize",
        )
        first = await self.load_plugin(read())
        await first.terminate()
        settings = read()
        self.assertEqual(settings["oauth_action"], self.plugin.NO_ACTION)
        self.assertEqual(settings["oauth_url"], "https://example.invalid/authorize")
        self.assertNotIn("pending-handle", path.read_text(encoding="utf-8-sig"))
        settings.save_config({"oauth_code": " temporary-code "})

        async def exchange(handle, code):
            self.assertEqual((handle, code), ("pending-handle", "temporary-code"))
            self.assertEqual(read()["oauth_code"], "")
            self.assertEqual(read()["oauth_url"], "")

        self.client.complete.side_effect = exchange
        second = await self.load_plugin(read())
        self.assertEqual(read()["oauth_result"], "登录成功")
        await second.terminate()
        await self.load_plugin(read())
        self.client.complete.assert_awaited_once()

    async def test_config_login_rejects_stale_codes_and_redacts_failure(self):
        settings = {"oauth_code": "stale"}
        plugin = await self.load_plugin(settings)
        self.client.complete.assert_not_awaited()
        self.assertEqual(settings["oauth_code"], "")
        self.client.start.return_value = ("handle", "https://example.invalid/authorize")
        settings["oauth_action"] = "生成登录链接"
        await plugin._config_login()
        settings["oauth_code"] = "bad-code"
        self.client.complete.side_effect = RuntimeError("secret: bad-code")
        await plugin._config_login()
        self.assertEqual(settings["oauth_url"], "")
        self.assertEqual(settings["oauth_code"], "")
        self.assertNotIn("bad-code", str(settings))
        self.assertIn("失败", settings["oauth_result"])
        self.assertIsNone(self.context._emrank_config_login)

    async def test_web_login_replaces_config_login_and_old_code_cannot_be_used(self):
        settings = {"oauth_action": "生成登录链接"}
        self.client.start.side_effect = [
            ("config", "https://example.invalid/first"),
            ("web", "https://example.invalid/second"),
        ]
        plugin = await self.load_plugin(settings)
        self.assertTrue(settings["oauth_url"])
        login = await plugin._account({"action": "start"})
        self.assertEqual(login["handle"], "web")
        self.client.cancel.assert_awaited_once_with("config")
        self.assertEqual(settings["oauth_url"], "")
        settings["oauth_code"] = "old"
        await plugin._config_login()
        self.client.complete.assert_not_awaited()
        self.assertEqual(settings["oauth_code"], "")

    async def test_manual_model_filter_and_dimensions_preserve_existing_index(self):
        model = SimpleNamespace(
            kind="embedding", id="demo/embed", dimensions=3, supported_dimensions=[2, 3]
        )
        second = SimpleNamespace(kind="embedding", id="demo/other", dimensions=3)
        rank = SimpleNamespace(kind="reranker", id="demo/rank")
        catalog = [model, second, rank]
        settings = {}
        plugin = await self.load_plugin(settings)
        await plugin.sync(catalog)
        settings.update(embedding_model=model.id, embedding_dimensions=2)
        result = await plugin.sync(catalog)
        self.assertEqual(
            result["models"], ["EMRank/demo/embed (2D)", "EMRank/demo/rank"]
        )
        self.assertNotIn("EMRank/demo/embed", self.manager.inst_map)
        provider = self.manager.inst_map["EMRank/demo/embed (2D)"]
        self.client.embeddings.return_value = [[1.0, 0.0]] * 3
        await provider.get_embeddings(["a", "b", "a"])
        self.client.embeddings.assert_awaited_once_with(
            model.id, ["a", "b", "a"], dimensions=2
        )
        settings.clear()
        await plugin.sync(catalog)
        self.assertEqual(self.manager.inst_map["EMRank/demo/embed"].get_dim(), 3)
        self.assertEqual(len(self.manager.embedding_provider_insts), 2)
        self.assertNotIn("EMRank/demo/embed (2D)", self.manager.inst_map)

    async def test_invalid_selections_cannot_replace_existing_models_or_block_logout(
        self,
    ):
        embed = SimpleNamespace(
            kind="embedding", id="demo/embed", dimensions=None, supported_dimensions=[2]
        )
        settings = {"embedding_model": embed.id, "embedding_dimensions": 2}
        plugin = await self.load_plugin(settings)
        await plugin.sync([embed])
        saved = list(self.manager.providers_config)
        for changes in [
            {"embedding_dimensions": 3},
            {"embedding_dimensions": True},
            {"embedding_model": ""},
            {"reranker_model": embed.id},
            {"embedding_model": "other"},
        ]:
            with self.subTest(changes=changes), patch.dict(settings, changes):
                with self.assertRaises(ValueError):
                    await plugin.sync([embed])
                self.assertEqual(self.manager.providers_config, saved)
        settings["embedding_model"] = "other"
        await plugin._account({"action": "logout"})
        self.assertFalse(self.manager.providers_config)

    async def test_sync_keeps_disabled_models_and_skips_missing_dimensions(self):
        model = SimpleNamespace(kind="reranker", id="demo/rank")
        disabled = self.plugin.provider_config(model)
        disabled["enable"] = False
        self.manager.providers_config.extend([disabled, {"id": "other"}])
        plugin = await self.load_plugin()
        missing = SimpleNamespace(kind="embedding", id="demo/unknown", dimensions=None)
        result = await plugin.sync([model, missing])
        self.assertEqual(result["models"], ["EMRank/demo/rank"])
        self.assertEqual(result["skipped"], ["demo/unknown"])
        self.assertEqual(self.manager.providers_config, [disabled, {"id": "other"}])
        self.assertFalse(self.manager.inst_map)

    async def test_switches_pause_and_resume_only_previously_enabled_models(self):
        embed = SimpleNamespace(kind="embedding", id="demo/embed", dimensions=2)
        manual = SimpleNamespace(kind="embedding", id="demo/off", dimensions=2)
        rank = SimpleNamespace(kind="reranker", id="demo/rank")
        decision = SimpleNamespace(kind="decision", id="demo/decide")
        self.manager.providers_config.extend(
            [
                self.plugin.provider_config(embed),
                {**self.plugin.provider_config(manual), "enable": False},
            ]
        )
        plugin = await self.load_plugin({"embedding": False, "decision": False})
        self.assertEqual(plugin.kinds, ["reranker"])
        self.assertTrue(all(not c["enable"] for c in self.manager.providers_config))
        result = await plugin.sync([embed, manual, rank, decision])
        self.assertEqual(result, {"models": ["EMRank/demo/rank"], "skipped": []})
        self.assertEqual(len(self.manager.rerank_provider_insts), 1)
        await plugin.terminate()
        self.assertFalse(self.manager.rerank_provider_insts)
        plugin = await self.load_plugin({"reranker": False})
        await plugin.sync([embed, manual, rank])
        self.assertEqual(list(self.manager.inst_map), ["EMRank/demo/embed"])
        await plugin.sync([])
        self.assertFalse(self.manager.embedding_provider_insts)
        self.assertFalse(self.manager.providers_config)
        await plugin.sync([embed])
        self.assertEqual(len(self.manager.embedding_provider_insts), 1)

    async def test_cli_login_and_logout_are_observed_without_polling_the_catalog(self):
        plugin = await self.load_plugin()
        self.client.status.side_effect = [None, "不过期", "不过期", None]
        self.client.models.return_value = [
            SimpleNamespace(kind="reranker", id="demo/rank")
        ]
        observed = []
        done = asyncio.Event()

        async def tick(_delay):
            observed.append(list(self.manager.inst_map))
            if len(observed) == 4:
                done.set()
                await asyncio.Event().wait()

        with patch.object(asyncio, "sleep", tick):
            await plugin.on_loaded()
            watcher = plugin.watcher
            await plugin.on_loaded()
            self.assertIs(plugin.watcher, watcher)
            await asyncio.wait_for(done.wait(), timeout=3)
            await plugin.terminate()
        self.assertTrue(watcher.done())
        self.assertEqual(observed, [[], ["EMRank/demo/rank"], ["EMRank/demo/rank"], []])
        self.client.models.assert_awaited_once()
        self.assertFalse(self.manager.providers_config)
        self.assertFalse(self.context.registered_web_apis)

    async def test_system_one_routes_through_native_client(self):
        if not self.plugin.HAS_DECISION:
            self.skipTest("AstrBot does not expose the native decision provider")
        from astrbot.core.provider.entities import DecisionBooleanQuestion

        model = SimpleNamespace(kind="decision", id="demo/decide")
        config = self.plugin.provider_config(model)
        config["proxy"] = "http://ignored.invalid"
        provider = self.plugin.EMRankDecision(config, {})
        self.addAsyncCleanup(provider.terminate)
        self.assertIsNone(provider.proxy)
        self.client.systemone.return_value = {
            "model": model.id,
            "answers": {"sent": {"type": "noul", "noul": 0.9}},
        }
        answers = await provider.ask(
            {"sent": DecisionBooleanQuestion("已发货")}, "发出"
        )
        self.client.systemone.assert_awaited_once_with(
            model.id, "发出", {"sent": {"type": "noul", "instructions": "已发货"}}
        )
        self.assertEqual(answers["sent"].probability, 0.9)

    async def test_embeddings_preserve_batch_and_check_dimensions(self):
        model = SimpleNamespace(kind="embedding", id="demo/embed", dimensions=2)
        provider = self.plugin.EMRankEmbedding(self.plugin.provider_config(model), {})
        vectors = [[1.0, 0.0], [0.0, 1.0], [1.0, 0.0]]
        self.client.embeddings.return_value = vectors
        result = await provider.get_embeddings(["甲", "乙", "甲"])
        self.client.embeddings.assert_awaited_once_with(model.id, ["甲", "乙", "甲"])
        self.assertEqual(result, vectors)
        self.client.embeddings.return_value = [[1.0]]
        with self.assertRaises(ValueError):
            await provider.get_embedding("甲")

    async def test_rerank_keeps_original_index(self):
        model = SimpleNamespace(kind="reranker", id="demo/rank")
        provider = self.plugin.EMRankRerank(self.plugin.provider_config(model), {})
        self.client.rerank.return_value = [(1, 0.8)]
        results = await provider.rerank("物流", ["价格", "配送"], top_n=1)
        self.client.rerank.assert_awaited_once_with(
            model.id, "物流", ["价格", "配送"], 1
        )
        self.assertEqual(results[0].index, 1)
        self.assertEqual(results[0].relevance_score, 0.8)
