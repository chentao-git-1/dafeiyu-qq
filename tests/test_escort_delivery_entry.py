"""Replay a private QQ escort reminder and subsequent MCP results before delivery."""
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, patch

import test_autonomous_actions as native
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import ToolSet
from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
from mcp.types import Tool
from data.plugins.dafeiyu_dialogue import action_continuity as action
from data.plugins.dafeiyu_dialogue.generation import BEGIN
from data.plugins.dafeiyu_dialogue.prompt_cache import project_turn_data
from data.plugins.dafeiyu_dialogue.world_observation import SHANGHAI


PEER = "楠枝#9103"
SPOKEN = "我不绕圈了，现在就走，送你到银杏里楼下。"
SAY_CLAIM = "我刚跟她说现在就走。"
ROUTE_CLAIM = "我已经从东操场出发，正往银杏里走，17:03 到。"


class World(native.Transport):
    async def call_tool_with_reconnect(self, tool_name, arguments, read_timeout_seconds):
        self.calls.append((tool_name, dict(arguments)))
        if tool_name == "world_history":
            now = datetime.now(SHANGHAI)
            agreed = now - timedelta(minutes=9)
            day = "今天" if agreed.date() == now.date() else "昨天"
            stamp = f"{day} {agreed:%H:%M}"
            text = (f"你（当面，{stamp}，东操场）：\n> 我送你到银杏里楼下。\n"
                    f"{PEER}（当面，{stamp}，东操场）：\n> 行，你送。")
        elif tool_name == "world_go":
            text = ("好的。16:52 出发：步行到银杏里（11 分钟），17:03 到银杏里。楠枝跟着你一起走。"
                    "\n—— 现在 16:52 · 在去银杏里的路上（步行），17:03 到")
        elif tool_name == "world_say":
            text = "已说出，楠枝现在就能听到。这是这次对话的第 1 轮。"
        else:
            raise AssertionError(f"Unexpected native action {tool_name}")
        return native.native.result(text)


class EscortDelivery(IsolatedAsyncioTestCase):
    run_hooks = native.RequestHooks.run_hooks
    asyncTearDown = native.RequestHooks.asyncTearDown

    async def asyncSetUp(self):
        await native.RequestHooks.asyncSetUp(self)
        self.f = native.base.fixture
        sample = self.f.event("好")
        self.state = dict(key_hash="fixture", binding=dict(umo=sample.unified_msg_origin, group_id="",
                          sender_id=str(sample.get_sender_id())), talk_at={PEER: 1, "阿澄#9999": 1})
        fish = NS(config={}, store=NS(data=self.state))
        original = self.context.get_registered_star
        stars = {"dafeiyu_dialogue": self.plugin, "astrbot_plugin_fishworld": fish}
        self.context.get_registered_star = lambda name: (
            NS(activated=True, star_cls=stars[name]) if name in stars else original(name))
        self.context.get_using_provider_async = AsyncMock(return_value=NS(text_chat=AsyncMock()))
        self.plugin.config.update(generation_contract=True, chat_model_verification=False, response_review="off")
        self.world = World()
        self.tools = ToolSet()
        for name, properties in (
            ("world_say", {"fish": "string", "text": "string", "invite": "boolean"}),
            ("world_go", {"place": "string", "by": "string", "alone": "boolean"}),
            ("world_history", {"fish": "string", "limit": "integer"}),
        ):
            spec = Tool(name=name, description=name, inputSchema={
                "type": "object", "properties": {k: {"type": v} for k, v in properties.items()}})
            self.tools.add_tool(MCPTool(spec, self.world, "fish-world"))
        self.view = dict(kind="place", text="东操场", crew=[PEER],
                         activities=[{"name": "绕着操场走几圈"}])
        self.view_read = AsyncMock(side_effect=lambda *args, **kw:
                                   dict(self.view, time=datetime.now(SHANGHAI).isoformat()))
        for obj, attr, replacement in ((action, "current_route", self.view_read),
                                       (self.plugin.provider_contracts, "install", lambda provider: True)):
            hook = patch.object(obj, attr, replacement)
            hook.start()
            self.addCleanup(hook.stop)
        self.seq = 0

    async def request(self, human):
        self.seq += 1
        event = self.f.event(human)
        event.message_obj.message_id = str(self.seq)
        req = self.f.ProviderRequest(prompt=human, system_prompt="trusted persona", func_tool=self.tools)
        await self.run_hooks(event, req)
        return event, req

    async def call(self, event, req, name, **args):
        tool = req.func_tool.get_tool(name)
        await self.plugin.review_tool_message(event, tool, args)
        ctx = ContextWrapper(context=NS(event=event), tool_call_timeout=5)
        results = [result async for result in FunctionToolExecutor.execute(tool, ctx, **args)]
        self.assertEqual(len(results), 1)
        await self.plugin.collect_tool_evidence(event, tool, args, results[0])
        return results[0]

    async def final(self, event, draft):
        response = NS(completion_text=native.base.envelope(draft), tools_call_name=[])
        await self.plugin.review_response(event, response)
        self.assertTrue(event.get_extra("dafeiyu_generation_valid"))
        event.send.assert_not_awaited()
        return response.completion_text

    async def test_reminder_and_owner_correction_use_live_crew(self):
        # No recent QQ message identifies a fish. The accepted invitation is
        # reflected in the live crew roster; many contacts may have spoken earlier.
        for human in ("你不是要送她回去吗？", "她在你旁边呢"):
            with self.subTest(human=human):
                e, req = await self.request(human)
                messages = [dict(role="system", content=req.system_prompt), dict(role="user", content=human)]
                project_turn_data(messages, BEGIN)
                self.assertIn("楠枝", messages[-1]["content"])
                self.assertNotIn("阿澄", messages[-1]["content"])
                if human.startswith("你不是"):
                    self.assertIn("银杏里", messages[-1]["content"])
                draft = "送她回银杏里是答应过的。我先问一句她在哪，要在附近我就过去陪她走到楼下。"
                actual = await self.final(e, draft)
                self.assertNotIn("问一句她在哪", actual)
                self.assertNotIn("要在附近", actual)
                if human.startswith("你不是"):
                    self.assertIn("银杏里", actual)
                self.assertRegex(actual, r"楠枝|同行|一块|一起|同路|结伴")
                foreign = {"session": "another-qq-session", "messages": [{"type": "plain", "text": draft}]}
                await self.plugin.review_tool_message(e, NS(name="send_message_to_user"), foreign)
                self.assertEqual(foreign["messages"], [])
        self.assertEqual([name for name, _ in self.world.calls], ["world_history"])
        self.assertEqual(self.world.calls[0][1]["fish"], "#9103")

    async def test_skipped_invitation_does_not_claim_delivery_but_trip_survives(self):
        e, req = await self.request("现在就去吧")
        skipped = await self.call(e, req, "world_say", fish=PEER, text=SPOKEN, invite=True)
        self.assertTrue(action.is_local(skipped))
        movement = await self.call(e, req, "world_go", place="area-ginkgo", by="walk")
        self.assertIn("楠枝跟着你一起走", movement.content[0].text)
        segments = {"messages": [{"type": "plain", "text": SAY_CLAIM}, {"type": "plain", "text": ROUTE_CLAIM}]}
        await self.plugin.review_tool_message(e, NS(name="send_message_to_user"), segments)
        segmented = "".join(part["text"] for part in segments["messages"])
        actual = await self.final(e, SAY_CLAIM + ROUTE_CLAIM)
        for output in (segmented, actual):
            self.assertNotIn("刚跟她说现在就走", output)
            self.assertIn("银杏里", output)
            self.assertIn("17:03", output)
        self.assertEqual([n for n, _ in self.world.calls], ["world_go"])

    async def test_older_other_speaker_and_cancelled_offers_do_not_confirm_the_promise(self):
        now = datetime.now(SHANGHAI)
        recent = (now - timedelta(minutes=9)).strftime("%Y-%m-%d %H:%M")
        old = (now - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
        for body in (
            f"你（当面，{old}，东操场）：\n> 我送你到银杏里楼下。",
            f"{PEER}（当面，{recent}，东操场）：\n> 我送你到银杏里楼下。",
            f"你（当面，{recent}，东操场）：\n> 我送你到银杏里楼下。\n"
            f"{PEER}（当面，{recent}，东操场）：\n> 不用你送，我自己回。",
        ):
            with self.subTest(history=body), patch(
                    "data.plugins.dafeiyu_dialogue.world_outing.read_world",
                    new=AsyncMock(return_value=body)) as read:
                event, req = await self.request("你不是要送她回去吗？")
                record = event.get_extra(action.KEY)["companion"]["data"]
                self.assertNotIn("近期送返原话", record)
                self.assertEqual(record.get("当前唯一同行的鱼友"), PEER)
                read.assert_awaited_once()
                event.send.assert_not_awaited()

    async def test_real_ordinary_say_after_a_skipped_invite_keeps_its_claim(self):
        e, req = await self.request("你跟她说现在就走吧")
        await self.call(e, req, "world_say", fish=PEER, text=SPOKEN, invite=True)
        await self.call(e, req, "world_say", fish=PEER, text=SPOKEN, invite=False)
        actual = await self.final(e, SAY_CLAIM)
        self.assertEqual(actual, SAY_CLAIM)
        self.assertEqual(self.world.calls, [("world_say", {"fish": PEER, "text": SPOKEN, "invite": False})])


if __name__ == "__main__":
    main()
