"""Exercise the actual scheduler with a simulated clock, model and FishWorld."""
import asyncio
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

import test_heartbeat_scheduler as fixture
from data.plugins.astrbot_plugin_fishworld import heartbeat_tasks, sleep_choice


class SleepChoice(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        case = self.case = fixture.HeartbeatScheduler()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.active = "睡觉（起床 world_do 填 wake）"
        self.provider = NS(text_chat=AsyncMock(return_value=NS(completion_text='{"wake_after_minutes": 17}')))
        case.context.get_using_provider_async = AsyncMock(return_value=self.provider)
        self.tool = fixture.MCPTool(fixture.Tool(name="world_do", inputSchema={"type": "object"}),
                                   Mock(), "fish-world")
        self.tool.call = AsyncMock(return_value=fixture.CallToolResult(
            content=[fixture.TextContent(type="text", text="你醒了，起来了。")]))
        case.context.get_llm_tool_manager = lambda: NS(get_func=lambda n: self.tool if n == "world_do" else None)

    async def test_chosen_time_survives_restart_and_wakes_once_with_unread_intact(self):
        case = self.case
        case.incoming = fixture.SPEECH
        await case.fish.check()
        alarm = case.state["heartbeat"]["sleep_choice"]["wake_at"]
        self.assertEqual(alarm, case.now + 17*60)
        case.fish.store = fixture.StateStore(case.fish.path, case.now)
        case.state = case.fish.store.data
        case.incoming = ""
        case.now = alarm - 10
        await case.fish.check()
        self.tool.call.assert_not_awaited()
        case.now = alarm
        await asyncio.gather(case.fish.check(), case.fish.check())
        self.assertEqual(self.tool.call.await_args.kwargs, {"id": "wake"})
        self.tool.call.assert_awaited_once()
        self.provider.text_chat.assert_awaited_once()
        self.assertTrue(case.state["heartbeat"]["inbox"])
        case.active = ""
        case.now += 300
        await case.fish.check()
        self.assertNotIn("sleep_choice", case.state["heartbeat"])
        self.assertEqual(len(case.queue), 1)
        case.context.send_message.assert_not_awaited()

    async def test_bedtime_choice_across_midnight_and_manual_wake(self):
        case = self.case
        case.now += 13*3600+55*60
        record = case.state["heartbeat"] = {"scope": [case.binding["umo"], case.state["key_hash"]], "inbox": []}
        e = fixture.Event("night")
        e.is_private_chat = lambda: True
        e.unified_msg_origin = case.binding["umo"]
        e.get_sender_id = lambda: case.binding["sender_id"]
        await case.fish.heartbeat_receipt(e, self.tool, {"id": "sleep"}, "好的，你开始睡觉了。")
        turn = heartbeat_tasks.HeartbeatTurn(Mock(), tuple(record["scope"]), "night", [], [])
        e.set_extra(heartbeat_tasks.TURN, turn)
        case.state["busy"] = dict(id="night", started=case.now)
        e.set_extra("fishworld_heartbeat_snapshot", {"at": case.now, "result": None,
                    "wake_id": "night", "scope": tuple(record["scope"])})
        e.set_extra("dafeiyu_generation_valid", True)
        e.set_extra(heartbeat_tasks.CHOICE, {"wake_after_minutes": 390})
        case.fish.heartbeat_finish(e, accepted=True)
        case.state["busy"] = None
        self.assertEqual(record["sleep_choice"]["wake_at"], case.now+390*60)
        case.now += 350*60
        await case.fish.check()
        self.provider.text_chat.assert_not_awaited()
        self.tool.call.assert_not_awaited()
        e.set_extra("fishworld_heartbeat_snapshot", None)
        await case.fish.heartbeat_receipt(e, self.tool, {"id": "wake"}, "你醒了，起来了。")
        case.active = ""
        case.now += 40*60
        await case.fish.check()
        self.assertNotIn("sleep_choice", record)
        self.tool.call.assert_not_awaited()

    async def test_invalid_decision_and_uncertain_receipt_do_not_force_or_repeat_wake(self):
        case = self.case
        self.provider.text_chat.return_value.completion_text = '{"wake_after_minutes":false}'
        await case.fish.check()
        self.assertNotIn("wake_at", case.state["heartbeat"]["sleep_choice"])
        case.now += 900
        self.provider.text_chat.return_value.completion_text = '{"wake_after_minutes":0}'
        await case.fish.check()
        self.tool.call.assert_not_awaited()
        self.tool.call.side_effect = TimeoutError
        case.now += 2
        await case.fish.check()
        case.now += 300
        await case.fish.check()
        self.tool.call.assert_awaited_once()
        self.assertFalse(case.state["heartbeat"]["sleep_choice"].get("confirmed"))
        self.assertFalse(case.queue)


if __name__ == "__main__":
    unittest.main(verbosity=2)
