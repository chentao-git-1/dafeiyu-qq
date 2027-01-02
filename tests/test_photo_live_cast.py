"""Offline live group photos. Keep rendering, anonymous evidence and user requirements distinct."""
import json
import unittest

import test_photo_cast_integration as fixture
from data.plugins.astrbot_plugin_dafeiyu_draw import scene_check as checks


OWN = "蓝白格子睡衣和睡裤、灰色毛绒拖鞋"
LIVE = "燕麦色圆领毛衣；墨绿色百褶长裙；棕色鞋，戴着一顶黑色毛线帽，围着一条深灰色针织围巾，戴着一双黑色棉手套"
BENCH = ("听澜和小湾坐在长椅上，听澜穿蓝白格子睡衣和睡裤、灰色毛绒拖鞋，蓝紫色长发披在肩膀，"
         "小湾蓝色长发发尾微卷、发夹、鱼鳍、蓝眼睛，穿卡其色灯芯绒翻领短棉服、燕麦色圆领毛衣，"
         "围着燕麦色粗针织围巾，两人看着夕阳")


class OutfitFocus(unittest.TestCase):
    def test_props_and_optional_clothes_do_not_overwrite_explicit_framing(self):
        for request, framing in (
            ("在那套沙发上来张合影", "多人同框"),
            ("在那一套茶具旁拍全身照", "全身"),
            ("你和小湾一起织毛衣，拍张合照", "多人同框"),
            ("把毛衣放在椅背上，拍张近景", "近景"),
            ("穿着随意，拍张全身照", "全身"),
            ("要半身照，穿着随便", "半身"),
            ("随便穿什么，拍张半身照", "半身"),
            ("随意穿啥，来张合影", "多人同框"),
        ):
            with self.subTest(request=request):
                scene = checks.review_scene(dict(look=OWN), request, {})
                self.assertFalse(scene["outfit_focus"])
                self.assertEqual(scene["framing_focus"], (framing,))
                self.assertNotIn("明确要求看穿搭", checks.review_conditions(scene))
                self.assertTrue(checks.withhold_frame("unknown", scene))

    def test_explicit_wear_and_change_requests_stay_mandatory(self):
        for request in ("想看那一套", "看看你穿的毛衣", "拍张你织的毛衣上身照",
                        "一边织毛衣一边展示今天穿搭", "穿着随意，但要看你穿的鞋子",
                        "坐在那套沙发上展示你的毛衣", "看看针织毛衣",
                        "穿着随意但一定要展示外套", "随意穿什么，我想看今天的穿搭"):
            with self.subTest(request=request):
                scene = checks.review_scene(dict(look=OWN), request, {})
                self.assertTrue(checks.review_conditions(scene)["明确要求看穿搭"])
                self.assertTrue(checks.withhold_frame("unknown", scene))
        for flow in ({"intent":"change"}, {"resume":True, "pending":{"change":True}}):
            self.assertTrue(checks.review_scene(dict(look=OWN), "穿着随意", flow)["outfit_focus"])


class LiveCast(unittest.IsolatedAsyncioTestCase):
    async def test_live_records_survive_end_to_end_without_turning_into_a_dress_request(self):
        photo = fixture.PhotoCastIntegration()
        self.addCleanup(photo.doCleanups)
        await photo.asyncSetUp()
        photo.app.photo_before_draw.return_value[0].update(look=OWN, photo_place="长椅旁")
        photo.live["#101"] = "小湾#101\n> 外貌：蓝色长发，鱼鳍，蓝色眼睛\n> 穿着：" + LIVE
        for request in ("拍一张", "给你和小湾拍张合影，穿着随意"):
            with self.subTest(request=request):
                text, review, _ = await photo.shoot(request, BENCH, verdict="mismatch:clothing")
                photo.assert_sent(note=True)
                header = json.loads(text.splitlines()[0].split("：", 1)[1])
                tail = text.partition("以下数据只用于出镜鱼友")[2]
                actor, = json.loads(tail[tail.index("{"):])["出镜鱼友"]
                self.assertEqual(header["听澜入镜时的穿着"], OWN)
                self.assertEqual(actor["本次查到的衣饰"], {"穿着":LIVE})
                self.assertNotIn("本次明确要看穿搭", text)
                peer, = review["出镜鱼友"]
                self.assertEqual(peer["本次衣饰"], {"穿着":LIVE})
                self.assertIn("蓝色长发", str(peer["辨认特征"]))
                self.assertNotIn("明确要求看穿搭", review)
                self.assertEqual(review["听澜衣着参考（只用于区分合影人物）"], OWN)
                self.assertNotRegex(str(review), "小湾|101|短棉服|燕麦色粗针织围巾")


if __name__ == "__main__":
    unittest.main(argv=[__file__])
