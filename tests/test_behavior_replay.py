"""Replay private delivery, action and world updates with fake transports only."""
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_initiative_progress as initiative
import test_reply_bubbles as bubbles
import test_world_receipt_continuity as native
from astrbot.api.event import MessageChain
from astrbot.core.provider.entities import LLMResponse
from dafeiyu.initiative import continuity
from dafeiyu.world import verified_context as verified
from dafeiyu.world.receipts import ledger_for, _matches


RADIO = ("好的，你开始听广播了。\n海湾台在播《晚间新闻》：主持人说，天黑得早，回家的路上看着点脚下。\n"
         "广播里在报天气：今天晴，最低 -6°C、最高 2°C；明天晴转阴，最低 -5°C、最高 1°C。\n"
         "下一档 20:00《听众热线》。\n—— 现在 19:42 · 在家 · 在做：听广播")
TRIP = ("好的。17:56 出发：步行到海边·南湾（12 分钟，走灯塔路、沿海路），18:08 到海边·南湾。"
        "\n—— 现在 17:55 · 在去海边·南湾的路上（准备出发），18:08 到")
CABBAGE = "你买了 1 颗大白菜（一颗 4 份），花了 8 贝，还剩 370 贝。"
SALE = "好的，你在海鲜排档卖了 1 条黑鲷，得到 46 贝，现在有 378 贝。"


class Delivery(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = bubbles.OwnerBubbleDelivery.asyncSetUp
    ready = bubbles.OwnerBubbleDelivery.ready
    run_hooks = bubbles.OwnerBubbleDelivery.run_hooks

    async def test_success_keeps_one_receipt_and_one_learning_pass_without_renderer_text(self):
        event, _ = await self.ready("想吃哪种饺子？")
        body = "我在沙发上呢。\n想捏成元宝样。\n等明天就试试。"
        receipt = dict(text=body, kind="reply", message_id="97", at=1)
        event.set_extra("dafeiyu_confirmed_delivery", [receipt])
        raw = bubbles.base.envelope(body)
        chain = MessageChain().message(raw)
        response = LLMResponse(role="assistant", completion_text=raw, result_chain=chain)
        context = NS(messages=[bubbles.Message(role="assistant", content=raw)])
        with (patch.object(self.plugin.natural(), "remember_delivered_reply", AsyncMock()) as memory,
              patch.object(self.plugin, "enqueue_learning", AsyncMock()) as learning):
            await self.plugin.review_response(event, response)
            self.assertEqual(response.completion_text, body)
            await self.plugin.save_native_context(event, context, response)
            await self.plugin.review_response(event, response)
            self.assertEqual(response.completion_text, "")
            self.assertIsNone(response.result_chain)
            self.assertEqual(chain.chain, [])
            self.assertEqual(len(context.messages), 1)
            self.assertEqual(context.messages[-1].content[0].text, body)
            self.assertFalse(getattr(context.messages[-1], "_no_save", False))
            self.assertTrue(event.get_extra("dafeiyu_generation_valid"))
            self.assertTrue(event.get_extra("dafeiyu_generation_delivery_only"))
            self.assertEqual(event.get_extra("dafeiyu_generation_final_text"), body)
            self.assertEqual(event.get_extra("dafeiyu_confirmed_delivery"), [receipt])
            memory.assert_awaited_once_with(event)
            learning.assert_awaited_once_with(event)
            event.send.assert_not_awaited()

    async def test_missing_receipt_interim_and_other_target_do_not_consume_final_text(self):
        for i, rows in enumerate(([], [dict(kind="interim", text="稍等")], [dict(kind="other", text="不同的人")])):
            event, _ = await self.ready("想吃哪种？", message_id=str(i))
            event.set_extra("dafeiyu_confirmed_delivery", rows)
            body = "我想吃白菜馅儿的。"
            response = NS(completion_text=bubbles.base.envelope(body), tools_call_name=[])
            await self.plugin.review_response(event, response)
            self.assertEqual(response.completion_text, body)

    async def test_repeat_tool_preserves_new_text_media_and_separate_target(self):
        event, _ = await self.ready("再说说。")
        event.set_extra("dafeiyu_confirmed_delivery", [dict(kind="reply", text="我在想饺子。", message_id="1")])
        old, new = dict(type="plain", text="我在想饺子。"), dict(type="plain", text="要不要放点葱？")
        image = dict(type="image", path="fixture.png")
        tool = NS(name="send_message_to_user")
        with patch.object(self.plugin, "reviewed", AsyncMock(side_effect=lambda e, parts, dest:NS(segments=parts))):
            args = {"messages":[old, image, new]}
            await self.plugin.review_tool_message(event, tool, args)
            self.assertEqual(args["messages"], [image, new])
            args = {"session":"separate", "messages":[old]}
            await self.plugin.review_tool_message(event, tool, args)
            self.assertEqual(args["messages"], [old])


class Actions(unittest.IsolatedAsyncioTestCase):
    setUp = native.Receipts.setUp
    feed = native.Receipts.feed
    turn = native.Receipts.turn

    def at(self, h, m, s=0):
        self.clock = self.start.replace(hour=h, minute=m, second=s).timestamp()

    def say(self, event, text):
        return ledger_for(self.plugin).wording(self.plugin.context, event, text, event.message_str, self.clock)

    def test_discard_receipts_keep_quantities_conditions_and_mixed_result(self):
        event, _ = self.turn("坏掉的菜都扔掉吧", auto=False)
        self.feed(event, "world_do", dict(id="throw-pepper"), "好的，你把 3 个青椒（不新鲜了）扔掉了。")
        self.feed(event, "world_do", dict(id="throw-potato"), "[E_RULE] 无法执行", failed=True)
        partial = self.say(event, "三个青椒和两个土豆都扔掉了。")
        self.assertIn("青椒", partial)
        self.assertNotIn("土豆", partial)
        self.feed(event, "world_do", dict(id="throw-potato"), "好的，你把 2 个土豆（不新鲜了）扔掉了。")
        for text in ("三个青椒和两个土豆都扔掉了。", "青椒、土豆都扔了。"):
            self.assertEqual(self.say(event, text), text)
        answer = self.say(event, "翻了一圈，三个青椒、两个土豆全软了，扔了没，我还说不准。胡萝卜留着。")
        self.assertNotIn("说不准", answer)
        self.assertRegex(answer,"已确认.*丢弃.*3 个青椒.*2 个土豆")
        self.assertIn("胡萝卜留着", answer)
        self.assertNotIn("四个", self.say(event, "四个青椒扔掉了。"))
        self.assertFalse(event.get_extra("dafeiyu_pending_food_commands"))
        self.assertIn("不新鲜", ledger_for(self.plugin).completed[-1].item)

    def test_discard_does_not_invent_success_or_change_unit(self):
        self.assertTrue(_matches("discard", "三个青椒", "3 个青椒（不新鲜了）"))
        for name in ("四个青椒", "三袋青椒", "黄椒"):
            self.assertFalse(_matches("discard", name, "3 个青椒（不新鲜了）"))
        self.assertFalse(_matches("discard", "青椒", "青椒（新品种）"))
        event, _ = self.turn("把青椒扔掉", auto=False)
        self.feed(event, "world_do", dict(id="throw-pepper"), "[E_RULE] 无法执行", failed=True)
        self.assertNotIn("扔掉了", self.say(event, "青椒扔掉了。"))

    def test_trip_clock_survives_across_turns_but_not_arrival(self):
        event, _ = self.turn("回南湾取车吧", auto=False)
        self.at(17,55,6)
        self.feed(event, "world_go", {"by":"walk","place":"bay"}, TRIP)
        self.at(17,56,12)
        later, _ = self.turn("还有多久？", auto=False)
        for phrase in ("一分钟就摸到车了。", "一分钟就能取到车了。"):
            self.assertIn("18:08", self.say(later, phrase))
        for phrase in ("再等一分钟就能煮好。", "一分钟就能到家？", "明天一分钟就到家。"):
            self.assertEqual(self.say(later, phrase), phrase)
        self.feed(later, "world_now", {}, "11-25 周三 17:56 · 晴 3°C\n你在：海边·南湾")
        self.assertNotIn("trip", ledger_for(self.plugin).evidence.packet((), self.clock))

    def test_successful_payment_is_neither_a_menu_nor_an_inventory(self):
        event, _ = self.turn("看看粉条和白菜买到了吗", auto=False)
        self.at(18,12,19)
        self.feed(event, "world_do", dict(id="cabbage"), CABBAGE)
        self.at(18,26,3)
        self.feed(event, "world_do", dict(id="noodles"), "[E_RULE] 未知商品", failed=True)
        for draft in ("粉条早翻着了，挑的宽粉。", "粉条找到了，细的粗的都有，我挑了宽粉，炖着更挂汤。"):
            reply = self.say(event, draft)
            self.assertNotRegex(reply, "翻着了|找到了|挑的|挑了|都有")
            self.assertIn("宽粉", reply)
        answer = self.say(event, "还差一颗大白菜。")
        self.assertRegex(answer,"历史购买.*大白菜")
        self.assertNotIn("还差", answer)
        for draft in ("还想再买一颗大白菜。", "大白菜都吃完了。", "要是找到了粉条，我想试试。", "爸爸买了宽粉。"):
            self.assertEqual(self.say(event, draft), draft)
        self.feed(event, "world_do", dict(id="cabbage"), CABBAGE.replace("370", "362"))
        self.assertEqual(self.say(event, "又买了一颗大白菜。"), "又买了一颗大白菜。")

    def test_offered_is_not_paid_and_preview_is_not_movement(self):
        event, _ = self.turn("看看有啥", auto=False)
        self.at(17,55,8)
        self.feed(event, "world_go", dict(place="bay"), TRIP)
        self.feed(event, "world_now", {}, "11-25 周三 17:55 · 晴 3°C\n你在：超市\n能买（world_do）：\n"
                  "· 宽粉 noodles —— 10 贝\n· 香油 oil —— 卖完了")
        evidence = ledger_for(self.plugin).evidence
        self.assertEqual(evidence.packet((), self.clock), {"offered":["宽粉"]})
        reply=self.say(event, "我买了宽粉。")
        self.assertRegex(reply,"商品在售.*宽粉.*购买没有确认")
        self.assertNotIn("我买了",reply)
        self.assertNotIn("offered", evidence.packet((), self.clock + 100))
        self.assertNotIn("offered", evidence.packet((), self.clock, cutoff=self.clock))

    def test_radio_preserves_personal_ideas_owner_words_and_schedule(self):
        self.at(19,42,26)
        event, _ = self.turn("听听广播吧", auto=False)
        self.feed(event, "world_do", dict(id="radio"), RADIO)
        self.at(19,49,49)
        body = self.say(event, "广播里说到小元宝饺子，我一下来精神了——捏成元宝样，是不是讨个好彩头？")
        self.assertRegex(body,"个人联想.*小元宝饺子")
        self.assertIn("是不是讨个好彩头？", body)
        self.assertIn("20:00", self.say(event, "广播里热线还在响，我有点困了。"))
        warning = "天黑路滑那句我记下了，你说得对，明儿出门我走慢点。"
        self.assertNotIn("你说得对", self.say(event, warning))
        other, _ = self.turn("天黑路滑，小心脚下", auto=False)
        self.assertEqual(self.say(other, warning), warning)
        for draft in ("广播里说今天晴。", "广播里说到小元宝饺子了吗？", "“广播里说到饺子”是我说错了。"):
            self.assertEqual(self.say(event, draft), draft)
        self.at(20,0,13)
        self.assertNotIn("在响", self.say(event, "广播里热线还在响。"))
        self.at(21,0)
        self.assertNotIn("radio", ledger_for(self.plugin).evidence.packet((), self.clock))

    def test_no_failed_command_or_other_epoch_can_prove_a_fact(self):
        event, _ = self.turn("听听广播", auto=False)
        self.feed(event, "world_do", dict(id="radio"), RADIO, failed=True)
        self.feed(event, "world_do", dict(id="sell-bream"), SALE, failed=True)
        self.assertFalse(event.get_extra("dafeiyu_confirmed_sale"))
        self.assertFalse(ledger_for(self.plugin).evidence.packet((), self.clock))
        self.feed(event, "world_do", dict(id="sell-bream"), SALE)
        self.assertEqual(event.get_extra("dafeiyu_confirmed_sale"), ("黑鲷",46))
        self.feed(event, "world_do", dict(id="radio"), RADIO)
        later, _ = self.turn("聊点别的", auto=False)
        later.set_extra("dafeiyu_context_epoch", 999)
        self.say(later, "好呀。")
        self.assertFalse(ledger_for(self.plugin).evidence.packet((), self.clock))


class Shares(unittest.TestCase):
    def test_same_sale_different_channels_keeps_the_fresh_comment(self):
        history = [continuity.Said(400, "我在海鲜排档卖了 1 条黑鲷，得到 46 贝，现在有 378 贝\n"
                                  "钱包到三百七十八了\n我正走回南湾取车，十二分钟后骑上就回家", "fishworld")]
        draft = "黑鲷卖了四十六贝，钱包三百七十八\n这条比鲈鱼有面子\n我正往南湾取车，到了就骑回家弄口热的"
        self.assertEqual(continuity.fresh_text(draft, history, now=411), "这条比鲈鱼有面子\n到了就骑回家弄口热的")
        self.assertIn("四十六", continuity.fresh_text(draft, history, now=411, new_sale=("黑鲷",46)))
        self.assertNotIn("四十六", continuity.fresh_text(draft, history, now=411, new_sale=("鲈鱼",32)))
        self.assertIn("四十七", continuity.fresh_text(draft.replace("六贝", "七贝"), history, now=411))

    def test_no_gap_owner_question_or_topic_quota(self):
        old = "广播里热线还在响，我这眼皮已经开始打架了。沙发太软，坐下去就不想起来。"
        history = [continuity.Said(1000, old, "spontaneous")]
        draft = "广播里热线还在响，我这眼皮已经开始打架了\n沙发太软，一坐下去就不想挪\n锅里那点热气也散了，屋里只剩收音机的声"
        self.assertEqual(continuity.fresh_text(draft, history, now=1624), "锅里那点热气也散了，屋里只剩收音机的声")
        for text in ("广播里换了首歌，我又醒了。", "爸爸，你听过这个节目吗？", "我还想接着聊沙发呀！"):
            self.assertEqual(continuity.fresh_text(text, history, now=1000), text)
        self.assertEqual(continuity.fresh_text(old, history, now=1000, direct=True), old)


class Initiative(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = initiative.InitiativeProgress.asyncSetUp
    initiative_fixture = initiative.InitiativeProgress.initiative_fixture
    iso = initiative.InitiativeProgress.iso
    fetch = initiative.InitiativeProgress.fetch

    async def model(self, **kw):
        packet=json.loads(kw["prompt"])
        if "事实组" in packet:
            self.assertIsNone(kw["func_tool"])
            self.assertEqual(packet["事实组"][0]["主题"],"个人联想")
            return NS(completion_text=json.dumps({"parts":["脑袋里蹦出来个小元宝饺子"]}))
        if draft := packet.get("draft"):
            self.draft = draft
        return await initiative.InitiativeProgress.model(self, **kw)

    async def test_real_author_review_and_dispatch_keep_own_association(self):
        self.draft = "广播里说到小元宝饺子，我一下来精神了！捏成元宝样是不是很可爱？"
        evidence = verified.Evidence()
        evidence.observe("world_do", {"id":"radio"}, RADIO, self.now - 10)
        self.controller.world_receipts = NS(scope=(initiative.SESSION, "scope", 1), evidence=evidence, expenses=[])
        await self.engine.tick_semantic()
        self.assertIn("radio", self.packets[0]["timing"]["world"]["verified"])
        self.assertIn("radio", self.packets[1]["materials"]["world"]["verified"])
        self.send.assert_awaited_once()
        delivered = self.send.await_args.args[1].chain[0].text
        self.assertIn("脑袋里蹦出来个小元宝饺子",delivered)
        self.assertNotIn("⟦",delivered)
        self.assertIn("是不是很可爱？", delivered)
        self.assertNotIn("广播里说", delivered)


if __name__ == "__main__":
    unittest.main()
