"""Offline regressions for the scheduled private diary writer."""
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/diary/diary.py"
spec = importlib.util.spec_from_file_location("diary_writer", SCRIPT)
writer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(writer)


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

    def test_collects_only_configured_owner_chat(self):
        messages = "MC:him/101: hello\nMC:him/102: private\nPrepare to send - MC:him/101: hi"
        result = subprocess.CompletedProcess([], 0, stdout=messages, stderr="")
        with patch.dict(os.environ, {"DIARY_OWNER_QQ": "101"}), patch.object(subprocess, "run", return_value=result):
            self.assertEqual(writer.today_chat("2026-12-01"), "爸爸：hello\n我：hi")

    def test_unconfigured_owner_does_not_read_logs(self):
        with patch.dict(os.environ, {"DIARY_OWNER_QQ": ""}), patch.object(subprocess, "run") as run:
            with self.assertRaises(ValueError):
                writer.today_chat("2026-12-01")
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
