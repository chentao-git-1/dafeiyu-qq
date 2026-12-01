"""Replay a bound heartbeat and its authorized request tools without any FishWorld transport."""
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
            text = f"{stamp} · 晴\n你在：{self.location}"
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
