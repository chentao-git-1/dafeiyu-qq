"""Compare renderer input with the verification packet, using synthetic cards only."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import test_peer_outfit_attribution as fixture
from test_fishworld_followthrough import drawing, Event
from dafeiyu.life import peer_looks
from data.plugins.astrbot_plugin_dafeiyu_draw import photo_reference as camera, scene_check


OWN = "姜黄色粗针毛衣"
LIVE = "靛蓝色夹克"
USUAL = "酒红色大衣"


class SingleFrame(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture.Pair.setUp(self)
        self.live["#101"] = "小湾#101\n> 外貌：茶色短发，平时穿酒红色大衣，琥珀色眼睛\n> 穿着：靛蓝色夹克"
        self.drawer.config["use_view_references"] = True
        self.sheet = self.root / "mock-face.jpg"
        self.enterContext(patch.object(camera, "select_view_reference", return_value=self.sheet))
        self.enterContext(patch.object(camera, "film_sheet", return_value=None))
        self.enterContext(patch.object(drawing, "image_bytes", AsyncMock(return_value=b"explicit-reference")))
        self.app.photo_before_draw = AsyncMock(return_value=(
            dict(look=OWN, photo_place="图书馆", in_vehicle=False, travel=False), ""))
        self.app.photo_after_draw = AsyncMock()

    async def capture(self, request, brief, *, face=True, reference=""):
        event = Event(request)
        event.set_extra("dafeiyu_context_epoch", 7)
        event.set_extra("dafeiyu_world_activity", {"intent":"current"})
        event.set_extra("dafeiyu_reply_delivery", {})
        event.send = AsyncMock(return_value=False)
        before = self.render.await_count, self.vision.await_count
        await drawing.DafeiyuDraw.draw_tool(self.drawer, event, brief, "story_photo",
                                            shows_face=face, reference=reference)
        self.assertEqual((self.render.await_count, self.vision.await_count), (before[0]+1, before[1]+1))
        self.assertFalse(self.worker.ideas)
        rendered = self.render.await_args.args[1]
        review = json.loads(self.vision.await_args.kwargs["prompt"].split("：", 1)[1])
        return rendered, review, self.render.await_args.kwargs["reference"]

    async def test_explicit_solo_peer_does_not_take_the_cameras_outfit_or_reference(self):
        for brief in ("小湾#101的单人照，小湾拿着一本书", "只拍小湾的独照，小湾#101站在窗边",
                      "听澜掌镜，小湾#101站在窗边"):
            with self.subTest(brief=brief):
                text, review, ref = await self.capture("只拍小湾现在的穿搭", brief)
                self.assertIsNone(ref)
                self.assertNotIn(OWN, text)
                self.assertNotIn("听澜入镜时的穿着", review)
                self.assertNotIn("听澜辨认参考", review)
                self.assertEqual(review["出镜鱼友"][0]["本次衣饰"], {"穿着":LIVE})
                self.assertIn(LIVE, text)
                self.assertIn("图书馆", text)

    async def test_verified_live_outfit_does_not_compete_with_clothes_in_bio(self):
        text, review, _ = await self.capture("拍小湾现在的样子", "听澜掌镜，小湾#101在窗边阅读")
        self.assertEqual(self.worker.stats["conflicts"], 0)
        self.style.assert_not_awaited()
        for packet in (text, str(review)):
            self.assertIn("茶色短发", packet)
            self.assertIn("琥珀色眼睛", packet)
            self.assertIn(LIVE, packet)
            self.assertNotIn(USUAL, packet)
        self.assertIn(USUAL, self.live["#101"])

    def test_current_clothes_only_in_projection_with_unchanged_card_and_decision(self):
        card = {"外貌":"银色长发，圆脸，平时穿粉裙", "标志":"经常穿橙色外套"}
        row = {"角色":"小湾#101", "鱼世界名片":dict(card), "本次查到的衣饰":{"穿着":"蓝衬衫"},
               "听澜本次画法":"蓝衬衫袖口卷起"}
        text = peer_looks.guidance([row], "当下场景")
        verified, = scene_check.peer_conditions(text)
        self.assertNotRegex(text, "粉裙|橙色外套")
        self.assertNotRegex(str(verified), "粉裙|橙色外套")
        self.assertIn("银色长发，圆脸", text)
        self.assertEqual(verified["本次衣饰"], {"穿着":"蓝衬衫"})
        self.assertEqual(verified["本次画法"], row["听澜本次画法"])
        self.assertEqual(row["鱼世界名片"], card)
        for mode in ("回忆或复刻", "指定造型", "自由创作"):
            self.assertIn("平时穿粉裙", peer_looks.guidance([row], mode))
        del row["本次查到的衣饰"]
        self.assertIn("经常穿橙色外套", peer_looks.guidance([row], "当下场景"))

    async def test_full_bio_reaches_the_artist_before_projection(self):
        self.live["#101"] = "小湾#101\n> 外貌：银色长发，圆脸，平时穿粉裙\n> 穿着：蓝衬衫"
        self.style.return_value.completion_text = json.dumps({"1":{"本次画法":"蓝衬衫袖口卷起","形象理解":""}})
        text, review, _ = await self.capture("拍一张小湾的近照", "听澜掌镜，小湾#101在窗边")
        self.style.assert_awaited_once()
        self.assertIn("平时穿粉裙", self.style.await_args.kwargs["prompt"])
        for packet in (text, str(review)):
            self.assertNotIn("粉裙", packet)
            self.assertIn("蓝衬衫袖口卷起", packet)

    async def test_group_keeps_tinglan_and_peer_separate(self):
        text, review, ref = await self.capture("拍你和小湾的合影", "陈听澜和小湾#101在窗边合影")
        self.assertEqual(ref, self.sheet)
        self.assertIn(OWN, str(review))
        self.assertNotIn(OWN, str(review["出镜鱼友"]))
        self.assertEqual(review["出镜鱼友"][0]["本次衣饰"], {"穿着":LIVE})
        self.assertIn(OWN, text)
        self.assertIn(LIVE, text)

    async def test_deliberate_peer_costume_and_explicit_reference_survive(self):
        text, review, ref = await self.capture("给小湾换成紫色连衣裙", "听澜掌镜，小湾#101换成紫色连衣裙，站在窗边",
                                                face=False, reference="drawing:example")
        self.assertIn("紫色连衣裙", text)
        self.assertIn("小湾", text)
        self.assertEqual(ref, b"explicit-reference")
        self.assertNotIn("出镜鱼友", review)
        self.assertNotIn(OWN, text)

    async def test_negation_and_mirror_do_not_exclude_the_verified_wearer(self):
        for draft in ("不要拍小湾#101的单人照，窗边一起看书", "墙上挂着小湾#101的独照，坐在窗边",
                      "小湾#101的单人照，镜中映出听澜的侧脸"):
            with self.subTest(draft=draft):
                text, _, ref = await self.capture("看看你和小湾", draft)
                self.assertIn(OWN, text)
                self.assertEqual(ref, self.sheet)

    def test_bio_detail_and_other_peers_are_not_suppressed_by_someone_elses_shirt(self):
        rows = [{"角色":"小湾#101", "鱼世界名片":{"外貌":"银色长发，圆脸，平时穿粉裙","标志":"圆框眼镜"},
                 "本次查到的衣饰":{"穿着":"蓝衬衫"}},
                {"角色":"小河#202", "鱼世界名片":{"外貌":"黑色短发，平时穿粉裙"}}]
        brief = peer_looks.guidance(rows, "当下场景")
        first, second = json.loads(brief[brief.index("{"):])["出镜鱼友"]
        self.assertEqual(first["鱼世界名片"], {"外貌":"银色长发，圆脸","标志":"圆框眼镜"})
        self.assertEqual(second, rows[1])


if __name__ == "__main__":
    unittest.main(argv=[__file__])
