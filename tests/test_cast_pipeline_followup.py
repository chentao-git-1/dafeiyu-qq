"""Synthetic private shots separating a sitter, a clothing owner and a photographer."""
import unittest

import test_photo_cast_integration as fixture


OWNER_LOOK = "红毛衣、深蓝长裤、白短靴"
PEER_LOOK = "米色棉服、黑色长裤"
SOFA = ("听澜自己的家里，客厅沙发旁，小湾穿着听澜那件雾蓝色绒面长褙子，"
        "白色绒边，下面灰粉色裙子，蓝色长发，坐在沙发上，中景")


class CastPipelineFollowup(unittest.IsolatedAsyncioTestCase):
    # Reuse the real draw_tool, background handoff and fake wire without
    # inheriting the earlier suite's test methods.
    shoot = fixture.PhotoCastIntegration.shoot
    send_image = fixture.PhotoCastIntegration.send_image
    assert_sent = fixture.PhotoCastIntegration.assert_sent

    async def asyncSetUp(self):
        await fixture.PhotoCastIntegration.asyncSetUp(self)
        self.app.photo_before_draw.return_value[0].update(
            look=OWNER_LOOK, photo_place="家中客厅", accessories=["橙色围巾"])
        self.live["#101"] = f"小湾#101\n> 外貌：蓝色长发\n> 穿着：{PEER_LOOK}\n> 配饰：灰色帽子"

    async def capture(self, request, draft, verdict="match", *, peers=("#101",)):
        text, review, ref = await self.shoot(request, draft, verdict=verdict)
        self.assertCountEqual(self.reads, peers)
        self.style.assert_not_awaited()
        self.assertNotRegex(str(review), "#101|#202|小湾|蓝团|听澜自己的家里")
        self.assert_sent(note=verdict == "mismatch:clothing")
        return text, review, ref

    def assert_peer_only(self, text, review, ref):
        self.assertIsNone(ref)
        self.assertNotIn("听澜辨认参考", review)
        self.assertNotIn("听澜入镜时的穿着", review)
        for packet in (text, str(review)):
            self.assertNotRegex(packet, "红毛衣|白短靴|橙色围巾")

    def assert_borrowed(self, text, review, skirt="裙子"):
        for detail in ("长褙子", "白色绒边", "灰粉色" + skirt, "坐在沙发", "中景"):
            self.assertIn(detail, text)
        # Keep identity evidence while excluding this borrower's everyday outfit.
        peers = review.get("出镜鱼友", [])
        self.assertIn("蓝色长发", str([peer.get("辨认特征") for peer in peers]))
        for packet in (str(review), text):
            self.assertNotRegex(packet, "米色棉服|黑色长裤")

    def assert_live(self, text, review):
        peer, = review["出镜鱼友"]
        self.assertEqual(peer["本次衣饰"]["穿着"], PEER_LOOK)
        self.assertEqual(peer["本次衣饰"]["配饰"], "灰色帽子")
        self.assertNotIn(OWNER_LOOK, str(peer))
        self.assertIn(PEER_LOOK, text)
        self.assertIn("灰色帽子", text)

    async def test_borrowed_layers_survive_a_short_followup(self):
        # Naming the lender does not by itself determine who is in frame.
        for request, draft, skirt in (
            ("拍一张", SOFA, "裙子"),
            ("再来一张", SOFA.replace("穿着", "穿上了"), "襦裙"),
            ("再拍一张", SOFA.replace("听澜那件雾蓝色绒面", "陈听澜的"), "百褶裙"),
        ):
            with self.subTest(request=request):
                text, review, _ = await self.capture(request, draft.replace("裙子", skirt))
                self.assert_borrowed(text, review, skirt)
        # A delivered try-on must not replace the next shot's verified wardrobe.
        text, review, ref = await self.capture("再拍一张，只拍小湾现在的穿搭", "听澜的客厅，小湾在沙发上翻书，中景")
        self.assert_peer_only(text, review, ref)
        self.assert_live(text, review)
        self.assertNotRegex(text, "褙子|襦裙|百褶裙")

    async def test_explicit_solo_still_needs_the_try_on_instead_of_live_clothes(self):
        draft = SOFA.replace("穿着", "试穿") + "，一只手放在膝盖上，另一只手捧着杯子"
        for request in ("只拍小湾", "只拍小湾，看看她试穿你那件长褙子的穿搭"):
            with self.subTest(request=request):
                text, review, ref = await self.capture(request, draft)
                self.assert_peer_only(text, review, ref)
                self.assertIn("另一只手捧着杯子", text)
                self.assertNotIn("多人同框", review.get("指定取景", []))
                self.assert_borrowed(text, review)

    async def test_generic_try_on_uses_only_this_wearers_current_draft(self):
        for request in ("只拍小湾，看看她试穿你的衣服", "只拍小湾试穿你那件衣服"):
            with self.subTest(request=request):
                text, review, ref = await self.capture(request, SOFA)
                self.assert_peer_only(text, review, ref)
                self.assert_borrowed(text, review)
                peer, = review["出镜鱼友"]
                self.assertEqual(peer.get("借穿衣物"), "雾蓝色绒面长褙子、灰粉色裙子")

    async def test_trimmed_coat_and_skirt_stay_together_across_poses(self):
        for verb, layers, action in (
            ("穿上了", "白绒毛滚边贴着下巴，配灰粉百迭裙", "站在窗旁，一只手扶着衣带"),
            ("穿着", "白绒毛滚边，下面灰粉百迭裙", "在窗边转身"),
            ("穿着", "白绒毛滚边，下面灰粉百迭裙", "坐在沙发上，另一只手拿书"),
        ):
            with self.subTest(action=action):
                draft = f"听澜的家里，小湾{verb}听澜那件雾蓝加绒长褙子，{layers}，{action}，中景"
                text, review, _ = await self.capture("再拍一张", draft)
                self.assertIn(action, text)
                self.assertIn(layers, text)
                self.assertNotIn("米色棉服", text)
                wearer, = review["出镜鱼友"]
                self.assertEqual(wearer.get("借穿衣物"), "雾蓝加绒长褙子、灰粉百迭裙")
                self.assertNotIn("穿着", wearer["本次衣饰"])
                self.assertEqual(wearer["本次衣饰"]["配饰"], "灰色帽子")
                self.assertNotRegex(str(wearer), "灰粉百迭裙，|白绒毛滚边|沙发|扶着衣带|转身|拿书")

    async def test_borrower_identity_conflict_still_blocks_delivery(self):
        _, review, _ = await self.shoot("只拍小湾", SOFA, verdict="mismatch:subject")
        self.assertIn("蓝色长发", str(review.get("出镜鱼友")))
        self.app.context.send_message.assert_not_awaited()
        self.wire.assert_not_awaited()

    async def test_clothing_owner_can_also_be_in_the_picture(self):
        text, review, ref = await self.capture("你和小湾合影，小湾借穿你的衣服",
                                               SOFA + "，听澜坐在她旁边一起看书")
        self.assertEqual(ref, self.sheet)
        self.assertIn("听澜辨认参考", review)
        self.assertIn("多人同框", review["指定取景"])
        self.assertIn(OWNER_LOOK, text)
        self.assertIn("一起看书", text)
        self.assert_borrowed(text, review)

    async def test_owner_has_a_visible_action_or_reflection_without_group_request(self):
        for action in ("听澜蹲在一旁替她整理头发", "镜子里映出听澜的侧脸"):
            with self.subTest(action=action):
                text, review, ref = await self.capture("拍一张", SOFA + "，" + action)
                self.assertEqual(ref, self.sheet)
                self.assertIn("听澜辨认参考", review)
                self.assertIn(action, text)
                self.assert_borrowed(text, review)

    async def test_only_one_peer_borrows_in_a_group(self):
        self.live["#202"] = "蓝团#202\n> 外貌：棕色短发\n> 穿着：青色夹克\n> 配饰：白色耳环"
        draft = SOFA + "，蓝团站在右侧微笑，听澜站在左侧"
        for request in ("拍张你和小湾、蓝团的合影", "你和小湾、蓝团合影，小湾试穿你的衣服"):
            with self.subTest(request=request):
                text, review, ref = await self.capture(request, draft, peers=("#101", "#202"))
                self.assertEqual(ref, self.sheet)
                self.assertIn(OWNER_LOOK, text)
                self.assertIn("青色夹克", text)
                others = [peer for peer in review.get("出镜鱼友", [])
                          if "棕色短发" in str(peer.get("辨认特征"))]
                self.assertEqual(len(others), 1)
                self.assertEqual(others[0]["本次衣饰"], {"穿着":"青色夹克", "配饰":"白色耳环"})
                self.assert_borrowed(text, review)

    async def test_request_for_current_peer_outfit_takes_precedence(self):
        text, review, ref = await self.capture("只拍小湾，按小湾的实际穿搭拍", SOFA)
        self.assert_peer_only(text, review, ref)
        self.assert_live(text, review)
        self.assertNotRegex(text, "长褙子|灰粉色裙子|白色绒边")

    async def test_style_and_colours_alone_do_not_override_verified_clothes(self):
        text, review, ref = await self.capture("只拍小湾，水彩风格", SOFA.replace("听澜那件", "一件"))
        self.assert_peer_only(text, review, ref)
        self.assert_live(text, review)
        self.assertIn("坐在沙发", text)

    async def test_holding_or_displaying_a_garment_is_not_wearing_it(self):
        for request, action in (("只拍小湾", "手里拿着听澜的灰粉色半身裙"),
                                ("只拍小湾，摆拍展示听澜的衣服", "举着听澜那件雾蓝色绒面长褙子，给镜头展示白色绒边")):
            with self.subTest(request=request):
                text, review, ref = await self.capture(request, f"听澜的客厅，小湾坐在沙发上，{action}，中景")
                self.assert_peer_only(text, review, ref)
                self.assert_live(text, review)
                self.assertIn(action, text)
                self.assertNotRegex(str(review), "半身裙|长褙子")

    async def test_live_group_keeps_both_outfits_and_only_clothing_adds_a_note(self):
        draft = "听澜和小湾在沙发上合影，听澜穿红毛衣，小湾穿着米色棉服，戴着灰色帽子"
        for verdict in ("mismatch:accessory", "mismatch:clothing"):
            with self.subTest(verdict=verdict):
                text, review, ref = await self.capture("拍你和小湾今天的合影", draft, verdict)
                self.assertEqual(ref, self.sheet)
                self.assertIn(OWNER_LOOK, text)
                self.assertIn(OWNER_LOOK, str(review))
                self.assert_live(text, review)


if __name__ == "__main__":
    unittest.main(argv=[__file__])
