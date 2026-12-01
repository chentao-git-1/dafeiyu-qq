"""A work photo should receive a real activity without requiring another lookup or a selfie."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch

import test_fishworld_followthrough as native
from data.plugins.dafeiyu_dialogue.wardrobe import photo_intent, portrait_prompt
from data.plugins.dafeiyu_dialogue.world_observation import SHANGHAI


class PhotoSceneEvidence(IsolatedAsyncioTestCase):
    async def test_work_photo_uses_same_state_read_for_action_and_outfit(self):
        with TemporaryDirectory() as folder:
            app, _, world = native.app(Path(folder))
            snapshot = world.view()
            snapshot.update(where={"kind": "place", "text": "青屿大学二食堂"},
                            time=datetime.now(SHANGHAI).isoformat(),
                            doing={"name": "在二食堂打零工"})
            with patch.object(world, "view", return_value=snapshot) as watch:
                _, req = await native.prepare(app, world, "看看你上班")
            self.assertIn("青屿大学二食堂", req.system_prompt)
            self.assertIn("在二食堂打零工", req.system_prompt)
            self.assertNotIn("本次自拍", req.system_prompt)
            self.assertNotIn("端汤", req.system_prompt)
            self.assertEqual(watch.call_count, 1)

    def test_non_photo_work_questions_and_missing_clothing(self):
        for question in ("看看你上班几点结束", "看看你的工作记录", "看看你上班赚了多少"):
            self.assertIsNone(photo_intent(question))
        self.assertEqual(photo_intent("给我一张自拍"), "current")
        note = portrait_prompt("拍餐台上的碗", {})
        self.assertIn("碗", note)
        self.assertNotIn("面部和正在做的事同框", note)

    def test_outfit_replacement_preserves_actions_other_people_and_props(self):
        worn={"look":"蓝色开衫","wardrobe_names":("海盐斗篷",)}
        for draft,keep,drop in (
            ("她穿着毛衣伸手拿书，窗边有阳光","她伸手拿书，窗边有阳光","毛衣"),
            ("听澜穿着海盐斗篷捡起纸片","听澜捡起纸片","海盐斗篷"),
            ("穿着青绿薄毛衣和白裤子推开书架","推开书架","青绿"),
            ("灰色外套，俯身摸一下猫碗","俯身摸一下猫碗","灰色外套"),
            ("朋友穿着毛衣翻书，听澜拉开书包的拉链","朋友穿着毛衣翻书，听澜拉开书包的拉链",None),
            ("她把毛衣叠好放进篮子，转头看窗外","她把毛衣叠好放进篮子，转头看窗外",None),
        ):
            with self.subTest(draft=draft):
                brief=portrait_prompt(draft,worn)
                self.assertIn(worn["look"],brief)
                self.assertIn(keep,brief)
                if drop:self.assertNotIn(drop,brief)

    def test_unknown_outfit_and_framing_do_not_erase_the_action(self):
        brief=portrait_prompt("她穿着毛衣伸手拿书，全身入镜侧过脸看书页",{})
        self.assertIn("衣着细节留在画面外",brief)
        self.assertIn("伸手拿书",brief)
        self.assertIn("侧过脸看书页",brief)
        self.assertNotIn("毛衣",brief)
        self.assertNotIn("全身入镜",brief)


if __name__ == "__main__":
    main(argv=[__file__])
