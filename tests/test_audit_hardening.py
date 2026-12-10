"""Regressions for audit hardening: defensive guards, offloaded I/O, and KV-cache prefix stability."""
import asyncio
import datetime as dt
import importlib
import json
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

    async def test_heartbeat_contact_budget_and_fishworld_sections_project_off_system_prefix(self):
        def build_heartbeat_wire(stamp, secs, extra_sections=""):
            system = (
                "BASE_SYSTEM\n"
                + provider_contract.MARKER
                + "\n<!-- BEGIN_DAFEIYU_OWNER_CONTACT_BUDGET -->\n"
                + json.dumps({"beijing_now": stamp, "seconds_since_last_activity": secs}, ensure_ascii=False)
                + "\n<!-- END_DAFEIYU_OWNER_CONTACT_BUDGET -->"
                + extra_sections
            )
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": "旧消息"},
                {"role": "assistant", "content": "旧回复"},
                {"role": "user", "content": "【鱼的世界后台唤醒】"},
            ]
            prompt_cache.project_turn_data(messages, provider_contract.MARKER, world_wake=True)
            return messages

        first = build_heartbeat_wire("2026-12-06T18:48:20.123456+08:00", 120.5)
        second = build_heartbeat_wire(
            "2026-12-06T18:48:26.987654+08:00",
            126.9,
            extra_sections=(
                "\n<!-- BEGIN_FISHWORLD_GLOBAL_TENDENCIES -->\n倾向资料\n<!-- END_FISHWORLD_GLOBAL_TENDENCIES -->"
                "\n<!-- BEGIN_FISHWORLD_TIEBA_PENDING -->\n待阅候选\n<!-- END_FISHWORLD_TIEBA_PENDING -->"
                "\n<!-- BEGIN_FISHWORLD_BOARD_POSITION -->\n本轮 world_now 的棋局记录\n棋盘\n<!-- END_FISHWORLD_BOARD_POSITION -->"
            ),
        )
        self.assertEqual(first[0]["content"], second[0]["content"])
        self.assertNotIn("OWNER_CONTACT_BUDGET", first[0]["content"])
        self.assertNotIn("FISHWORLD_GLOBAL_TENDENCIES", second[0]["content"])
        self.assertNotIn("FISHWORLD_TIEBA_PENDING", second[0]["content"])
        self.assertNotIn("FISHWORLD_BOARD_POSITION", second[0]["content"])
        self.assertIn("18:48:26.987654", second[-1]["content"])
        self.assertIn("待阅候选", second[-1]["content"])
        self.assertIn("棋盘", second[-1]["content"])

    async def test_initiative_review_checklist_fail_closed_and_retry_error_feedback(self):
        from dafeiyu.initiative.spontaneous_policy import (
            comparison_sources_hint,
            parse_initiative_review,
            review_initiative as review_world,
        )
        from dafeiyu.dialogue.review import structured_result
        conv_ev = importlib.import_module("data.plugins.dafeiyu_companion.conversation_evidence")

        already_sent = [
            {"source": "world_activity:" + "a" * 64, "kind": "world_activity", "body": "刚才打完零工。"},
            {"source": "conversation:abc123", "kind": "conversation", "body": None},
            {"source": "direction:67", "kind": "intention", "body": "想整理笔记。"},
        ]
        hint = comparison_sources_hint(already_sent)
        self.assertIn("world_activity:" + "a" * 64, hint)
        self.assertIn("direction:67", hint)
        self.assertNotIn("conversation:abc123", hint)

        # Unambiguous rejection (same_information or worth_sending=False) with partial comparisons returns False instead of ValueError.
        dup_reject = json.dumps({
            "facts_supported": True,
            "worth_sending": False,
            "new_information": "",
            "comparisons": [{"source": "world_activity:" + "a" * 64, "relation": "same_information"}],
            "reason": "与已发零工消息重复",
        }, ensure_ascii=False)
        self.assertFalse(parse_initiative_review(dup_reject, "打完零工啦", already_sent))

        # Approval with missing required comparison source MUST still fail closed with ValueError naming the missing ID.
        incomplete_approve = json.dumps({
            "facts_supported": True,
            "worth_sending": True,
            "new_information": "新观察",
            "comparisons": [{"source": "world_activity:" + "a" * 64, "relation": "different_topic"}],
            "reason": "新话题",
        }, ensure_ascii=False)
        with self.assertRaises(ValueError) as ctx_err:
            parse_initiative_review(incomplete_approve, "今天有个新观察", already_sent)
        self.assertIn("direction:67", str(ctx_err.exception))

        # structured_result passes safe error reason to retry attempt.
        seen_instructions = []
        async def fake_call(_prompt, instruction):
            seen_instructions.append(instruction)
            if len(seen_instructions) == 1:
                return incomplete_approve
            return json.dumps({
                "facts_supported": True,
                "worth_sending": True,
                "new_information": "新观察",
                "comparisons": [
                    {"source": "world_activity:" + "a" * 64, "relation": "different_topic"},
                    {"source": "direction:67", "relation": "different_topic"},
                ],
                "reason": "新话题",
            }, ensure_ascii=False)

        self.assertTrue(await structured_result(
            fake_call,
            {"draft": "今天有个新观察"},
            "POLICY",
            lambda raw: parse_initiative_review(raw, "今天有个新观察", already_sent),
            5,
        ))
        self.assertEqual(len(seen_instructions), 2)
        self.assertIn("direction:67", seen_instructions[1])

        # Both world_activity and conversation review prompts include the required comparison checklist.
        prov = NS(text_chat=AsyncMock(return_value=NS(completion_text=dup_reject)))
        self.assertFalse(await review_world(
            prov,
            {"id": "w1", "kind": "world_activity", "day": "2026-12-06", "occurred_at": "2026-12-06T18:00+08:00", "note": "散步"},
            "去散步了",
            [],
            already_sent,
        ))
        self.assertIn("direction:67", prov.text_chat.await_args.kwargs["system_prompt"])

        conv_reject = json.dumps({
            "attribution": {"subject": "discussion", "owner_quote": ""},
            "facts_supported": True,
            "worth_sending": False,
            "new_information": "",
            "comparisons": [],
            "reason": "无需重复续话",
        }, ensure_ascii=False)
        prov_conv = NS(text_chat=AsyncMock(return_value=NS(completion_text=conv_reject)))
        self.assertFalse(await conv_ev.review_initiative(
            prov_conv,
            {"id": "c1", "kind": "conversation", "evidence": "今天有点困"},
            "困了就歇会儿吧",
            [],
            already_sent,
        ))
        self.assertIn("direction:67", prov_conv.text_chat.await_args.kwargs["system_prompt"])

    async def test_choose_initiative_retries_schema_error_and_chat_share_window_relaxes(self):
        from dafeiyu.initiative.spontaneous_policy import choose_initiative
        world_act = importlib.import_module("data.plugins.dafeiyu_dialogue.world_activity")

        cand = {
            "id": "world_activity:w1",
            "kind": "world_activity",
            "day": "2026-12-06",
            "occurred_at": "2026-12-06T20:30+08:00",
            "note": "在家泡了杯热茶。",
        }
        bad_quote = json.dumps({
            "candidate_id": "world_activity:w1",
            "text": "刚才在家泡了杯热茶，暖呼呼的。",
            "source_quote": "不存在的原句",
            "reason": "随手分享",
            "related_message_ids": [],
            "activity_day": "2026-12-06",
            "reconsider_after_minutes": 25,
            "await_reply": False,
        }, ensure_ascii=False)
        good_quote = json.dumps({
            "candidate_id": "world_activity:w1",
            "text": "刚才在家泡了杯热茶，暖呼呼的。",
            "source_quote": "在家泡了杯热茶。",
            "reason": "随手分享",
            "related_message_ids": [],
            "activity_day": "2026-12-06",
            "reconsider_after_minutes": 25,
            "await_reply": False,
        }, ensure_ascii=False)
        prov = NS(text_chat=AsyncMock(side_effect=[NS(completion_text=bad_quote), NS(completion_text=good_quote)]))
        source, body, minutes, await_reply = await choose_initiative(
            prov, [cand], [], [], "2026-12-06", include_reply_intent=True
        )
        self.assertEqual(source["id"], "world_activity:w1")
        self.assertEqual(minutes, 25)
        self.assertFalse(await_reply)
        self.assertEqual(prov.text_chat.await_count, 2)
        self.assertIn("Initiative lacks a current source", prov.text_chat.await_args_list[1].kwargs["system_prompt"])

        # Same state: chat share after >2h is allowed, while immediate duplicate progress is still blocked.
        event = _owner_event("wake")
        facts = {"你在": "家 · 客厅", "在做": "发呆"}
        old_chat = world_act.proposed_share(
            NS(get_extra=lambda k, d=None: {"auto": True, "facts": facts, "shares": []} if k == world_act.FLOW else d),
            "在家发呆想爸爸了。",
            {"share": "chat", "topic": "在家想爸爸"},
        )
        self.assertIsNotNone(old_chat)
        old_chat["stamp"] = time.time() - 7300  # >2 hours ago
        event.set_extra(world_act.FLOW, {"auto": True, "facts": facts, "shares": [old_chat]})
        self.assertIsNotNone(world_act.proposed_share(event, "在家发呆想爸爸了。", {"share": "chat", "topic": "在家想爸爸"}))
        self.assertIsNone(world_act.proposed_share(event, "我还在家呢。", {"share": "progress", "topic": "在家进度"}))

    async def test_fishworld_mood_grounding_tolerates_tool_prefix_and_spacing_and_trims_seen(self):
        mood_mod = importlib.import_module("data.plugins.dafeiyu_dialogue.self_mood")
        hb_tasks = importlib.import_module("data.plugins.astrbot_plugin_fishworld.heartbeat_tasks")

        receipt_text = "好的，你打包了关东煮，8 贝，还剩 408 贝，带在身上。"
        ctx = {
            "sources": {
                "world_do:1": ("a" * 24, time.time(), receipt_text),
                "world_update:1": ("b" * 24, time.time(), "你换上了浅蓝针织衫，整个人暖和不少。"),
            },
            "tone": "平静",
            "mid": "fishworld_1",
        }
        # 1. tool:world_do prefix + missing space ("8贝") -> matches verbatim slice "8 贝"
        c1 = mood_mod.grounded_change(ctx, {"source": "tool:world_do", "quote": "你打包了关东煮，8贝...", "tone": "开心", "delta": 3}, False)
        self.assertIsNotNone(c1)
        self.assertIn("8 贝", c1["cause"]["text"])
        # 2. world_update source works
        c2 = mood_mod.grounded_change(ctx, {"source": "tool:world_update", "quote": "换上了浅蓝针织衫", "tone": "满足", "delta": 2}, False)
        self.assertIsNotNone(c2)
        self.assertEqual(c2["cause"]["kind"], "world_update")
        # 3. Hallucinated quote is still rejected
        self.assertIsNone(mood_mod.grounded_change(ctx, {"source": "tool:world_do", "quote": "凭空编造的句子", "tone": "开心", "delta": 2}, False))
        # 4. REST["chatting"] exists and MAX_SEEN prunes oversized state on load
        self.assertIn("chatting", hb_tasks.REST)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "state.json"
            raw = fish_core.fresh_state(time.time())
            raw["seen"] = [f"h{i}" for i in range(fish_core.MAX_SEEN + 200)]
            p.write_text(json.dumps(raw), encoding="utf-8")
            store = fish_core.StateStore(p, time.time())
            self.assertEqual(len(store.data["seen"]), fish_core.MAX_SEEN)
            self.assertEqual(store.data["seen"][-1], f"h{fish_core.MAX_SEEN + 199}")

    async def test_active_chat_quiet_guard_and_world_action_tool_enforcement(self):
        from dafeiyu.initiative.spontaneous_store import InitiativeStore
        from dafeiyu.dialogue import generation, prompt_cache, tool_reference

        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            store = InitiativeStore(
                Path(tmp) / "proactive.db",
                clock=lambda: now,
                config={"active_chat_quiet_minutes": 10, "world_share_min_gap_minutes": 20},
            )
            self.assertEqual(store.status()["active_chat_quiet_minutes"], 10)
            self.assertEqual(store.status()["world_share_min_gap_minutes"], 20)
            # Fresh incoming owner message triggers 10-minute active-chat quiet guard for BOTH companion and world_share
            self.assertTrue(store.observe_incoming("m1", now))
            self.assertFalse(store.eligible())
            self.assertIsNone(store.due())
            self.assertFalse(store.reserve_contact("world:w_chat_1"))
            # Outgoing owner reply resets the 10-minute quiet window
            now += 30
            store.observe_outgoing()
            now += 24  # 24s after reply (previous live interruption pattern)
            self.assertFalse(store.eligible())
            self.assertIsNone(store.due())
            self.assertFalse(store.reserve_contact("world:w_chat_2"))
            now += 575  # 599s after reply
            self.assertFalse(store.eligible())
            self.assertFalse(store.reserve_contact("world:w_chat_3"))
            now += 1  # 600s after reply -> unblocked
            self.assertTrue(store.eligible())
            # world_share succeeds once, then 20-minute cooldown blocks rapid back-to-back world shares
            self.assertTrue(store.reserve_contact("world:w_ok_1"))
            self.assertFalse(store.reserve_contact("world:w_inflight"))
            store.finish_contact("world:w_ok_1", True)
            now += 24  # 24s after previous world_share
            self.assertFalse(store.reserve_contact("world:w_too_soon"))
            now += 19 * 60 + 35  # 19m59s after previous world_share
            self.assertFalse(store.reserve_contact("world:w_still_cooling"))
            now += 1  # 20m after previous world_share -> unblocked
            self.assertTrue(store.reserve_contact("world:w_ok_2"))
            store.finish_contact("world:w_ok_2", True)
            now += 20 * 60
            day, slot = store.due()
            epoch = store.epoch()
            # Unanswered proactive share uses share_pause, NOT blocked by active-chat guard;
            # and blocks immediate world_share 15s later via shared initiative_contacts cooldown.
            self.assertTrue(store.reserve(day, slot, "life:1", "life", epoch))
            self.assertTrue(store.begin_send(day, slot, epoch, "分享一件小事"))
            store.finish(day, slot, "sent", confirmed=True)
            now += 15
            self.assertFalse(store.reserve_contact("world:w_after_ordinary"))
            self.assertTrue(store.confirm_share_pause(day, slot, epoch, 5))
            now += 5 * 60
            self.assertTrue(store.sharing_again_without_reply())

        # Prompt rules enforce calling world_do/world_go/world_update instead of text-only promises
        self.assertIn("world_do / world_go / world_update", prompt_cache.DATA_POLICY)
        self.assertIn("严禁只用纯文字口头说", prompt_cache.DATA_POLICY)
        self.assertIn("实际调用对应世界工具", generation.POLICY)
        self.assertIn("world_do / world_go / world_update", tool_reference.SHIPPED_BLOCKS["DAFEIYU_FISH_WORLD"][1])
        self.assertIn("普通闲聊、接梗、表达情绪时不需要先调用工具", tool_reference.SHIPPED_BLOCKS["DAFEIYU_FISH_WORLD"][1])

    async def test_two_step_trip_intention_and_internal_world_share_filter(self):
        intentions = importlib.import_module("data.plugins.astrbot_plugin_fishworld.intentions")
        plans = importlib.import_module("data.plugins.astrbot_plugin_fishworld.plans")
        world_act = importlib.import_module("data.plugins.dafeiyu_dialogue.world_activity")

        # 1. Two-step QQ transit follow-on captures the second leg after world_go
        event = _owner_event("骑车去吧")
        event.set_extra("dafeiyu_world_activity", {"auto": False, "change": "出发 burger"})
        event.set_extra("dafeiyu_confirmed_delivery", [{
            "kind": "reply",
            "text": "行行行，听你的\n我这就掉头回浪花汉堡门口取车，三分钟就到\n取了车再骑去旧书店，这回不拿腿走了",
            "at": time.time(),
        }])
        item = intentions.proposed(event, None, None, False)
        self.assertIsNotNone(item)
        self.assertEqual(item[0], "骑去旧书店")
        self.assertEqual(item[1], "私聊已说出口")
        # Without world_go started in this turn, casual chatter must NOT create a trip intention
        event_no_trip = _owner_event("聊聊")
        event_no_trip.set_extra("dafeiyu_confirmed_delivery", [{
            "kind": "reply",
            "text": "取了车再骑去旧书店，这回不拿腿走了",
            "at": time.time(),
        }])
        self.assertIsNone(intentions.proposed(event_no_trip, None, None, False))
        self.assertIn("两步行程", plans.PLAN_POLICY)

        # 2. Internal sentinels ("不动", "本轮自主活动", meta-bracket self-talk) are NEVER sent as world_share
        for bad in ("不动", "不动。", "（不动）", "本轮自主活动。", "（发给你了吗？ 没有。 ）"):
            ev = _owner_event("wake")
            ev.set_extra(world_act.FLOW, {"auto": True, "facts": {"你在": "旧书店"}, "shares": []})
            self.assertIsNone(world_act.proposed_share(ev, bad, {"share": "progress", "topic": "读书"}))
        # Resting flag also blocks world_share
        ev_rest = _owner_event("wake")
        ev_rest.set_extra(world_act.FLOW, {"auto": True, "facts": {"你在": "旧书店"}, "shares": []})
        ev_rest.set_extra("fishworld_heartbeat_resting", True)
        self.assertIsNone(world_act.proposed_share(ev_rest, "我在旧书店接着看书呢", {"share": "chat", "topic": "看书"}))
        # Normal world_share still passes
        ev_ok = _owner_event("wake")
        ev_ok.set_extra(world_act.FLOW, {"auto": True, "facts": {"你在": "旧书店"}, "shares": []})
        self.assertIsNotNone(world_act.proposed_share(ev_ok, "我在旧书店挑到一本有意思的旧书~", {"share": "chat", "topic": "挑书"}))

    async def test_heartbeat_todo_drop_cancels_obsolete_task_with_reason(self):
        hb_notes = importlib.import_module("data.plugins.astrbot_plugin_fishworld.heartbeat_notes")
        hb_tasks = importlib.import_module("data.plugins.astrbot_plugin_fishworld.heartbeat_tasks")

        with tempfile.TemporaryDirectory() as tmp:
            notes = hb_notes.HeartbeatNotes(Path(tmp), {"umo": "u1"}, "k1")
            tid = notes.add("P1", "问许药师嘴里起泡用什么药，买回来")
            self.assertEqual([t["id"] for t in notes.pending()], [tid])

            class _FakePlugin(hb_tasks.HeartbeatTasks):
                def __init__(self):
                    self.store = NS(data={"heartbeat": {}})

                def follow_scope(self, _ev):
                    return ("u1", "k1")

            plugin = _FakePlugin()
            # Empty/too-short reason must NOT cancel the task
            ev_bad = _owner_event("wake")
            ev_bad.set_extra("fishworld_wake_id", "w1")
            turn_bad = hb_tasks.HeartbeatTurn(notes=notes, scope=("u1", "k1"), wake="w1", tasks={tid: "问许药师嘴里起泡用什么药，买回来"})
            ev_bad.set_extra(hb_tasks.TURN, turn_bad)
            ev_bad.set_extra("dafeiyu_generation_valid", True)
            ev_bad.set_extra(hb_tasks.CHOICE, {"todo_drop": {"id": tid, "reason": " "}})
            plugin.heartbeat_finish(ev_bad, accepted=False)
            self.assertEqual([t["id"] for t in notes.pending()], [tid])

            # Valid reason cancels the task cleanly without needing a purchase receipt
            ev_ok = _owner_event("wake")
            ev_ok.set_extra("fishworld_wake_id", "w2")
            turn_ok = hb_tasks.HeartbeatTurn(notes=notes, scope=("u1", "k1"), wake="w2", tasks={tid: "问许药师嘴里起泡用什么药，买回来"})
            ev_ok.set_extra(hb_tasks.TURN, turn_ok)
            ev_ok.set_extra("dafeiyu_generation_valid", True)
            ev_ok.set_extra(hb_tasks.CHOICE, {"todo_drop": {"id": tid, "reason": "嘴里起泡已经好了，不用再买药"}})
            plugin.heartbeat_finish(ev_ok, accepted=False)
            self.assertEqual(notes.pending(), [])
            md = notes.path.read_text("utf-8")
            self.assertIn("- [x] P1 问许药师嘴里起泡用什么药，买回来（已取消：嘴里起泡已经好了，不用再买药）", md)
            self.assertIn("todo_drop", fish_core.heartbeat_prompt(dt.datetime.now(fish_core.BEIJING), "无"))

    async def test_initiative_parse_decision_specific_reasons_and_whitespace_tolerant_quote(self):
        from dafeiyu.initiative.spontaneous_policy import parse_decision

        cand = {
            "id": "world_activity:w9",
            "kind": "world_activity",
            "day": "2026-12-06",
            "note": "在便利店打包了关东煮，8 贝，热乎乎的。",
        }
        base_obj = {
            "candidate_id": "world_activity:w9",
            "text": "刚才打包了热乎乎的关东煮",
            "source_quote": "打包了关东煮，8贝...",
            "reason": "随手分享",
            "related_message_ids": [],
            "activity_day": "2026-12-06",
            "reconsider_after_minutes": 25,
            "await_reply": False,
        }
        # 1. Whitespace/ellipsis difference in verbatim quote passes cleanly
        source, text, minutes, await_reply = parse_decision(
            json.dumps(base_obj, ensure_ascii=False), [cand], [], include_reply_intent=True
        )
        self.assertEqual(source["id"], "world_activity:w9")
        self.assertEqual(minutes, 25)
        self.assertFalse(await_reply)
        # 2. Wrong activity_day gives specific candidate day hint
        bad_day = dict(base_obj, activity_day="2026-12-07")
        with self.assertRaises(ValueError) as err_day:
            parse_decision(json.dumps(bad_day, ensure_ascii=False), [cand], [])
        self.assertIn("2026-12-06", str(err_day.exception))
        # 3. Over-length text gives specific length hint
        bad_len = dict(base_obj, text="哈" * 125)
        with self.assertRaises(ValueError) as err_len:
            parse_decision(json.dumps(bad_len, ensure_ascii=False), [cand], [])
        self.assertIn("125", str(err_len.exception))
        # 4. Invented quote is still rejected
        bad_quote = dict(base_obj, source_quote="完全没出现过的话")
        with self.assertRaises(ValueError) as err_q:
            parse_decision(json.dumps(bad_quote, ensure_ascii=False), [cand], [])
        self.assertIn("source_quote", str(err_q.exception))
        # 5. Conversation candidate accepts tinglan_reply quote and punctuation differences
        conv_cand = {
            "id": "conversation:c1",
            "kind": "conversation",
            "day": "2026-12-09",
            "evidence": "可以",
            "tinglan_reply": "那我先去老街夜市转一圈，回来再跟你说！",
        }
        conv_obj = dict(
            base_obj,
            candidate_id="conversation:c1",
            activity_day="2026-12-09",
            source_quote="“那我先去老街夜市转一圈,回来再跟你说!”",
        )
        src2, _, _, _ = parse_decision(json.dumps(conv_obj, ensure_ascii=False), [conv_cand], [], include_reply_intent=True)
        self.assertEqual(src2["id"], "conversation:c1")

    def test_fishworld_autonomy_nudges_for_empty_todo_and_repeated_workplace(self):
        import os
        from data.plugins.astrbot_plugin_fishworld.heartbeat_notes import HeartbeatNotes
        from data.plugins.astrbot_plugin_fishworld.heartbeat_tasks import HeartbeatTasks

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binding = {"umo": "u1", "account": "a1"}
            notes = HeartbeatNotes(root, binding, "k" * 16)
            notes.pending()
            now = dt.datetime(2026, 12, 9, 15, 0, tzinfo=dt.timezone(dt.timedelta(hours=8))).timestamp()
            os.utime(notes.path, (now - 20 * 3600, now - 20 * 3600))
            act_dir = notes.directory / "activity"
            act_dir.mkdir(parents=True, exist_ok=True)
            (act_dir / "2026-12-08.md").write_text(
                "- 10:00 下班了：在浪花汉堡打零工\n- 15:00 下班了：在浪花汉堡打零工\n", encoding="utf-8"
            )
            (act_dir / "2026-12-09.md").write_text(
                "- 11:00 下班了：在浪花汉堡打零工\n- 14:00 好的，你在浪花汉堡上了一班\n", encoding="utf-8"
            )
            nudges = HeartbeatTasks._autonomy_nudges(notes, now, [])
            joined = "\n".join(nudges)
            self.assertIn("todo_add", joined)
            self.assertIn("浪花汉堡", joined)
            # With an active pending task, todo_add nudge is omitted
            nudges_with_todo = HeartbeatTasks._autonomy_nudges(notes, now, [{"id": "1", "text": "买东西"}])
            self.assertNotIn("todo_add", "\n".join(nudges_with_todo))

    def test_idle_no_activity_reconsider_is_capped_while_active_reading_is_preserved(self):
        from types import SimpleNamespace as NS
        from data.plugins.astrbot_plugin_fishworld import heartbeat_pace as pace

        at = dt.datetime(2026, 12, 10, 12, 55, tzinfo=dt.timezone(dt.timedelta(hours=8))).timestamp()
        idle_world = NS(isError=False, content=[NS(type="text", text="12-10 周四 12:55 · 阴 2°C\n你在：家（厨房）")])
        active_world = NS(isError=False, content=[NS(type="text", text="12-10 周四 12:55 · 阴 2°C\n你在：家（客厅）\n在做：看书")])

        rec_idle = {}
        pace.choose(rec_idle, {"reconsider_after_minutes": 40}, idle_world, at, last_action="")
        self.assertEqual(rec_idle["pace"]["until"], at + pace.IDLE_NO_ACTIVITY_CAP_MINUTES * 60)

        rec_active = {}
        pace.choose(rec_active, {"reconsider_after_minutes": 40}, active_world, at, last_action="")
        self.assertEqual(rec_active["pace"]["until"], at + 40 * 60)

    def test_reading_world_do_receipt_is_recognized_as_progress(self):
        from types import SimpleNamespace as NS
        from data.plugins.astrbot_plugin_fishworld.heartbeat_tasks import tool_receipt, proves_task

        tool = NS(mcp_server_name="fish-world", name="world_do")
        res = NS(isError=False, content=[NS(type="text", text="《晾衣绳上的四季》阮青禾 · 第 5 段（共 7 段）「夜班」，13:49 读完")])
        rc = tool_receipt(tool, {"id": "read-liangyisheng"}, res)
        self.assertIsNotNone(rc)
        self.assertEqual(rc.kind, "progress")
        self.assertIn("《晾衣绳上的四季》", rc.text)
        # In-progress reading segment must not prematurely complete a reading task
        self.assertFalse(proves_task("把《晾衣绳上的四季》读完", rc.text, rc))


if __name__ == "__main__":
    unittest.main()
