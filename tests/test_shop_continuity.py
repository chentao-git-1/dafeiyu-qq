"""Replay QQ shopping follow-ups and purchases through the bound FishWorld hooks."""
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, main

from test_activity_continuity import ContinuityRig, native
from data.plugins.dafeiyu_dialogue import action_continuity, fact_check, handovers, private_diary
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for

STORE = "织岸服装店"
SWEATER = "你买了 1 套粗针毛衣，花了 150 贝，还剩 178 贝。"
SCARF = "你买了 1 条燕麦色粗针织围巾，花了 45 贝，还剩 105 贝。"


class Shop(ContinuityRig, IsolatedAsyncioTestCase):
    async def one_call(self, name, arguments, read_timeout_seconds):
        self.writes.append(dict(arguments))
        if self.lost:
            raise TimeoutError()
        text = self.rejection or (SCARF if arguments["id"].startswith("acc-") else SWEATER)
        return native.result(text + self.world.footer())

    async def test_same_scarf_on_next_heartbeat_cannot_charge_again_even_after_restart(self):
        code = "acc-scarf-oat"
        first = self.wake(mid="fishworld_first", place=STORE)
        self.assertFalse(action_continuity.is_local(await self.perform(first, code)))
        del self.plugin.world_action_memory, self.plugin.world_receipts
        self.clock += 600
        retry = self.wake(mid="fishworld_again", place=STORE)
        self.assertTrue(action_continuity.is_local(await self.perform(retry, code, count=2)))
        self.assertEqual(len(self.writes), 1)
        self.assertFalse(action_continuity.is_local(await self.perform(retry, "wear-sweater-thick")))
        again = self.wake(auto=False, mid="qq_new", place=STORE, human="再买两条同款围巾送朋友")
        self.assertFalse(action_continuity.is_local(await self.perform(again, code, count=2)))
        self.assertEqual(self.writes[-1]["count"], 2)
        self.assertTrue(action_continuity.is_local(await self.perform(again, code, count=2)))

    async def test_lost_payment_and_definitive_refusal_are_distinct(self):
        self.lost = True
        await self.perform(self.wake(mid="fishworld_lost", place=STORE), "acc-scarf-oat")
        del self.plugin.world_action_memory
        self.lost = False
        await self.perform(self.wake(mid="fishworld_next", place=STORE), "acc-scarf-oat")
        self.assertEqual(len(self.writes), 1)
        event = self.wake(mid="fishworld_other", place=STORE)
        self.rejection = "[E_FUNDS] 贝不够"
        await self.perform(event, "wear-sweater-thick")
        self.rejection = ""
        self.assertFalse(action_continuity.is_local(await self.perform(event, "wear-sweater-thick")))
        self.assertEqual(len(self.writes), 3)

    async def test_paid_receipt_from_older_install_supplies_private_answer_and_prevents_repurchase(self):
        app, _, world = native.app(Path(self.temp.name))
        app.root = Path(self.temp.name)
        event = native.Event("挑件过冬的")
        tool = native.NS(name="world_do", mcp_server_name="fish-world")
        ledger_for(app).observe(app.context, event, tool, {"id":"wear-sweater-thick"},
                                SWEATER + "\n—— 现在 20:46 · 在" + STORE, False, self.clock)
        del app.world_receipts
        self.clock += 360
        snapshot = self.snapshot(place=STORE)
        world.now = lambda: snapshot
        for _ in range(2):
            question, req = await native.prepare(app, world, "买了吗")
            await fact_check.prepare(app, question, req, {"text":"买了吗","previous_text":"买完衣服跟我报账"})
            reply = await fact_check.wording(app, question, "我那天写的是「晚上去夜市买糖葫芦」。")
            self.assertIn("粗针毛衣", reply)
            self.assertIn("150", reply)
            self.assertNotIn("夜市", reply)
        self.assertIsNone(private_diary.lookup(app.root, event.unified_msg_origin, "买了吗", "去挑衣服", "owner", self.clock))
        # The new process has no garment reservation table or in-memory list from the original purchase.
        ledger_for(self.plugin).observe(self.plugin.context, event, tool, {"id":"wear-sweater-thick"},
                                       SWEATER, False, self.clock)
        result = await self.perform(self.wake(mid="fishworld_older", place=STORE), "wear-sweater-thick")
        self.assertTrue(action_continuity.is_local(result))
        self.assertEqual(self.writes, [])

    async def test_current_visit_from_history_when_no_local_receipt_survived(self):
        app, _, world = native.app(Path(self.temp.name))
        app.root = Path(self.temp.name)
        world.now = lambda: self.snapshot(place=STORE)
        world.history = "20:10  到达：夜市。\n20:15  买了糖葫芦。\n20:35  到达：织岸服装店。\n20:42  买了1 套粗针毛衣，花了 150 贝。"
        e, req = await native.prepare(app, world, "买了吗")
        await fact_check.prepare(app, e, req, {"text":"买了吗","previous_text":"去买毛衣"})
        answer = await fact_check.wording(app, e, "不知道")
        self.assertIn("毛衣", answer)
        self.assertNotIn("糖葫芦", answer)
        e, req = await native.prepare(app, world, "买了吗")
        await fact_check.prepare(app, e, req, {"text":"买了吗","previous_text":"薄外套还没挑好吗"})
        self.assertNotIn("买了", await fact_check.wording(app, e, "买了毛衣。"))
        tool = native.NS(name="world_do", mcp_server_name="fish-world")
        receipt = "你买了 1 件薄外套，花了 60 贝，还剩 118 贝。\n—— 现在 20:46 · 在" + STORE
        fact_check.observe(app, e, tool, {"id":"wear-coat"}, native.result(receipt))
        self.assertIn("60 贝", await fact_check.wording(app, e, "还没买"))

    async def test_question_about_shop_counter_does_not_reopen_old_photo_tasks(self):
        app, _, world = native.app(Path(self.temp.name))
        app.root = Path(self.temp.name)
        for text in ("请给鱼友拍张合影", "拍窗外的风景给我看看"):
            e = native.Event(text)
            await handovers.begin(app, e, {"text":text})
        world.now = lambda: self.snapshot(place=STORE)
        for text, previous in (("还能换吗？", "砖红这件毛衣已经有了"), ("问了吗", "去柜台问问能不能换色"),
                               ("你问过店员了没？", "我去柜台问问换色")):
            e, req = await native.prepare(app, world, text)
            source = {"text":text, "previous_text":previous}
            await handovers.begin(app, e, source)
            await fact_check.prepare(app, e, req, source)
            await handovers.prepare(app, e, req, source)
            self.assertFalse((e.get_extra(handovers.KEY) or {}).get("photo_query"))
            actual = await fact_check.wording(app, e, "我这就去柜台问，问完回你。")
            self.assertIn("没看到", actual)
            self.assertNotIn("这就去", actual)
        world.now = lambda: self.snapshot(place=STORE, extra="在这里能做（world_do）：\n· 询问店员退换 ask-clerk —— 免费")
        e, req = await native.prepare(app, world, "问了吗")
        await fact_check.prepare(app, e, req, {"text":"问了吗", "previous_text":"能不能去柜台问退换"})
        self.assertIn("ask-clerk", req.system_prompt)
        native_tool = native.NS(name="world_do", mcp_server_name="fish-world")
        fact_check.observe(app, e, native_tool, {"id":"ask-clerk"}, native.result("店员说这件可以换色。"))
        self.assertIn("可以换色", await fact_check.wording(app, e, "还没问"))
        e.unified_msg_origin += "_other"
        self.assertNotIn("换色", await fact_check.wording(app, e, "问了"))


if __name__ == "__main__":
    main()
