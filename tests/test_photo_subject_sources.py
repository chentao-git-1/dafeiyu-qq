"""Only subjects in the shot can supply clothes. Use synthetic actors and no transport."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import test_peer_outfit_attribution as fixture
from test_fishworld_followthrough import Event, drawing


class SubjectSources(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture.Pair.setUp(self)
        self.scene = dict(look="蓝团印花卫衣", photo_place="小湾码头", in_vehicle=False, travel=False)
        self.app.photo_before_draw = AsyncMock(return_value=(self.scene, ""))
        self.app.photo_after_draw = AsyncMock()

    async def take(self, request, draft, **options):
        event = Event(request)
        event.set_extra("dafeiyu_context_epoch", 7)
        event.set_extra("dafeiyu_world_activity", {"intent":"current"})
        result = await drawing.DafeiyuDraw.draw_tool(self.drawer, event, draft, "story_photo", shows_face=True,
                                                    **options)
        return event, result

    def inputs(self):
        self.render.assert_awaited_once()
        self.vision.assert_awaited_once()
        return (self.render.await_args.args[1],
                json.loads(self.vision.await_args.kwargs["prompt"].split("：", 1)[1]))

    async def test_automatic_location_and_outfit_are_not_a_cast_list(self):
        event, _ = await self.take("拍张你的近照", "听澜倚在栏杆边看船")
        prompt, review = self.inputs()
        self.assertIn("小湾码头", prompt)
        self.assertIn("蓝团印花卫衣", prompt)
        self.assertEqual(self.reads, [])
        self.assertNotIn("出镜鱼友", review)
        self.assertEqual(len(event.sent), 1)
        self.assertFalse(fixture.Pair.rows(self, "SELECT peer FROM peer_visual_cast"))

    async def test_verified_scenery_skips_named_shops(self):
        self.scene["scene_only"] = True
        await self.take("只拍风景", "小湾花店门口的招牌和风铃")
        prompt, review = self.inputs()
        self.assertIn("小湾花店", prompt)
        self.assertEqual(self.reads, [])
        self.assertNotIn("出镜鱼友", prompt)
        self.assertNotIn("出镜鱼友", review)

    async def test_verified_self_outfit_does_not_erase_the_jacket_she_is_carrying(self):
        self.scene.update(look="红色毛衣", photo_place="图书馆")
        event, _ = await self.take("拍张你现在的穿搭", "听澜穿浅蓝色外套看书，手里拿着黑色夹克")
        prompt, review = self.inputs()
        saved, = self.drawer.works.recent("11", event.unified_msg_origin)
        for text in (prompt, saved["description"]):
            self.assertIn("红色毛衣", text)
            self.assertIn("看书", text)
            self.assertIn("手里拿着黑色夹克", text)
            self.assertNotIn("浅蓝色外套", text)
        self.assertEqual(review["听澜入镜时的穿着"], "红色毛衣")

    async def test_requested_change_does_not_copy_the_request_into_a_photo_or_scene(self):
        event, _ = await self.take("给小湾换成紫色连衣裙，合成旁注勿入画", "听澜掌镜，小湾换成紫色连衣裙翻书")
        prompt, review = self.inputs()
        saved, = self.drawer.works.recent("11", event.unified_msg_origin)
        self.assertIn("紫色连衣裙翻书", prompt)
        self.assertNotIn("出镜鱼友", review)
        self.assertNotIn("costume_request", self.scene)
        for text in (prompt, str(review), saved["description"], str(event.get_extra("dafeiyu_shutter_scene"))):
            self.assertNotIn("合成旁注", text)

    async def test_outfit_requested_for_peer_needs_the_peers_evidence(self):
        self.scene["look"] = ""
        event, _ = await self.take("只拍小湾现在的穿搭", "听澜掌镜，小湾#101站在窗边")
        prompt, review = self.inputs()
        self.assertEqual(self.reads, ["#101"])
        self.assertIn("白衬衫", prompt)
        self.assertEqual(review["出镜鱼友"][0]["本次衣饰"], {"穿着":"白衬衫"})
        self.assertEqual(len(event.sent), 1)

    async def test_rejected_single_shot_does_not_force_the_owner_off_camera(self):
        await self.take("不要只拍小湾，拍你和她的合影", "小湾#101的单人照，小湾在桌旁看书")
        prompt, review = self.inputs()
        self.assertNotIn("听澜不入镜", prompt)
        self.assertNotIn("小湾#101的单人照", prompt)
        self.assertIn("听澜辨认参考", review)
        self.assertIn("多人同框", review["指定取景"])
        self.assertEqual(self.reads, ["#101"])

    async def test_peer_layers_are_reconciled_together_after_camera_owner_is_excluded(self):
        self.live["#101"] = "小湾#101\n> 外貌：茶色短发\n> 穿着：格子睡衣"
        await self.take("只拍小湾", "小湾一个人在沙发上睡着，头发散开，她穿着棉服，里面是橙色毛衣，牛仔裤，围巾在旁边")
        prompt, review = self.inputs()
        self.assertIn("格子睡衣", prompt)
        self.assertIn("围巾在旁边", prompt)
        self.assertNotRegex(prompt, "棉服|橙色毛衣|牛仔裤")
        self.assertEqual(review["出镜鱼友"][0]["本次衣饰"]["穿着"], "格子睡衣")

    async def test_explicit_reference_with_current_outfit_keeps_image_not_stale_draft(self):
        with patch.object(drawing, "image_bytes", AsyncMock(return_value=b"reference")):
            await self.take("只拍小湾，按实际穿搭拍", "听澜掌镜，小湾穿着黄色毛衣翻书", reference="drawing:fixture")
        prompt, review = self.inputs()
        self.assertEqual(self.render.await_args.kwargs["reference"], b"reference")
        self.assertNotIn("黄色毛衣", prompt)
        self.assertIn("翻书", prompt)
        self.assertIn("白衬衫", prompt)
        self.assertEqual(review["出镜鱼友"][0]["本次衣饰"]["穿着"], "白衬衫")

    async def test_photographers_verified_clothes_cannot_substitute_for_peer(self):
        self.live["#101"] = "小湾#101\n> 外貌：茶色短发"
        event, result = await self.take("只拍小湾现在的穿搭", "听澜掌镜，小湾#101站在窗边")
        self.assertEqual(self.reads, ["#101"])
        self.assertIn("未核实", result)
        self.render.assert_not_awaited()
        self.assertFalse(event.sent)

    async def test_delivered_description_does_not_reintroduce_old_outfit(self):
        event, _ = await self.take("单拍小湾现在的穿搭", "听澜掌镜，小湾#101穿着橙色棉服翻书，桌上有一副手套")
        prompt, review = self.inputs()
        self.assertEqual(len(event.sent), 1)
        self.assertEqual(self.reads, ["#101"])
        self.assertIn("白衬衫", prompt)
        self.assertNotIn("蓝团印花卫衣", prompt)
        self.assertNotIn("听澜辨认参考", review)
        saved, = self.drawer.works.recent("11", event.unified_msg_origin)
        for text in (prompt, saved["description"]):
            self.assertNotIn("橙色棉服", text)
            self.assertIn("翻书", text)
            self.assertIn("手套", text)


if __name__ == "__main__":
    unittest.main(argv=[__file__])
