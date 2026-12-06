"""Offline regressions for the scheduled private diary writer."""
from contextlib import closing
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/diary/diary.py"
spec = importlib.util.spec_from_file_location("diary_writer", SCRIPT)
writer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(writer)


def _seed_exchanges(db_path: Path, rows):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as con, con:
        con.execute(
            "CREATE TABLE exchanges("
            "id INTEGER PRIMARY KEY, qq TEXT NOT NULL, origin TEXT NOT NULL, "
            "message_id TEXT NOT NULL, human TEXT NOT NULL, reply TEXT NOT NULL, at REAL NOT NULL)"
        )
        con.executemany(
            "INSERT INTO exchanges(qq, origin, message_id, human, reply, at) VALUES(?,?,?,?,?,?)",
            rows,
        )


def _seed_barrier(db_path: Path, platform: str, cutoff: float):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as con, con:
        con.execute("CREATE TABLE privacy_barriers(platform TEXT PRIMARY KEY, at REAL)")
        con.execute("INSERT INTO privacy_barriers VALUES(?,?)", (platform, cutoff))


def _seed_reflections(db_path: Path, rows):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as con, con:
        con.execute(
            "CREATE TABLE reflections(work_id TEXT PRIMARY KEY, insight TEXT, next_question TEXT, recorded REAL)"
        )
        con.executemany(
            "INSERT INTO reflections(work_id, insight, next_question, recorded) VALUES(?,?,?,?)",
            rows,
        )


class _FakeResponse:
    def __init__(self, body: bytes, headers=None):
        self._body = body
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class DiaryWriterTests(unittest.TestCase):
    def test_repeat_run_preserves_first_entry_and_skips_generation(self):
        day = datetime.now(writer.TZ).date().isoformat()
        with TemporaryDirectory() as directory, patch.object(writer, "DIARIES", Path(directory)):
            path = writer.write_diary(day, "first")
            writer.write_diary(day, "second")
            with patch.object(writer, "world_now", side_effect=AssertionError):
                self.assertEqual(writer.main(), 0)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["text"], "first")
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_collects_only_configured_owner_day_chat_honoring_privacy_and_sensitive(self):
        day = "2026-12-01"
        t_prev = datetime(2026, 11, 30, 23, 59, tzinfo=writer.TZ).timestamp()
        t_before = datetime(2026, 12, 1, 9, 0, tzinfo=writer.TZ).timestamp()
        t_cutoff = datetime(2026, 12, 1, 10, 0, tzinfo=writer.TZ).timestamp()
        t_after = datetime(2026, 12, 1, 11, 0, tzinfo=writer.TZ).timestamp()
        t_secret = datetime(2026, 12, 1, 12, 0, tzinfo=writer.TZ).timestamp()
        t_next = datetime(2026, 12, 2, 0, 1, tzinfo=writer.TZ).timestamp()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            interaction_db = root / "interaction.db"
            learning_db = root / "learning.db"
            _seed_exchanges(interaction_db, [
                ("101", "dafeiyu-qq:FriendMessage:101", "m0", "yesterday", "old", t_prev),
                ("101", "dafeiyu-qq:FriendMessage:101", "m1", "forgotten morning", "hidden", t_before),
                ("102", "dafeiyu-qq:FriendMessage:102", "m2", "other peer", "nope", t_after),
                ("101", "dafeiyu-qq:GroupMessage:999", "m3", "group msg", "nope", t_after),
                ("101", "dafeiyu-qq:FriendMessage:101", "m4", "hello", "hi", t_after),
                ("101", "dafeiyu-qq:FriendMessage:101", "m5", "my 验证码 is 1234", "ok", t_secret),
                ("101", "dafeiyu-qq:FriendMessage:101", "m6", "tomorrow", "later", t_next),
            ])
            _seed_barrier(learning_db, "dafeiyu-qq", t_cutoff)
            with patch.dict(os.environ, {"DIARY_OWNER_QQ": "101"}), \
                    patch.object(writer, "INTERACTION_DB", interaction_db), \
                    patch.object(writer, "LEARNING_DB", learning_db):
                self.assertEqual(writer.today_chat(day), "爸爸：hello\n我：hi")

    def test_unconfigured_owner_raises_without_reading_db(self):
        with patch.dict(os.environ, {"DIARY_OWNER_QQ": ""}):
            with self.assertRaises(ValueError):
                writer.today_chat("2026-12-01")

    def test_reflections_are_scoped_to_requested_beijing_day(self):
        day = "2026-12-01"
        t_prev = datetime(2026, 11, 30, 23, 59, tzinfo=writer.TZ).timestamp()
        t_today = datetime(2026, 12, 1, 15, 30, tzinfo=writer.TZ).timestamp()
        t_next = datetime(2026, 12, 2, 0, 0, tzinfo=writer.TZ).timestamp()
        with TemporaryDirectory() as directory:
            life_db = Path(directory) / "self_journal.db"
            _seed_reflections(life_db, [
                ("w1", "old reflection", "", t_prev),
                ("w2", "today reflection", "", t_today),
                ("w3", "next day reflection", "", t_next),
            ])
            with patch.object(writer, "LIFE_DB", life_db):
                self.assertEqual(writer.reflections(day), ["today reflection"])

    def test_mcp_forwards_session_id_and_parses_sse_response(self):
        seen_requests = []
        sse = (
            b"event: message\n"
            b'data: {"jsonrpc":"2.0","id":2,"result":{"content":[{"type":"text","text":"sunny pier"}]}}\n\n'
        )
        responses = iter([
            _FakeResponse(b'{"jsonrpc":"2.0","id":1,"result":{}}', {"Mcp-Session-Id": "sess-42"}),
            _FakeResponse(sse, {"Content-Type": "text/event-stream"}),
        ])

        def fake_urlopen(req, timeout=30):
            seen_requests.append(req)
            return next(responses)

        with patch.object(writer.urllib.request, "urlopen", side_effect=fake_urlopen):
            text = writer._mcp("secret-key", "world_now", {})
        self.assertEqual(text, "sunny pier")
        self.assertEqual(len(seen_requests), 2)
        self.assertEqual(seen_requests[1].get_header("Mcp-session-id"), "sess-42")


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
