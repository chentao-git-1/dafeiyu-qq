"""Exercise /日记 against temporary dated entries and synthetic private QQ events."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import data.plugins

data.plugins.__path__ = [sys.argv.pop(1), *data.plugins.__path__]
from data.plugins.dafeiyu_diary.main import Diary
from data.plugins.dafeiyu_dialogue import private_diary


class CloudDiary(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.owner = "example-owner"
        natural = SimpleNamespace(activated=True, star_cls=SimpleNamespace(actor_owner=lambda: self.owner))
        self.diary = object.__new__(Diary)
        self.diary.context = Mock()
        self.diary.context.get_registered_star.return_value = natural
        self.diary.root = Path(temporary.name)
        self.folder = self.diary.root / private_diary.FOLDER
        self.folder.mkdir(parents=True)
        self.today = datetime.now(timezone(timedelta(hours=8))).date()
        self.yesterday = self.today - timedelta(days=1)
        for day, body in ((self.today, "今天在书店看画册。"), (self.yesterday, "昨天在山路上看云。")):
            (self.folder / f"{day}.json").write_text(
                json.dumps({"date": str(day), "text": body}, ensure_ascii=False), encoding="utf-8"
            )

    def event(self):
        event = Mock()
        event.get_platform_name.return_value = "aiocqhttp"
        event.get_sender_id.return_value = self.owner
        event.get_self_id.return_value = "example-bot"
        event.get_group_id.return_value = ""
        event.is_private_chat.return_value = True
        event.get_extra.return_value = None
        event.unified_msg_origin = "dafeiyu-qq:FriendMessage:" + self.owner
        event.message_obj.raw_message = {
            "post_type": "message", "message_type": "private",
            "user_id": self.owner, "self_id": event.get_self_id(),
        }
        event.plain_result.side_effect = lambda text: text
        return event

    async def read(self, event, day=""):
        return [text async for text in self.diary.show(event, day)]

    async def test_latest_yesterday_and_explicit_date(self):
        self.assertEqual(await self.read(self.event()), [f"{self.today}\n\n今天在书店看画册。"])
        for day in ("昨天", str(self.yesterday)):
            self.assertEqual(await self.read(self.event(), day), [f"{self.yesterday}\n\n昨天在山路上看云。"])

    async def test_invalid_date_and_missing_entry(self):
        for day in ("2026-02-31", "2001-01-01"):
            self.assertEqual(await self.read(self.event(), day), ["没有该日期的可读日记。"])
        self.assertIn("用法", (await self.read(self.event(), "../archive"))[0])

    async def test_private_boundaries(self):
        for mismatch in ("group", "peer", "origin", "platform", "raw_sender", "raw_group", "wake", "cron"):
            with self.subTest(mismatch=mismatch):
                event = self.event()
                if mismatch == "group":
                    event.is_private_chat.return_value = False
                    event.get_group_id.return_value = "example-group"
                elif mismatch == "peer":
                    event.get_sender_id.return_value = "someone-else"
                elif mismatch == "origin":
                    event.unified_msg_origin = "other:FriendMessage:" + self.owner
                elif mismatch == "platform":
                    event.get_platform_name.return_value = "other"
                elif mismatch == "raw_sender":
                    event.message_obj.raw_message["user_id"] = "another"
                elif mismatch == "raw_group":
                    event.message_obj.raw_message["message_type"] = "group"
                else:
                    flag = "fishworld_wake_id" if mismatch == "wake" else "cron_payload"
                    event.get_extra.side_effect = lambda key: key == flag
                self.assertEqual(await self.read(event), ["日记只在主人的 QQ 私聊里查看。"])

    async def test_missing_identity_and_forgotten_diaries(self):
        with patch.object(private_diary, "privacy_time", return_value=float("inf")):
            self.assertEqual(await self.read(self.event()), ["没有可读的日记。"])
        self.diary.context.get_registered_star.return_value = None
        self.assertEqual(await self.read(self.event()), ["日记只在主人的 QQ 私聊里查看。"])


if __name__ == "__main__":
    unittest.main()
