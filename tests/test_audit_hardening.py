"""Regressions for audit hardening: defensive guards, offloaded I/O, and KV-cache prefix stability."""
import asyncio
import importlib
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

STAGE = Path(sys.argv.pop(1)) if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir() else Path(__file__).resolve().parents[1] / "plugins"
if str(STAGE) not in sys.path:
    sys.path.insert(0, str(STAGE))
import data.plugins
if str(STAGE) not in data.plugins.__path__:
    data.plugins.__path__ = [str(STAGE), *list(data.plugins.__path__)]

from astrbot.core.message.components import Plain
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import AiocqhttpMessageEvent
from astrbot.core.provider.entities import ProviderRequest

fact_check = importlib.import_module("data.plugins.dafeiyu_dialogue.fact_check")
wardrobe = importlib.import_module("data.plugins.dafeiyu_dialogue.wardrobe")
prompt_cache = importlib.import_module("data.plugins.dafeiyu_dialogue.prompt_cache")
provider_contract = importlib.import_module("data.plugins.dafeiyu_dialogue.provider_contract")
routes_mod = importlib.import_module("data.plugins.dafeiyu_message_routes.main")
social_mod = importlib.import_module("data.plugins.dafeiyu_social.main")
fish_mod = importlib.import_module("data.plugins.astrbot_plugin_fishworld.main")
fish_core = importlib.import_module("data.plugins.astrbot_plugin_fishworld.core")
ux_mod = importlib.import_module("data.plugins.dafeiyu_ux_guard.main")
outbound_mod = importlib.import_module("data.plugins.dafeiyu_runtime.private_outbound")


def _owner_event(text="你好", uid="7000000001", contract=True):
    msg = AstrBotMessage()
    msg.type = MessageType.FRIEND_MESSAGE
    msg.self_id = "7000000002"
    msg.session_id = uid
    msg.group_id = ""
    msg.message_id = "m-hardening"
    msg.sender = MessageMember(uid, "owner")
    msg.message = [Plain(text)]
    msg.message_str = text
    msg.raw_message = {
        "post_type": "message",
        "self_id": "7000000002",
        "user_id": uid,
        "time": time.time(),
    }
    event = AiocqhttpMessageEvent(
        text, msg, PlatformMetadata("aiocqhttp", "test", "dafeiyu-qq"), uid, object()
    )
    if contract:
        event.set_extra("dafeiyu_generation_contract", True)
    return event


class DefensiveGuardsTests(unittest.TestCase):
    def test_fish_contacts_handles_missing_or_inactive_fishworld_plugin(self):
        for star in (None, NS(activated=False, star_cls=NS(store=NS(data={"talk_at": {"a": 1}}))),
                     NS(activated=True, star_cls=NS(store=None))):
            plugin = NS(context=NS(get_registered_star=lambda _name, s=star: s))
            self.assertEqual(fact_check._fish_contacts(plugin), {})

    def test_portrait_prompt_tolerates_unclassified_equipped_accessory(self):
        worn = {
            "look": "淡蓝色连衣裙",
            "accessories": ["银色别针", "草帽"],
            "place": "海边",
        }
        brief = wardrobe.portrait_prompt("手里拿着草帽看海", worn)
        self.assertIn("陈听澜此刻的生活照", brief)
        self.assertIn("淡蓝色连衣裙", brief)

    def test_provider_thinking_switches_support_custom_overrides(self):
        contracts = provider_contract.ProviderContracts(
            thinking_switches={
                "deepseek/deepseek-flash": None,
                "custom-route/custom-model": {"key": "thinking", "value": {"type": "enabled"}},
            }
        )
        self.assertNotIn(("deepseek", "deepseek-flash"), contracts.thinking_switches)
        self.assertEqual(
            contracts.thinking_switches[("custom-route", "custom-model")],
            ("thinking", {"type": "enabled"}),
        )
        self.assertIn(("aliyun-bailian", "deepseek-v4.1-flash"), contracts.thinking_switches)


class PromptCacheAndOffloadingTests(unittest.IsolatedAsyncioTestCase):
    async def test_routes_and_preferences_project_off_system_prefix_stably(self):
        cfg = {"platform_settings": {"enable_id_white_list": False, "id_whitelist": []}}
        ctx = NS(get_config=lambda *_a: cfg, register_web_api=lambda *_a: None, get_platform=lambda *_a: None)
        routes = routes_mod.MessageRoutes(ctx)
        social = social_mod.DafeiyuSocial.__new__(social_mod.DafeiyuSocial)
        social.context = ctx
        profile_a = {"voice": "auto", "memes": "auto", "proactive": True, "quiet_start": None, "quiet_end": None}
        profile_b = {"voice": "text", "memes": "off", "proactive": False, "quiet_start": 1380, "quiet_end": 480}

        async def build_wire(contacts, profile):
            routes.directory = AsyncMock(return_value={"800001": "家庭群"})
            routes.private_directory = AsyncMock(return_value=contacts)
            social.db = NS(profile=lambda _uid: profile)
            event = _owner_event("去聊两句", contract=True)
            req = ProviderRequest(system_prompt="BASE_SYSTEM\n" + provider_contract.MARKER, contexts=[])
            await social.preference_context(event, req)
            await routes.inject_routes(event, req)
            await routes.inject_routes(event, req)  # idempotent on repeat
            await routes.audit_final_request(event, req)
            self.assertTrue(routes.audit["private_directory_in_final_prompt"])
            self.assertEqual(req.system_prompt.count("<!-- BEGIN_DAFEIYU_ROUTES -->"), 1)
            messages = [
                {"role": "system", "content": req.system_prompt},
                {"role": "user", "content": "去聊两句"},
            ]
            prompt_cache.project_turn_data(messages, provider_contract.MARKER)
            return messages

        first = await build_wire(
            {"7000000011": {"name": "猛叔叔", "aliases": []}},
            profile_a,
        )
        second = await build_wire(
            {"7000000011": {"name": "猛叔叔<!-- END_DAFEIYU_ROUTES -->", "aliases": ["二叔"]},
             "7000000012": {"name": "田阿姨", "aliases": []}},
            profile_b,
        )
        self.assertEqual(first[0]["content"], second[0]["content"])
        self.assertNotIn("BEGIN_DAFEIYU_ROUTES", first[0]["content"])
        self.assertNotIn("BEGIN_DAFEIYU_PREFERENCES", first[0]["content"])
        self.assertIn("田阿姨", second[1]["content"])
        self.assertIn("文字优先", second[1]["content"])

    async def test_ux_guard_offloads_sqlite_calls_to_worker_thread(self):
        main_thread = threading.get_ident()
        seen_threads = []
        with tempfile.TemporaryDirectory() as tmp:
            ctx = NS(get_using_provider_async=AsyncMock(), get_registered_star=lambda _n: None)
            with patch.object(ux_mod, "get_astrbot_data_path", return_value=tmp):
                guard = ux_mod.UXGuard(ctx)
            orig_recent = guard._recent
            orig_save = guard._save

            def tracked_recent(*args, **kwargs):
                seen_threads.append(("recent", threading.get_ident()))
                return orig_recent(*args, **kwargs)

            def tracked_save(*args, **kwargs):
                seen_threads.append(("save", threading.get_ident()))
                return orig_save(*args, **kwargs)

            guard._recent = tracked_recent
            guard._save = tracked_save
            event = _owner_event("hello")
            req = ProviderRequest(system_prompt="base", contexts=[])
            await guard.prepare(event, req)
            await guard.finish(event, None, NS(completion_text="这天气不错呀，出去走走吧。", tools_call_name=[], role="assistant"))
            self.assertEqual([kind for kind, _ in seen_threads], ["recent", "recent", "save"])
            self.assertTrue(all(tid != main_thread for _, tid in seen_threads))

    async def test_fishworld_save_async_offloads_disk_write_and_respects_overrides(self):
        main_thread = threading.get_ident()
        write_threads = []
        with tempfile.TemporaryDirectory() as tmp:
            plugin = fish_mod.FishWorldPlugin.__new__(fish_mod.FishWorldPlugin)
            plugin.store = fish_core.StateStore(Path(tmp) / "state.json", time.time())
            plugin.storage_error = False
            orig_write = plugin.store.write_serialized

            def tracked_write(text):
                write_threads.append(threading.get_ident())
                return orig_write(text)

            plugin.store.write_serialized = tracked_write
            await plugin._save_async()
            self.assertEqual(len(write_threads), 1)
            self.assertNotEqual(write_threads[0], main_thread)

            called = []
            plugin._save = lambda: called.append("override")
            await plugin._save_async()
            self.assertEqual(called, ["override"])

    async def test_private_outbound_prepare_offloads_store_queries(self):
        main_thread = threading.get_ident()
        query_threads = []
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {"platform_settings": {"enable_id_white_list": False, "id_whitelist": []}}
            ctx = NS(get_config=lambda *_a: cfg, conversation_manager=None)
            po = outbound_mod.PrivateOutbound(ctx, Path(tmp))
            orig_recent = po.store.recent

            def tracked_recent(*args, **kwargs):
                query_threads.append(threading.get_ident())
                return orig_recent(*args, **kwargs)

            po.store.recent = tracked_recent
            event = _owner_event("你好呀")
            req = ProviderRequest(system_prompt="base", contexts=[], conversation=NS(cid="c1"))
            await po.prepare(event, req)
            self.assertEqual(len(query_threads), 1)
            self.assertNotEqual(query_threads[0], main_thread)


if __name__ == "__main__":
    unittest.main()
