"""Load the real AstrBot providers with a stand-in for the private OAuth wheel."""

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
        self.client = AsyncMock()
        self.enterContext(patch.object(self.plugin, "CLIENT", self.client))

    async def test_dashboard_and_provider_registration(self):
        from astrbot.core.config.default import VERSION
        from astrbot.core.star.context import Context
        from astrbot.core.star.star_manager import PluginManager
        from packaging.specifiers import SpecifierSet

        metadata = PluginManager._load_plugin_metadata(str(Path.cwd()))
        self.assertEqual(metadata.name, self.plugin.PLUGIN)
        # 4.29.3 lacks DecisionError and the System One provider.
        supported = SpecifierSet(metadata.astrbot_version)
        self.assertNotIn("4.29.3", supported)
        self.assertIn("4.29.4", supported)
        self.assertIn(VERSION, supported)
        self.assertTrue(Path("pages/EMRank/index.html").is_file())
        manager = SimpleNamespace(_mcp_init_task=None, inst_map={})
        context = SimpleNamespace(provider_manager=manager, registered_web_apis=[])
        context.register_web_api = Context.register_web_api.__get__(context)
        plugin = self.plugin.EMRankPlugin(context)
        await plugin.initialize()
        self.addAsyncCleanup(plugin.terminate)
        self.assertEqual(context.registered_web_apis[0][0], f"/{metadata.name}/account")
        self.assertEqual(
            set(plugin.adapters),
            {"EMRank Decision", "EMRank Embedding", "EMRank Rerank"},
        )

    async def test_sync_keeps_disabled_models_and_skips_missing_dimensions(self):
        model = SimpleNamespace(kind="decision", id="demo/decide")
        disabled = self.plugin.provider_config(model)
        disabled["enable"] = False
        manager = AsyncMock()
        manager.providers_config = [disabled, {"id": "other"}]
        manager.inst_map = {}
        plugin = self.plugin.EMRankPlugin(SimpleNamespace(provider_manager=manager))
        missing = SimpleNamespace(kind="embedding", id="demo/unknown", dimensions=None)
        result = await plugin.sync([model, missing])
        self.assertEqual(result["models"], ["EMRank/demo/decide"])
        self.assertEqual(result["skipped"], ["demo/unknown"])
        manager.create_provider.assert_not_awaited()
        manager.update_provider.assert_not_awaited()
        manager.load_provider.assert_not_awaited()
        manager.delete_provider.assert_not_awaited()

    async def test_system_one_routes_through_native_client(self):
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
