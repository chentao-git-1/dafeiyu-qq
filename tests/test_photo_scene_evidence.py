"""A work photo should receive a real activity without requiring another lookup or a selfie."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, patch

import test_fishworld_followthrough as native
from data.plugins.dafeiyu_dialogue import fact_check
from data.plugins.dafeiyu_dialogue.wardrobe import photo_intent, portrait_prompt
from data.plugins.dafeiyu_dialogue.world_observation import SHANGHAI
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for


class PhotoSceneEvidence(IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def booked_trip(self):
        app, _, world = native.app(self.root)
        app.root = self.root
        booked = datetime(2026, 10, 15, 14, 26, tzinfo=SHANGHAI).timestamp()
        clock = self.enterContext(patch("time.time", return_value=booked))
        tool = native.NS(name="world_go", mcp_server_name="fish-world")
        ledger_for(app).observe(app.context, native.Event("准备出门"), tool, {"place":"bookshop","by":"taxi"},
            "好的。14:32 出发：打车到小院书店（15 分钟），14:47 到小院书店。车费 8 贝，还剩 82 贝。\n"
            "—— 现在 14:26 · 在去小院书店的路上（等出租车），14:47 到", False, booked)
        # Reopen the actual receipt journal, like the next process handling a QQ request.
        del app.world_receipts
        clock.return_value += 180
        snapshot = world.view()
        where = {"kind":"trip", "text":"在去小院书店的路上（出租车），14:47 到", "to":{"id":"bookshop","name":"小院书店"}}
        self.enterContext(patch.object(world, "view", side_effect=lambda: dict(snapshot, where=where,
            time=datetime.fromtimestamp(clock.return_value, SHANGHAI).isoformat())))
        return app, world, clock, where

    async def test_departure_receipt_grounds_both_actual_camera_prompt_and_qq_wording(self):
        app, world, _, _ = self.booked_trip()
        event, req = await native.prepare(app, world, "看看你")
        self.assertIn("14:32 出发", req.system_prompt)
        await fact_check.prepare(app, event, req, {"text":"看看你"})
        draft = "我在出租车后座上，窗外是山茶街。我把书也带上啦。"
        checked = await fact_check.wording(app, event, draft)
        self.assertIn("我还在等出租车", checked)
        self.assertIn("我把书也带上啦", checked)
        self.assertNotIn("后座", checked)
        self.assertNotIn("山茶街", checked)
        hypothetical = "等我坐在出租车后座上，再给你看看。"
        self.assertEqual(await fact_check.wording(app, event, hypothetical), hypothetical)
        drawer = native.draw_fixture(app, self.root)
        drawer._draw = AsyncMock(return_value="已生成")
        await native.drawing.DafeiyuDraw.draw_tool(drawer, event, draft, shows_face=True)
        prompt = drawer._draw.await_args.args[1]
        self.assertIn("等出租车", prompt)
        self.assertIn(native.LOOKS[world.worn], prompt)
        self.assertNotIn("后座", prompt)
        self.assertNotIn("山茶街", prompt)
        self.assertTrue(drawer._draw.await_args.kwargs["shows_face"])

    async def test_boarding_requires_fresh_state_and_scene_photo_uses_outward_camera(self):
        app, world, clock, where = self.booked_trip()
        clock.return_value += 175  # 14:31:55
        event, _ = await native.prepare(app, world, "看看你那边")
        clock.return_value += 10  # Cross the scheduled departure before the shutter.
        where["text"] = "在去小院书店的路上（等出租车），14:47 到"
        drawer = native.draw_fixture(app, self.root)
        drawer._draw = AsyncMock(return_value="已生成")
        await native.drawing.DafeiyuDraw.draw_tool(drawer, event, "车窗外的山茶街，听澜正脸自拍", shows_face=True)
        args = drawer._draw.await_args
        self.assertIn("等出租车", args.args[1])
        self.assertNotIn("山茶街", args.args[1])
        self.assertNotIn("自拍", args.args[1])
        self.assertFalse(args.kwargs["shows_face"])
        where["text"] = "在去小院书店的路上（出租车），14:47 到"
        event, _ = await native.prepare(app, world, "给我一张自拍")
        worn, reason = await app.photo_before_draw(event)
        self.assertFalse(reason)
        self.assertIn("后座", portrait_prompt("我坐在出租车后座上", worn))
        self.assertFalse(worn["waiting_for"])

    async def test_paid_trip_to_another_destination_does_not_change_current_ride(self):
        app, world, _, where = self.booked_trip()
        where.update(text="在去花市的路上（公交），14:35 到", to={"id":"flowers", "name":"花市"})
        event, _ = await native.prepare(app, world, "给我一张自拍")
        worn, reason = await app.photo_before_draw(event)
        self.assertFalse(reason)
        self.assertTrue(worn["in_vehicle"])
        self.assertFalse(worn["waiting_for"])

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
