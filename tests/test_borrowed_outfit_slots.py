"""A borrowed look must not add a decision about the wearer's unrelated daily clothes."""
import json
import unittest

import test_peer_outfit_attribution as fixture
from test_fishworld_followthrough import Event
from data.plugins.dafeiyu_dialogue import peer_outfits


class BorrowedSlots(unittest.IsolatedAsyncioTestCase):
    setUp = fixture.Pair.setUp

    async def prepare(self, request, draft):
        event = Event(request)
        event.set_extra("dafeiyu_context_epoch", 7)
        self.live["#101"] = "小湾#101\n> 外貌：茶色短发，常穿粉色连衣裙\n> 穿着：棉服和长裤\n> 配饰：灰围巾"
        text, receipt = await peer_outfits.prepare(self.app, event, draft, False, 30)
        rows = json.loads(text[text.index("{"):])["出镜鱼友"]
        return rows, receipt

    async def test_single_borrower_never_requests_a_decision_about_the_previous_clothes(self):
        rows, receipt = await self.prepare("再来一张", "小湾穿上了听澜那件雾蓝色长褙子，灰粉色襦裙")
        self.style.assert_not_awaited()
        self.assertEqual(self.reads, ["#101"])
        self.assertTrue(rows[0].get("本轮借穿"))
        self.assertIn("茶色短发", str(rows))
        self.assertNotIn("棉服", str(rows))
        self.assertFalse(receipt[1])
        self.assertEqual(self.worker.stats["conflicts"], 0)

    async def test_borrower_does_not_take_the_other_sitters_slot(self):
        rows, receipt = await self.prepare("拍一张合影", "小湾穿着听澜那件雾蓝长褙子，蓝团在右边，听澜站在左侧")
        self.style.assert_awaited_once()
        slots = json.loads(self.style.await_args.kwargs["prompt"])["出镜资料"]
        self.assertEqual(list(slots), ["1"])
        self.assertEqual(slots["1"]["称呼"], "蓝团")
        self.assertTrue(rows[0]["本轮借穿"])
        self.assertNotIn("听澜本次画法", rows[0])
        self.assertNotIn("本轮借穿", rows[1])
        self.assertEqual(rows[1]["听澜本次画法"], fixture.EFFECT)
        self.assertEqual([r[:3] for r in receipt[2]], [("101", True, "regular"), ("202", True, "chosen")])
        self.assertEqual([note[0] for note in receipt[1]], ["202"])

    async def test_prop_keeps_the_current_appearance_check(self):
        rows, _ = await self.prepare("看看小湾现在的穿搭", "小湾手里拿着听澜那件雾蓝长褙子")
        self.style.assert_awaited_once()
        self.assertNotIn("本轮借穿", rows[0])
        self.assertIn("棉服", rows[0]["本次查到的衣饰"]["穿着"])


if __name__ == "__main__":
    unittest.main(argv=[__file__])
