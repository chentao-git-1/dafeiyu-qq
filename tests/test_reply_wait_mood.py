"""The optional wait feeling belongs to the owner binding that sent the follow-up."""
import asyncio
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from test_fishworld_followthrough import Fish, StateStore
from data.plugins.astrbot_plugin_fishworld.self_mood import mood_view


OWNER = "7000000001"
ORIGIN = "dafeiyu-qq:FriendMessage:" + OWNER


class ReplyWaitMood(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fish = Fish(Path(directory.name))
        self.fish.store.data["binding"].update(umo=ORIGIN, sender_id=OWNER, session_id=OWNER, self_id="7000000002")
        self.fish.store.save()
        self.sent_at = time.time() - 13 * 3600
        self.token = self.fish.reply_wait_mood_binding(ORIGIN)

    def record(self, tone="委屈", *, token=None):
        return self.fish.record_reply_wait_mood(ORIGIN, "private-wait-identifier", self.sent_at, tone,
                                                binding=self.token if token is None else token)

    async def test_one_fresh_light_feeling_persists_with_no_conversation_text(self):
        results = await asyncio.gather(self.record(), self.record("生气"))
        self.assertEqual(results.count(True), 1)
        self.assertNotIn("private-wait-identifier", self.fish.path.read_text(encoding="utf-8"))
        self.fish.store = StateStore(self.fish.path, time.time())
        row = self.fish.store.data["self_mood"]
        self.assertEqual(mood_view(row, row["at"]), {
            "score": 48, "tone": "委屈", "feelings": [{"tone": "委屈", "strength": 2}]})
        item, = row["feelings"]
        self.assertEqual((item["span"], item["cause"]), ("短", {}))
        self.assertEqual(item["at"], row["at"])
        self.assertGreater(item["at"], self.sent_at + 12 * 3600)
        self.assertEqual(mood_view(row, row["at"] + 6*3600)["tone"], "平静")
        entry, = self.fish.store.data["mood_journal"]["refs"].values()
        self.assertEqual((entry["tone"], entry["cause"]), ("委屈", {}))
        self.sent_at = int(self.sent_at)
        self.assertFalse(await self.record("生气", token=self.fish.reply_wait_mood_binding(ORIGIN)))

    async def test_disabled_wrong_owner_account_group_or_binding_cannot_receive_mood(self):
        self.assertIsNone(self.fish.reply_wait_mood_binding("other"))
        self.fish.config["enabled"] = False
        self.assertFalse(await self.record())
        self.fish.config["enabled"] = True
        bound = self.fish.store.data["binding"]
        for change in ({"group_id": "group"}, {"message_type": "GroupMessage"}, {"umo": "other"},
                       {"sender_id": "other"}, {"session_id": "other"}, {"self_id": "other"}, {"platform_id": "other"}):
            with self.subTest(change=change), patch.dict(bound, change):
                self.assertIsNone(self.fish.reply_wait_mood_binding(ORIGIN))
                self.assertFalse(await self.record())
        self.assertFalse(await self.record("低落"))
        self.assertIsNone(self.fish.store.data["self_mood"])

    async def test_waiting_writer_observes_unbind_rebind_and_key_rotation(self):
        async with self.fish.lock:
            pending = asyncio.create_task(self.record())
            await asyncio.sleep(0)
            # A new binding can use exactly the old account and QQ contact.
            self.fish.store.data["binding"] = dict(self.fish.store.data["binding"])
        self.assertFalse(await pending)
        token = self.fish.reply_wait_mood_binding(ORIGIN)
        self.fish.store.use_key("new-fish-key", time.time())
        self.assertFalse(await self.record(token=token))
        self.assertIsNone(self.fish.store.data["mood_journal"])

    async def test_disk_failure_rolls_back_both_records_and_allows_retry(self):
        original = self.fish.path.read_bytes()
        with patch.object(self.fish.store, "save", side_effect=OSError("disk")), self.assertRaises(OSError):
            await self.record("生气")
        self.assertIsNone(self.fish.store.data["self_mood"])
        self.assertIsNone(self.fish.store.data["mood_journal"])
        self.assertEqual(self.fish.path.read_bytes(), original)
        self.assertTrue(await self.record("生气"))
        self.assertEqual(self.fish.store.data["self_mood"]["tone"], "生气")


if __name__ == "__main__":
    unittest.main(argv=[__file__])
