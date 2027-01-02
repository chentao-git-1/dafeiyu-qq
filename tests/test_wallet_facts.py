"""Synthetic financial facts at the same private heartbeat entry used by the scheduler."""
from datetime import datetime, timedelta
from types import SimpleNamespace
import unittest

import test_heartbeat_integration as integration
import test_heartbeat_tasks as notebook
from astrbot_plugin_fishworld.core import BEIJING


class GoalFacts(unittest.TestCase):
    def setUp(self):
        notebook.HeartbeatTasksTest.setUp(self)
        self.now += 12 * 3600
        self.clock = datetime.fromtimestamp(self.now, BEIJING)

    def prompt(self, body, *, at=None, binding=None, error=False):
        raw = f"{at or self.clock:%m-%d 周二 %H:%M} · 晴\n你在：家\n{body}"
        result = SimpleNamespace(isError=error, content=[SimpleNamespace(type="text", text=raw)])
        return self.fish.heartbeat_prompt_for(binding or self.binding, self.now, {}, overview=result)

    def test_targets_compare_independently_without_editing_or_reserving(self):
        self.notes.add("P1", "攒够 800 贝再买一辆电动车")
        self.notes.add("P2", "想买头灯（预算 60 贝）")
        self.notes.add("P2", "储蓄目标：100 贝")
        prior = self.notes.pending()
        body = ("钱包：100 贝\n\n上次看过之后：\n10:00 下班了：在小店打零工，拿到 57 贝工钱，另外拿了 3 贝小费\n"
                "10:10 买了鱼饵，花了 15 贝，还剩 100 贝。\n\n这里能买（world_do）：\n· 头灯 lamp —— 55 贝")
        prompt, tasks = self.prompt(body)
        self.assertIn("还差 700 贝", prompt)
        self.assertIn("若按待办金额 60 贝支出", prompt)
        self.assertIn("预计余 40 贝", prompt)
        self.assertIn("钱包正好达到目标金额", prompt)
        self.assertIn("未核实成交价", prompt)
        self.assertEqual(tasks, prior)
        self.assertEqual(self.prompt(body), (prompt, tasks))
        self.assertEqual(self.notes.pending(), prior)

    def test_zero_is_known_and_estimates_are_not_payments(self):
        self.notes.add("P1", "买一本书，预计花 30 贝")
        self.notes.add("P1", "存到 120 贝")
        prompt, _ = self.prompt("身体：不饿\n钱包：0 贝")
        self.assertIn("估算还差 30 贝", prompt)
        self.assertIn("还差 120 贝", prompt)
        self.assertNotIn("已支付", prompt)
        prompt, _ = self.prompt("钱包：150 贝")
        self.assertIn("高出目标金额 30 贝", prompt)
        self.assertIn("预计余 120 贝", prompt)
        prompt, _ = self.prompt("身体：不饿")
        self.assertIn("钱包未核实", prompt)
        self.assertNotIn("预计余", prompt)

    def test_explicit_target_and_estimate_with_a_material_name(self):
        self.notes.add("P1", "攒钱买电动车，目标 800 贝")
        self.notes.add("P1", "我的储蓄目标是 500 贝")
        self.notes.add("P2", "买不锈钢锅（预算 60 贝）")
        prompt, _ = self.prompt("钱包：320 贝")
        self.assertIn("还差 480 贝", prompt)
        self.assertIn("还差 180 贝", prompt)
        self.assertIn("预计余 260 贝", prompt)

    def test_missing_conflicting_or_quoted_balances_are_unknown(self):
        self.notes.add("P1", "攒到200贝")
        for body in ("手账：两项合计 120 贝", "身体：不饿\n\n钱包：120 贝", "未读：1 条\n钱包：120 贝",
                     "钱包：120 贝\n钱包：140 贝", "钱包：120 贝左右", "钱包：-1 贝",
                     "钱包：120 贝\n—— 现在 12:00 · 在家 · 钱包：140 贝",
                     "上次看过之后：\n11:58 买了鱼饵，花了 10 贝，还剩 120 贝。",
                     "某鱼#123（消息，今天 11:50）：\n> 钱包：120 贝"):
            with self.subTest(body=body):
                prompt, _ = self.prompt(body)
                self.assertIn("钱包未核实", prompt)
                self.assertNotIn("还差", prompt)

    def test_no_guess_from_tentative_dropped_or_compound_tasks(self):
        dropped = self.notes.add("P1", "攒够 150 贝")
        self.notes.complete(dropped, "攒够 150 贝")
        for text in ("再攒 100 贝", "今天赚 200 贝", "帮朋友攒够 300 贝", "买杯奶茶", "储蓄目标：500 元",
                     "攒够 600 贝买头灯，算了", "我已存到 500 贝", "存到 500 贝了吗？", "攒够 500 贝买头灯又不想买了",
                     "买过头灯，预算60贝", "买头灯（预算60贝", "存到800贝买车吗", "攒够800贝买车再借钱",
                     "买书，预算 20 贝，另留 50 贝", "攒到 10.5 贝", "存到 0 贝", "看到标价 800 贝"):
            self.notes.add("P1", text)
        prompt, _ = self.prompt("钱包：45 贝")
        self.assertNotIn("钱包对照", prompt)

    def test_only_current_private_bound_overview_and_offered_tasks(self):
        self.notes.add("P1", "存到 120 贝")
        for changes in (dict(at=self.clock-timedelta(minutes=5)), dict(error=True)):
            self.assertNotIn("钱包对照", self.prompt("钱包：30 贝", **changes)[0])
        for other in ({"umo":"other"}, {"umo":"group", "group_id":"33"}):
            self.fish._heartbeat_notes(other).add("P1", "存到 120 贝")
            if other.get("group_id"):
                self.fish.store.data["binding"] = other
            self.assertNotIn("钱包对照", self.prompt("钱包：30 贝", binding=other)[0])
        self.fish.store.data["binding"] = self.binding
        self.notes.add("P0", "很长的待办" * 1100)
        prompt, tasks = self.prompt("钱包：30 贝")
        self.assertEqual(tasks, [])
        self.assertNotIn("钱包对照", prompt)


class NativeGoal(unittest.IsolatedAsyncioTestCase):
    setUp = integration.HeartbeatIntegration.setUp
    load = integration.HeartbeatIntegration.load
    bind = integration.HeartbeatIntegration.bind
    notes = integration.HeartbeatIntegration.notes
    read_world = integration.HeartbeatIntegration.read_world
    start_request = integration.HeartbeatIntegration.start_request

    async def test_goal_reaches_first_request_without_another_read_or_action(self):
        await self.bind()
        self.activity = "午睡"
        await self.plugin.check()
        self.calls.clear()
        self.notes().add("P1", "攒到 800 贝再去买电动车")
        self.now += 300
        self.activity = "看书"
        self.body = "不饿\n钱包：310 贝"
        await self.plugin.check()
        event, = self.events
        request = await self.start_request(event)
        self.assertIn("还差 490 贝", request.prompt)
        self.assertEqual(self.calls, [("world_now", {})])
        self.assertEqual(len(self.notes().pending()), 1)
        self.action_client.call_tool_with_reconnect.assert_not_awaited()
        self.qq_send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main(argv=[__file__])
