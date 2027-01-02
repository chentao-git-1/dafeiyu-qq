"""A bound heartbeat's optional fishing history, with only synthetic receipts."""
import unittest

import test_fishing_history as replay
from astrbot.core.provider.entities import ProviderRequest
from dafeiyu.dialogue.generation import BEGIN as CONTRACT, request_contract
from dafeiyu.dialogue.prompt_cache import project_turn_data


BEGIN = "<!-- BEGIN_FISHWORLD_FISHING_HISTORY -->"
END = "<!-- END_FISHWORLD_FISHING_HISTORY -->"


class FishingHistorySection(unittest.IsolatedAsyncioTestCase):
    setUp = replay.NativeDecision.setUp
    asyncSetUp = replay.NativeDecision.asyncSetUp
    bind = replay.NativeDecision.bind
    load = replay.NativeDecision.load
    action = replay.NativeDecision.action
    finish = replay.NativeDecision.finish
    read_world = replay.NativeDecision.read_world
    request_for = replay.NativeDecision.request_for
    round_trip = replay.NativeDecision.round_trip

    def attach(self, event, base=""):
        req = ProviderRequest(prompt="", func_tool=self.tools, system_prompt=base)
        self.plugin.fishing.attach(event, req)
        return req

    async def test_only_fresh_history_is_framed_once_without_touching_the_tools(self):
        self.assertNotIn(BEGIN, self.request.system_prompt)
        previous = ""
        for result in (replay.WIN, replay.MISS):
            prompt = await self.round_trip(result)
            raw = replay.history.reference(self.plugin.store.data, 3, self.now, replay.SOUTH)
            self.assertTrue(raw)
            self.assertNotEqual(raw, previous)
            self.assertEqual(prompt.count(BEGIN), 1)
            self.assertEqual(prompt.count(END), 1)
            self.assertIn("\n" + BEGIN + raw + "\n" + END, prompt)
            self.assertEqual(prompt.count(raw), 1)
            if previous:
                self.assertNotIn(previous, prompt)
            previous = raw
            # Both a second hook and a rebuilt tool registry must be idempotent.
            self.plugin.fishing.attach(self.wake, self.request)
            self.assertEqual(self.request.system_prompt, prompt)
            rebuilt = self.attach(self.wake, prompt)
            self.assertEqual(rebuilt.system_prompt, prompt)
            self.assertEqual(rebuilt.func_tool.openai_schema(), self.tools.openai_schema())
        self.assertEqual(self.action_client.call_tool_with_reconnect.await_count, 2)
        self.qq_send.assert_not_awaited()

    async def test_history_appears_changes_and_disappears_after_the_same_prefix(self):
        def project():
            base = request_contract("固定角色", {}, True, nonce="a"*32)
            req = self.attach(self.wake, base)
            rows = [dict(role="system", content=req.system_prompt), dict(role="user", content="上一轮"),
                    dict(role="assistant", content="已完成的上一轮"), dict(role="user", content="本轮通知")]
            project_turn_data(rows, CONTRACT, world_wake=True, cache_window=True)
            return rows

        empty = project()
        for result in (replay.WIN, replay.MISS):
            await self.round_trip(result)
            raw = replay.history.reference(self.plugin.store.data, 3, self.now, replay.SOUTH)
            rows = project()
            self.assertEqual(rows[:-1], empty[:-1])
            self.assertEqual(rows[-1]["content"].count(BEGIN + raw + "\n" + END), 1)
            self.assertTrue(rows[-1]["content"].endswith("本轮通知"))
        self.wake.set_extra("fishworld_due_p0", True)
        self.assertEqual(project(), empty)
        self.qq_send.assert_not_awaited()

    async def test_unavailable_history_and_private_turns_preserve_unrelated_text(self):
        await self.round_trip(replay.WIN)
        base = "本轮资料以原样保留。近30天自己的钓鱼记录（示例）"
        self.assertEqual(self.attach(self.direct, base).system_prompt, base)
        for flag in ("fishworld_manual_wake", "fishworld_manual_test", "fishworld_due_p0",
                     "fishworld_peer_notifications", "dafeiyu_semantic_forgetting", "dafeiyu_public_privacy"):
            with self.subTest(flag=flag):
                self.wake.set_extra(flag, True)
                self.assertEqual(self.attach(self.wake, base).system_prompt, base)
                self.wake.set_extra(flag, None)
        self.wake.set_extra("dafeiyu_context_epoch", 4)
        self.assertEqual(self.attach(self.wake, base).system_prompt, base)
        self.qq_send.assert_not_awaited()

    async def test_active_cast_hint_is_not_fishing_history(self):
        await self.round_trip(replay.WIN)
        await self.action(self.wake, "world_do", {"id": "cast-bait-plain"}, replay.rig.CAST)
        for event in (self.wake, self.direct):
            prompt = self.attach(event).system_prompt
            self.assertIn("这竿还没有结束通知", prompt)
            self.assertNotIn(BEGIN, prompt)
            self.assertNotIn(END, prompt)
        self.qq_send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main(argv=[__file__])
