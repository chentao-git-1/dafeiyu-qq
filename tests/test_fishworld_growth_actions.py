"""Exercise the watch cursor, owner binding, and public growth facts without a live server."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_fishworld_followthrough import FishWorldPlugin, StateStore
from data.plugins.astrbot_plugin_fishworld.main import API, settings


class GrowthActions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now = int(time.time()) - 3 * 86400
        self.fish = FishWorldPlugin.__new__(FishWorldPlugin)
        self.fish.path = Path(temp.name) / "state.json"
        self.fish.store = StateStore(self.fish.path, self.now)
        self.fish.lock = asyncio.Lock()
        self.fish.config = {"enabled": True, "watch_key": "fwr_test"}
        self.fish.storage_error = False
        self.fish.failures = 0
        self.fish.store.use_key("fwr_test", self.now)
        self.event = SimpleNamespace(
            unified_msg_origin="test:FriendMessage:11", get_extra=lambda *a: None, get_platform_name=lambda: "aiocqhttp",
            get_platform_id=lambda: "test", get_sender_id=lambda: "11", get_group_id=lambda: "", get_self_id=lambda: "22",
            message_obj=SimpleNamespace(session_id="11", type=SimpleNamespace(value="FriendMessage")),
            plain_result=str, stop_event=lambda: None,
        )
        await self.command("绑定")

    async def command(self, command):
        with patch("time.time", return_value=self.now):
            return [r async for r in self.fish.command(self.event, command)]

    def item(self, kind, text, **kwargs):
        return {"kind": kind, "text": text, "t": self.now * 1000, **kwargs}

    def ingest(self, *items):
        # Notification delivery is intentionally disabled: no new wake is needed.
        self.fish.store.ingest({"cursor": str(self.now), "items": list(items)}, set(), self.now)

    def view(self):
        return self.fish.growth_world_actions()

    async def test_native_start_completion_arrival_retry_and_new_day(self):
        self.ingest(self.item("done", "洗碗结束了"))   # First cursor only establishes baseline.
        self.now += 60
        self.ingest(self.item("done", "好的，你开始看书了。"), self.item("arrive", "你出发去图书馆。"))
        self.assertEqual(self.view()["actions"], [])
        self.now += 300
        reading = self.item("done", "读《私密标题》结束了", **{"from": None})
        self.ingest(reading, self.item("arrive", "到达：图书馆"), self.item("done", "做运动结束了"))
        original = self.view()
        self.assertRegex(original["scope"], r"^[0-9a-f]{64}$")
        self.assertEqual({r["activity"] for r in original["actions"]}, {"reading", "exercise", "visit_library"})
        for r in original["actions"]:
            self.assertEqual(set(r), {"id", "version", "activity", "at"})
            self.assertRegex(r["id"], r"^[0-9a-f]{64}$")
            self.assertEqual((r["version"], r["at"]), (1, self.now))
        self.assertNotIn("私密标题", self.fish.path.read_text(encoding="utf-8"))
        self.fish.store = StateStore(self.fish.path, self.now)
        self.now += 60
        self.ingest(self.item("done", "看书结束了"), reading)
        self.assertEqual(self.view(), original)
        self.now += 86400
        self.ingest(reading)
        self.assertEqual(self.view(), original)
        self.ingest(self.item("done", "看书结束了"))
        self.assertEqual(len(self.view()["actions"]), 4)
        self.assertFalse(self.fish.store.data["pending"])

    async def test_untrusted_sources_are_never_promoted(self):
        self.ingest()
        self.now += 5
        self.ingest(self.item("message", "自习结束了"), self.item("done", "自习结束了", **{"from": "小鱼#22"}),
                    self.item("done", "自习结束了", sender="另一条鱼"), self.item("done", "买了书，自习结束了"),
                    self.item("done", "鱼友说：看书结束了"), self.item("done", "做运动结束了\n> 我也去了"),
                    self.item("arrive", "别人到了图书馆"), self.item("arrive", "到达：图书馆找小鱼"),
                    self.item("done", "钓鱼结束了"), self.item("done", "洗碗结束了", t=True),
                    self.item("done", "洗碗结束了", t=(self.now + 60) * 1000))
        self.assertEqual(self.view()["actions"], [])

    async def test_existing_authenticated_fetch_feeds_facts_without_enabling_delivery(self):
        self.ingest()
        self.now += 60
        cfg = settings(dict(self.fish.config, plan_wakes=False, heartbeat_enabled=False))
        payload = {"cursor": "next", "items": [self.item("done", "自习结束了"), self.item("arrive", "到达：书店")]}

        async def chunks(_size):
            yield json.dumps(payload).encode()

        @asynccontextmanager
        async def request(*args, **kwargs):
            yield SimpleNamespace(status=200, content=SimpleNamespace(iter_chunked=chunks))

        self.fish.session = SimpleNamespace(get=Mock(side_effect=request))
        with patch("time.time", return_value=self.now):
            self.assertEqual(await self.fish._fetch(cfg, self.now), 0)
        self.fish.session.get.assert_called_once_with(API, params={"cursor": str(self.now-60)},
                                                      headers={"Authorization": "Bearer fwr_test"}, allow_redirects=False)
        self.assertEqual({r["activity"] for r in self.view()["actions"]}, {"study", "visit_bookstore"})

    async def test_rebind_and_key_rotation_cannot_replay_old_facts(self):
        self.ingest()
        self.now += 60
        previous = self.item("done", "自习结束了")
        self.ingest(previous)
        original = self.view()
        await self.command("重置确认")
        self.assertEqual(self.view(), original)
        await self.command("解绑")
        self.assertIsNone(self.view())
        self.now += 60
        await self.command("绑定")
        self.ingest()
        self.ingest(previous)
        self.assertEqual(self.view()["actions"], [])
        self.fish.config["watch_key"] = "fwr_other"
        self.assertIsNone(self.view())
        self.fish.store.use_key("fwr_other", self.now)
        self.ingest(previous)
        self.assertNotEqual(self.view()["scope"], original["scope"])
        self.assertEqual(self.view()["actions"], [])

    async def test_failed_save_retries_and_unavailable_journal_is_not_a_retraction(self):
        self.ingest()
        before = self.fish.path.read_bytes()
        self.now += 60
        event = self.item("done", "洗碗结束了")
        with patch.object(self.fish.store, "save", side_effect=OSError("write")), self.assertRaises(OSError):
            self.ingest(event)
        self.assertEqual(self.fish.path.read_bytes(), before)
        self.assertEqual(self.view()["actions"], [])
        self.ingest(event)
        self.assertEqual(self.view()["actions"][0]["activity"], "housework")
        with patch.dict(self.fish.config, enabled=False), self.assertRaises(RuntimeError):
            self.view()
        self.fish.store.data["growth_actions"]["days"] = "invalid"
        self.fish.store.save()
        self.fish.store = StateStore(self.fish.path, self.now)
        self.ingest(self.item("done", "看书结束了"))
        with self.assertRaises(RuntimeError):
            self.view()


if __name__ == "__main__":
    unittest.main(argv=[__file__])
