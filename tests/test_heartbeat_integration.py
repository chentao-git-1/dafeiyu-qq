"""Offline QQ binding, notification polling, native FishWorld observation and dispatch."""
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import ToolSet
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import AiocqhttpMessageEvent
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
from mcp.types import CallToolResult, TextContent, Tool

from astrbot_plugin_fishworld import heartbeat_world
from astrbot_plugin_fishworld.core import BEIJING, StateStore
from astrbot_plugin_fishworld.heartbeat_notes import HeartbeatNotes
from astrbot_plugin_fishworld.main import FishWorldPlugin
from dafeiyu.dialogue.generation import empty_learning
from dafeiyu_dialogue.main import Dialogue
from dafeiyu_dialogue.world_activity import parse_scoped


class NotificationFeed:
    def __init__(self):
        self.items = []
        self.cursors = []

    @asynccontextmanager
    async def get(self, url, *, params, **kwargs):
        self.cursors.append(params.get("cursor"))
        payload = {"items": self.items, "cursor": f"cursor-{len(self.cursors)}"}
        self.items = []

        async def chunks(size):
            yield json.dumps(payload).encode()

        yield SimpleNamespace(status=200, content=SimpleNamespace(iter_chunked=chunks))


class HeartbeatIntegration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.now = datetime(2026, 11, 30, 12, 0, tzinfo=BEIJING).timestamp()
        self.enterContext(patch("time.time", side_effect=lambda: self.now))
        clock = self.enterContext(patch.object(heartbeat_world, "datetime", wraps=datetime))
        clock.now.side_effect = lambda tz: datetime.fromtimestamp(self.now, tz)
        self.activity = "看书"
        self.speech = ""
        self.calls = []
        self.action_client = SimpleNamespace(call_tool_with_reconnect=AsyncMock())
        self.feed = NotificationFeed()
        self.events = []
        self.meta = PlatformMetadata("aiocqhttp", "fixture", "dafeiyu-qq")
        self.adapter = SimpleNamespace(meta=lambda: self.meta, get_client=object, commit_event=self.events.append)
        self.qq_send = AsyncMock(return_value=True)
        client = SimpleNamespace(call_tool_with_reconnect=self.read_world)
        self.overview = MCPTool(Tool(name="world_now", inputSchema={"type": "object"}), client, "fish-world")
        self.tools = ToolSet()
        self.tools.add_tool(self.overview)
        for name in ("world_go", "world_do"):
            spec = Tool(name=name, inputSchema={"type": "object"})
            self.tools.add_tool(MCPTool(spec, self.action_client, "fish-world"))
        self.dialogue = Dialogue.__new__(Dialogue)
        self.dialogue.config = {"mode": "active", "all_allowed_private": True}
        self.dialogue.review_stats = Counter()
        self.dialogue.collect_tool_evidence = AsyncMock()
        natural = SimpleNamespace(dialogue_context_protocol=4, actor=lambda event: event.get_sender_id())
        self.registry = {"dafeiyu_dialogue": SimpleNamespace(activated=True, star_cls=self.dialogue),
                         "dafeiyu_natural_chat": SimpleNamespace(activated=True, star_cls=natural)}
        self.context = SimpleNamespace(
            platform_manager=SimpleNamespace(get_insts=lambda: [self.adapter]),
            get_registered_star=self.registry.get,
            get_llm_tool_manager=lambda: SimpleNamespace(get_func=self.tools.get_tool),
            send_message=self.qq_send)
        self.dialogue.context = self.context
        self.config = {"enabled": True, "watch_key": "fwr_fixture", "mode": "agent", "heartbeat_enabled": True,
                       "event_kinds": ["message"], "wake_kinds": ["message"]}
        self.plugin = self.load()

    def load(self):
        plugin = FishWorldPlugin(self.context, self.config)
        plugin.path = self.directory / "state.json"
        plugin.store = StateStore(plugin.path, self.now)
        plugin.session = self.feed
        self.registry["astrbot_plugin_fishworld"] = SimpleNamespace(activated=True, star_cls=plugin)
        return plugin

    async def read_world(self, tool_name, arguments, **kwargs):
        self.calls.append((tool_name, arguments))
        clock = datetime.fromtimestamp(self.now, BEIJING).strftime("%m-%d 周一 %H:%M")
        text = f"{clock} · 晴\n你在：家\n在做：{self.activity}"
        if self.speech:
            text += "\n\n" + self.speech
            self.speech = ""  # The native world may mark a message seen on read.
        return CallToolResult(content=[TextContent(type="text", text=text)])

    async def bind(self):
        message = AstrBotMessage()
        message.type = MessageType.FRIEND_MESSAGE
        message.self_id = "22"
        message.session_id = "11"
        message.group_id = ""
        message.message_id = "1"
        message.sender = MessageMember("11", "测试")
        message.message = []
        event = AiocqhttpMessageEvent("/鱼世界 绑定", message, self.meta, "11", object())
        replies = [r async for r in self.plugin.command(event, "绑定")]
        self.assertEqual(len(replies), 1)
        self.assertEqual(self.plugin.store.data["binding"]["umo"], event.unified_msg_origin)

    def notes(self):
        state = self.plugin.store.data
        return HeartbeatNotes(self.directory, state["binding"], state["key_hash"])

    async def start_request(self, event, *, unified=True):
        request = ProviderRequest(prompt=event.message_str, func_tool=self.tools, system_prompt="")
        reads = len(self.calls)
        await self.plugin.on_request(event, request)
        if unified:
            await self.dialogue.prefetch_world_now(event, request)
        await self.plugin.heartbeat_admit(event, request)
        self.assertFalse(event.is_stopped())
        self.assertIn("你在：家", request.system_prompt)
        self.assertEqual(len(self.calls), reads, "prepared requests reuse this heartbeat's native overview")
        self.request = request
        return request

    async def action(self, event, name, arguments, text, *, failed=False):
        result = CallToolResult(isError=failed, content=[TextContent(type="text", text=text)])
        self.action_client.call_tool_with_reconnect.return_value = result
        tool = self.request.func_tool.get_tool(name)
        context = ContextWrapper(context=SimpleNamespace(event=event), tool_call_timeout=5)
        receipt = await tool.call(context, **arguments)
        self.assertIs(receipt, result)
        await self.plugin.heartbeat_receipt(event, tool, arguments, receipt)

    async def finish(self, event, choice):
        raw = json.dumps({"focus": ["self"], "claims": [], "learning": empty_learning(),
                          "expression": "chat", "reply": "记下了。", "heartbeat": choice}, ensure_ascii=False)
        generated = parse_scoped(event, raw)
        self.assertTrue(generated.metadata_valid)
        event.set_extra("dafeiyu_generation_valid", True)
        final = LLMResponse(role="assistant", completion_text=generated.reply)
        await self.plugin.on_response(event, final)
        await self.plugin.heartbeat_finished(event, None, final)

    async def test_bound_sleeping_fish_observes_and_next_slot_merges_one_notification(self):
        await self.plugin.check()
        self.assertFalse(self.feed.cursors)
        self.assertFalse(self.calls)
        await self.bind()
        self.activity = "睡觉（12:05 结束）"
        self.speech = "小满#123（消息，今天 11:59）：\n> 我在书店等你。"
        self.feed.items = [{"kind": "message", "text": "初次绑定前的历史通知"}]
        await self.plugin.check()
        self.assertEqual(self.calls, [("world_now", {})])
        self.assertFalse(self.events)
        self.assertFalse(self.plugin.store.data["pending"])
        self.assertEqual(self.plugin.store.data["wake_count"], 0)
        self.now += 299
        self.feed.items = [{"kind": "message", "text": "书店的消息", "from": "小满#123"}]
        await self.plugin.check()
        self.assertEqual(len(self.plugin.store.data["pending"]), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.events)
        self.notes().add("P2", "空时去散步")
        self.notes().add("P0", "先到约好的书店")
        self.activity = "看书"
        self.now += 1
        await self.plugin.check()
        self.assertEqual(self.calls, [("world_now", {}), ("world_now", {})])
        self.assertEqual(len(self.events), 1)
        event = self.events[0]
        self.assertEqual(event.unified_msg_origin, self.plugin.store.data["binding"]["umo"])
        self.assertIn("我在书店等你", event.message_str)
        self.assertIn("书店的消息", event.message_str)
        self.assertNotIn("初次绑定前的历史通知", event.message_str)
        self.assertLess(event.message_str.index("先到约好的书店"), event.message_str.index("空时去散步"))
        self.assertTrue(event.get_extra("fishworld_heartbeat_snapshot"))
        self.assertEqual(self.plugin.store.data["wake_count"], 1)
        self.assertEqual(self.plugin.store.data["idle_count"], 0)
        await self.start_request(event)
        self.assertEqual(len(self.plugin.store.data["pending"]), 1)
        await self.action(event, "world_do", {"id": "read"}, "你开始看书。")
        self.assertFalse(self.plugin.store.data["pending"])
        self.qq_send.assert_not_awaited()

    async def test_consumed_slot_survives_restart_after_final_response(self):
        await self.bind()
        await self.plugin.check()
        self.assertEqual(len(self.events), 1)
        await self.start_request(self.events[0])
        await self.finish(self.events[0], {})
        self.assertIsNone(self.plugin.store.data["busy"])
        self.plugin = self.load()
        self.now += 90
        await self.plugin.check()
        self.assertEqual(self.feed.cursors, [None, "cursor-1"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.events), 1)
        self.now += 210
        await self.plugin.check()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.events), 2)
        self.assertEqual(self.plugin.store.data["wake_count"], 2)
        self.assertNotEqual(self.events[0].get_extra("fishworld_wake_id"),
                            self.events[1].get_extra("fishworld_wake_id"))
        self.qq_send.assert_not_awaited()

    async def test_delayed_queue_item_keeps_unhandled_messages_for_the_next_fresh_read(self):
        await self.bind()
        self.activity = "午睡"
        await self.plugin.check()
        self.activity = "看书"
        self.speech = "小满#123（消息，今天 12:04）：\n> 记得来取书。"
        self.feed.items = [{"kind": "message", "text": "有朋友留言"}]
        self.now += 300
        await self.plugin.check()
        stale, = self.events
        self.now += 300
        await self.plugin.on_request(stale, SimpleNamespace(system_prompt=""))
        self.assertTrue(stale.is_stopped())
        self.assertIsNone(self.plugin.store.data["busy"])
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        fresh = self.events[-1]
        self.assertIn("记得来取书", fresh.message_str)
        self.assertIn("有朋友留言", fresh.message_str)
        await self.start_request(fresh)
        self.assertTrue(self.plugin.store.data["pending"])
        await self.finish(fresh, {})
        self.assertFalse(self.plugin.store.data["pending"])
        self.assertEqual(len(self.calls), 3)
        self.qq_send.assert_not_awaited()

    async def test_failed_model_turn_keeps_messages_even_after_admission_and_tool_error(self):
        await self.bind()
        self.activity = "午睡"
        await self.plugin.check()
        self.activity = "看书"
        self.speech = "小满#123（消息，今天 12:04）：\n> 邮箱里有你的信。"
        self.feed.items = [{"kind": "message", "text": "你有留言"}]
        self.now += 300
        await self.plugin.check()
        event, = self.events
        request = await self.start_request(event)
        self.assertIn("邮箱里有你的信", request.system_prompt)
        await self.action(event, "world_do", {"id": "read"}, "工具暂时不可用", failed=True)
        failed = LLMResponse(role="err", completion_text="服务暂时不可用")
        await self.plugin.on_response(event, failed)
        await self.plugin.heartbeat_finished(event, None, failed)
        self.assertTrue(self.plugin.store.data["pending"])
        self.assertTrue(self.plugin.store.data["heartbeat"]["inbox"])
        self.plugin = self.load()
        self.now += 300
        await self.plugin.check()
        retried = self.events[-1]
        self.assertIsNot(retried, event)
        self.assertIn("邮箱里有你的信", retried.message_str)
        await self.start_request(retried)
        await self.finish(retried, {})
        self.assertFalse(self.plugin.store.data["pending"])
        self.assertFalse(self.plugin.store.data["heartbeat"]["inbox"])
        self.qq_send.assert_not_awaited()

    async def check_standalone(self):
        await self.bind()
        self.speech = "小满#123（消息，今天 12:00）：\n> 明天一起去书店吧。"
        await self.plugin.check()
        event, = self.events
        self.assertIs(event.get_extra("enable_streaming"), False)
        self.assertIs(event.get_extra("enable_reasoning"), False)
        request = await self.start_request(event, unified=False)
        self.assertIn("明天一起去书店吧", request.system_prompt)
        self.assertIn("owner_reply", event.message_str + request.system_prompt)
        self.assertTrue(self.plugin.store.data["heartbeat"]["inbox"])
        response = LLMResponse(role="assistant", completion_text=json.dumps(
            {"heartbeat": {"todo_add": {"priority": "P1", "text": "明天去书店"}}, "owner_reply": ""},
            ensure_ascii=False))
        await self.plugin.on_response(event, response)
        await self.plugin.heartbeat_finished(event, None, response)
        self.assertEqual(response.completion_text, "")
        self.assertEqual([(r["priority"], r["text"]) for r in self.notes().pending()], [("P1", "明天去书店")])
        self.assertFalse(self.plugin.store.data["heartbeat"]["inbox"])
        self.assertEqual(self.calls, [("world_now", {})])
        self.qq_send.assert_not_awaited()

    async def test_standalone_without_dialogue_can_add_a_task_silently(self):
        del self.registry["dafeiyu_dialogue"]
        await self.check_standalone()

    async def test_default_shadow_dialogue_can_add_a_task_silently(self):
        self.dialogue.config = {}
        await self.check_standalone()

    async def test_standalone_unparseable_draft_stays_private_and_keeps_unread_speech(self):
        del self.registry["dafeiyu_dialogue"]
        await self.bind()
        self.speech = "小满#123（消息，今天 12:00）：\n> 我到了。"
        await self.plugin.check()
        event, = self.events
        await self.start_request(event, unified=False)
        response = LLMResponse(role="assistant", completion_text="我会把这段写进内部笔记。")
        await self.plugin.on_response(event, response)
        await self.plugin.heartbeat_finished(event, None, response)
        self.assertEqual(response.completion_text, "")
        self.assertFalse(self.notes().pending())
        self.assertTrue(self.plugin.store.data["heartbeat"]["inbox"])
        self.assertIsNone(self.plugin.store.data["busy"])
        self.qq_send.assert_not_awaited()

    async def test_only_the_purchase_receipt_completes_a_purchase_in_the_notebook(self):
        await self.bind()
        self.activity = "午睡"
        await self.plugin.check()
        notes = self.notes()
        notes.path.write_text("# 待办\n- [ ] P0 买一份蜂蜜面包\n", encoding="utf-8")
        task_id = notes.pending()[0]["id"]
        self.activity = "看书"
        for step, receipt in (("queue", "你开始排队购买蜂蜜面包，五分钟后结束。"),
                              ("eat", "你已经吃完了蜂蜜面包。"),
                              ("buy", "你买了 1 份蜂蜜面包，花了 6 贝。")):
            with self.subTest(step=step):
                self.now += 300
                await self.plugin.check()
                event = self.events[-1]
                await self.start_request(event)
                self.assertIn(task_id, event.message_str)
                await self.action(event, "world_do", {"id": step}, receipt)
                if step == "buy":
                    await self.action(event, "world_go", {"place": "home"}, "你正在回家的路上。")
                await self.finish(event, {"todo_done": {"id": task_id, "evidence": receipt}})
                tick = "x" if step == "buy" else " "
                self.assertIn(f"- [{tick}] P0 买一份蜂蜜面包", notes.path.read_text(encoding="utf-8"))
        entries = (notes.directory / "activity" / "2026-11-30.md").read_text(encoding="utf-8").splitlines()
        self.assertIn("你买了 1 份蜂蜜面包", entries[-1])
        self.assertFalse(notes.pending())
        self.qq_send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main(argv=[__file__])
