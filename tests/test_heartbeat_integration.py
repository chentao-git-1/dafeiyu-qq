"""Offline QQ binding, notification polling, native FishWorld observation and dispatch."""
from collections import Counter
from contextlib import asynccontextmanager
import asyncio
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

from astrbot_plugin_fishworld import board, heartbeat_world
from astrbot_plugin_fishworld.core import BEIJING, StateStore
from astrbot_plugin_fishworld.heartbeat_notes import HeartbeatNotes
from astrbot_plugin_fishworld.main import FishWorldPlugin, settings
from dafeiyu.dialogue.generation import empty_learning
from dafeiyu.dialogue.growth import GrowthStore
from dafeiyu_dialogue import self_mood as dialogue_mood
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
    async def test_confirmed_visits_can_become_a_habit_on_a_later_heartbeat(self):
        self.dialogue.config["personality_growth_v1"] = True
        self.dialogue._growth = GrowthStore(self.directory / "growth.db", clock=lambda: self.now)
        self.dialogue.growth_lock = asyncio.Lock()
        self.registry["dafeiyu_natural_chat"].star_cls.actor_owner = lambda: "11"
        self.config["event_kinds"] = ["arrive", "message"]
        self.activity = "睡觉"
        await self.bind()
        await self.plugin.check()

        for _ in range(3):
            self.now += 86400
            self.feed.items = [{"kind": "arrive", "text": "到达：图书馆", "t": int(self.now * 1000)}]
            await self.plugin.check()
        self.assertFalse(self.events)
        self.plugin = self.load()

        tendency = "空闲时会想到去图书馆走走"
        async def assess(**request):
            packet = json.loads(request["prompt"])
            if "proposal" in packet:
                value = {"accepted": True, "reason": "只概括了连续几天的到访。"}
            else:
                experiences = packet["experiences"]
                self.assertEqual(len(experiences), 3)
                self.assertTrue(all(e["details"]["nature"] == "verified_fishworld_action" for e in experiences))
                self.assertTrue(all(e["details"]["activity"] == "visit_library" for e in experiences))
                value = dict(decision="update", target_id="", tendency=tendency, when="手头事情办妥以后",
                             counterweight="有约先赴约", evidence_ids=packet["new_evidence_ids"],
                             reason="几次独立的到访。")
            return SimpleNamespace(completion_text=json.dumps(value, ensure_ascii=False))

        provider = SimpleNamespace(text_chat=AsyncMock(side_effect=assess))
        self.context.get_using_provider_async = AsyncMock(return_value=provider)
        self.dialogue.metered_provider = lambda model, purpose: model
        self.assertEqual(await self.dialogue.review_growth(), 1)
        self.activity = "休息"
        self.now += 300
        await self.plugin.check()
        event, = self.events
        request = await self.start_request(event, unified=False)
        self.assertEqual(request.system_prompt.count(tendency), 1)
        self.assertIn("有约先赴约", request.system_prompt)
        self.assertEqual(provider.text_chat.await_count, 2)
        self.qq_send.assert_not_awaited()

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.now = datetime(2026, 11, 30, 12, 0, tzinfo=BEIJING).timestamp()
        self.enterContext(patch("time.time", side_effect=lambda: self.now))
        clock = self.enterContext(patch.object(heartbeat_world, "datetime", wraps=datetime))
        clock.now.side_effect = lambda tz: datetime.fromtimestamp(self.now, tz)
        self.activity = "看书"
        self.body = ""
        self.board_signal = ""
        self.board_detail = ""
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
        if self.body:
            text += "\n身体：" + self.body
        if self.board_signal:
            text += "\n" + self.board_signal
        if self.board_detail:
            text += "\n\n" + self.board_detail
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
        return event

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

    def set_position(self, black, white):
        self.board_signal = "五子棋轮到你落子（12:10 前）"
        self.board_detail = f"和主人下五子棋（你执黑，主人执白）\n黑（你）：{black}\n白（主人）：{white}"

    async def board_notify(self, text):
        self.now += 30
        self.feed.items = [{"kind": "board", "text": text, "t": int(self.now * 1000)}]
        await self.plugin.check()

    async def test_private_board_subscription_with_preexisting_config_and_opt_out(self):
        await self.bind()
        binding = self.plugin.store.data["binding"]
        self.assertEqual(self.plugin._settings()["wake_kinds"], {"message", "board"})
        for override, target in (({"board_wakes": False}, binding), ({"mode": "notify"}, binding),
                                 ({"heartbeat_enabled": False}, binding), ({}, dict(binding, group_id="33")), ({}, None)):
            cfg = settings(dict(self.config, **override), target)
            self.assertEqual((cfg["event_kinds"], cfg["wake_kinds"]), ({"message"}, {"message"}))

    async def test_board_notifications_use_current_position_once_across_restart(self):
        await self.bind()
        await self.plugin.check()
        initial, = self.events
        await self.start_request(initial)
        await self.finish(initial, {"reconsider_after_minutes": 30})
        self.config["max_idle_wakes_per_day"] = 1
        self.board_signal = "主人约你下五子棋（12:08 前答复：gomoku-yes 下、gomoku-no 不下）"
        await self.board_notify("主人发来棋局邀请")
        invitation = self.events[-1]
        self.assertIsNot(invitation, initial)
        self.assertEqual(self.calls[-1], ("world_now", {"full": True}))
        await self.start_request(invitation)
        # A native read alone doesn't acknowledge the board event if the model then fails.
        await self.plugin.heartbeat_receipt(invitation, self.overview, {}, await self.read_world("world_now", {}))
        self.assertEqual(len(self.plugin.store.data["pending"]), 1)
        await self.action(invitation, "world_do", {"id": "gomoku-yes"}, "开始和主人下五子棋。")
        self.assertFalse(self.plugin.store.data["pending"])
        await self.finish(invitation, {})
        self.plugin = self.load()
        await self.board_notify("同一份迟到的邀请")
        self.assertEqual(self.events, [initial, invitation])
        self.assertFalse(self.plugin.store.data["pending"])
        self.set_position("h8", "i8")
        await self.board_notify("轮到你走")
        first = self.events[-1]
        await self.start_request(first)
        self.assertIn("白（主人）：i8", self.request.system_prompt)
        await self.action(first, "world_do", {"id": "gomoku-h9"}, "黑落在 h9。")
        await self.finish(first, {})
        self.set_position("h8、h9", "i8、i9")  # Same displayed deadline, different board.
        await self.board_notify("轮到你走")
        second = self.events[-1]
        self.assertIsNot(second, first)
        await self.start_request(second)
        await self.finish(second, {})
        self.board_signal = ""
        await self.board_notify("过期的轮次")
        self.assertEqual(self.events, [initial, invitation, first, second])
        self.assertEqual(self.plugin.store.data["idle_count"], 1)
        self.qq_send.assert_not_awaited()

    async def test_concurrent_qq_and_heartbeat_only_submit_one_move_and_keep_new_speech(self):
        direct = await self.bind()
        self.set_position("h8", "i8")
        await self.plugin.check()
        wake, = self.events
        req = await self.start_request(wake)
        prompt = ProviderRequest(prompt="该你了", func_tool=self.tools, system_prompt="")
        await self.plugin.heartbeat_admit(direct, prompt)
        await self.plugin.heartbeat_receipt(direct, self.overview, {}, await self.read_world("world_now", {}))
        receipt = CallToolResult(content=[TextContent(type="text", text="黑落在 h9。")])
        self.action_client.call_tool_with_reconnect.return_value = receipt
        self.speech = "小满#123（消息，今天 12:00）：\n> 晚点见。"

        async def move(event, request):
            context = ContextWrapper(context=SimpleNamespace(event=event), tool_call_timeout=5)
            return await request.func_tool.get_tool("world_do").call(context, id="gomoku-h9")

        results = await asyncio.gather(move(direct, prompt), move(wake, req))
        self.assertEqual(sum(result is receipt for result in results), 1)
        self.action_client.call_tool_with_reconnect.assert_awaited_once()
        notices = [r for r in results if r is not receipt]
        self.assertTrue(notices[0].meta["dafeiyu_local_action_notice"])
        inbox = self.plugin.store.data["heartbeat"]["inbox"]
        self.assertEqual(len(inbox), 1)
        self.assertIn("晚点见", inbox[0]["text"])
        await self.finish(wake, {})
        self.assertEqual(self.plugin.store.data["heartbeat"]["inbox"], inbox)
        self.set_position("h8、h9", "i8、i9")
        replacement = await move(direct, prompt)
        self.assertIn("重新决定", replacement.content[0].text)
        self.assertIn("i8、i9", replacement.content[0].text)
        self.action_client.call_tool_with_reconnect.assert_awaited_once()

    async def test_body_change_interrupts_reading_once_and_lets_a_nap_finish(self):
        await self.bind()
        self.body = "没感到饿 · 精神不错 · 体感正合适（屋里 22°C）"
        await self.plugin.check()
        initial, = self.events
        await self.start_request(initial)
        await self.finish(initial, {"reconsider_after_minutes": 45})
        self.body = self.body.replace("22°C", "21°C")
        self.now += 300
        await self.plugin.check()
        self.assertEqual(self.events, [initial])
        self.body = "没感到饿 · 有点累 · 体感很热（屋里 22°C）"
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        event = self.events[-1]
        await self.start_request(event)
        self.assertIn(self.body, self.request.system_prompt)
        await self.finish(event, {"reconsider_after_minutes": 30})
        self.plugin = self.load()
        for temperature in ("很热", "有点热"):
            self.body = f"没感到饿 · 有点累 · 体感{temperature}（屋里 22°C）"
            self.now += 300
            await self.plugin.check()
            self.assertEqual(len(self.events), 2)
        self.activity = "打个盹（12:40 结束）"
        self.body = "肚子饿了 · 很累 · 体感很热（屋里 22°C）"
        self.now += 300
        self.set_position("还没有", "还没有")
        await self.board_notify("轮到你走")
        self.assertEqual(len(self.events), 2)
        self.assertEqual(self.plugin.store.data["heartbeat"]["status"], "sleeping")
        self.assertEqual(len(self.plugin.store.data["pending"]), 1)
        self.qq_send.assert_not_awaited()

    async def test_verified_invite_receipt_allows_an_opening_move_and_handles_a_lost_reply(self):
        event = await self.bind()
        await self.plugin.check()
        request = ProviderRequest(prompt="一起来下棋吧", func_tool=self.tools, system_prompt="")
        await self.plugin.heartbeat_admit(event, request)
        context = ContextWrapper(context=SimpleNamespace(event=event), tool_call_timeout=5)
        play = request.func_tool.get_tool("world_do").call
        self.board_signal = "主人约你下五子棋（12:08 前答复：gomoku-yes 下、gomoku-no 不下）"
        acceptance = ("开始和主人下五子棋。\n和主人下五子棋（你执黑，主人执白）\n黑（你）：还没有\n白（主人）：还没有\n"
                      "轮到你落子（12:10 前），world_do 填 gomoku- 加坐标")
        native = self.action_client.call_tool_with_reconnect
        native.return_value = CallToolResult(content=[TextContent(type="text", text=acceptance)])
        self.assertIs(await play(context, id="gomoku-yes"), native.return_value)
        self.set_position("还没有", "还没有")
        native.return_value = CallToolResult(isError=True, content=[TextContent(type="text", text="[E_ACTION] 该手无效")])
        self.assertIs(await play(context, id="gomoku-g8"), native.return_value)
        self.assertIsNone(self.plugin.store.data.get("board_submission"))
        native.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await play(context, id="gomoku-h8")
        self.assertEqual(native.await_count, 3)
        self.plugin = self.load()
        request = ProviderRequest(prompt="刚才下了吗", func_tool=self.tools, system_prompt="")
        await self.plugin.heartbeat_admit(event, request)
        repeat = await request.func_tool.get_tool("world_do").call(context, id="gomoku-i8")
        self.assertTrue(repeat.meta["dafeiyu_local_action_notice"])
        self.assertEqual(native.await_count, 3)
        self.qq_send.assert_not_awaited()

    async def test_board_recheck_blocks_partial_old_other_players_and_revoked_views(self):
        event = await self.bind()
        await self.plugin.check()
        self.set_position("h8", "i8")
        request = ProviderRequest(prompt="该你啦", func_tool=self.tools, system_prompt="")
        await self.plugin.heartbeat_admit(event, request)
        context = ContextWrapper(context=SimpleNamespace(event=event), tool_call_timeout=5)
        play = request.func_tool.get_tool("world_do").call
        await self.plugin.heartbeat_receipt(event, self.overview, {}, await self.read_world("world_now", {}))
        full = await self.read_world("world_now", {})
        self.assertIn("已有棋子", (await play(context, id="gomoku-h8")).content[0].text)
        self.board_detail = ""
        self.assertTrue((await play(context, id="gomoku-h9")).meta["dafeiyu_local_action_notice"])
        self.board_signal = ""
        self.assertIn("没有待你", (await play(context, id="gomoku-h9")).content[0].text)
        self.now += 600
        reader = self.overview.mcp_client
        reader.call_tool_with_reconnect = AsyncMock(return_value=full)
        self.assertIn("当前棋盘", (await play(context, id="gomoku-h9")).content[0].text)
        self.now -= 600

        async def revoke(**kwargs):
            self.plugin.store.data["key_hash"] = "new-owner"
            return full

        reader.call_tool_with_reconnect = revoke
        self.assertIn("绑定", (await play(context, id="gomoku-h9")).content[0].text)
        self.action_client.call_tool_with_reconnect.assert_not_awaited()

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

    async def test_reading_continues_across_restart_and_a_friends_interruption(self):
        await self.bind()
        await self.plugin.check()
        first, = self.events
        await self.start_request(first)
        await self.finish(first, {"reconsider_after_minutes": 22})
        self.notes().add("P1", "买面包")
        self.plugin = self.load()
        for _ in range(2):
            self.now += 300
            await self.plugin.check()
        self.assertEqual(self.events, [first])
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.plugin.store.data["idle_count"], 1)
        self.now += 60
        self.feed.items = [{"kind": "message", "text": "你看到哪一章啦？", "from": "小满#123"}]
        await self.plugin.check()
        visit = self.events[-1]
        self.assertIsNot(visit, first)
        self.assertIn("12:22", visit.message_str)
        self.assertIn("你看到哪一章啦", visit.message_str)
        await self.start_request(visit)
        await self.finish(visit, {})
        self.now += 240
        await self.plugin.check()
        self.now += 300
        await self.plugin.check()
        self.assertEqual(self.events, [first, visit])
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 3)
        self.assertEqual(self.calls, [("world_now", {})] * 7)
        self.assertEqual(self.plugin.store.data["idle_count"], 2)
        self.qq_send.assert_not_awaited()

    async def test_native_activity_end_and_scene_change_interrupt_standalone_pace(self):
        del self.registry["dafeiyu_dialogue"]
        self.activity = "看书（12:10 结束）"
        await self.bind()
        await self.plugin.check()

        async def decide(choice):
            event = self.events[-1]
            await self.start_request(event, unified=False)
            response = LLMResponse(role="assistant", completion_text=json.dumps({"heartbeat": choice, "owner_reply": ""}))
            await self.plugin.heartbeat_finished(event, None, response)

        await decide({})
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 1)
        self.now += 300
        self.activity = "休息"
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        await decide({"reconsider_after_minutes": 60})
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        self.activity = "散步"
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 3)
        self.qq_send.assert_not_awaited()

    async def test_due_and_edited_p0_interrupt_even_with_idle_budget_spent(self):
        self.config["max_idle_wakes_per_day"] = 1
        await self.bind()
        self.now -= 300
        await self.plugin.check()
        await self.start_request(self.events[-1])
        await self.finish(self.events[-1], {})
        self.assertEqual(self.plugin.store.data["idle_count"], 1)
        self.now += 300
        notes = self.notes()
        notes.add("P0", "12:10 去码头赴约")
        await self.plugin.check()
        first = self.events[-1]
        await self.start_request(first)
        await self.finish(first, {"reconsider_after_minutes": 45})
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 3)
        await self.start_request(self.events[-1])
        await self.finish(self.events[-1], {})
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 3)
        notes.path.write_text(notes.path.read_text().replace("12:10 去码头赴约", "现在去书店，朋友在等"), encoding="utf-8")
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 4)
        self.assertIn("现在去书店", self.events[-1].message_str)
        self.assertEqual(self.plugin.store.data["idle_count"], 1)

    async def test_tomorrows_appointment_keeps_its_date_through_midnight(self):
        self.now = datetime(2026, 11, 30, 23, 50, tzinfo=BEIJING).timestamp()
        await self.bind()
        await self.plugin.check()
        await self.start_request(self.events[-1])
        await self.finish(self.events[-1], {"reconsider_after_minutes": 60})
        self.notes().add("P0", "明天 00:07 去码头和小满见面")
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        await self.start_request(self.events[-1])
        await self.finish(self.events[-1], {})
        self.plugin = self.load()
        for _ in range(2):
            self.now += 300
            await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 3)
        self.assertIn("去码头和小满见面", self.events[-1].message_str)
        self.assertIn("2026-12-01 00:07，已到", self.events[-1].message_str)

    async def test_a_plan_can_interrupt_at_its_chosen_minute_inside_an_observation_slot(self):
        self.config["plan_wakes"] = True
        await self.bind()
        await self.plugin.check()
        first, = self.events
        await self.start_request(first)
        await self.finish(first, {"reconsider_after_minutes": 50})
        state = self.plugin.store.data
        plan = dict(id="123456789abc", title="一起吃午饭", intent="等小满下班", created=self.now,
                    opened=self.now + 300, due=self.now + 420, until=self.now + 1200, event=None)
        state["world_plans"] = [plan]
        self.now += 300
        await self.plugin.check()
        self.assertEqual(self.events, [first])
        self.now += 120
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        self.assertEqual(self.events[-1].get_extra("fishworld_plan_reminders"), ([plan], []))
        await self.start_request(self.events[-1])
        await self.finish(self.events[-1], {"reconsider_after_minutes": 0})
        self.assertFalse(state["world_plans"])
        self.now += 180
        await self.plugin.check()
        self.assertEqual(len(self.events), 3)

    async def test_newly_started_activity_waits_for_its_real_end_then_speech_is_delivered(self):
        await self.bind()
        await self.plugin.check()
        first, = self.events
        await self.start_request(first)
        await self.action(first, "world_do", {"id": "read"}, "你开始看书。")
        await self.finish(first, {})
        self.activity = "读画册（12:30 结束）"
        self.now += 300
        await self.plugin.check()
        self.assertEqual(self.events, [first])
        self.now += 300
        self.speech = "小满#123（消息，今天 12:10）：\n> 看完借我好不好？"
        await self.plugin.check()
        event = self.events[-1]
        self.assertIsNot(event, first)
        request = await self.start_request(event)
        self.assertIn("看完借我", request.system_prompt)
        await self.finish(event, {})
        for _ in range(3):
            self.now += 300
            await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 3)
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

    async def test_standalone_heartbeat_remembers_a_feeling_once_and_carries_it_into_an_idle_turn(self):
        del self.registry["dafeiyu_dialogue"]
        await self.bind()
        self.activity = "睡觉"
        await self.plugin.check()
        self.assertFalse(self.events)
        self.now += 300
        self.activity = "休息"
        notice = "图书馆给你留了一本想看的书"
        self.feed.items = [{"kind": "message", "text": notice, "t": int(self.now * 1000)}]
        await self.plugin.check()
        event, = self.events
        req = await self.start_request(event, unified=False)
        await self.plugin.heartbeat_admit(event, req)
        self.assertEqual(req.system_prompt.count("BEGIN_FISHWORLD_MOOD"), 1)
        self.assertIn(notice, req.system_prompt)
        self.assertIn("event1", req.system_prompt)
        feeling = dict(source="event1", tone="惊喜", strength=6, delta=3, span="短")
        choices = [dict(feeling, cause={"kind": "event", "text": "这不是通知原文"}), dict(feeling, source="event9", tone="生气")]

        def response(choices):
            return LLMResponse(role="assistant", completion_text=json.dumps(
                {"heartbeat": {"feelings": choices}, "owner_reply": ""}, ensure_ascii=False))

        first = response(choices)
        await self.plugin.heartbeat_finished(event, None, first)
        self.assertEqual(first.completion_text, "")
        self.plugin = self.load()
        state = self.plugin.store.data
        saved = state["self_mood"]
        self.assertEqual([(f["tone"], f["strength"]) for f in saved["feelings"]], [("惊喜", 6)])
        stored = json.dumps([saved, state["mood_journal"]], ensure_ascii=False)
        self.assertNotIn("这不是通知原文", stored)
        self.assertNotIn(notice, stored)

        await dialogue_mood.prepare(self.dialogue, event, "")
        unified = event.get_extra(dialogue_mood.TURN)
        replay = dialogue_mood.grounded_change(unified, feeling, legacy=False)
        self.assertIsNotNone(replay)
        self.assertFalse(await self.plugin.update_feelings(event, unified["scope"], unified["turn"], [replay]))
        self.assertEqual(event.get_extra("dafeiyu_mood_write_result"), "duplicate")

        self.now += 300
        await self.plugin.check()
        idle = self.events[-1]
        self.assertIsNot(idle, event)
        req = await self.start_request(idle, unified=False)
        section = req.system_prompt.split("BEGIN_FISHWORLD_MOOD", 1)[1].split("END_FISHWORLD_MOOD", 1)[0]
        self.assertIn("惊喜", section)
        self.assertNotIn("event1", section)
        self.assertNotIn(notice, section)
        await self.plugin.heartbeat_finished(idle, None, response([dict(feeling, tone="失落")]))
        self.assertEqual(state["self_mood"], saved)
        self.assertEqual(self.calls, [("world_now", {})] * 3)
        self.qq_send.assert_not_awaited()

    async def test_default_shadow_dialogue_can_add_a_task_silently(self):
        self.dialogue.config = {}
        await self.check_standalone()

    async def test_standalone_unparseable_draft_stays_private_and_keeps_unread_speech(self):
        del self.registry["dafeiyu_dialogue"]
        await self.bind()
        self.activity = "读书（12:30 结束）"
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
        self.assertNotIn("pace", self.plugin.store.data["heartbeat"])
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


    async def test_authorized_global_tendencies_reach_both_heartbeat_modes_and_rollback_clears_them(self):
        self.dialogue.config["personality_growth_v1"] = True
        trait = {"tendency": "做选择时更愿意试一试新办法", "when": "有两种可行的做法时",
                 "counterweight": "约定在先时按约定办", "evidence_ids": ["私密资料编号"]}
        profile = {
            "global": {"version": 3, "tendencies": [trait]},
            "with_current_person": {"version": 2, "tendencies": [{"tendency": "仅对私聊对象的称呼"}]},
        }
        self.dialogue.growth_profile = AsyncMock()
        await self.bind()
        for unified in (True, False):
            with self.subTest(unified=unified):
                self.dialogue.growth_profile.return_value = profile
                self.dialogue.config["personality_growth_v1"] = True
                await self.plugin.check()
                event = self.events[-1]
                event.set_extra("fishworld_heartbeat_standalone", not unified)
                req = await self.start_request(event, unified=unified)
                self.dialogue.growth_profile.assert_awaited_with()
                self.assertEqual(req.system_prompt.count(trait["tendency"]), 1)
                self.assertIn(trait["when"], req.system_prompt)
                self.assertIn(trait["counterweight"], req.system_prompt)
                self.assertNotIn("私密资料编号", req.system_prompt)
                self.assertNotIn("仅对私聊对象的称呼", req.system_prompt)
                reads = len(self.calls)
                await self.plugin.heartbeat_admit(event, req)
                self.assertEqual(req.system_prompt.count(trait["tendency"]), 1)
                self.dialogue.growth_profile.return_value = {"global": {"version": 4, "tendencies": []}}
                await self.plugin.heartbeat_admit(event, req)
                self.assertNotIn(trait["tendency"], req.system_prompt)
                self.dialogue.config["personality_growth_v1"] = False
                self.dialogue.growth_profile.reset_mock()
                await self.plugin.heartbeat_admit(event, req)
                self.dialogue.growth_profile.assert_not_awaited()
                self.assertNotIn(trait["tendency"], req.system_prompt)
                self.assertEqual(len(self.calls), reads)
                await self.finish(event, {})
                self.now += 300
        self.qq_send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main(argv=[__file__])
