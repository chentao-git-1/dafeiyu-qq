"""One offline visual check per frame, with synthetic cast and an in-memory renderer."""
import json
import unittest

import test_draw_scene_contract as fixture
from dafeiyu.life import peer_looks
from data.plugins.astrbot_plugin_dafeiyu_draw import scene_check as checks


def peers():
    row = {"角色":"小湾#451", "鱼世界名片":{"外貌":"银色长发，圆脸，平时穿粉裙", "标志":"经常穿橙色外套"},
           "本次查到的衣饰":{"穿着":"蓝衬衫", "配饰":"绿发卡"}}
    return checks.peer_conditions(peer_looks.guidance([row], "当下场景"))


class ReviewAttribution(unittest.TestCase):
    def test_live_clothes_do_not_compete_with_a_biography(self):
        item, = peers()
        self.assertEqual(item["本次衣饰"], {"穿着":"蓝衬衫", "配饰":"绿发卡"})
        self.assertIn("银色长发", str(item["辨认特征"]))
        self.assertIn("圆脸", str(item["辨认特征"]))
        self.assertNotRegex(str(item), "小湾|451|粉裙|橙色外套")

    def test_peer_does_not_make_optional_photographer_outfit_a_requirement(self):
        review = checks.review_scene(fixture.SCENE, "随手拍一张", {})
        review["peer_cast"] = peers()
        self.assertNotIn("听澜入镜时的穿着", checks.review_conditions(review))
        self.assertIn("灰色大衣", checks.shot_guidance(review))
        self.assertNotIn("灰色大衣", str(checks.review_conditions(dict(review, photographer_only=True))))
        focused = checks.review_scene(fixture.SCENE, "看看你穿的衣服", {})
        focused["peer_cast"] = peers()
        self.assertEqual(checks.review_conditions(focused)["听澜入镜时的穿着"], "灰色大衣")
        self.assertTrue(checks.withhold_frame(checks.checked_verdict("mismatch:clothing", focused), focused))

    def test_only_fixed_reason_codes_leave_the_checker(self):
        review = checks.review_scene(fixture.SCENE, "你俩拍个合影", {})
        review["peer_cast"] = peers()
        for text, reason in (("mismatch:clothing","clothing"), ("mismatch：主体","subject"),
                             ("mismatch:travel","travel"), ("mismatch:lighting, subject","subject"),
                             ("mismatch:location","location"), ("mismatch","unspecified")):
            self.assertTrue(checks.withhold_frame(checks.checked_verdict(text, review), review))
            self.assertEqual(review.get("_frame_reason"), reason)
        self.assertEqual(checks.checked_verdict("minor:clothing", review), "minor")
        self.assertEqual(review.get("_frame_reason"), "clothing")
        self.assertEqual(checks.checked_verdict("unknown:privatefixture", review), "unknown")
        self.assertEqual(review.get("_frame_reason"), "unparsed")
        self.assertNotIn("privatefixture", str(review))
        self.assertNotIn("_frame_reason", str(checks.review_conditions(review)))
        self.assertNotIn("_frame_reason", checks.shot_guidance(review))
        self.assertNotIn("_frame_reason", fixture.SCENE)


class ReviewFlow(unittest.IsolatedAsyncioTestCase):
    setUp = fixture.DrawScene.setUp
    shoot = fixture.DrawScene.shoot

    async def test_known_peer_visible_major_conflict_still_blocks_without_replay(self):
        brief = peer_looks.guidance(fixture.CAST, "当下场景")
        receipt = (("scope", 0, 0), (), (("321", True, "regular", ""), ("123", True, "regular", "")))
        self.app.prepare_peer_picture = fixture.AsyncMock(return_value=(brief, receipt))
        self.app.peer_picture_delivered = fixture.AsyncMock()
        self.vision.side_effect = [fixture.native.NS(completion_text=label)
                                   for label in ("minor:clothing","mismatch:clothing","mismatch:subject")]
        for i, count in enumerate((1,0,0),1):
            event, _ = await self.shoot("拍一张合影")
            self.assertEqual(len(event.sent), count)
            self.assertEqual((self.render.await_count, self.vision.await_count), (i,i))
        self.app.peer_picture_delivered.assert_awaited_once()
        self.drawer.works.record.assert_called_once()
        packet = json.loads(self.vision.await_args.kwargs["prompt"].split("：",1)[1])
        self.assertNotIn("听澜入镜时的穿着", packet)
        self.assertIn("灰色大衣", str(packet))
        self.assertIn("蓝衬衫", str(packet["出镜鱼友"]))
        self.assertNotRegex(str(packet), "同名|#321|#123|_frame_reason")


if __name__ == "__main__":
    unittest.main(argv=[__file__])
