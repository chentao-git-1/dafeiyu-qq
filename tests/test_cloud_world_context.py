"""Offline coverage of the deployed snapshot format and the native heartbeat boundary."""
import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]


def load_adapter():
    # This suite tests the shipped plugin without starting AstrBot or a QQ adapter.
    modules = {name: ModuleType(name) for name in (
        "astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.star",
    )}
    modules["astrbot.api"].logger = Mock()
    modules["astrbot.api.event"].filter = SimpleNamespace(on_llm_request=lambda **kw: lambda fn: fn)
    star = modules["astrbot.api.star"]
    star.Context = object
    star.Star = type("Star", (), {"__init__": lambda self, context: None})
    star.register = lambda *args: lambda cls: cls
    spec = importlib.util.spec_from_file_location("world_context_under_test", ROOT / "plugins/dafeiyu_world_context/main.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


world = load_adapter()


class SnapshotContract(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.plugin = world.WorldContext(None)
        self.plugin.line = "在码头 <世界>"
        self.plugin.fetched_at = 1000
        self.request = SimpleNamespace(system_prompt="system")

    async def inject(self, age=10, platform="dafeiyu-qq", **extras):
        event = SimpleNamespace(get_platform_id=lambda: platform, get_extra=extras.get)
        with patch.object(world.time, "monotonic", return_value=1000 + age):
            await self.plugin.inject(event, self.request)

    async def test_contract_formats_fresh_bounded_data_once(self):
        await self.inject(dafeiyu_generation_contract=True)
        await self.inject(dafeiyu_generation_contract=True)
        self.assertEqual(self.request.system_prompt.count(world.BEGIN), 1)
        body = self.request.system_prompt.split(world.BEGIN)[1].split(world.END)[0]
        self.assertNotIn("<", body)
        self.assertEqual(json.loads(body), {"snapshot": self.plugin.line, "fresh_for_simple_status": True})
        self.request.system_prompt = ""
        await self.inject(age=91, dafeiyu_generation_contract=True)
        self.assertIn('"fresh_for_simple_status": false', self.request.system_prompt)

    async def test_dialogue_prefetch_removes_equivalent_snapshot(self):
        with patch.object(sys, "path", [str(ROOT / "src"), str(ROOT), *sys.path]):
            from plugins.dafeiyu_dialogue.prompt_cache import merge_world_snapshot
        await self.inject(dafeiyu_generation_contract=True)
        merged, removed = merge_world_snapshot(self.request.system_prompt, self.plugin.line)
        self.assertEqual(merged, "system")
        self.assertGreater(removed, 0)

    async def test_heartbeat_foreign_and_expired_requests_are_untouched(self):
        await self.inject(fishworld_heartbeat_snapshot={}, dafeiyu_generation_contract=True)
        await self.inject(platform="other")
        await self.inject(age=601)
        self.assertEqual(self.request.system_prompt, "system")

    async def test_legacy_prompt_retains_world_status(self):
        await self.inject()
        await self.inject()
        self.assertEqual(self.request.system_prompt.count(self.plugin.line), 1)
        self.assertIn(world.LEGACY_HEADER, self.request.system_prompt)

    async def test_get_only_endpoint_legacy_file_and_secret_handling(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            url = "https://world.example.invalid/v1/now"
            cfg.write_text(json.dumps({"now_api": url, "key": "test-only"}), encoding="utf-8-sig")
            response = SimpleNamespace(status=200, text=AsyncMock(return_value="【世界】 你上次活动是读书"))
            session = MagicMock()
            session.get.return_value.__aenter__.return_value = response
            with patch.object(world, "CONFIG_PATH", cfg.with_name("missing.json")), patch.object(world, "FALLBACK_CONFIG", cfg), patch.object(world.aiohttp, "ClientSession") as client:
                client.return_value.__aenter__.return_value = session
                await self.plugin._fetch()
            session.get.assert_called_once_with(url, headers={"Authorization": "Bearer test-only"}, allow_redirects=False)
            session.post.assert_not_called()
            self.assertEqual(self.plugin.line, "上次活动是读书")
            cfg.write_text(json.dumps({"now_api": url.replace("https:", "http:"), "key": "test-only"}))
            with patch.object(world, "CONFIG_PATH", cfg), patch.object(world.aiohttp, "ClientSession") as client:
                with self.assertRaises(ValueError):
                    await self.plugin._fetch()
                client.assert_not_called()

    async def test_initialize_twice_and_terminate(self):
        with patch.object(self.plugin, "_loop", new=AsyncMock(side_effect=asyncio.Event().wait)):
            await self.plugin.initialize()
            first = self.plugin.task
            await self.plugin.initialize()
            self.assertIs(self.plugin.task, first)
            await asyncio.sleep(0)
            await self.plugin.terminate()
            self.assertTrue(first.cancelled())
            self.assertIsNone(self.plugin.task)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
