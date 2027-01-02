"""Synthetic one-peer frames. Never contact a model, QQ or a real city."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import test_draw_scene_contract as fixture
from test_draw_scene_contract import checks, native, peer_looks


class CasualPeerClothing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture.DrawScene.setUp(self)
        # Map the synthetic private account to the owner for this test only.
        self.enterContext(patch.object(fixture.background, "OWNER", "11"))
        self.enterContext(patch.object(fixture.background, "ORIGIN", native.Event.unified_msg_origin))
        self.peer = peer_looks.guidance([fixture.CAST[0]], "当下场景")
        self.receipt = (("scope", 0, 0), (), (("321", True, "regular", ""),))
        self.app.prepare_peer_picture = AsyncMock(return_value=(self.peer, self.receipt))
        self.app.peer_picture_delivered = AsyncMock()

    def review(self, words="随手拍一张", **extra):
        return dict(checks.review_scene(fixture.SCENE, words, {}),
                    peer_cast=checks.peer_conditions(self.peer), _allow_clothing_note=True, **extra)

    def test_clothing_alone_is_not_a_veto(self):
        for words in ("随手拍一张", "给我看看今天的穿搭", "拍一张全身照"):
            for label in ("mismatch:clothing", "mismatch：clothing"):
                with self.subTest(words=words, label=label):
                    scene = self.review(words)
                    self.assertEqual(checks.checked_verdict(label, scene), "minor")
                    self.assertIs(scene.get("_clothing_note"), True)

    def test_no_opt_in_or_unrecognised_label_does_not_grant_exception(self):
        scene = self.review()
        scene.pop("_allow_clothing_note")
        self.assertEqual(checks.checked_verdict("mismatch:clothing", scene), "mismatch")
        self.assertFalse(scene.get("_clothing_note"))
        for label in ("clothing", "unknown", "mismatch", "mismatch:unclear", "match"):
            with self.subTest(label=label):
                scene = self.review("看看穿搭")
                verdict = checks.checked_verdict(label, scene)
                self.assertFalse(scene.get("_clothing_note"))
                self.assertEqual(checks.withhold_frame(verdict, scene), label != "match")

    def test_serious_and_mixed_conflicts_still_block(self):
        for label in ("mismatch", "mismatch:subject", "mismatch:location", "mismatch:travel",
                      "mismatch:lighting", "mismatch:clothing, subject", "mismatch:location + clothing",
                      "mismatch:clothing + travel", "mismatch:clothing, lighting", "mismatch:clothing, request",
                      "mismatch:clothing + weather", "mismatch:clothing, 主体错误"):
            with self.subTest(label=label):
                scene = self.review(lighting={"时段":"夜晚"})
                self.assertTrue(checks.withhold_frame(checks.checked_verdict(label, scene), scene))
                self.assertFalse(scene.get("_clothing_note"))

    def test_requested_framing_is_still_checked(self):
        for label in ("mismatch:framing", "mismatch:clothing, framing", "unknown"):
            with self.subTest(label=label):
                scene = self.review("拍一张全身照")
                self.assertTrue(checks.withhold_frame(checks.checked_verdict(label, scene), scene))
                self.assertFalse(scene.get("_clothing_note"))

    async def test_subject_mixup_never_reaches_send_or_memory(self):
        self.vision.return_value = native.NS(completion_text="mismatch:clothing + subject")
        event, _ = await fixture.DrawScene.shoot(self, "随手拍一张")
        self.render.assert_awaited_once()
        self.vision.assert_awaited_once()
        self.app.photo_before_draw.assert_not_awaited()
        self.assertFalse(event.sent)
        self.drawer.works.record.assert_not_called()
        self.app.peer_picture_delivered.assert_not_awaited()

    async def test_casual_frame_gets_one_recheck_and_one_delivery_without_redraw(self):
        self.vision.return_value = native.NS(completion_text="mismatch:clothing")
        event, result = await fixture.DrawScene.shoot(self, "随手拍一张")
        packet = json.loads(self.vision.await_args.kwargs["prompt"].split("：", 1)[1])
        self.assertEqual(packet["出镜鱼友"][0]["本次衣饰"]["穿着"], "蓝衬衫")
        self.render.assert_awaited_once()
        self.vision.assert_awaited_once()
        self.app.photo_before_draw.assert_awaited_once_with(event, sending=True)
        self.assertEqual(len(event.sent), 1, result)
        self.app.peer_picture_delivered.assert_awaited_once_with(event, self.receipt, "drawing:1")

    async def test_clothing_cannot_override_revocation_at_recheck(self):
        self.vision.return_value = native.NS(completion_text="mismatch:clothing")
        event = native.Event("随手拍一张")
        event.set_extra("dafeiyu_verified_photo", True)
        event.set_extra("dafeiyu_shutter_scene", fixture.SCENE)
        self.app.photo_before_draw = AsyncMock(return_value=(None, "授权撤销，未发送"))
        await self.drawer._draw(event, "站前广场的生活照", "story_photo")
        self.render.assert_awaited_once()
        self.vision.assert_awaited_once()
        self.assertFalse(event.sent)
        self.drawer.works.record.assert_not_called()
        self.app.peer_picture_delivered.assert_not_awaited()
        self.app.photo_before_draw.assert_awaited_once_with(event, sending=True)


if __name__ == "__main__":
    unittest.main(argv=[__file__])
