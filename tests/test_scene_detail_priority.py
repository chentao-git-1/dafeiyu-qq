"""Real rendering briefs with a fake generator and no transport."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock

from astrbot_plugin_dafeiyu_draw.photo_reference import photo_input
from astrbot_plugin_qzone.core.post_images import prepare_post_images, world_cover_scene


class RenderDetail(IsolatedAsyncioTestCase):
    def test_diary_distinguishes_a_shared_portrait_from_someone_elses_portrait(self):
        for caption, face_hint, expected in (
            ("我和店员一起合影", None, True),
            ("我看见店员在自拍", True, False),
            ("思思的自拍", None, False),
            ("我和店员一起合影，只拍背影", False, False),
        ):
            with self.subTest(caption=caption):
                _, visible = world_cover_scene(caption, ["12:00  事件：" + caption], face_hint)
                self.assertEqual(visible, expected)

    def test_current_action_keeps_contact_and_explicit_selfie(self):
        scene = "食堂里上班中的自拍，一手端着汤碗，另一手举手机自拍。"
        for request, selfie in (("看看你上班的样子", False), ("想看你的自拍", True)):
            with self.subTest(request=request):
                brief, reference = photo_input(scene, "story_photo", Path("unused"), shows_face=True,
                                              chat_request=request)
                self.assertIsNone(reference)
                self.assertIn("一手端着汤碗", brief)
                self.assertIn("相接处", brief)
                self.assertNotIn("另一手举手机自拍", brief)
                self.assertEqual("前置摄像头" in brief, selfie)
                self.assertEqual("上班中的自拍" in brief, selfie)
        brief, reference = photo_input("镜头朝外，空餐厅的长桌", "story_photo", Path("unused"),
                                      shows_face=False, chat_request="只拍桌面，不露脸")
        self.assertIn("镜头后", brief)
        self.assertNotIn("蓝紫色长发的女孩", brief)
        self.assertIsNone(reference)

    async def test_primary_panel_follows_evidence_and_calls_once(self):
        events = ["09:15  事件：码头边的浮标浮在水面上",
                  "12:00  完成：给客人端汤碗", "18:10  事件：操场那头亮起了一排灯"]
        editorial = NS(world_cover_timeline=AsyncMock(return_value=events))
        text = "码头边的浮标浮在水面上。我给客人端汤碗。操场那头亮起了一排灯。"
        for modern in (True, False):
            with self.subTest(modern=modern):
                calls = []

                async def current(prompt, *, presentation, shows_face, collage=False):
                    calls.append((prompt, collage))
                    return "daily.jpg"

                async def legacy(prompt, *, presentation, shows_face):
                    calls.append((prompt, None))
                    return "daily.jpg"

                adapter = NS(generate_for_qzone=current if modern else legacy)
                context = NS(get_registered_star=lambda _: NS(activated=True, star_cls=adapter))
                result = await prepare_post_images(context, text, editorial=editorial, layout="collage")
                self.assertEqual(result, ["daily.jpg"])
                self.assertEqual(len(calls), 1)
                prompt, flag = calls[0]
                self.assertEqual(flag, True if modern else None)
                _, panels = prompt.split("第1格", 1)
                first, panels = panels.split("第2格", 1)
                main_panel, last = panels.split("第3格", 1)
                self.assertIn("小分镜", first)
                self.assertIn("浮标", first)
                self.assertIn("主画面", main_panel)
                self.assertIn("端汤碗", main_panel)
                self.assertIn("小分镜", last)
                self.assertIn("一排灯", last)
                self.assertNotIn("汤碗", first + last)


if __name__ == "__main__":
    main(argv=[__file__])
