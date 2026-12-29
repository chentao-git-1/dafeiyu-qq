"""A casual shot can differ in detail, but a verified trip or explicit focus still matters."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image
import test_fishworld_followthrough as native
from data.plugins.astrbot_plugin_dafeiyu_draw import scene_check as checks


SCENE = dict(photo_place="临海小店", look="灰色外套", accessories=("蓝色手套", "围巾"))


class FrameTolerance(unittest.IsolatedAsyncioTestCase):
    def test_hints_are_kept_for_rendering_but_not_required(self):
        common = checks.review_scene(SCENE, "随手拍一张看看你", {})
        guide = checks.shot_guidance(common)
        for word in ("灰色外套", "蓝色手套", "围巾"):
            self.assertIn(word, guide)
        self.assertEqual(checks.review_conditions(common), {"地点或行程":"临海小店"})
        self.assertNotIn("outfit_focus", SCENE)
        for answer in ("mismatch:clothing", "mismatch:framing", "mismatch:accessory",
                       "mismatch: clothing / accessory", "MISMATCH：构图", "**minor**"):
            self.assertEqual(checks.checked_verdict(answer, common), "minor")
        self.assertFalse(checks.withhold_frame("minor", common))

    def test_only_a_requested_detail_is_essential(self):
        outfit = checks.review_scene(SCENE, "看看你今天的穿搭", {})
        later = checks.review_scene(SCENE, "", {"resume":True, "pending":{"change":True}})
        gloves = checks.review_scene(dict(SCENE, accessory_focus="手套"), "想看手套", {})
        full = checks.review_scene(SCENE, "拍张全身照", {})
        self.assertEqual(checks.review_conditions(full)["指定取景"], ("全身",))
        self.assertEqual(checks.review_conditions(gloves)["本人正戴着"], ["蓝色手套"])
        self.assertFalse(checks.review_scene(SCENE, "不用全身，随手拍吧", {})["framing_focus"])
        for focus, reason in ((outfit, "clothing"), (later, "clothing"), (gloves, "accessory"), (full, "framing")):
            verdict = checks.checked_verdict("mismatch:" + reason, focus)
            self.assertTrue(checks.withhold_frame(verdict, focus))
        self.assertTrue(checks.withhold_frame("unknown", gloves))

    def test_unexpected_answers_and_major_conflicts(self):
        normal = checks.review_scene(SCENE, "自拍", {})
        for answer in ("mismatch:location", "mismatch:travel", "mismatch:subject",
                       "mismatch:framing, travel", "mismatch：地点", "mismatch"):
            self.assertTrue(checks.withhold_frame(checks.checked_verdict(answer, normal), normal))
        for answer in ("mismatch:other", "Not a match", "", "mismatch，无法辨认"):
            verdict = checks.checked_verdict(answer, normal)
            self.assertEqual(verdict, "unknown")
            self.assertFalse(checks.withhold_frame(verdict, normal))
            self.assertTrue(checks.withhold_frame(verdict, dict(normal, travel=True)))

    def test_view_from_a_window_is_not_a_wrong_trip(self):
        scene = checks.review_scene(dict(SCENE, travel=True, in_vehicle=True, scene_only=True), "看看你那边", {})
        self.assertEqual(checks.review_conditions(scene)["取景位置"], "车内")
        self.assertFalse(checks.withhold_frame(checks.checked_verdict("minor", scene), scene))
        self.assertTrue(checks.withhold_frame(checks.checked_verdict("mismatch:travel", scene), scene))
        self.assertTrue(checks.withhold_frame("timeout", scene))

    async def test_real_draw_path_sends_minor_difference_once_without_redrawing(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            app, _, world = native.app(root)
            app.root = root
            event, _ = await native.prepare(app, world, "看看你")
            drawer = native.draw_fixture(app, root)
            image = BytesIO()
            Image.new("RGB", (32, 32)).save(image, format="PNG")
            generate = AsyncMock(return_value=(image.getvalue(), ".png", (32,32)))
            provider = native.NS(text_chat=AsyncMock(return_value=native.NS(completion_text="mismatch:clothing")))
            cfg = {"provider_settings":{"default_image_caption_provider_id":"vision"}}
            with patch.object(native.drawing, "generate", generate), \
                 patch.object(drawer.context, "get_config", lambda *_: cfg, create=True), \
                 patch.object(drawer.context, "get_provider_by_id", lambda *_: provider, create=True):
                await native.drawing.DafeiyuDraw.draw_tool(drawer, event, "家里，抬头看向镜头")
            self.assertEqual(len(event.sent), 1)
            self.assertEqual(event.get_extra("dafeiyu_image_result")["delivery"], "sent")
            self.assertFalse(app.active_portraits)
            generate.assert_awaited_once()
            provider.text_chat.assert_awaited_once()
            self.assertIn(native.LOOKS[world.worn], generate.await_args.args[1])
            prompt = provider.text_chat.await_args.kwargs["prompt"]
            self.assertNotIn("毛衣", prompt)
            self.assertIn("家", prompt)


if __name__ == "__main__":
    unittest.main(argv=["frame_tolerance"])
