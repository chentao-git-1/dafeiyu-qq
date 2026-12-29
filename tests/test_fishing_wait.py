"""Exercise actual bound MCP wrappers, the poller and restart with an offline clock."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

import test_heartbeat_integration as integration
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.provider.entities import ProviderRequest
from astrbot_plugin_fishworld import fishing
from mcp.types import CallToolResult, TextContent


CAST = "好的，你在礁石上甩出了一竿（用掉一只活虾饵，还剩 1 盒），最多等 5 分钟，鱼咬钩就收竿。"


def receipt(text=CAST, **kwargs):
    return CallToolResult(content=[TextContent(type="text", text=text)], **kwargs)


class FishingWait(unittest.IsolatedAsyncioTestCase):
    setUp = integration.HeartbeatIntegration.setUp
    bind = integration.HeartbeatIntegration.bind
    read_world = integration.HeartbeatIntegration.read_world
    load = integration.HeartbeatIntegration.load
    start_request = integration.HeartbeatIntegration.start_request
    finish = integration.HeartbeatIntegration.finish
    action = integration.HeartbeatIntegration.action

    async def asyncSetUp(self):
        self.direct = await self.bind()
        self.activity = "空闲"
        await self.plugin.check()
        self.wake, = self.events
        self.heartbeat = await self.start_request(self.wake)
        self.action_client.call_tool_with_reconnect.return_value = receipt()

    async def private(self):
        req = ProviderRequest(prompt="钓鱼", func_tool=self.tools, system_prompt="")
        await self.plugin.heartbeat_admit(self.direct, req)
        return req

    async def call(self, request, name="world_do", **args):
        event = self.wake if request is self.heartbeat else self.direct
        ctx = ContextWrapper(context=SimpleNamespace(event=event), tool_call_timeout=5)
        return await request.func_tool.get_tool(name).call(ctx, **(args or {"id":"cast-bait-shrimp"}))

    async def cast(self):
        await self.action(self.wake, "world_do", {"id":"cast-bait-shrimp"}, CAST)
        await self.finish(self.wake, {"reconsider_after_minutes": 40})
        self.assertEqual(self.plugin.store.data["fishing"]["at"], self.now)

    async def test_replay_fast_recasts_across_private_and_heartbeat_and_reload(self):
        await self.cast()
        start = self.now
        self.plugin = self.load()
        req = await self.private()
        self.assertIn("四分钟", req.system_prompt)
        for delta in (22, 53, 120, 143, 173, 203, 239):
            self.now = start + delta
            blocked = await self.call(req, id="cast-bait-plain", repeat_for="再试一竿")
            self.assertTrue(blocked.meta["dafeiyu_local_action_notice"])
            self.assertEqual(self.plugin.store.data["fishing"]["at"], start)
        move = await self.call(req, "world_go", by="walk", place="market")
        self.assertIn("没执行", move.content[0].text)
        self.assertEqual(self.action_client.call_tool_with_reconnect.await_count, 1)
        await self.plugin.check()
        self.assertEqual(len(self.events), 1)
        self.now = start + 240
        await self.plugin.check()
        self.assertNotIn("fishing", self.plugin.store.data)
        self.assertEqual(len(self.events), 2)
        self.assertIn("上一竿已等满四分钟", self.events[-1].message_str)
        await self.call(req)
        self.assertEqual(self.action_client.call_tool_with_reconnect.await_count, 2)
        self.assertEqual(self.plugin.store.data["fishing"]["at"], self.now)
        self.qq_send.assert_not_awaited()

    async def test_cast_from_private_chat_blocks_competing_heartbeat(self):
        req = await self.private()
        a, b = await asyncio.gather(self.call(req), self.call(self.heartbeat))
        self.assertEqual(sum(bool((r.meta or {}).get("dafeiyu_local_action_notice")) for r in (a,b)), 1)
        self.assertEqual(self.action_client.call_tool_with_reconnect.await_count, 1)
        self.assertFalse(hasattr(self.tools.get_tool("world_do"), "_fishing_event"))
        await self.call(req, "world_now", full=True)
        self.assertEqual(self.calls[-1], ("world_now", {"full":True}))

    async def test_wait_out_live_rod_then_read_again_at_five_minutes(self):
        await self.cast()
        self.activity = "坐着钓鱼"
        before = len(self.calls)
        self.now += 240
        await self.plugin.check()
        self.assertEqual(len(self.calls), before + 1)
        self.assertEqual(len(self.events), 1)
        self.now += 59
        await self.plugin.check()
        self.assertEqual(len(self.calls), before + 1)
        self.assertIn("没执行", (await self.call(await self.private())).content[0].text)
        self.now += 1
        self.activity = "空闲"
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        self.assertNotIn("fishing", self.plugin.store.data)

    async def test_cross_slot_neither_ends_early_nor_delays_deadline(self):
        self.now += 98
        await self.cast()
        self.now += 202
        await self.plugin.check()
        self.assertEqual(len(self.events), 1)
        self.now += 38
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)

    async def test_message_can_interrupt_idle_wait_but_not_the_cast(self):
        await self.cast()
        self.now += 35
        self.feed.items = [{"kind": "message", "text": "鱼友的问候", "t": int(self.now * 1000), "from":"小鱼#123"}]
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        self.wake = self.events[-1]
        self.heartbeat = await self.start_request(self.wake)
        self.assertIn("四分钟", self.heartbeat.system_prompt)
        self.assertIn("没执行", (await self.call(self.heartbeat)).content[0].text)
        await self.finish(self.wake, {"reconsider_after_minutes": 25})
        self.now += 205
        await self.plugin.check()
        self.assertEqual(len(self.events), 3)
        self.assertEqual(self.action_client.call_tool_with_reconnect.await_count, 1)

    async def test_quoted_fishing_or_menu_is_not_own_activity(self):
        self.assertTrue(fishing.still_fishing("标题\n你在：南湾\n在做：钓鱼"))
        self.assertFalse(fishing.still_fishing("标题\n你在：南湾\n在做：空闲\n· 小鱼 —— 在钓鱼\n在做：坐着钓鱼"))
        self.assertFalse(fishing.still_fishing("标题\n你在：南湾\n在做：空闲\n\n> 在做：钓鱼"))

    async def test_failed_or_quoted_or_local_receipt_does_not_start_wait(self):
        req = await self.private()
        for result in (receipt("[E_RULE] 鱼饵不足"), receipt(isError=True),
                       receipt("别人说：" + CAST), receipt(_meta={"dafeiyu_local_action_notice": True})):
            self.action_client.call_tool_with_reconnect.return_value = result
            await self.call(req)
            self.assertNotIn("fishing", self.plugin.store.data)

    async def test_delayed_receipt_sets_start_time_and_failed_read_retries_without_spinning(self):
        async def slow(*args, **kwargs):
            self.now += 12
            return receipt()
        self.action_client.call_tool_with_reconnect.side_effect = slow
        await self.call(await self.private())
        await self.finish(self.wake, {})
        self.assertEqual(self.plugin.store.data["fishing"]["at"], self.now)
        self.now += 240
        reader = self.overview.mcp_client
        reader.call_tool_with_reconnect = AsyncMock(side_effect=TimeoutError)
        await self.plugin.check()
        self.now += 2
        await self.plugin.check()
        self.assertEqual(reader.call_tool_with_reconnect.await_count, 1)
        self.assertEqual(len(self.events), 1)
        reader.call_tool_with_reconnect = self.read_world
        self.now += 13
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)

    async def test_changed_scope_or_invalid_clock_cannot_lock_another_fish(self):
        await self.cast()
        state = self.plugin.store.data
        scope = state["fishing"]["scope"]
        self.assertIsNone(fishing.current(state, ["other", scope[1]], self.now))
        self.assertIsNone(fishing.current(state, scope, self.now - 1))
        self.assertIsNone(fishing.current(state, scope, self.now + 360))
        self.plugin.config["watch_key"] = "fwr_changed"
        result = await self.call(self.heartbeat)
        self.assertIn("绑定已变化", result.content[0].text)
        self.assertEqual(self.action_client.call_tool_with_reconnect.await_count, 1)


if __name__ == "__main__":
    unittest.main(argv=[__file__])
