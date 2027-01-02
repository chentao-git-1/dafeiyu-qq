"""Synthetic cast, camera and vision packets. No live images or external services."""
import json
import unittest

import test_peer_single_frame as fixture
from dafeiyu.life import peer_looks
from data.plugins.astrbot_plugin_dafeiyu_draw import photo_reference as camera, scene_check as checks


PREFIX = "陈听澜此刻的生活照。取景地点：听澜家的客厅。听澜的实际穿着是灰色大衣。动作与场景："
CAST = [
    {"角色":"小湾#101", "鱼世界名片":{"发型":"短发"}, "本次查到的衣饰":{"穿着":"蓝衬衫"}},
    {"角色":"小河#202", "鱼世界名片":{"发型":"长发"}, "本次查到的衣饰":{"穿着":"白毛衣"}},
]


class CameraRole(unittest.TestCase):
    def test_solo_with_and_without_automatic_camera_brief(self):
        for draft in ("给小湾#101拍张单人照", "只拍小湾", "小湾一个人坐在沙发上，单人中景",
                      "小湾一个人睡在沙发，单人中景，小湾穿着灰毛衣和牛仔裤",
                      "小湾蜷在沙发上，单人中景", "小湾在听澜家一个人坐在沙发上，单人中景",
                      "听澜家的客厅，小湾#101独自坐在沙发上，单人中景", "听澜掌镜，小湾在窗边"):
            for prefix in ("", PREFIX):
                with self.subTest(draft=draft, prefix=bool(prefix)):
                    self.assertTrue(camera.photographer_only(prefix + draft))
                    self.assertFalse(camera.face_in_frame(prefix + draft, True, True, "", private_photo=True))

    def test_request_alone_can_identify_the_only_sitter(self):
        self.assertTrue(camera.photographer_only(PREFIX + "小湾#101坐在桌旁", "只拍小湾"))
        self.assertFalse(camera.face_in_frame("小湾坐在桌旁", True, True, "只拍小湾", private_photo=True))
        self.assertTrue(camera.photographer_only("听澜掌镜，小湾和小河合影"))
        self.assertTrue(camera.photographer_only("蓝团#202在窗边", "只拍蓝团"))
        self.assertTrue(camera.photographer_only("小湾#101正在看书", "只拍小湾今天穿的毛衣"))

    def test_objects_are_not_sitters(self):
        for request in ("只拍毛衣", "只拍桌上的毛衣", "只拍一双鞋子", "只拍手套", "只拍手上的手套",
                        "只拍一件红色大衣", "只拍窗边的蓝花瓶", "只拍沙发上的围巾", "只拍桌上的杯子",
                        "只拍小毛衣", "只拍蓝衬衫", "只拍那条裙子", "只拍书本", "只拍一张",
                        "只拍小木桌", "只拍小花瓶"):
            with self.subTest(request=request):
                self.assertFalse(camera.photographer_only(request))
                self.assertFalse(camera.photographer_only(PREFIX + "桌上的物品特写", request))

    def test_only_the_action_is_cast_evidence(self):
        self.assertEqual(camera.shot_subject(PREFIX.partition("动作与场景：")[0]), "")
        self.assertEqual(camera.shot_subject(PREFIX + "小湾站在窗边"), "小湾站在窗边")
        self.assertEqual(camera.shot_subject("取景建议：小湾在左边\n只有听澜"), "只有听澜")
        self.assertEqual(checks.review_scene({}, "背对镜头拍全身照", {})["framing_focus"], ("背影","全身"))
        self.assertEqual(checks.review_scene({}, "对镜拍全身照", {})["framing_focus"], ("全身","对镜"))
        mirror = "听澜在镜头外，小湾独照，镜中映出听澜的侧脸"
        self.assertTrue(camera.face_in_frame(mirror, True, True, "", private_photo=True))
        self.assertFalse(camera.face_in_frame(mirror, False, True, "", private_photo=True))

    def test_negation_existing_photo_and_owner_in_frame_win(self):
        for draft, request in (
            ("不要给小湾#101拍张单人照", ""), ("墙上挂着小湾#101的独照", ""),
            ("小湾#101的单人照挂在墙上", ""), ("听澜拿着小湾的独照", ""),
            ("听澜掌镜，镜中映出听澜的侧脸", ""), ("小湾#101的独照，镜子里也有听澜", ""),
            ("听澜一个人坐在沙发上，单人中景", ""), ("听澜和小湾并肩站着", "拍你们的合影"),
            ("听澜的背影", "只拍背影"), ("听澜不露脸，侧身看书", "只拍上半身"),
            ("她坐在沙发上，单人中景", "拍张你的单人照"), ("拿着杯子", "只拍手上的手套"),
            ("小湾一个人坐着，听澜也在旁边", ""), ("小湾#101的独照", "只拍你自己"),
            ("听澜躺在沙发上，单人中景，杯子在茶几上", ""),
            ("小湾在窗边", "别只拍小湾"), ("小湾#101的独照", "不要只拍小湾，拍你和她的合照"),
            ("小湾的单人照，听澜也出镜", ""), ("听澜给自己拍张单人照", ""),
            ("小湾一个人坐着，听澜站在旁边", ""), ("小湾的独照", "拍你和小湾一起看书")):
            with self.subTest(draft=draft, request=request):
                self.assertFalse(camera.photographer_only(PREFIX + draft, request))


class CastPositions(unittest.TestCase):
    def packet(self, subject, rows=CAST):
        return checks.peer_conditions(peer_looks.guidance(rows, "当下场景"), subject)

    def test_reverse_order_uses_positions_only_for_named_people(self):
        left, right = self.packet(PREFIX + "小河#202站在画面右侧，小湾#101在左边，合成草稿不外传")
        self.assertEqual((left["画面位置"], right["画面位置"]), ("左侧", "右侧"))
        self.assertEqual((left["本次衣饰"], right["本次衣饰"]), ({"穿着":"蓝衬衫"}, {"穿着":"白毛衣"}))
        reversed_roles = self.packet("画面左侧是小河，右边的小湾坐在椅子上")
        self.assertEqual([row["画面位置"] for row in reversed_roles], ["右侧","左侧"])
        self.assertNotRegex(str((left, right, reversed_roles)), r"小湾|小河|101|202|#|合成草稿|灰色大衣")

    def test_ambiguous_or_relative_positions_are_never_guessed(self):
        baseline = checks.peer_conditions(peer_looks.guidance(CAST, "当下场景"))
        for draft in ("小河和小湾合照", "小湾左手挥手，小河望向右边", "小湾在小河左边",
                      "小湾不在左边，小河可能在右边", "墙上的照片里小湾在右边",
                      "小湾在左边，小湾在右边", "小河在左边，小湾在左边",
                      "小湾#202在左边，小河#101在右边", "小湾在右边还是左边"):
            with self.subTest(draft=draft):
                self.assertEqual(self.packet(draft), baseline)

    def test_same_name_requires_the_exact_tag_and_an_old_shot_is_ignored(self):
        rows = [CAST[0], dict(CAST[1], 角色="小湾#202")]
        self.assertTrue(all("画面位置" not in row for row in self.packet("小湾在左边", rows)))
        packet = self.packet("小湾#101在左边\n本轮完整画面描述：小湾#202在右边", rows)
        self.assertNotIn("画面位置", packet[0])
        self.assertEqual(packet[1]["画面位置"], "右侧")
        self.assertNotRegex(json.dumps(packet, ensure_ascii=False), r"小湾|101|202|#")

    def test_embedded_names_are_anonymous_and_cross_person_details_are_omitted(self):
        rows = [
            dict(CAST[0], 鱼世界名片={"外貌":"小湾留着茶色短发"}, 听澜本次画法="小湾把衣袖卷起"),
            dict(CAST[1], 本次查到的衣饰={"穿着":"白毛衣", "配饰":"小湾戴蓝围巾"}),
            {"角色":"深蓝#303", "本次查到的衣饰":{"穿着":"深蓝色外套"}},
        ]
        packet = self.packet("小湾在画面左侧挥手，小河在正中间", rows)
        self.assertNotRegex(str(packet), "小湾|小河|101|202|303|#|挥手")
        self.assertIn("茶色短发", packet[0]["辨认特征"]["外貌"])
        self.assertIn("衣袖卷起", packet[0]["本次画法"])
        self.assertEqual(packet[0]["画面位置"], "左侧")
        self.assertEqual(packet[1]["画面位置"], "中间")
        self.assertEqual(packet[1]["本次衣饰"], {"穿着":"白毛衣"})
        self.assertEqual(packet[2]["本次衣饰"], {"穿着":"深蓝色外套"})

    def test_one_character_names_are_not_garment_colours(self):
        for name in ("蓝", "红", "澜"):
            row = {"角色":name+"#451", "鱼世界名片":{"外貌":name+"留着银发"},
                   "本次查到的衣饰":{"穿着":"蓝衬衫配红毛衣"}}
            item, = self.packet(name+"#451在左侧", [row])
            self.assertEqual(item["本次衣饰"]["穿着"], "蓝衬衫配红毛衣")
            self.assertEqual(item["辨认特征"]["外貌"], "该鱼友留着银发")

    def test_a_colour_named_peer_cannot_erase_someone_elses_outfit(self):
        rows = [dict(CAST[0], 角色="深蓝#101"),
                dict(CAST[1], 本次查到的衣饰={"穿着":"深蓝外套", "配饰":"深蓝戴着发卡"})]
        first, second = self.packet("深蓝#101与小河合影", rows)
        self.assertEqual(first["本次衣饰"]["穿着"], "蓝衬衫")
        self.assertEqual(second["本次衣饰"], {"穿着":"深蓝外套"})

    def test_unknown_outfit_is_not_an_item_to_verify(self):
        row = dict(CAST[0], 本次查到的衣饰={"穿着":"未核实", "配饰":"银发夹"})
        item, = self.packet("小湾在左边", [row])
        self.assertEqual(item["本次衣饰"], {"配饰":"银发夹"})

    def test_optional_cue_does_not_change_verdict_policy(self):
        scene = dict(peer_cast=self.packet("小湾在左侧，小河在右侧"), _allow_clothing_note=True,
                     lighting={"时段":"白天"}, framing_focus=("多人同框",))
        for label in ("subject", "location", "travel", "lighting", "framing", "clothing + subject"):
            result = checks.checked_verdict("mismatch:" + label, scene)
            self.assertTrue(checks.withhold_frame(result, scene))
            self.assertFalse(scene.get("_clothing_note"))
        result = checks.checked_verdict("mismatch:clothing", scene)
        self.assertFalse(checks.withhold_frame(result, scene))
        self.assertTrue(scene["_clothing_note"])


class CastPipeline(unittest.IsolatedAsyncioTestCase):
    setUp = fixture.SingleFrame.setUp
    capture = fixture.SingleFrame.capture

    async def test_only_the_sitter_is_sent_to_the_renderer_and_verifier(self):
        for draft in ("给小湾#101拍张单人照", "小湾一个人坐在沙发上，单人中景", "小湾#101坐在窗边"):
            text, review, ref = await self.capture("只拍小湾", draft)
            self.assertIsNone(ref)
            self.assertNotIn(fixture.OWN, text + str(review))
            self.assertNotIn("听澜辨认参考", review)
            self.assertEqual(review["出镜鱼友"][0]["本次衣饰"], {"穿着":fixture.LIVE})
            self.assertNotRegex(str(review), r"小湾|#101")
        self.assertEqual(self.render.await_count, self.vision.await_count)

    async def test_group_keeps_the_owners_reference_and_the_peers_position(self):
        text, review, ref = await self.capture("拍你们的合影", "听澜在左边，小湾#101在右边")
        self.assertEqual(ref, self.sheet)
        self.assertIn(fixture.OWN, text)
        self.assertEqual(review["出镜鱼友"][0]["画面位置"], "右侧")
        self.assertNotIn(fixture.OWN, str(review["出镜鱼友"]))
        self.assertNotRegex(str(review), r"小湾|#101")


if __name__ == "__main__":
    unittest.main(argv=[__file__])
