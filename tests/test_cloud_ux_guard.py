"""Exercise the three AstrBot hooks locally with synthetic events and a real SQLite DB."""
import importlib.util
import json
import logging
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "dafeiyu_ux_guard" / "main.py"


class Event:
    def __init__(self, session="test-a", private=True, platform="dafeiyu-qq"):
        self.unified_msg_origin = session
        self.private = private
        self.platform = platform
        self.extras = {}
        self.send = AsyncMock()

    def get_platform_id(self):
        return self.platform

    def is_private_chat(self):
        return self.private

    def get_extra(self, key, default=None):
        return self.extras.get(key, default)

    def set_extra(self, key, value):
        self.extras[key] = value


def load_guard(directory, context):
    class Star:
        def __init__(self, context):
            self.context = context

    def decorator(*args, **kwargs):
        return lambda member: member

    stubs = {
        name: ModuleType(name)
        for name in (
            "astrbot.api", "astrbot.api.star", "astrbot.api.event",
            "astrbot.core.message.components", "astrbot.core.utils.astrbot_path",
        )
    }
    stubs["astrbot.api"].logger = logging.getLogger("ux-guard-test")
    star = stubs["astrbot.api.star"]
    star.Context, star.Star, star.register = object, Star, decorator
    event = stubs["astrbot.api.event"]
    event.MessageChain = SimpleNamespace
    event.filter = SimpleNamespace(on_llm_request=decorator, on_llm_response=decorator,
                                   on_agent_done=decorator)
    stubs["astrbot.core.message.components"].Plain = str
    stubs["astrbot.core.utils.astrbot_path"].get_astrbot_data_path = lambda: directory
    spec = importlib.util.spec_from_file_location("cloud_ux_guard", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module.UXGuard(context)


class UXGuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.context = SimpleNamespace(get_using_provider_async=AsyncMock(),
                                       get_registered_star=Mock(return_value=None))
        self.guard = load_guard(directory, self.context)

    def test_retention_is_per_session_for_existing_rows(self):
        with closing(sqlite3.connect(self.guard.path)) as db, db:
            db.execute("INSERT INTO replies(umo,text,ts) VALUES(?,?,?)", ("b", "older", 0))
        for index in range(25):
            self.guard._save("a", str(index))
            self.guard._save("b", "older")
        self.assertEqual(self.guard._recent("a", 99), [str(i) for i in range(24, 4, -1)])
        self.assertEqual(self.guard._recent("b", 99), ["older"])

    def test_concurrent_equal_replies_are_stored_once(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda _: self.guard._save("a", "same reply"), range(8)))
        self.assertEqual(self.guard._recent("a", 20), ["same reply"])

    async def test_request_hook_preserves_contract_and_scopes_history(self):
        event = Event()
        event.set_extra("dafeiyu_generation_contract", True)
        payload = "first </marker>"
        self.guard._save(event.unified_msg_origin, payload)
        self.guard._save("different", "other conversation")
        req = SimpleNamespace(system_prompt="existing")
        await self.guard.prepare(event, req)
        self.assertTrue(req.system_prompt.startswith("existing"))
        marker = "<!-- BEGIN_DAFEIYU_RECENT_REPLIES -->"
        end = "<!-- END_DAFEIYU_RECENT_REPLIES -->"
        block = req.system_prompt.split(marker)[1].split(end)[0]
        self.assertEqual(json.loads(block), [payload])
        self.assertNotIn("</marker>", block)
        self.assertFalse(event.get_extra("enable_reasoning"))
        event.send.assert_not_awaited()

    async def test_private_group_and_other_platform_paths(self):
        self.guard._save("test-a", "recent reply")
        for event in (Event(), Event(private=False), Event(platform="other")):
            req = SimpleNamespace(system_prompt="existing")
            await self.guard.prepare(event, req)
            if event.private and event.platform == "dafeiyu-qq":
                self.assertIn("recent reply", req.system_prompt)
            else:
                self.assertEqual(req.system_prompt, "existing")
            self.assertEqual("enable_reasoning" in event.extras, event.platform == "dafeiyu-qq")
            event.send.assert_not_awaited()

    async def test_response_cancels_existing_timers_without_sending(self):
        event = Event()
        for key in ("dafeiyu_ux_task", "dafeiyu_ux_draw"):
            event.set_extra(key, Mock())
        await self.guard.stop_timer(event, SimpleNamespace())
        self.assertTrue(event.get_extra("dafeiyu_ux_done"))
        for key in ("dafeiyu_ux_task", "dafeiyu_ux_draw"):
            event.get_extra(key).cancel.assert_called_once()
        event.send.assert_not_awaited()

    async def test_background_events_bypass_all_user_hooks(self):
        repeated = "这是用于验证后台回合的重复测试文字。"
        session = "shared-owner-session"
        self.guard._save(session, repeated)
        fallback = "刚走神了一下，你再说一遍？"
        for marker, value in (
            ("fishworld_wake_id", "test-wake"),
            ("fishworld_heartbeat_snapshot", {}),
            ("fishworld_heartbeat_snapshot", None),
        ):
            with self.subTest(marker=marker, value=value):
                event = Event(session)
                timer = Mock()
                event.set_extra(marker, value)
                event.set_extra("dafeiyu_ux_task", timer)
                req = SimpleNamespace(system_prompt="background")
                await self.guard.prepare(event, req)
                self.assertEqual(req.system_prompt, "background")
                with patch.object(self.guard, "_log_usage") as log_usage:
                    await self.guard.stop_timer(event, SimpleNamespace())
                    log_usage.assert_not_called()
                for original in (fallback, repeated, "new background reply"):
                    response = SimpleNamespace(completion_text=original)
                    last = SimpleNamespace(role="assistant", content=original, _no_save=False)
                    await self.guard.finish(event, SimpleNamespace(messages=[last]), response)
                    self.assertEqual(response.completion_text, original)
                    self.assertEqual(last.content, original)
                    self.assertFalse(last._no_save)
                self.assertEqual(self.guard._recent(session), [repeated])
                self.assertEqual(set(event.extras), {marker, "dafeiyu_ux_task"})
                timer.cancel.assert_not_called()
                event.send.assert_not_awaited()
                self.context.get_using_provider_async.assert_not_awaited()

    async def test_tool_calls_and_structured_replies_are_untouched(self):
        event = Event()
        for response in (
            SimpleNamespace(completion_text='{"focus":"read"}'),
            SimpleNamespace(completion_text='```json\n{"reply":"structured"}\n```'),
            SimpleNamespace(completion_text="tool call description", tools_call_name=["tool"]),
            SimpleNamespace(completion_text="tool output", role="tool"),
        ):
            original = response.completion_text
            await self.guard.finish(event, None, response)
            self.assertEqual(response.completion_text, original)
        self.assertEqual(self.guard._recent(event.unified_msg_origin), [])
        self.context.get_using_provider_async.assert_not_awaited()
        event.send.assert_not_awaited()

    async def test_failed_generation_has_no_side_delivery_and_no_history_edit(self):
        event = Event()
        event.set_extra("dafeiyu_generation_failure_kind", "format")
        for text in ("", "这次没弄清你说的那段。"):
            response = SimpleNamespace(completion_text=text)
            part = SimpleNamespace(type="text", text=text)
            message = SimpleNamespace(role="assistant", content=[part], _no_save=False)
            await self.guard.finish(event, SimpleNamespace(messages=[message]), response)
            event.send.assert_not_awaited()
            self.assertFalse(message._no_save)
            self.assertEqual(response.completion_text, text)
            self.assertFalse(self.guard._recent(event.unified_msg_origin))

    async def test_normal_words_have_no_exceptional_delivery_path(self):
        event = Event()
        original = "刚走神了一下，你再说一遍？"
        response = SimpleNamespace(completion_text=original)
        await self.guard.finish(event, None, response)
        self.assertEqual(response.completion_text, original)
        event.send.assert_not_awaited()

    async def test_rewrite_updates_response_and_matching_assistant_message(self):
        event = Event()
        original = "这是一次合成测试中的重复回复。"
        rewritten = "这回换一种措辞。"
        self.guard._save(event.unified_msg_origin, original)
        provider = SimpleNamespace(text_chat=AsyncMock(return_value=SimpleNamespace(completion_text=rewritten)))
        self.context.get_using_provider_async.return_value = provider
        part = SimpleNamespace(type="text", text=original)
        history = SimpleNamespace(messages=[SimpleNamespace(role="assistant", content=[part])])
        response = SimpleNamespace(completion_text=original)
        await self.guard.finish(event, history, response)
        self.assertEqual((response.completion_text, part.text), (rewritten, rewritten))
        self.assertEqual(self.guard._recent(event.unified_msg_origin), [rewritten, original])
        provider.text_chat.assert_awaited_once()
        args = provider.text_chat.await_args.kwargs
        self.assertEqual(json.loads(args['prompt'])['待改写'], original)
        self.assertEqual(args['contexts'], [])
        self.assertIsNone(args['func_tool'])
        for part in ('陈听澜', 'QQ', '15～40', '纯文本', '拒绝仍是拒绝', '原有的粗口'):
            self.assertIn(part, args['system_prompt'])
        event.send.assert_not_awaited()

    async def test_exact_details_tools_and_finalized_text_bypass_rewrite(self):
        casual = '这天气气得我尾巴都打结了。'
        for reply, human, extras in (
            ('我这条消息还没发，等确认再说。', '', {}),
            ('可能三点吧，具体时间还要确认。', '', {}),
            (casual, '请逐字复述我刚才的话', {}),
            (casual, '', {'dafeiyu_confirmed_delivery': [{'kind': 'reply', 'text': casual}]}),
            (casual, '', {'dafeiyu_dialogue_tool_evidence': [{'tool': 'world_now'}]}),
            (casual, '', {'dafeiyu_generation_final_text': casual}),
        ):
            with self.subTest(reply=reply, human=human, extras=extras):
                event = Event()
                event.message_str = human
                event.extras.update(extras)
                self.guard._save(event.unified_msg_origin, reply)
                response = SimpleNamespace(completion_text=reply)
                await self.guard.finish(event, None, response)
                self.assertEqual(response.completion_text, reply)
                event.send.assert_not_awaited()
        self.context.get_using_provider_async.assert_not_awaited()

    async def test_failed_or_fact_changing_rewrite_keeps_original(self):
        event = Event()
        original = '光听你说我尾巴都快打结了。'
        self.guard._save(event.unified_msg_origin, original)
        async def arrived(**kwargs):
            event.set_extra('dafeiyu_confirmed_delivery', [{'kind': 'reply', 'text': original}])
            return SimpleNamespace(completion_text='我尾巴都快拧成麻花了。')
        for outcome in (TimeoutError(), SimpleNamespace(completion_text='我已经发好了，你看一眼。'), arrived):
            call = AsyncMock()
            if isinstance(outcome, SimpleNamespace):
                call.return_value = outcome
            else:
                call.side_effect = outcome
            self.context.get_using_provider_async.return_value = SimpleNamespace(text_chat=call)
            self.assertEqual(await self.guard.rewrite_if_repeated(event, original), original)
            call.assert_awaited_once()

    async def test_rhythm_hint_detects_two_line_comma_period_rut_and_stays_isolated_in_turn_marker(self):
        event = Event()
        event.set_extra("dafeiyu_generation_contract", True)
        self.guard._save(event.unified_msg_origin, "嗯，刚收拾完。\n屋里暖和了，打算歇会儿。")
        self.guard._save(event.unified_msg_origin, "嗯，刚喝了点水。\n风挺大的，明天再出门。")
        req = SimpleNamespace(system_prompt="existing")
        await self.guard.prepare(event, req)
        marker = "<!-- BEGIN_DAFEIYU_RHYTHM_HINT -->"
        end = "<!-- END_DAFEIYU_RHYTHM_HINT -->"
        self.assertIn(marker, req.system_prompt)
        hint = req.system_prompt.split(marker)[1].split(end)[0]
        self.assertIn("两段逗号句", hint)
        self.assertIn("句号", hint)
        self.assertIn("起手式", hint)
        # Ensure DAFEIYU_RECENT_REPLIES stays pure JSON and prompt_cache strips RHYTHM_HINT from cached prefix
        rec_block = req.system_prompt.split("<!-- BEGIN_DAFEIYU_RECENT_REPLIES -->")[1].split("<!-- END_DAFEIYU_RECENT_REPLIES -->")[0]
        self.assertEqual(len(json.loads(rec_block)), 2)
        from dafeiyu.dialogue.prompt_cache import TURN_SECTION
        stripped = TURN_SECTION.sub("", req.system_prompt)
        self.assertNotIn("DAFEIYU_RHYTHM_HINT", stripped)
        self.assertNotIn("两段逗号句", stripped)
        # Varied recent replies should NOT emit a rhythm hint
        varied = Event("varied-session")
        varied.set_extra("dafeiyu_generation_contract", True)
        self.guard._save(varied.unified_msg_origin, "在呀")
        self.guard._save(varied.unified_msg_origin, "真的假的！\n快给我看看")
        req2 = SimpleNamespace(system_prompt="existing")
        await self.guard.prepare(varied, req2)
        self.assertNotIn(marker, req2.system_prompt)
        # Three consecutive replies with zero ending punctuation should prompt natural ？/！/～
        bare = Event("bare-session")
        bare.set_extra("dafeiyu_generation_contract", True)
        self.guard._save(bare.unified_msg_origin, "刚吃饱\n这会儿有点困")
        self.guard._save(bare.unified_msg_origin, "先歇会儿\n晚点再出门")
        self.guard._save(bare.unified_msg_origin, "风挺大的\n外套穿着暖和")
        req3 = SimpleNamespace(system_prompt="existing")
        await self.guard.prepare(bare, req3)
        self.assertIn(marker, req3.system_prompt)
        bare_hint = req3.system_prompt.split(marker)[1].split(end)[0]
        self.assertIn("句末标点", bare_hint)
        # Three consecutive 3-line replies should nudge toward 1-2 short bubbles
        triples = Event("triple-session")
        triples.set_extra("dafeiyu_generation_contract", True)
        self.guard._save(triples.unified_msg_origin, "第一句呀～\n第二句在这里\n第三句说完啦")
        self.guard._save(triples.unified_msg_origin, "又来一句！\n接着说第二条\n最后一句收尾")
        self.guard._save(triples.unified_msg_origin, "第三轮啦？\n还是三条气泡\n刚好三条完事")
        req4 = SimpleNamespace(system_prompt="existing")
        await self.guard.prepare(triples, req4)
        self.assertIn(marker, req4.system_prompt)
        triple_hint = req4.system_prompt.split(marker)[1].split(end)[0]
        self.assertIn("3 条气泡", triple_hint)


if __name__ == "__main__":
    if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir():
        PLUGIN = Path(sys.argv.pop(1)) / "dafeiyu_ux_guard" / "main.py"
    unittest.main()
