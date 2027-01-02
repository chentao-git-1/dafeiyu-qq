"""Synthetic adjacent photographs, scoped gallery and single-call vision checks."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image
import test_fishworld_followthrough as native
from dafeiyu.life import peer_looks
from dafeiyu.media.drawing.intent import IntentContext, continue_prompt, latest_brief
from dafeiyu.media.drawing.works import WorkHistory
from data.plugins.astrbot_plugin_dafeiyu_draw import main as draw, photo_reference as camera, scene_check


SCOPE = ("room", 1, 0)
HINT = "上张构思的外形参考（可调整）"


def cast(rows, scope=SCOPE, mode="当下场景"):
    people = tuple((row["角色"].split("#")[1], True, "regular", "") for row in rows)
    return peer_looks.guidance(rows, mode), (scope, (), people)


def peer(tag, clothes, **features):
    return {"角色":tag, "鱼世界名片":features, "本次查到的衣饰":{"穿着":clothes}}


class AdjacentShots(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.app, _, self.world = native.app(self.root)
        self.drawer = draw.DafeiyuDraw.__new__(draw.DafeiyuDraw)
        self.drawer.__dict__.update(vars(native.draw_fixture(self.app, self.root)))
        del self.drawer._draw, self.drawer._intent
        self.drawer.image_dir = self.root / "images"
        self.drawer.image_dir.mkdir()
        self.drawer.works = WorkHistory(self.drawer.image_dir)
        self.drawer.intent_context = IntentContext()
        self.drawer.config["use_view_references"] = True
        self.sheet = self.root / "references" / camera.FACE_SHEET
        self.views = self.sheet.parent / "views"
        self.views.mkdir(parents=True)
        image = Image.new("RGB", (24, 24), "blue")
        for file in (self.sheet, *(self.views / (name + ".jpg") for name in ("wink", "profile", "front", "smile"))):
            image.save(file)
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        self.raw = buf.getvalue()
        self.render = self.enterContext(patch.object(draw, "generate", AsyncMock(return_value=(self.raw, ".png", (24,24)))))
        self.vision = AsyncMock(return_value=NS(completion_text="match"))
        self.app.context.get_config = lambda *_: {"provider_settings":{"default_image_caption_provider_id":"fixture"}}
        self.app.context.get_provider_by_id = lambda *_: NS(text_chat=self.vision)

    async def shoot(self, request, brief, *, presentation="story_photo", event=None, **kwargs):
        event = event or native.Event(request)
        result = await self.drawer.draw_tool(event, brief, presentation, **kwargs)
        self.assertEqual(json.loads(result)["delivery"], "sent")
        self.assertEqual(len(event.sent), 1)
        return self.render.await_args.args[1]

    def gallery(self):
        return self.drawer.works.recent("11", native.Event.unified_msg_origin)

    async def test_third_shot_has_no_old_costume_cast_or_nested_instructions(self):
        self.app.prepare_peer_picture = AsyncMock(return_value=("", ()))
        await self.shoot("拍一张自拍", "听澜和小桥#21在旧车站合影，红外套", shows_face=True)
        second = await self.shoot("换个角度", "听澜独自在新书店，穿蓝衬衫", shows_face=True)
        third = await self.shoot("再来一张", "听澜在河边看水鸟", shows_face=True)
        self.assertNotRegex(second, "旧车站|红外套|#21")
        self.assertNotRegex(third, "旧车站|红外套|#21|新书店|蓝衬衫|取景建议：")
        self.assertEqual(third.count("本轮完整画面描述："), 1)
        self.assertEqual(self.app.prepare_peer_picture.await_args.args[1], "听澜在河边看水鸟")
        self.assertEqual(latest_brief(self.gallery()[0]["description"]), "听澜在河边看水鸟")
        self.assertEqual(self.render.await_count, 3)
        self.vision.assert_not_awaited()

    async def test_generic_angle_can_vary_but_directed_expression_and_camera_take_precedence(self):
        action = "听澜坐在书桌边翻书，手里拿着书签"
        first = await self.shoot("拍一张照片", action, shows_face=True)
        second = await self.shoot("换个角度", action, shows_face=True, requested_pose="换个角度")
        choices = [next(v for v in camera.VIEWS if v in text) for text in (first, second)]
        self.assertNotEqual(*choices)
        self.assertTrue(all(v in camera.VIEWS[1:4] for v in choices))
        side = await self.shoot("别眨眼，改成侧脸", "听澜在书桌边眨眼", shows_face=True)
        self.assertEqual(self.render.await_args.kwargs["reference"], self.views / "profile.jpg")
        self.assertNotIn("自然可行时的机位建议", side)
        await self.shoot("别笑，换成正脸", "听澜微笑", shows_face=True)
        self.assertEqual(self.render.await_args.kwargs["reference"], self.views / "front.jpg")
        await self.shoot("眨个眼看看", "听澜侧脸看向门外", shows_face=True)
        self.assertEqual(self.render.await_args.kwargs["reference"], self.views / "wink.jpg")
        await self.shoot("再来一张全身合影", "听澜和同伴一起眨眼", shows_face=True)
        self.assertEqual(self.render.await_args.kwargs["reference"], self.sheet)

    async def test_photographer_does_not_lend_her_face_to_the_sitter(self):
        for brief in ("听澜给小桥拍单人照，小桥侧脸微笑", "听澜掌镜，小桥在门口眨眼", "只拍小桥#21的单人照"):
            text = await self.shoot("拍一张", brief, shows_face=True)
            self.assertIsNone(self.render.await_args.kwargs["reference"])
            self.assertNotIn("借参考图辨认陈听澜", text)
        await self.shoot("拍一张", "听澜掌镜，镜中映出听澜的侧脸", shows_face=True)
        self.assertEqual(self.render.await_args.kwargs["reference"], self.views / "profile.jpg")

    async def test_requested_expression_change_uses_the_actual_previous_brief_without_forcing_a_mood(self):
        first = await self.shoot("拍张照片", "听澜在窗边翻书，眨眼", shows_face=True)
        self.assertIn("眨眼", first)
        self.assertEqual(self.render.await_args.kwargs["reference"], self.views/"wink.jpg")
        second = await self.shoot("换个表情", "听澜在窗边翻书，眨眼，目光落在插画上", shows_face=True)
        self.assertIn("目光落在插画上", second)
        self.assertNotRegex(second, "眨眼|微笑")
        self.assertNotIn("眨眼", self.gallery()[0]["description"])
        self.assertNotEqual(self.render.await_args.kwargs["reference"], self.views/"wink.jpg")
        await self.shoot("换个表情，别笑", "听澜在门口，微笑，手里有花", shows_face=True)
        self.assertNotIn("微笑", self.gallery()[0]["description"])
        self.assertIn("手里有花", self.gallery()[0]["description"])
        self.assertEqual(camera.expression_frame("听澜和小桥合照，小桥眨眼", "别眨眼"), "听澜和小桥合照，小桥眨眼")
        self.assertIn("微笑", camera.expression_frame("听澜坐在窗边，微笑", "换个神态，还是微笑", ("smile",)))

    async def test_short_repeat_and_old_wrapped_catalog_keep_only_the_latest_brief(self):
        await self.shoot("拍张照", "听澜在桥头看水鸟", shows_face=True)
        repeated = await self.shoot("再拍一张", "", shows_face=True)
        self.assertIn("桥头看水鸟", repeated)
        event = native.Event("换个角度")
        event.get_messages = lambda: []
        legacy = dict(self.gallery()[0], description="取景建议：旧角度\n旧车站\n本轮完整画面描述：河边垂钓")
        request = NS(system_prompt="", func_tool=None)
        with patch.object(self.drawer.works, "recent", return_value=[legacy]):
            await self.drawer.prepare_drawing(event, request)
        self.assertIn("河边垂钓", request.system_prompt)
        self.assertNotRegex(request.system_prompt, "旧车站|旧角度")

    async def test_real_life_shot_omits_the_photographers_clothes_but_keeps_place_and_subject(self):
        self.app.prepare_peer_picture = AsyncMock(return_value=cast([peer("小桥#21","靛蓝夹克",发型="短发")]))
        self.app.peer_picture_delivered = AsyncMock()
        event, _ = await native.prepare(self.app, self.world, "拍一张你那边的照片")
        text = await self.shoot("", "听澜给小桥拍单人照，小桥#21站在门口", event=event, shows_face=True)
        self.assertIsNone(self.render.await_args.kwargs["reference"])
        self.vision.assert_awaited_once()
        evidence = self.vision.await_args.kwargs["prompt"]
        for prompt in (text, evidence):
            self.assertIn("靛蓝夹克", prompt)
            self.assertIn("家", prompt)
            self.assertNotIn(native.LOOKS[self.world.worn], prompt)
        self.assertNotIn("蓝紫色长发", self.vision.await_args.kwargs["system_prompt"])
        self.assertNotIn("听澜的实际穿着是", self.gallery()[0]["description"])
        self.render.assert_awaited_once()

    async def test_selected_side_view_and_actual_reference_agree(self):
        with patch.object(draw, "choose_view", return_value=camera.VIEWS[1]):
            text = await self.shoot("换个机位", "听澜看书，手里拿着木书签", shows_face=True)
            self.assertIn(camera.VIEWS[1], text)
            self.assertEqual(self.render.await_args.kwargs["reference"], self.views/"profile.jpg")
            self.drawer.config["use_view_references"] = False
            await self.shoot("再来一张", "听澜看书", shows_face=True)
            self.assertEqual(self.render.await_args.kwargs["reference"], self.sheet)
        await self.shoot("不要眨眼，改成侧脸", "听澜眨眼", shows_face=True)
        self.assertEqual(self.render.await_args.kwargs["reference"], self.sheet)

    def test_missing_requested_view_does_not_fall_back_to_a_conflicting_draft_expression(self):
        missing = self.root / "alternative" / "sheet.jpg"
        (missing.parent / "views").mkdir(parents=True)
        Image.new("RGB", (12,12), "white").save(missing.parent / "views/wink.jpg")
        self.assertIsNone(camera.select_view_reference(missing, "听澜眨眼", "想看侧颜"))

    def test_adjacent_work_expires_without_expanding_the_original_ttl(self):
        now = [0]
        history = IntentContext(lambda: now[0])
        key = ("room", "actor")
        history.remember(key, "合影", "drawing:1", {"roles":{"小桥#21":{"发色":"蓝色"}}})
        now[0] = 600
        self.assertFalse(history.observe(key, "换个机位")["previous_prompt"])
        self.assertFalse(history.records)

    async def test_selected_work_replaces_default_sheet_in_both_pixels_and_instructions(self):
        film = self.sheet.parent / "film"
        film.mkdir()
        Image.new("RGB", (24,24), "green").save(film / camera.FACE_SHEET)
        await self.shoot("拍一张照片", "听澜在旧街", shows_face=True)
        self.assertEqual(self.render.await_args.kwargs["reference"], film / camera.FACE_SHEET)
        ident = self.gallery()[0]["id"]
        text = await self.shoot("换个角度", "听澜在新码头", reference=ident, shows_face=True)
        self.assertEqual(self.render.await_args.kwargs["reference"], self.raw)
        self.assertNotRegex(text, "上排|下方多视图|旧街|三视图")
        self.assertEqual(self.render.await_count, 2)

    async def test_no_continuation_from_failed_send_or_forgotten_work(self):
        event = native.Event("画一只银色鲸鱼")
        event.send = AsyncMock(return_value=False)
        result = await self.drawer.draw_tool(event, "银色鲸鱼", "artwork")
        self.assertIn("未确认", result)
        self.assertFalse(self.gallery())
        self.assertFalse(self.drawer._intent(native.Event("再来一张"))["previous_prompt"])
        await self.shoot("画一幅海报", "原本的海报", presentation="artwork")
        event = native.Event("换成橙色")
        event.get_messages = lambda: []
        await self.drawer.prepare_drawing(event, NS(system_prompt="", func_tool=None))
        self.assertEqual(event.get_extra("dafeiyu_draw_intent")["mode"], "continue")
        self.drawer.forget_works("11", event.unified_msg_origin)
        self.assertFalse(self.drawer.intent_context.get((event.unified_msg_origin, "11")))
        text = await self.shoot("换成橙色", "新作", event=event, presentation="artwork")
        self.assertNotIn("原本的海报", text)

    async def test_explicit_edit_of_latest_artwork_retains_art_mode_without_repeating_old_scene(self):
        await self.shoot("画一张图", "红色海报", presentation="artwork")
        latest = self.gallery()[0]["id"]
        text = await self.shoot("改成蓝色", "蓝色海报", presentation="", reference=latest)
        self.assertEqual(text, "蓝色海报")
        self.assertEqual(self.gallery()[0]["presentation"], "artwork")
        self.assertEqual(self.render.await_args.kwargs["reference"], self.raw)
        self.assertEqual(self.render.await_count, 2)
        self.vision.assert_not_awaited()

    async def test_photographer_role_alone_does_not_start_paid_vision(self):
        event = native.Event("看看这边")
        event.set_extra("dafeiyu_shutter_scene", {"look":"青绿毛衣"})
        await self.shoot("", "听澜掌镜，小桥站在河边", event=event, shows_face=True)
        self.vision.assert_not_awaited()
        self.render.assert_awaited_once()

    async def test_only_an_existing_life_check_gets_visible_identity_clues(self):
        scene = {"photo_place":"河堤", "look":"青绿毛衣"}
        self.app.photo_before_draw = AsyncMock(return_value=(scene, ""))
        for request, brief, visible, expected in (
                ("拍照", "听澜在河堤边翻书", True, True),
                ("换发色", "听澜把头发染成银色", True, False),
                ("回忆旧事", "听澜童年时的合照", True, False),
                ("只拍背影", "听澜的背影", False, False)):
            event = native.Event(request)
            event.set_extra("dafeiyu_verified_photo", True)
            event.set_extra("dafeiyu_shutter_scene", scene)
            await self.shoot("", brief, event=event, shows_face=visible)
            check = self.vision.await_args.kwargs
            self.assertEqual("听澜辨认参考" in check["prompt"], expected)
            self.assertEqual("浅灰蓝偏紫的眼睛" in check["prompt"], expected)
            self.assertEqual(check["contexts"], [])
        self.assertEqual((self.render.await_count, self.vision.await_count), (4, 4))
        self.assertFalse(scene_check.review_conditions({"tinglan_face":True, "look":"外套"}))

    async def test_selected_portrait_is_not_compared_to_the_default_character_sheet(self):
        await self.shoot("画一幅插画", "另一个人物", presentation="artwork")
        ident = self.gallery()[0]["id"]
        scene = {"photo_place":"公园", "look":"白衬衫"}
        self.app.photo_before_draw = AsyncMock(return_value=(scene, ""))
        event = native.Event("这次用指定参考图")
        event.set_extra("dafeiyu_verified_photo", True)
        event.set_extra("dafeiyu_shutter_scene", scene)
        await self.shoot("", "她站在公园", event=event, shows_face=True, reference=ident)
        self.assertEqual(self.render.await_args.kwargs["reference"], self.raw)
        self.vision.assert_awaited_once()
        self.assertNotIn("听澜辨认参考", self.vision.await_args.kwargs["prompt"])

    async def test_artwork_reprise_and_scoped_revision_preserve_current_requested_details(self):
        await self.shoot("画一幅插画", "古城堡里的白猫", presentation="artwork")
        changed = await self.shoot("换成水彩", "城堡里的白猫伏在窗台", presentation="")
        self.assertIn("古城堡里的白猫", changed)
        self.assertEqual(self.gallery()[0]["presentation"], "artwork")
        self.assertNotIn("本轮完整画面描述", self.gallery()[0]["description"])
        await self.shoot("拍张照片", "听澜在银杏树下", shows_face=True)
        reprise = await self.shoot("沿用上一张的场景", "听澜抬头看落叶", shows_face=True)
        self.assertIn("银杏树下", reprise)
        other_sender = native.Event("再来一张")
        other_sender.get_sender_id = lambda:"22"
        other_origin = native.Event("再来一张")
        other_origin.unified_msg_origin = "fixture:elsewhere"
        for event in (other_sender, other_origin):
            self.assertFalse(self.drawer._intent(event)["previous_prompt"])

    def test_current_details_have_budget_priority_and_old_inspiration_is_not_the_current_view(self):
        long_scene = "书架旁，" * 265 + "镜中映出听澜的侧脸"
        prompt = continue_prompt("旧构图" * 300, "改为侧脸", long_scene)
        self.assertLessEqual(len(prompt), 1500)
        self.assertTrue(prompt.endswith(long_scene))
        old = "旧作，以这些听澜自己的作品为灵感：旧街\n本轮完整画面描述：听澜在书店"
        self.assertEqual(camera.current_frame(old), "听澜在书店")

    async def test_same_name_reordered_cast_uses_current_clothes_and_only_missing_features(self):
        before = [peer("阿青#21", "红外套", 外貌="银色长发，圆脸，常穿粉裙"),
                  peer("阿青#22", "灰毛衣", 外貌="黑色短发，眼睛是琥珀色")]
        after = [peer("阿青#22", "蓝衬衫", 发色="金色"), peer("阿青#21", "绿背心")]
        self.app.prepare_peer_picture = AsyncMock(side_effect=[cast(before), cast(after), cast(after)])
        self.app.peer_picture_delivered = AsyncMock()
        scene = dict(photo_place="广场", look="米色大衣")
        self.app.photo_before_draw = AsyncMock(return_value=(scene, ""))
        frames = []
        for request, brief in (("拍张合影","阿青#21、阿青#22和听澜合影"), ("再来一张","听澜和阿青#22、阿青#21同框"),
                               ("再来一张","听澜和阿青#22、阿青#21合影")):
            event = native.Event(request)
            event.set_extra("dafeiyu_verified_photo", True)
            event.set_extra("dafeiyu_shutter_scene", scene)
            frames.append(await self.shoot(request, brief, event=event, shows_face=True))
        self.assertNotRegex(frames[1], "红外套|灰毛衣|粉裙|黑色")
        self.assertIn("听澜入镜时的穿着", frames[1])
        rows = json.loads(frames[1][frames[1].rindex('{"出镜鱼友"'):])["出镜鱼友"]
        self.assertEqual(rows[0][HINT]["发型"], "短发")
        self.assertNotIn("发色", rows[0][HINT])
        self.assertEqual(rows[0]["本次查到的衣饰"]["穿着"], "蓝衬衫")
        self.assertEqual(rows[1][HINT]["发色"], "银色")
        self.assertEqual(rows[1]["本次查到的衣饰"]["穿着"], "绿背心")
        self.assertNotIn(HINT, frames[2])
        check = self.vision.await_args_list[1].kwargs["prompt"]
        self.assertNotRegex(check, "阿青|#21|#22|银色|短发|红外套")
        self.assertIn("绿背心", check)
        self.assertEqual((self.render.await_count, self.vision.await_count, self.app.peer_picture_delivered.await_count), (3,3,3))

    def test_binding_creative_choice_and_current_evidence_have_priority(self):
        initial = cast([peer("阿青#21", "红毛衣", 外貌="银色长发")])
        _, previous = scene_check.cast_continuity(*initial, "合影", {})
        for rows, scope, mode in (([peer("阿青#22","绿衣")], SCOPE, "当下场景"),
                                  ([peer("阿青#21","绿衣")], ("other",1,0), "当下场景"),
                                  ([peer("阿青#21","绿衣")], ("room",2,0), "当下场景"),
                                  ([peer("阿青#21","绿衣", 外貌="金色短发")], SCOPE, "当下场景"),
                                  ([dict(peer("阿青#21","绿衣"), 听澜本次画法="这次梳丸子头")], SCOPE, "当下场景"),
                                  *(([peer("阿青#21","绿衣")], SCOPE, m) for m in ("指定造型","回忆或复刻","自由创作"))):
            text, receipt = cast(rows, scope, mode)
            result, _ = scene_check.cast_continuity(text, receipt, "合影", previous)
            self.assertEqual(result, text)


if __name__ == "__main__":
    unittest.main(argv=[__file__])
