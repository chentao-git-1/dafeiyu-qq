from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from astrbot_plugin_fishworld.heartbeat_notes import HeartbeatNotes


class HeartbeatNoteTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.binding = {"umo": "onebot:FriendMessage:owner123", "self_id": "fish123"}
        self.notes = HeartbeatNotes(self.root, self.binding, "watch-hash")

    def test_manual_checkboxes_and_unrelated_markdown_survive_completion(self):
        self.assertEqual(self.notes.pending(), [])
        body = ("# 我自己的备忘\r\n\r\n~~错误~~\r\n"
                "```md\r\n- [ ] P0 模板示例\r\n```\r\n"
                "<!-- 手记\r\n- [ ] P0 注释示例\r\n-->\r\n"
                "- [ ] [P2] 看花\r\n* [ ] P0 赶车\r\n- [x] P1 寄信\r\n"
                "- [ ] 未分级手记\r\n")
        self.notes.path.write_bytes(body.encode())
        rows = self.notes.pending()
        self.assertEqual([(r["priority"], r["text"]) for r in rows], [("P0", "赶车"), ("P2", "看花")])
        self.assertTrue(self.notes.complete(rows[0]["id"], "赶车"))
        self.assertEqual(self.notes.path.read_bytes(), body.replace("* [ ]", "* [x]").encode())
        self.assertFalse(self.notes.complete(rows[0]["id"], "赶车"))

    def test_snapshot_cannot_complete_task_after_owner_changes_the_text(self):
        task_id = self.notes.add("P1", "找青竹")
        self.assertEqual(self.notes.add("P1", "找青竹"), task_id)
        edited = self.notes.path.read_text().replace("找青竹", "先吃饭")
        self.notes.path.write_text(edited)
        self.assertFalse(self.notes.complete(task_id, "找青竹"))
        self.assertEqual(self.notes.path.read_text(), edited)
        self.assertEqual(self.notes.pending()[0], dict(id=task_id, priority="P1", text="先吃饭"))
        self.assertTrue(self.notes.complete(task_id, "先吃饭"))
        self.assertEqual(self.notes.add("P1", "先吃饭"), task_id)
        self.assertFalse(self.notes.pending())

    def test_duplicate_handwritten_rows_can_be_completed_separately(self):
        self.notes.pending()
        self.notes.path.write_text("- [ ] P1 聊聊\n- [ ] P1 聊聊\n")
        first, second = self.notes.pending()
        self.assertNotEqual(first["id"], second["id"])
        self.notes.complete(first["id"], first["text"])
        self.assertEqual(self.notes.pending(), [second])

    def test_a_new_occasion_can_repeat_a_completed_errand_without_replaying_the_old_one(self):
        key = self.notes.add("P1", "帮朋友买早餐", occasion="first")
        self.assertTrue(self.notes.complete(key, "帮朋友买早餐"))
        self.assertEqual(self.notes.add("P1", "帮朋友买早餐", occasion="first"), key)
        self.assertFalse(self.notes.pending())
        later = self.notes.add("P1", "帮朋友买早餐", occasion="next-day")
        self.assertNotEqual(later, key)
        self.assertEqual(self.notes.pending()[0]["id"], later)

    def test_scope_survives_restart_but_separates_accounts_and_bindings(self):
        task_id = self.notes.add("P0", "问候")
        reordered = dict(reversed(list(self.binding.items())))
        same = HeartbeatNotes(self.root, reordered, "watch-hash")
        self.assertEqual(same.pending()[0]["id"], task_id)
        for other in [HeartbeatNotes(self.root, self.binding, "other-key"),
                      HeartbeatNotes(self.root, dict(self.binding, self_id="other-fish"), "watch-hash")]:
            self.assertEqual(other.pending(), [])
            self.assertFalse(other.complete(task_id, "问候"))
        self.assertEqual(self.notes.path.name, "待办.md")
        self.assertRegex(self.notes.directory.name, r"^[0-9a-f]{64}$")

    def test_add_preserves_unclosed_markdown_example(self):
        self.notes.pending()
        self.notes.path.write_text("```\n- [ ] P0 文档里的示例")
        task_id = self.notes.add("P2", "散步")
        self.assertEqual(self.notes.pending(), [dict(id=task_id, priority="P2", text="散步")])
        self.assertTrue(self.notes.path.read_text().endswith("```\n- [ ] P0 文档里的示例"))

    def test_parallel_writers_and_journal_midnight(self):
        now = datetime(2026, 1, 1, 16, 0, tzinfo=timezone.utc).timestamp()
        def write(i):
            instance = HeartbeatNotes(self.root, self.binding, "watch-hash")
            instance.add("P0", "同一件事")
            instance.add("P1", f"任务{i}")
            instance.record(now, f"活动{i}\n记录")

        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(write, range(12)))
        self.assertEqual(len(self.notes.pending()), 13)
        log = self.notes.directory / "activity" / "2026-01-02.md"
        self.assertCountEqual(log.read_text().splitlines()[2:],
                              [f"- 00:00:00 活动{i} 记录" for i in range(12)])
        self.notes.record(now - 1, "昨天")
        self.assertTrue((log.parent / "2026-01-01.md").read_text().endswith("- 23:59:59 昨天\n"))

    def test_owner_edit_during_update_is_read_again(self):
        task_id = self.notes.add("P0", "原文")
        read_bytes = Path.read_bytes
        calls = 0

        def edit_during_write(path):
            nonlocal calls
            calls += 1
            if calls == 2:
                path.write_text(path.read_text().replace("原文", "我已经改了"))
            return read_bytes(path)

        with patch.object(Path, "read_bytes", edit_during_write):
            self.assertFalse(self.notes.complete(task_id, "原文"))
        self.assertEqual(self.notes.pending()[0]["text"], "我已经改了")

    def test_invalid_priority_and_multiline_task_are_rejected(self):
        for priority, text in [("P4", "无效"), ("P1", ""), ("P0", "一行\n另一行")]:
            with self.assertRaises(ValueError):
                self.notes.add(priority, text)
        self.assertFalse(self.notes.path.exists())

    def test_consecutive_idle_boilerplate_lines_are_deduplicated(self):
        t0 = datetime(2026, 12, 10, 4, 0, tzinfo=timezone.utc).timestamp()
        self.notes.record(t0, "已查看世界，沿用上轮打算。")
        self.notes.record(t0 + 300, "已查看世界，沿用上轮打算。")
        self.notes.record(t0 + 600, "已查看世界，沿用上轮打算。")
        self.notes.record(t0 + 900, "到了客厅看书")
        self.notes.record(t0 + 1200, "已查看世界，沿用上轮打算。")
        self.notes.record(t0 + 1500, "已查看世界，沿用上轮打算。")
        log = self.notes.directory / "activity" / "2026-12-10.md"
        bullets = [l for l in log.read_text(encoding="utf-8").splitlines() if l.startswith("- ")]
        self.assertEqual(len(bullets), 3)
        self.assertIn("沿用上轮打算", bullets[0])
        self.assertIn("到了客厅看书", bullets[1])
        self.assertIn("沿用上轮打算", bullets[2])


if __name__ == "__main__":
    unittest.main(argv=[__file__])
