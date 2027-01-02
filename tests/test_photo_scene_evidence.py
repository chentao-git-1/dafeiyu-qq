"""A work photo should receive a real activity without requiring another lookup or a selfie."""
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, patch
from PIL import Image

import test_fishworld_followthrough as native
from data.plugins.dafeiyu_dialogue import fact_check, photo_reply, transit_scene
from data.plugins.astrbot_plugin_dafeiyu_draw.scene_check import compare_frame
from data.plugins.dafeiyu_dialogue.wardrobe import photo_intent, portrait_prompt
from data.plugins.dafeiyu_dialogue.world_observation import SHANGHAI
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for


class PhotoSceneEvidence(IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    async def background_scene(self):
        app, fish, world = native.app(self.root)
        event, _ = await native.prepare(app, world, "看看你在家的样子")
        scene, reason = await app.photo_before_draw(event)
        self.assertTrue(scene)
        self.assertFalse(reason)
        event.set_extra("dafeiyu_background_picture", native.NS(live=lambda: True))
        return app, world, event

    async def test_slow_final_state_get_only_extends_background_photo_read(self):
        from data.plugins.dafeiyu_dialogue import route_receipts
        app, world, event = await self.background_scene()
        original, budgets = world.get, []
        def slow(*args, **kwargs):
            budgets.append(kwargs["timeout"].total)
            if budgets[-1] < 4:
                raise TimeoutError()
            return original(*args, **kwargs)
        with patch.object(world, "get", side_effect=slow):
            scope = event.get_extra(native.FLOW)["scope"]
            self.assertIsNone(await route_receipts.current_route(app.context, event, scope, details=True))
            latest, reason = await app.photo_before_draw(event, sending=True)
        self.assertEqual(budgets, [3, 8])
        self.assertTrue(latest)
        self.assertFalse(reason or event.sent)

    async def test_failed_final_lookup_never_reuses_the_original_scene(self):
        app, world, event = await self.background_scene()
        with patch.object(world, "get", side_effect=TimeoutError()) as fetch:
            latest, reason = await app.photo_before_draw(event, sending=True)
        fetch.assert_called_once()
        self.assertFalse(latest or event.sent)
        self.assertIn("未核实", reason)
        self.assertTrue(event.get_extra("dafeiyu_photo_recheck_unavailable"))

    async def test_replaced_job_cannot_use_a_late_scene(self):
        app, world, event = await self.background_scene()
        original = world.get
        def replace_job(*args, **kwargs):
            app.active_portraits.clear()
            return original(*args, **kwargs)
        with patch.object(world, "get", side_effect=replace_job):
            latest, reason = await app.photo_before_draw(event, sending=True)
        self.assertFalse(latest or event.sent)
        self.assertTrue(reason)
        self.assertFalse(event.get_extra("dafeiyu_photo_recheck_unavailable"))

    async def test_unavailable_state_service_blocks_delivery_without_extra_requests(self):
        app, world, event = await self.background_scene()
        from unittest.mock import MagicMock
        response = MagicMock()
        response.__aenter__.return_value.status = 503
        with patch.object(world, "get", return_value=response) as fetch:
            latest, reason = await app.photo_before_draw(event, sending=True)
        fetch.assert_called_once()
        self.assertFalse(fetch.call_args.kwargs["allow_redirects"])
        self.assertFalse(latest or event.sent)
        self.assertIn("未核实", reason)
        self.assertTrue(event.get_extra("dafeiyu_photo_recheck_unavailable"))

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

    async def test_walk_transfer_and_new_taxi_share_one_grounded_scene(self):
        app, _, world = native.app(self.root)
        app.root = self.root
        def at(h, m):
            return datetime(2026, 12, 4, h, m, tzinfo=SHANGHAI)
        clock = self.enterContext(patch("time.time", return_value=at(18, 48).timestamp()))
        tool = native.NS(name="world_go", mcp_server_name="fish-world")
        receipt = ("好的。18:49 出发：步行到西街站（9 分钟，走西街） → 19:02 坐 12 路到东街站 → "
                   "步行到小区（15 分钟，走公园路），19:27 到家。车费 2 贝，还剩 80 贝。")
        ledger = ledger_for(app)
        ledger.observe(app.context, native.Event("回家"), tool, {"place":"home","by":"bus"}, receipt, False, clock.return_value)
        where = {"kind":"trip", "text":"去家的路上，19:27 到", "to":{"id":"home","name":"家"}}
        snapshot = world.view()
        self.enterContext(patch.object(world, "view", side_effect=lambda: dict(snapshot, where=where,
            time=datetime.fromtimestamp(clock.return_value, SHANGHAI).isoformat())))
        clock.return_value = at(18, 50).timestamp()
        event, req = await native.prepare(app, world, "看看你")
        await fact_check.prepare(app, event, req, {"text":"看看你"})
        corrected = await fact_check.wording(app, event, "我骑车回家啦。公交上拍的。")
        self.assertIn("步行", corrected)
        self.assertNotIn("公交上", corrected)
        self.assertNotIn("骑车", corrected)
        actual = await fact_check.wording(app, event, "因为我收完工已经骑上车往家走了。钱包里还有零钱。")
        self.assertIn("步行", actual)
        self.assertNotIn("骑上车", actual)
        self.assertIn("钱包里还有零钱", actual)
        worn, _ = await app.photo_before_draw(event)
        prompt = portrait_prompt("公交车里，车厢灯下，床上的书", worn)
        self.assertIn("步行", prompt)
        self.assertNotIn("车厢", prompt)
        await app.photo_after_draw(event, False)
        clock.return_value = at(18, 58).timestamp()
        event, req = await native.prepare(app, world, "你下车了吗？")
        await fact_check.prepare(app, event, req, {"text":"你下车了吗？"})
        self.assertIn("等公交车", await fact_check.wording(app, event, "我刚下了公交车。"))
        ledger.observe(app.context, event, tool, {"place":"home","by":"taxi"},
            "好的。19:05 出发：打车到家（8 分钟），19:13 到家。车费 8 贝，还剩 72 贝。", False, at(18,59).timestamp())
        clock.return_value = at(19, 1).timestamp()
        state = transit_scene.with_departure(app, event, {"kind":"trip","text":"去家的路上，19:13 到","to":"home"}, clock.return_value)
        self.assertEqual(state["waiting_for"], "出租车")
        self.assertNotIn("before_boarding", state)

    async def test_waiting_taxi_and_confirmed_bicycle_are_reported_in_the_correct_tense(self):
        app, world, _, where = self.booked_trip()
        event, req = await native.prepare(app, world, "那现在呢")
        await fact_check.prepare(app, event, req, {"text":"那现在呢"})
        reply = await fact_check.wording(app, event, "得嘞，车已经掉头回家了。药房的事晚点说。")
        self.assertIn("等出租车", reply)
        self.assertNotIn("掉头", reply)
        self.assertIn("药房的事晚点说", reply)
        for future in ("等车掉头我就给你说。", "你看见车掉头了吗？", "路口那辆车已经掉头开走了。"):
            self.assertEqual(await fact_check.wording(app, event, future), future)
        where.update(text="在去家的路上（自行车），14:35 到", to={"id":"home", "name":"家"})
        event, req = await native.prepare(app, world, "那现在呢")
        await fact_check.prepare(app, event, req, {"text":"那现在呢"})
        riding = "已经骑上车往家走了。"
        self.assertEqual(await fact_check.wording(app, event, riding), riding)

    async def test_spontaneous_shot_uses_native_outfit_and_mismatched_pixels_never_send(self):
        app, _, world = native.app(self.root)
        app.root = self.root
        world.now = lambda: (datetime.now(SHANGHAI).strftime("%m-%d 周五 %H:%M")
                             + " · 晴 3°C\n你在：便利店\n穿着：格子棉布睡衣和拖鞋")
        event, _ = await native.prepare(app, world, "自动", auto=True)
        drawer = native.draw_fixture(app, self.root)
        gen = AsyncMock(return_value=(b"generated data", ".jpg", (32,32)))
        verifier = AsyncMock(return_value="mismatch")
        with patch.object(native.drawing, "generate", gen), patch.object(native.drawing, "compare_frame", verifier):
            result = await native.drawing.DafeiyuDraw.draw_tool(drawer, event, "便利店里，这里换成雾蓝色薄毛衣配米色阔腿裤")
            self.assertIn("未发送", result)
            self.assertFalse(event.sent)
            self.assertFalse(app.active_portraits)
            self.assertIn("格子棉布睡衣", gen.await_args.args[1])
            self.assertIn("便利店", gen.await_args.args[1])
            self.assertNotIn("雾蓝色薄毛衣", gen.await_args.args[1])
            self.assertEqual(verifier.await_args.args[2], b"generated data")
            self.assertIn("未发送", photo_reply.shot_wording(event, "图发过去啦！公交上拍的。"))
            await native.drawing.DafeiyuDraw.draw_tool(drawer, event, "再拍")
            gen.assert_awaited_once()
        event.set_extra("dafeiyu_photo_withheld", False)
        event.set_extra("dafeiyu_image_result", {"delivery":"sent"})
        self.assertEqual(photo_reply.shot_wording(event, "公交上拍的。到家再聊。"), "到家再聊。")

    async def test_booking_footer_and_stale_watch_never_release_an_unlocated_bus_photo(self):
        from data.plugins.dafeiyu_dialogue import wardrobe
        from data.plugins.dafeiyu_dialogue.world_activity import FLOW
        app, _, world = native.app(self.root)
        app.root = self.root
        stamp = datetime(2026,12,4,18,48,37,tzinfo=SHANGHAI).timestamp()
        clock = self.enterContext(patch("time.time",return_value=stamp))
        receipt = ("好的。18:49 出发：步行到老城站（9 分钟，走老街） → 19:02 坐 37 路到住宅区站 → "
                   "步行到松园小区（15 分钟，走公园路），19:27 到家。路上经过社区公园。车费 2 贝，还剩 805 贝。\n"
                   "—— 现在 18:48 · 在去家的路上（准备出发），19:27 到")
        tool = native.NS(name="world_go",mcp_server_name="fish-world")
        ledger_for(app).observe(app.context,native.Event("回家"),tool,{"place":"home","by":"bus"},receipt,False,stamp)
        del app.world_receipts
        with patch.object(wardrobe,"current_route",AsyncMock(return_value=None)):
            event, _ = await native.prepare(app,world,"看看你")
            flow = event.get_extra(FLOW)
            flow.update(view=None,facts={},observed=0)
            scene, reason = await app.photo_before_draw(event)
            self.assertFalse(reason)
            self.assertIn("准备步行",scene["photo_place"])
            self.assertNotIn("公交车里",portrait_prompt("公交车里坐着看书",scene))
            # The watcher has lost its current position while the image was rendering.
            clock.return_value += 180
            latest, reason = await app.photo_before_draw(event,sending=True)
            self.assertIsNone(latest)
            self.assertIn("未核实",reason)
            self.assertFalse(app.active_portraits)
            self.assertNotIn("公交上拍的",photo_reply.shot_wording(event,"图发过去啦！公交上拍的。"))

    async def test_in_transit_photo_needs_a_visible_match_before_delivery(self):
        app, world, _, _ = self.booked_trip()
        drawer = native.draw_fixture(app, self.root)
        generated = AsyncMock(return_value=(b"fixture frame", ".jpg", (16, 16)))
        with patch.object(native.drawing, "generate", generated), patch.object(native.drawing, "compare_frame",
                AsyncMock(side_effect=["unknown", "match"])):
            first, _ = await native.prepare(app, world, "看看你")
            held = await native.drawing.DafeiyuDraw.draw_tool(drawer, first, "此刻的近景")
            self.assertIn("画面未核实，未发送", held)
            self.assertFalse(first.sent)
            self.assertFalse(first.get_extra("dafeiyu_image_result"))
            second, _ = await native.prepare(app, world, "看看你")
            await native.drawing.DafeiyuDraw.draw_tool(drawer, second, "此刻的近景")
            self.assertEqual(second.get_extra("dafeiyu_image_result")["delivery"], "sent")
            self.assertEqual(len(second.sent), 1)
            self.assertEqual(generated.await_count, 2)

    async def test_equipped_mittens_are_checked_as_worn_through_generation_and_send(self):
        from data.plugins.dafeiyu_dialogue import wardrobe
        import time
        app, _, world = native.app(self.root)
        app.root = self.root
        world.now = lambda: datetime.now(SHANGHAI).strftime("%m-%d 周六 %H:%M") + " · 晴\n你在：织岸服装店\n穿着：黑棉服"
        tool = native.NS(name="world_update", mcp_server_name="fish-world")
        args = {"outfit":"acc-glove-blue"}
        first = native.Event("买件衣服")
        ledger = ledger_for(app)
        ledger.observe(app.context, first, tool, args, "好的，你戴上了雾蓝雪花连指手套。在外面暖和一些。", False, time.time())
        del app.world_receipts
        drawer = native.draw_fixture(app, self.root)
        photo = "看看你戴在手上的手套"
        self.assertEqual(wardrobe.photo_intent(photo), "current")
        gen = AsyncMock(return_value=(b"frame", ".jpg", (32, 32)))
        with patch.object(native.drawing, "generate", gen), patch.object(native.drawing, "compare_frame",
                AsyncMock(side_effect=["unknown", "mismatch","match"])) as verify:
            for verdict in ("unknown", "mismatch", "match"):
                event, _ = await native.prepare(app, world, photo)
                await native.drawing.DafeiyuDraw.draw_tool(drawer, event, "她拎着雾蓝手套，站在店里")
                self.assertEqual(bool(event.sent), verdict == "match")
                self.assertEqual(verify.await_args.args[3]["accessories"], ("雾蓝雪花连指手套",))
                self.assertNotIn("拎着", gen.await_args.args[1])
                self.assertIn("同一个指袋", gen.await_args.args[1])
            ledger_for(app).observe(app.context, first, tool, args, "好的，你摘下了雾蓝雪花连指手套。", False, time.time())
            event, _ = await native.prepare(app, world, photo)
            await native.drawing.DafeiyuDraw.draw_tool(drawer, event, "手套近景")
            self.assertFalse(event.sent)
            self.assertFalse(app.active_portraits)
            self.assertEqual(gen.await_count, 3)

    async def test_frame_verifier_uses_only_the_configured_provider_and_actual_pixels(self):
        image = BytesIO()
        Image.new("RGB", (32, 32)).save(image, format="PNG")
        provider = native.NS(text_chat=AsyncMock(return_value=native.NS(completion_text="mismatch")))
        cfg = {"provider_settings":{"default_image_caption_provider_id":"vision"}}
        context = native.NS(get_config=lambda origin:cfg, get_provider_by_id=lambda name:provider)
        outcome = await compare_frame(context, "private", image.getvalue(), {"photo_place":"路上（步行）"})
        self.assertEqual(outcome, "mismatch")
        self.assertTrue(provider.text_chat.await_args.kwargs["image_urls"][0].startswith("data:image/jpeg;base64,"))
        cfg.clear()
        self.assertEqual(await compare_frame(context, "private", image.getvalue(), {"photo_place":"家"}), "unknown")
        provider.text_chat.assert_awaited_once()

    async def test_departure_receipt_grounds_both_actual_camera_prompt_and_qq_wording(self):
        app, world, _, _ = self.booked_trip()
        event, req = await native.prepare(app, world, "看看你")
        self.assertIn("14:32 出发", req.system_prompt)
        await fact_check.prepare(app, event, req, {"text":"看看你"})
        draft = "我在出租车后座上，窗外是山茶街。我把书也带上啦。"
        checked = await fact_check.wording(app, event, draft)
        self.assertRegex(checked,"候车.*等出租车.*14:32")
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
