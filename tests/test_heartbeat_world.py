"""Exercise the heartbeat's native MCP read and its delivery to the first model request."""
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import test_fishworld_followthrough as native
from data.plugins.astrbot_plugin_fishworld import board, heartbeat_pace as pace
from data.plugins.astrbot_plugin_fishworld import heartbeat_world as heartbeat
from data.plugins.dafeiyu_dialogue import provider_contract, turn_audit, world_prefetch


def overview(*lines, minutes_ago=0):
    at = datetime.now(heartbeat.BEIJING) - timedelta(minutes=minutes_ago)
    return native.result("\n".join([at.strftime("%m-%d 周一 %H:%M") + " · 晴", "你在：家", *lines]))


class NativeHeartbeat(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dialogue, self.fish, self.world = native.app(Path(tmp.name))
        self.tools = native.toolset(self.world)
        self.tool = self.tools.get_tool("world_now")
        self.fish.context = SimpleNamespace(get_llm_tool_manager=lambda: SimpleNamespace(get_func=self.tools.get_tool))
        self.binding = self.fish.store.data["binding"]

    async def test_reads_native_tool_only_once(self):
        result = await heartbeat.read_overview(self.fish, self.binding)
        self.assertIn("你在：家", heartbeat.overview_text(result))
        self.assertEqual(self.world.log, [("world_now", {})])

    async def test_slow_read_has_one_bounded_budget_without_repeating_world_now(self):
        async def simulated_read(context, **arguments):
            self.assertGreater(context.tool_call_timeout, 5)
            return overview("身体：精力充沛")
        self.tool.call = AsyncMock(side_effect=simulated_read)
        wait = heartbeat.asyncio.wait_for
        with patch.object(heartbeat.asyncio, "wait_for", wraps=wait) as outer:
            self.assertIsNotNone(await heartbeat.read_overview(self.fish, self.binding, full=True))
        self.tool.call.assert_awaited_once()
        self.assertEqual(self.tool.call.await_args.kwargs, {"full": True})
        self.assertEqual(outer.call_args.kwargs["timeout"], self.tool.call.await_args.args[0].tool_call_timeout)
        self.assertLessEqual(outer.call_args.kwargs["timeout"], 15)

    async def test_rejects_invalid_stale_and_rebound_results(self):
        for result in (native.result("没有位置"), native.result("错误", True), overview(minutes_ago=5)):
            self.tool.call = AsyncMock(return_value=result)
            self.assertIsNone(await heartbeat.read_overview(self.fish, self.binding))
            self.tool.call.assert_awaited_once()
        self.tool.call = AsyncMock(side_effect=TimeoutError)
        self.assertIsNone(await heartbeat.read_overview(self.fish, self.binding))
        self.tool.call.assert_awaited_once()

        async def rebind(*_args):
            self.fish.store.data["key_hash"] = "replacement"
            return overview()

        self.tool.call = AsyncMock(side_effect=rebind)
        self.assertIsNone(await heartbeat.read_overview(self.fish, self.binding))
        self.tool.call.assert_awaited_once()
        self.tool.active = False
        self.tool.call = AsyncMock()
        self.assertIsNone(await heartbeat.read_overview(self.fish, self.binding))
        self.tool.call.assert_not_awaited()

    def test_sleep_is_only_a_current_activity(self):
        for row in ("在做：睡觉（07:00 结束）", "同时：午睡（14:00 结束）", "在做：打个盹（15:49 结束）"):
            self.assertTrue(heartbeat.sleeping(overview(row)))
        self.assertFalse(heartbeat.sleeping(overview("在做：看书", "", "在这里能做（world_do）：",
                                                     "· 上床睡觉 sleep", "上次看过之后：", "05:00 睡觉结束了")))
        self.assertFalse(heartbeat.sleeping(overview("身体：有点困", "", "栖墨#91（消息，今天 18:30）：", "> 在做：睡觉")))

    def test_body_needs_only_from_the_native_personal_field(self):
        self.assertIsNone(heartbeat.body_needs(overview("在做：读书", "", "上次看过之后：", "身体：很冷")))
        self.assertIsNone(heartbeat.body_needs(overview("栖墨#91（消息，今天 18:30）：", "> 身体：很饿")))
        self.assertEqual(heartbeat.body_needs(overview("身体：没感到饿 · 精力充沛 · 体感正合适（外面 -5°C）")), [])
        needs = heartbeat.body_needs(overview("身体：吃撑了 · 有点累 · 体感很热（屋里 22°C） · 淋湿了"))
        self.assertEqual(set(needs), {"吃撑了", "有点累", "体感很热", "淋湿了"})
        self.assertTrue(heartbeat.body_needs_attention(["体感有点热"], ["体感很热"]))
        self.assertFalse(heartbeat.body_needs_attention(["体感很热"], ["体感热"]))
        self.assertTrue(heartbeat.body_needs_attention(["体感非常冷"], ["体感冻死了"]))
        self.assertFalse(heartbeat.body_needs_attention(["体感冻死了"], ["体感冷"]))
        self.assertFalse(heartbeat.body_needs_attention(["体感热死了"], ["体感非常热"]))
        self.assertTrue(heartbeat.body_needs_attention(["体感热"], ["体感冷"]))
        self.assertFalse(heartbeat.body_needs_attention(["很累", "很饿"], ["有点累", "肚子饿了"]))

    def test_board_reads_only_an_actionable_header_and_both_colours(self):
        move = "五子棋轮到你落子（15:13 前）"
        native_board = ["和主人下五子棋（你执白，主人执黑）", "黑（主人）：h8、h9", "白（你）：a15"]
        position = board.current_turn(heartbeat.overview_text(overview(move, "", *native_board)))
        self.assertEqual(position.stones, tuple(native_board[1:]))
        self.assertFalse(position.invitation)
        self.assertIsNone(board.current_turn(heartbeat.overview_text(overview("在做：等主人落子", "", move, *native_board))))
        self.assertIsNone(board.current_turn(heartbeat.overview_text(overview("栖墨#91（消息，今天 15:09）：", "> "+move))))
        partial = board.current_turn(heartbeat.overview_text(overview(move, "", "> "+native_board[0], *native_board[1:])))
        self.assertFalse(partial.stones)

    def test_a_board_turn_crossing_midnight_keeps_its_identity(self):
        invite = "主人约你下五子棋（00:08 前答复：gomoku-yes 下、gomoku-no 不下）"
        before = board.current_turn("12-31 周四 23:59\n你在：家\n" + invite)
        after = board.current_turn("01-01 周五 00:00\n你在：家\n" + invite)
        tomorrow = board.current_turn("01-02 周六 00:00\n你在：家\n" + invite)
        self.assertEqual(before.key, after.key)
        self.assertNotEqual(after.key, tomorrow.key)

    def test_native_deadlines_across_midnight_ignore_menus_and_speech(self):
        at = datetime(2026, 11, 30, 23, 55, tzinfo=heartbeat.BEIJING).timestamp()
        page = native.result("11-30 周一 23:55\n你在：步行去书店的路上，00:10 到\n"
                             "同时：听歌（00:05 结束）\n\n小鱼#22（消息，今天 23:55）：\n> 在做：画画（23:57 结束）")
        _, end = pace.current_activity(page, at)
        self.assertEqual(end, at + 600)
        short = native.result("11-30 周一 23:55\n你在：家\n在这里能做（world_do）：\n· 看书（00:10 结束）")
        for invalid in (True, "30", -2, 1441):
            with self.subTest(invalid=invalid):
                record = {}
                pace.choose(record, {"reconsider_after_minutes": invalid}, short, at)
                self.assertNotIn("pace", record)

    def test_countdown_does_not_change_scene_or_push_back_the_next_decision(self):
        at = datetime(2026, 11, 30, 12, 0, tzinfo=heartbeat.BEIJING).timestamp()
        page = native.result("11-30 周一 12:00\n你在：家\n在做：读书（还剩 25 分钟）")
        record = {}
        pace.choose(record, {}, page, at)
        self.assertEqual(record["pace"]["until"], at + 1500)
        page = native.result("11-30 周一 12:05\n你在：家\n在做：读书（还剩 22 分钟）")
        pace.observe(record, page, at + 300)
        self.assertEqual(record["pace"]["until"], at + 1500)
        page = native.result("11-30 周一 12:10\n你在：家\n在做：读书（还剩 3 分钟）")
        pace.observe(record, page, at + 600)
        self.assertEqual(record["pace"]["until"], at + 780)

    def test_unread_keeps_the_dated_quote_and_excludes_previous_reads(self):
        heading = "小满#123（消息，今天 12:32）："
        result = overview("未读：0 条", "", heading, "> 你到了吗？", "> 我在图书馆。",
                          "小满#123（消息，今天 12:01，12:03 已经看到过一次）：", "> 早先的话")
        self.assertEqual(heartbeat.unread_rows(result), [heading+"\n> 你到了吗？\n> 我在图书馆。"])
        self.assertTrue(heartbeat.unread(result))
        self.assertTrue(heartbeat.unread(overview("未读：2 条消息")))
        self.assertFalse(heartbeat.unread(overview("未读：0 条", "", "> 未读：3 条", heading)))

    def test_standalone_excerpt_keeps_core_activity_attributed_messages_and_action_ids(self):
        fields = ["在做：看书（15:20 结束）", "同时：洗衣服（15:30 完成）", "未读：1 条"]
        menu = ["在这里能做（world_do）：", "· 洗碗 dishes —— 5 分钟"]
        food = ["能吃的（world_do）：", "· 米饭 eat-rice —— 15 分钟"]
        message = ["小满#123（当面，今天 12:32，图书馆）：", "> 你到了吗？", "> 我在图书馆。"]
        short = overview(*fields, "", *menu, "", *food, "", *message)
        self.assertEqual(heartbeat.bounded_overview(short), heartbeat.overview_text(short))
        long = overview(*fields, "", *menu, *["· 游览 option-"+str(i) for i in range(300)],
                        "", *food, "", *message, "景"*5500)
        shown = heartbeat.bounded_overview(long)
        for block in (fields[:2], menu, food, message):
            self.assertIn("\n".join(block), shown)
        self.assertIn(heartbeat.EXCERPT_NOTICE, shown)
        self.assertLessEqual(len(shown), heartbeat.EXCERPT_LIMIT)
        self.assertEqual(heartbeat.bounded_overview(overview("在做："+"甲"*4000)), "")
        combined = native.result(heartbeat.overview_text(short)+"\n"+heartbeat.overview_text(overview()))
        self.assertEqual(heartbeat.bounded_overview(combined), "")

    async def test_consumed_snapshot_reaches_wire_and_fallback_without_another_read(self):
        prompt = "这是本轮系统心跳。\n- [ ] 赴图书馆之约"
        event = native.Event(prompt, auto=True)
        event.message_obj.message_id = "fishworld_" + "1"*32
        event.set_extra("fishworld_wake_id", "2"*32)
        result = await heartbeat.read_overview(self.fish, self.binding)
        self.assertTrue(self.fish.watch_key_matches())
        event.set_extra(world_prefetch.HEARTBEAT, dict(result=result, scope=self.fish.follow_scope(event),
                                                       at=time.time(), wake_id="2"*32))
        request = SimpleNamespace(func_tool=self.tools, system_prompt=provider_contract.MARKER)
        await self.dialogue.prefetch_world_now(event, request)
        await self.dialogue.prefetch_world_now(event, request)
        turn_audit.arm(event, "fixture-nonce")
        payload = {"messages":[{"role":"system", "content":request.system_prompt}, {"role":"user", "content":prompt}]}
        with turn_audit.provider_attempt("fixture-nonce"):
            provider_contract.constrain_payload(payload, allow_contract=True)
        self.assertEqual(payload["messages"][-1]["content"].count("赴图书馆之约"), 1)
        self.assertIn("你在：家", payload["messages"][-1]["content"])
        self.assertEqual(self.world.log, [("world_now", {})])

        # Plain providers retain the attached section in the actual system prompt.
        event.set_extra("dafeiyu_provider_json_mode", False)
        plain_request = SimpleNamespace(func_tool=None, system_prompt="普通请求")
        await self.dialogue.prefetch_world_now(event, plain_request)
        self.assertIn("你在：家", plain_request.system_prompt)
        self.assertEqual(self.world.log, [("world_now", {})])

        with patch.object(world_prefetch.time, "time", return_value=time.time() + 301):
            self.assertIsNone(world_prefetch.latest(self.dialogue, event))
            await self.dialogue.prefetch_world_now(event, plain_request)
            self.assertNotIn("你在：家", plain_request.system_prompt)
        event.d[world_prefetch.HEARTBEAT]["wake_id"] = "3"*32
        await self.dialogue.prefetch_world_now(event, plain_request)
        self.assertNotIn("你在：家", plain_request.system_prompt)
        self.assertEqual(self.world.log, [("world_now", {})])


if __name__ == "__main__":
    unittest.main(argv=["test_heartbeat_world"])
