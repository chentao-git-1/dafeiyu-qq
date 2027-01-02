"""Offline private photo replay with two wearers and an embedded scarf description."""
import unittest

import test_photo_cast_integration as fixture


OWN = "蓝白格子睡衣和睡裤、灰色毛绒拖鞋"
SWEATER = "燕麦色圆领毛衣"
SCARF = "深灰色针织围巾"
COAT = "卡其色灯芯绒翻领短棉服"
OLD_SCARF = "燕麦色粗针织围巾"
LIVE = (f"{SWEATER}；墨绿色百褶长裙；棕色鞋，戴着一顶黑色毛线帽，"
        f"围着一条{SCARF}，戴着一双黑色棉手套")
BENCH = (f"听澜和小湾坐在长椅上，听澜穿{OWN}，蓝紫色长发披在肩膀，"
         f"小湾蓝色长发发尾微卷、发夹、鱼鳍、蓝眼睛，穿{COAT}、{SWEATER}，围着{OLD_SCARF}，两人看着夕阳")


class TwoWearers(unittest.IsolatedAsyncioTestCase):
    shoot = fixture.PhotoCastIntegration.shoot
    send_image = fixture.PhotoCastIntegration.send_image
    assert_sent = fixture.PhotoCastIntegration.assert_sent

    async def asyncSetUp(self):
        await fixture.PhotoCastIntegration.asyncSetUp(self)
        scene, _ = self.app.photo_before_draw.return_value
        scene.update(look=OWN, photo_place="公园长椅")
        scene["lighting"].update(时段="黄昏", 天气="晴", 北京时间="2027-01-01 17:15")
        # The hat, scarf and gloves occur only inside the clothing field.
        self.live["#101"] = f"小湾#101\n> 外貌：蓝色长发，蓝眼睛\n> 穿着：{LIVE}"

    async def capture(self, draft, request="随手拍一张", *, verdict="match"):
        text, review, ref = await self.shoot(request, draft, verdict=verdict)
        self.assertEqual(self.reads, ["#101"])
        self.style.assert_not_awaited()
        self.assertEqual(ref, self.sheet)
        self.assert_sent(note=verdict == "mismatch:clothing")
        self.assertNotRegex(str(review), "小湾|#101|两人看着夕阳")
        # The saved draft feeds a later revision. Unlike the render prompt it
        # has no appended profile that could mask a deleted matching garment.
        saved, = self.drawer.works.recent("11", fixture.Event.unified_msg_origin)
        return text, review, saved["description"]

    async def test_bench_draft_agrees_with_each_wearers_verified_clothes(self):
        text, review, saved = await self.capture(BENCH, verdict="mismatch:clothing")
        peer, = review["出镜鱼友"]
        self.assertIn(OWN, text)
        self.assertIn(OWN, str(review))
        self.assertNotIn(OWN, str(peer))
        self.assertNotIn("明确要求看穿搭", review)
        self.assertNotIn("指定取景", review)
        for garment in (SWEATER, "墨绿色百褶长裙", "棕色鞋", "黑色毛线帽", SCARF, "黑色棉手套"):
            self.assertIn(garment, text)
            self.assertIn(garment, str(peer["本次衣饰"]))
        for detail in ("坐在长椅上", "发尾微卷", "发夹", "鱼鳍", "蓝眼睛", "两人看着夕阳"):
            self.assertIn(detail, text)
        for stale in ("棉服", "燕麦色(?:粗)?(?:针织)?围巾"):
            with self.subTest(stale=stale):
                self.assertNotRegex(str(review), stale)
                self.assertNotRegex(text, stale)
                self.assertNotRegex(saved, stale)

    async def test_same_coat_and_scarf_survive_when_the_card_confirms_both(self):
        matching = COAT + "、" + LIVE.replace(SCARF, OLD_SCARF)
        self.live["#101"] = self.live["#101"].replace(LIVE, matching)
        text, review, saved = await self.capture(BENCH)
        peer, = review["出镜鱼友"]
        for detail in (COAT, SWEATER, OLD_SCARF):
            self.assertIn(detail, text)
            self.assertIn(detail, saved)
            self.assertIn(detail, str(peer["本次衣饰"]))

    async def test_items_in_hand_do_not_become_the_peers_outfit(self):
        held = f"手里拎着{COAT}，另一只手拿着{OLD_SCARF}"
        draft = BENCH.replace(f"穿{COAT}、{SWEATER}，围着{OLD_SCARF}", f"穿{SWEATER}，{held}")
        text, review, saved = await self.capture(draft)
        self.assertIn(held, text)
        self.assertIn(held, saved)
        peer, = review["出镜鱼友"]
        self.assertIn(SCARF, str(peer["本次衣饰"]))
        self.assertNotIn(COAT, str(peer))
        self.assertNotIn(OLD_SCARF, str(peer))

    async def test_requested_costume_is_not_replaced_by_the_daily_outfit(self):
        request = f"给小湾穿上{COAT}，围上{OLD_SCARF}，拍一张你们在长椅上的照片"
        text, review, saved = await self.capture(BENCH, request)
        for detail in (COAT, OLD_SCARF):
            self.assertIn(detail, text)
            self.assertIn(detail, saved)
        self.assertIn(OWN, text)
        self.assertNotIn(SCARF, str(review))

    async def test_the_next_wearers_scarf_stays_with_her(self):
        # The identical scarf phrase is wrong for Xiaowan but right for Tinglan.
        scene, _ = self.app.photo_before_draw.return_value
        scene["look"] = f"{OWN}，围着{OLD_SCARF}"
        action = f"听澜围着{OLD_SCARF}向小湾挥手"
        text, review, saved = await self.capture(BENCH.replace("两人看着夕阳", action))
        peer, = review["出镜鱼友"]
        self.assertIn(SCARF, str(peer["本次衣饰"]))
        self.assertIn(OLD_SCARF, str(review))
        self.assertNotIn(OLD_SCARF, str(peer))
        for packet in (text, saved):
            self.assertIn(action, packet)
            before = packet.partition(action)[0]
            self.assertIn("发尾微卷", before)
            self.assertNotIn(OLD_SCARF, before.rpartition("发尾微卷")[2])


if __name__ == "__main__":
    unittest.main(argv=[__file__])
