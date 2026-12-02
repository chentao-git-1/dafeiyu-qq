"""Exercise the real poller with a fake clock, native observations and a local queue."""
import asyncio
from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import data.plugins
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.tool import ToolSet
from mcp.types import CallToolResult, TextContent, Tool

stage = Path(sys.argv.pop(1))
data.plugins.__path__ = [str(stage), *data.plugins.__path__]
from data.plugins.astrbot_plugin_fishworld import heartbeat_scheduler as scheduler, main as poller
from data.plugins.astrbot_plugin_fishworld.core import BEIJING, StateStore, wake_prompt

SPEECH = "小鱼#123（消息，今天 10:00）：\n> 你到了吗？"


class Event:
    def __init__(self, key):
        self.extras = {"fishworld_wake_id": key}
        self.stopped = False

    def get_extra(self, key, default=None):
        return self.extras.get(key, default)

    def set_extra(self, key, value):
        self.extras[key] = value

    def stop_event(self):
        self.stopped = True


class HeartbeatScheduler(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 1, 10, tzinfo=BEIJING).timestamp()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.binding = dict(umo="test:FriendMessage:123", group_id="", sender_id="123", self_id="42",
                            platform_id="test", session_id="123", message_type="FriendMessage")
        self.dialogue = SimpleNamespace(config={}, prefetch_world_now=AsyncMock(), identity=lambda e:e, selected=lambda t:True)
        self.context = SimpleNamespace(
            get_registered_star=lambda n: SimpleNamespace(activated=True, star_cls=self.dialogue),
            send_message=AsyncMock(return_value=True),
        )
        tool=MCPTool(Tool(name="world_now",inputSchema={"type":"object"}),Mock(),"fish-world")
        self.tools=ToolSet(tools=[tool])
        self.cfg = dict(heartbeat_enabled=True, watch_key="fwr_fixture")
        self.fish = poller.FishWorldPlugin(self.context, self.cfg)
        self.fish.path = Path(self.directory.name)/"state.json"
        self.fish.store = StateStore(self.fish.path, self.now)
        self.state = self.fish.store.data
        self.state["binding"] = self.binding
        self.fish.store.use_key(self.cfg["watch_key"], self.now)
        self.state = self.fish.store.data
        self.state["cursor"] = "fixture"
        self.fish.mcp_recovery.tick = Mock()
        self.fish.next_fetch = float("inf")
        self.fish.heartbeat_prompt_for = Mock(return_value=("查看待办", []))
        self.fish.heartbeat_prepare = Mock()
        self.fish.heartbeat_rest = Mock()
        self.queue = []
        self.prompts = []

        def make_event(prompt):
            self.prompts.append(prompt)
            return SimpleNamespace(commit_event=self.queue.append), Event(str(len(self.prompts)))

        self.fish._make_event = make_event
        self.active = ""
        self.incoming = ""
        self.error = False

        async def local_overview(fish, binding):
            self.assertIs(binding, self.state["binding"])
            if self.error:
                return None
            header = datetime.fromtimestamp(self.now, BEIJING).strftime("%m-%d 周二 %H:%M")
            raw = f"{header}\n你在：家\n在做：{self.active}\n\n{self.incoming}"
            return CallToolResult(content=[TextContent(type="text", text=raw)])

        self.read = AsyncMock(side_effect=local_overview)
        clock = SimpleNamespace(time=lambda:self.now, monotonic=lambda:self.now)
        for p in (patch.object(scheduler, "read_overview", self.read), patch.object(scheduler, "time", clock),
                  patch.object(poller,"time",clock)):
            p.start()
            self.addCleanup(p.stop)
        self.fish._save()

    def notification(self, kind="message"):
        return {"kind":kind, "t":int(self.now*1000), "from":"小鱼#123", "text":"有新动静"}

    async def test_delayed_speech_uses_fish_speaking_day_instead_of_first_observation(self):
        self.now = datetime(2026, 1, 1, 8, 10, tzinfo=BEIJING).timestamp()
        spoken = datetime(2025, 12, 31, 23, 58, tzinfo=BEIJING).timestamp()
        self.incoming = "小鱼#123（消息，昨天 23:58）：\n> 明天一起看画册吧。"
        self.active = "睡觉"
        note = dict(self.notification(), t=int(spoken*1000))
        self.fish.store.ingest({"cursor":"two","items":[note]}, {"message"}, self.now)
        await self.fish.check()
        self.assertFalse(self.prompts)
        self.incoming = self.active = ""
        self.now += 3600
        await self.fish.check()
        prompt, = self.prompts
        self.assertIn("2025-12-31 23:58）：", prompt)
        self.assertIn("明天一起看画册吧", prompt)
        self.assertIn('"事件时间": "2025-12-31 23:58"', prompt)
        self.assertIn('"首次观测时间": "2026-01-01 08:10"', prompt)
        self.assertIn("本轮查看于北京时间 2026-01-01 09:10", prompt)

    async def test_identical_words_from_different_days_survive_deduplication(self):
        self.incoming = SPEECH
        result = await self.read(self.fish, self.binding)
        row = dict(text=SPEECH, at=self.now-86400)
        self.assertIn("2026-11-30 10:00", scheduler.pending_prompt([row], result, self.now))
        self.incoming = SPEECH.replace("今天", "昨天")
        result = await self.read(self.fish, self.binding)
        self.assertEqual(scheduler.pending_prompt([row], result, self.now), "")

    async def test_read_that_reaches_midnight_keeps_the_native_day(self):
        self.now = datetime(2026, 1, 1, 0, 0, 12, tzinfo=BEIJING).timestamp()
        raw = "12-31 周三 23:59\n你在：家\n在做：睡觉\n\n小鱼#123（消息，今天 23:58）：\n> 明天一起看画册。"
        self.read.side_effect = None
        self.read.return_value = CallToolResult(content=[TextContent(type="text", text=raw)])
        await self.fish.check()
        row, = self.state["heartbeat"]["inbox"]
        self.assertEqual(row["at"], self.now)
        self.assertIn("2025-12-31 23:58", row["text"])
        self.assertIn("2025-12-31 23:58", scheduler.pending_prompt([row], self.read.return_value, self.now))

    def test_invalid_notification_time_only_reports_its_observation(self):
        for stamp in (None, True, int(self.now), int((self.now+86400)*1000)):
            row = {"item":dict(self.notification(), t=stamp, time="08:10"), "received":self.now}
            prompt = wake_prompt([row], now=self.now)
            self.assertNotIn('"事件时间"', prompt)
            self.assertIn('"首次观测时间"', prompt)
        rows = [{"item":dict(self.notification(), text="鱼友的消息"*100), "received":self.now}] * 50
        projected = wake_prompt(rows, now=self.now).splitlines()[-1]
        self.assertLessEqual(len(projected), 24000)
        self.assertTrue(0 < len(json.loads(projected)) < len(rows))

    async def finish(self):
        e = self.queue[-1]
        await self.fish.on_request(e, None)
        self.assertFalse(e.stopped)
        e.set_extra("dafeiyu_world_prefetch_cache",(e.get_extra("fishworld_heartbeat_snapshot")["scope"],"full"))
        e.set_extra("dafeiyu_world_prefetch_section","fixture overview")
        await self.fish.heartbeat_admit(e,SimpleNamespace(system_prompt="fixture overview",func_tool=self.tools))
        self.assertFalse(e.stopped)
        response=SimpleNamespace(tools_call_name=[], role="assistant", completion_text="")
        await self.fish.on_response(e, response)
        e.set_extra("dafeiyu_generation_valid", True)
        await self.fish.heartbeat_finished(e, None, response)
        return e

    async def test_sleep_and_restart_preserve_first_unread(self):
        self.active, self.incoming = "睡觉（11:00 结束）", SPEECH
        self.fish.store.ingest({"cursor":"two","items":[self.notification()]},{"message"},self.now)
        await asyncio.gather(self.fish.check(), self.fish.check())
        self.assertEqual((self.read.await_count,len(self.queue),len(self.state["pending"])),(1,0,1))
        self.fish.heartbeat_rest.assert_called_once_with(self.binding, self.now, "sleeping")
        self.fish.store = StateStore(self.fish.path,self.now)
        self.state = self.fish.store.data
        self.now += 299
        await self.fish.check()
        self.assertEqual(self.read.await_count,1)
        self.active, self.incoming = "", ""
        self.now += 1
        await self.fish.check()
        self.assertEqual(self.read.await_count,2)
        self.assertIn("你到了吗？",self.prompts[-1])
        self.assertEqual(self.state["idle_count"],0)
        snapshot=self.queue[0].get_extra("fishworld_heartbeat_snapshot")
        self.assertEqual(snapshot["wake_id"],self.queue[0].get_extra("fishworld_wake_id"))
        self.assertEqual(snapshot["scope"],(self.binding["umo"],self.state["key_hash"]))
        await self.finish()
        self.assertEqual((self.state["pending"],self.state["heartbeat"]["inbox"]),([],[]))
        self.context.send_message.assert_not_awaited()

    async def test_daily_status_distinguishes_observation_admission_and_actual_share(self):
        self.active="睡觉（11:00 结束）"
        await self.fish.check()
        self.assertIn("心跳观察 1 次，进入模型 0 轮，确认发到 QQ 的分享 0 轮", self.fish._status())
        self.now+=300
        self.active=""
        await self.fish.check()
        event = await self.finish()
        event.unified_msg_origin = self.binding["umo"]
        event.set_extra("dafeiyu_world_share_final",True)
        await self.fish.remember_spoken_intention(event)
        event.set_extra("dafeiyu_confirmed_delivery",[{"kind":"notice","text":"等一下"}])
        await self.fish.remember_spoken_intention(event)
        self.assertIn("心跳观察 2 次，进入模型 1 轮，确认发到 QQ 的分享 0 轮", self.fish._status())
        event.set_extra("dafeiyu_confirmed_delivery",[{"kind":"reply","media_types":["image"]}])
        await self.fish.remember_spoken_intention(event)
        await self.fish.remember_spoken_intention(event)
        self.fish.store = StateStore(self.fish.path,self.now)
        self.assertIn("心跳观察 2 次，进入模型 1 轮，确认发到 QQ 的分享 1 轮", self.fish._status())
        self.now+=86400
        self.assertIn("心跳观察 0 次，进入模型 0 轮，确认发到 QQ 的分享 0 轮", self.fish._status())

    async def test_urgent_wake_does_not_move_the_periodic_slot(self):
        await self.fish.check()
        self.assertEqual(self.state["idle_count"],1)
        await self.finish()
        self.now += 120
        self.fish.store.ingest({"cursor":"two","items":[self.notification()]},{"message"},self.now)
        await self.fish.check()
        await self.finish()
        self.now += 179
        await self.fish.check()
        self.assertEqual((self.read.await_count,len(self.queue)),(2,2))
        self.now += 1
        self.fish.store.ingest({"cursor":"three","items":[self.notification()]},{"message"},self.now)
        await self.fish.check()
        await self.finish()
        self.assertEqual((self.read.await_count,len(self.queue),self.state["idle_count"]),(3,3,1))

    async def test_quiet_and_total_budget_keep_notifications_until_available(self):
        self.cfg.update(quiet_start="09:00", quiet_end="11:00")
        self.fish.store.ingest({"cursor":"two","items":[self.notification()]},{"message"},self.now)
        await self.fish.check()
        self.fish.heartbeat_rest.assert_called_once_with(self.binding,self.now,"quiet")
        self.cfg.update(quiet_start="",quiet_end="",max_wakes_per_day=0)
        self.now += 300
        await self.fish.check()
        await self.fish.check()
        self.assertEqual((len(self.queue),len(self.state["pending"]),self.read.await_count),(0,1,2))
        self.context.send_message.assert_not_awaited()
        self.cfg["max_wakes_per_day"]=1
        self.now += 300
        await self.fish.check()
        await self.finish()
        self.assertEqual(len(self.state["pending"]),0)

    async def test_busy_and_failed_reads_do_not_start_or_repeat_an_action(self):
        self.state["busy"] = dict(id="previous",started=self.now)
        await self.fish.check()
        self.read.assert_not_awaited()
        self.state["busy"]=None
        self.error=True
        self.fish.store.ingest({"cursor":"two","items":[self.notification()]},{"message"},self.now)
        await self.fish.check()
        self.now += 60
        await self.fish.check()
        self.assertEqual((self.read.await_count,self.state["wake_count"],len(self.state["pending"])),(1,0,1))
        self.error=False
        self.now += 240
        await self.fish.check()
        await self.finish()
        self.assertEqual(len(self.queue),1)

    async def test_stale_queue_keeps_speech_and_completion_until_admitted(self):
        self.incoming=SPEECH
        self.fish.store.ingest({"cursor":"two","items":[self.notification("done")]},{"done"},self.now)
        await self.fish.check()
        self.assertTrue(self.queue[0].get_extra("fishworld_completion_signals"))
        self.now += 301
        await self.fish.on_request(self.queue[0],None)
        self.assertTrue(self.queue[0].stopped)
        self.assertEqual(len(self.state["pending"]),1)
        self.incoming=""
        await self.fish.check()
        self.assertIn("你到了吗",self.prompts[-1])
        await self.finish()

    async def test_unattached_snapshot_and_unauthorized_standalone_keep_unread(self):
        self.incoming=SPEECH
        self.dialogue.selected=lambda t:False
        await self.fish.check()
        event=self.queue[0]
        self.assertTrue(event.get_extra("fishworld_heartbeat_standalone"))
        self.assertEqual(len(self.state["heartbeat"]["inbox"]),1)
        await self.fish.on_request(event,None)
        await self.fish.heartbeat_admit(event,SimpleNamespace(func_tool=None,system_prompt=""))
        self.assertTrue(event.stopped)
        self.assertEqual(self.state["wake_count"],0)
        self.dialogue.selected=lambda t:True
        self.now += 300
        self.incoming=""
        await self.fish.check()
        event=self.queue[-1]
        event.set_extra("dafeiyu_generation_contract",True)
        await self.fish.on_request(event,None)
        await self.fish.heartbeat_admit(event,SimpleNamespace(system_prompt="unrelated"))
        self.assertTrue(event.stopped)
        self.assertIsNone(self.state["busy"])
        self.assertEqual(len(self.state["heartbeat"]["inbox"]),1)

    async def test_inactive_native_overview_blocks_unified_and_standalone_even_with_cached_data(self):
        self.tools.get_tool("world_now").active=False
        for unified in (True,False):
            with self.subTest(unified=unified):
                self.dialogue.selected=lambda t:unified
                self.incoming=SPEECH
                await self.fish.check()
                e=self.queue[-1]
                await self.fish.on_request(e,None)
                e.set_extra("dafeiyu_world_prefetch_cache",(e.get_extra("fishworld_heartbeat_snapshot")["scope"],"full"))
                e.set_extra("dafeiyu_world_prefetch_section","overview")
                await self.fish.heartbeat_admit(e,SimpleNamespace(func_tool=self.tools,system_prompt="overview"))
                self.assertTrue(e.stopped)
                self.assertFalse(e.get_extra("fishworld_heartbeat_admitted"))
                self.assertEqual((len(self.state["heartbeat"]["inbox"]),self.state["wake_count"]),(1,0))
                self.now+=300

    async def test_provider_failure_holds_input_without_replaying_same_slot(self):
        self.incoming=SPEECH
        self.fish.store.ingest({"cursor":"two","items":[self.notification()]},{"message"},self.now)
        await self.fish.check()
        e=self.queue[-1]
        await self.fish.on_request(e, None)
        e.set_extra("dafeiyu_world_prefetch_cache",(e.get_extra("fishworld_heartbeat_snapshot")["scope"],"full"))
        e.set_extra("dafeiyu_world_prefetch_section","overview")
        await self.fish.heartbeat_admit(e,SimpleNamespace(func_tool=self.tools,system_prompt="overview"))
        self.assertEqual(len(self.state["pending"]),1)
        await self.fish.heartbeat_finished(e, None, SimpleNamespace(completion_text=""))
        await self.fish.check()
        self.assertEqual(len(self.queue),1)
        self.now+=300
        self.incoming=""
        await self.fish.check()
        self.assertEqual(len(self.queue),2)
        self.assertIn("最终结果尚未确认",self.prompts[-1])
        self.assertIn("你到了吗",self.prompts[-1])
        await self.finish()
        self.assertEqual((len(self.state["pending"]),len(self.state["heartbeat"]["inbox"])),(0,0))

    async def test_subscribed_note_waits_for_slot_without_forwarding_to_owner(self):
        await self.fish.check()
        await self.finish()
        self.now += 30
        self.fish.store.ingest({"cursor":"two","items":[self.notification("note")]},{"note"},self.now)
        await self.fish.check()
        self.assertEqual((len(self.queue),len(self.state["pending"])),(1,1))
        self.now += 270
        await self.fish.check()
        await self.finish()
        self.assertEqual((len(self.queue),len(self.state["pending"])),(2,0))
        self.context.send_message.assert_not_awaited()

    async def test_notify_mode_and_disabled_heartbeat_keep_existing_schedule(self):
        self.cfg["mode"]="notify"
        self.fish.store.ingest({"cursor":"two","items":[self.notification()]},{"message"},self.now)
        await self.fish.check()
        self.context.send_message.assert_awaited_once()
        self.cfg.update(mode="agent",heartbeat_enabled=False)
        await self.fish.check()
        self.read.assert_not_awaited()
        self.assertFalse(self.queue)


if __name__=="__main__":
    unittest.main(argv=[__file__])
