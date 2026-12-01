"""Every valid generated image can be recorded after QQ delivery."""
from pathlib import Path
import tempfile
import unittest

from PIL import Image
from dafeiyu.media.drawing.drawing import MAX_IMAGE_BYTES, validate_image
from dafeiyu.media.drawing.works import WorkHistory


class GeneratedArtifactSize(unittest.TestCase):
    def test_large_accepted_png_remains_visible_only_in_its_own_chat(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "images"
            folder.mkdir()
            path = folder / "drawing-detail.png"
            with Image.new("RGB", (2048, 1536)) as picture:
                picture.save(path, compress_level=0)
            self.assertGreater(path.stat().st_size, 8 * 1024 * 1024)
            _, _, size = validate_image(path.read_bytes())
            self.assertEqual(size, (2048, 1536))
            history = WorkHistory(folder)
            work_id = history.record("owner", "chat", path, "听澜在食堂端汤", presentation="story_photo")
            self.assertEqual([r["id"] for r in history.recent("owner", "chat")], [work_id])
            self.assertEqual(history.recent("owner", "other-chat"), [])

    def test_above_generator_limit_cannot_be_indexed(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "images"
            folder.mkdir()
            path = folder / "drawing-too-large.png"
            with path.open("wb") as f:
                f.truncate(MAX_IMAGE_BYTES + 1)
            with self.assertRaises(ValueError):
                WorkHistory(folder).artifact(path)


if __name__ == "__main__":
    unittest.main(argv=[__file__])
