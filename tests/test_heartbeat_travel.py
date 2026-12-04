"""Replay a bound heartbeat and its authorized request tools without any FishWorld transport."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

import test_heartbeat_integration as integration
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
from astrbot.core.provider.entities import ProviderRequest
from astrbot_plugin_fishworld import heartbeat_travel as travel
from astrbot_plugin_fishworld.core import BEIJING
from dafeiyu_dialogue import action_continuity as actions
from mcp.types import CallToolResult, TextContent, Tool


class WorldMap(integration.NotificationFeed):
    def __init__(self):
        super().__init__()
        self.places = [{"id":"library","name":"图书馆"}, {"id":"market","name":"菜市场"}]

    @asynccontextmanager
    async def get(self, url, **kwargs):
        if url == travel.MAP:
            yield SimpleNamespace(status=200, json=AsyncMock(return_value={"places":self.places}))
        else:
            async with super().get(url, **kwargs) as response:
                yield response


class HeartbeatTravel(unittest.IsolatedAsyncioTestCase):
    bind = integration.HeartbeatIntegration.bind
    load = integration.HeartbeatIntegration.load
    finish = integration.HeartbeatIntegration.finish

    def setUp(self):
        integration.HeartbeatIntegration.setUp(self)
        self.feed = WorldMap()
        self.plugin.session = self.feed
        self.location = "去图书馆的路上（出租车），12:20 到"
        self.charges = []
        move = Tool(name="world_go", inputSchema={"type":"object","properties":{
            "place":{"type":"string"}, "by":{"type":"string"}}})
        self.move = MCPTool(move, self.overview.mcp_client, "fish-world")
        self.tools.add_tool(self.move)

    async def read_world(self, tool_name, arguments, **kwargs):
        self.calls.append((tool_name, dict(arguments)))
        if tool_name == "world_go":
            if arguments.get("by"):
                self.charges.append(dict(arguments))
                text = "好的。12:00 出发：打车到指定地点。"
            else:
                text = "可以步行，也可以打车。"
        else:
            stamp = datetime.fromtimestamp(self.now, BEIJING).strftime("%m-%d 周一 %H:%M")
            text = f"{stamp} · {getattr(self, 'weather', '晴')}\n你在：{self.location}"
            if getattr(self, "outfit", ""):
                text += "\n身体：体感正合适（屋里 22°C）\n穿着：" + self.outfit
        return CallToolResult(content=[TextContent(type="text",text=text)])

    async def wake(self, *, unified=False):
        if not unified:
            self.registry.pop("dafeiyu_dialogue", None)
        await self.plugin.check()
        event = self.events[-1]
        request = ProviderRequest(prompt=event.message_str, func_tool=self.tools, system_prompt="")
        await self.plugin.on_request(event, request)
        if unified:
            self.dialogue.root = self.directory
            actions.begin(self.dialogue, event, {"text":event.message_str})
            await self.dialogue.prefetch_world_now(event, request)
            actions.attach(self.dialogue, event, request)
            self.assertIsNotNone(getattr(request.func_tool.get_tool("world_go"), "_action_turn", None))
        await self.plugin.heartbeat_admit(event, request)
        self.assertFalse(event.is_stopped())
        self.assertIsNot(request.func_tool.get_tool("world_go"), self.move)
        self.assertIs(self.tools.get_tool("world_go"), self.move)
        return event, request

    async def execute(self, event, request, name, **args):
        tool = request.func_tool.get_tool(name)
        context = ContextWrapper(context=SimpleNamespace(event=event),tool_call_timeout=5)
        results = [r async for r in FunctionToolExecutor.execute(tool, context, **args)]
        self.assertEqual(len(results),1)
        return results[0]

    async def test_cold_departure_in_homewear_offers_one_real_decision_before_moving(self):
        direct = await self.bind()
        self.location, self.weather, self.outfit = "家", "晴 3°C", "格子睡衣和拖鞋（薄，居家）"
        event, request = await self.wake()
        read_count = len(self.calls)
        first = await self.execute(event, request, "world_go", place="library", by="taxi")
        self.assertIn("还在家", first.content[0].text)
        self.assertEqual(len(self.calls), read_count)
        self.assertFalse(self.charges)
        await self.execute(event, request, "world_go", place="library", by="taxi")
        self.assertEqual(len(self.charges), 1)
        # Normal bound QQ turns use the authorized reader before the paid move too.
        second = ProviderRequest(prompt="去图书馆", func_tool=self.tools, system_prompt="")
        await self.plugin.heartbeat_admit(direct, second)
        await self.execute(direct, second, "world_go", place="library", by="taxi")
        self.assertEqual(len(self.charges), 1)
        self.assertEqual(self.calls[-1], ("world_now", {}))
        stamp = datetime.fromtimestamp(self.now, BEIJING).strftime("%m-%d 周一 %H:%M")
        for warm in ("晴 20°C\n你在：家\n穿着：睡衣", "晴 3°C\n你在：家\n穿着：厚外套",
                     "晴 3°C\n你在：去家的路上（步行）\n穿着：薄睡衣"):
            self.assertFalse(travel.cold_departure(stamp + " · " + warm, self.now))

    async def test_restarted_plugin_continues_paid_journey_instead_of_departing_again(self):
        await self.bind()
        self.location = "家"
        event, request = await self.wake(unified=True)
        await self.execute(event, request, "world_go", place="library", by="taxi")
        self.assertEqual(len(self.charges),1)
        await self.finish(event, {})
        self.plugin = self.load()
        self.now += 300
        self.location = "在去图书馆的路上（出租车），12:20 到"
        event, request = await self.wake(unified=True)
        await self.execute(event, request, "world_go", place="library")
        result = await self.execute(event, request, "world_go", place="library", by="taxi")
        self.assertTrue(actions.is_local(result))
        self.assertIn("图书馆", result.content[0].text)
        self.assertEqual(len(self.charges),1)
        self.assertEqual([name for name,_ in self.calls].count("world_now"),2)
        await self.execute(event, request, "world_go", place="market", by="bus")
        self.assertEqual(self.charges[-1], {"place":"market","by":"bus"})

    async def test_standalone_exact_id_and_expiry(self):
        await self.bind()
        self.location = "去library的路上（公交），12:01 到"
        event, request = await self.wake()
        result = await self.execute(event, request, "world_go", place="library", by="walk")
        self.assertTrue(actions.is_local(result))
        self.now += 61
        await self.execute(event, request, "world_go", place="library", by="walk")
        self.assertEqual(len(self.charges),1)

    async def test_paid_shift_survives_a_heartbeat_and_allows_tasks_and_a_deliberate_exit(self):
        await self.bind()
        job = "在潮汐生活超市打零工"
        self.location = f"潮汐生活超市\n在做：{job}（13:00 下班；处理了 1 件活，没顾上 0 件）"
        event, request = await self.wake(unified=True)
        client = self.action_client.call_tool_with_reconnect
        client.return_value = CallToolResult(content=[TextContent(type="text", text="这件活处理好了。")])
        for _ in range(2):
            blocked = await self.execute(event, request, "world_do", id="stroll")
            self.assertTrue(actions.is_local(blocked))
            self.assertIn("13:00", blocked.content[0].text)
        self.assertTrue(actions.is_local(await self.execute(event, request, "world_go", place="home", by="walk")))
        client.assert_not_awaited()
        self.assertFalse(self.charges)
        self.assertFalse(actions.is_local(await self.execute(event, request, "world_do", id="task-1")))
        self.assertFalse(actions.is_local(await self.execute(event, request, "world_go", place="home")))
        self.assertFalse(actions.is_local(await self.execute(event, request, "world_do", id="stroll", interrupt_activity=job)))
        self.assertEqual(client.await_args.kwargs["arguments"], {"id": "stroll"})
        self.assertNotIn("interrupt_activity", self.tools.get_tool("world_do").parameters.get("properties", {}))

    async def test_new_meal_or_test_ride_replaces_old_permission_and_expires_on_time(self):
        await self.bind()
        self.location = "家\n在做：吃白米饭（12:15 结束）\n同时：洗衣服（13:05 结束）"
        event, request = await self.wake()
        result = await self.execute(event, request, "world_do", id="fold-clothes")
        self.assertTrue(actions.is_local(result))
        self.location = ("车行\n在做：在门口试骑一辆新车（12:02 结束）\n\n在这里能做（world_do）："
                         "\n· 看看车 look-bikes —— 一下子的事")
        await self.execute(event, request, "world_now")
        self.assertTrue(actions.is_local(await self.execute(event, request, "world_do", id="look-bikes",
                                                           interrupt_activity="吃白米饭")))
        client = self.action_client.call_tool_with_reconnect
        client.assert_not_awaited()
        self.now += 120
        client.return_value = CallToolResult(content=[TextContent(type="text",
            text="好的，你开始在门口试骑一辆新车，12:07 结束。\n—— 现在 12:02 · 在车行 · 在做：在门口试骑一辆新车（12:07 结束）")])
        self.assertFalse(actions.is_local(await self.execute(event, request, "world_do", id="test-ride")))
        self.assertTrue(actions.is_local(await self.execute(event, request, "world_do", id="look-bikes")))
        client.assert_awaited_once()

    async def test_background_chores_and_quoted_activities_do_not_pin_the_fish(self):
        await self.bind()
        self.location = "家\n在做：洗衣服（13:05 结束）\n\n小鱼#22（消息，今天 12:00）：\n> 在做：吃白米饭（12:15 结束）"
        event, request = await self.wake()
        self.assertFalse(actions.is_local(await self.execute(event, request, "world_go", place="library", by="walk")))
        self.assertEqual(len(self.charges), 1)

    async def test_instant_action_completion_and_next_idle_do_not_repeat_after_reload(self):
        self.config.update(event_kinds=["done"], wake_kinds=["done"])
        self.location = "家"
        await self.bind()
        event, request = await self.wake(unified=True)
        client = self.action_client.call_tool_with_reconnect
        client.return_value = CallToolResult(content=[TextContent(type="text", text="好的，你倒杯热水喝：手心暖了。\n—— 现在 12:00 · 在家")])
        results = await asyncio.gather(*(self.execute(event, request, "world_do", id="hot-water") for _ in range(4)))
        self.assertEqual(sum(not actions.is_local(r) for r in results), 1)
        await self.finish(event, {})
        self.plugin = self.load()
        self.now += 90
        self.feed.items = [{"kind":"done", "text":"倒杯热水喝", "t":int(self.now * 1000)}]
        completion, request = await self.wake(unified=True)
        self.assertNotEqual(event.get_extra("fishworld_wake_id"), completion.get_extra("fishworld_wake_id"))
        self.assertTrue(completion.get_extra("fishworld_completion_signals"))
        self.assertTrue(actions.is_local(await self.execute(completion, request, "world_do", id="hot-water")))
        await self.finish(completion, {})
        self.now += 215
        idle, request = await self.wake()
        self.assertFalse(idle.get_extra("fishworld_completion_signals"))
        self.assertTrue(actions.is_local(await self.execute(idle, request, "world_do", id="hot-water")))
        self.assertEqual(client.await_count, 1)
        self.assertFalse(actions.is_local(await self.execute(idle, request, "world_do", id="read")))
        self.qq_send.assert_not_awaited()

    async def test_instant_action_uses_real_receipt_and_allows_a_deliberate_repeat(self):
        await self.bind()
        self.location = "家"
        event, request = await self.wake(unified=True)
        client = self.action_client.call_tool_with_reconnect
        client.return_value = CallToolResult(content=[TextContent(type="text", text="你现在不能倒水。")])
        await self.execute(event, request, "world_do", id="hot-water")
        client.return_value = CallToolResult(content=[TextContent(type="text", text="好的，你又倒杯热水喝。")])
        await self.execute(event, request, "world_do", id="hot-water")
        self.assertEqual(client.await_count, 2)
        await self.finish(event, {})
        _, owner = self.plugin._make_event("再倒一杯")
        owner.set_extra("fishworld_wake_id", None)
        request = ProviderRequest(prompt=owner.message_str, func_tool=self.tools)
        await self.plugin.heartbeat_admit(owner, request)
        self.assertFalse(actions.is_local(await self.execute(owner, request, "world_do", id="hot-water")))
        self.now += 605
        later, request = await self.wake()
        self.assertFalse(actions.is_local(await self.execute(later, request, "world_do", id="hot-water")))
        self.assertEqual(client.await_count, 4)

    async def test_expired_snapshot_and_attributed_speech_do_not_block_a_journey(self):
        await self.bind()
        event, request = await self.wake()
        self.now += 91
        await self.execute(event, request, "world_go", place="library", by="taxi")
        self.location = "家\n\n小鱼#22（消息，今天 12:00）：\n> 你在：去图书馆的路上"
        await self.execute(event, request, "world_now")
        await self.execute(event, request, "world_go", place="library", by="taxi")
        self.assertEqual(len(self.charges),2)

    async def test_ambiguous_name_and_changed_native_location(self):
        await self.bind()
        self.feed.places.append({"id":"old-library","name":"图书馆"})
        event, request = await self.wake()
        await self.execute(event, request, "world_go", place="library", by="taxi")
        self.location = "回家的路上"
        await self.execute(event, request, "world_now")
        self.assertTrue(actions.is_local(await self.execute(event, request, "world_go", place="home", by="bus")))
        self.location = "家"
        await self.execute(event, request, "world_now")
        await self.execute(event, request, "world_go", place="home", by="bus")
        self.assertEqual(len(self.charges),2)


if __name__ == "__main__":
    unittest.main(argv=[__file__])
