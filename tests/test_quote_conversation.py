"""Bound private messages exercise the recall prompt and the outgoing QQ wording."""
import unittest
from unittest.mock import patch

import test_private_handover as fixture
from data.plugins.dafeiyu_dialogue import fact_check, handovers, old_quotes
from dafeiyu.dialogue import owner_recall


class RecallIntent(unittest.TestCase):
    def test_skills_and_public_facts_are_not_requests_for_old_messages(self):
        for text in ("还记得鱼怎么钓吗？","你还记得怎么钓鱼吗","记不记得如何换鱼饵？",
                     "还记得冰箱能放几格吗","上次没学会，这次教我怎么钓鱼吧",
                     "还记得鱼世界的打工规则吗","还记得鲸鱼是鱼吗","你还记得我该怎么换车锁吗"):
            with self.subTest(text=text):
                self.assertFalse(old_quotes.intent(text))
                self.assertEqual(old_quotes.recall(text,"昨天聊了什么",[],1),{})
                self.assertTrue(old_quotes.context_first(text))

    def test_reminders_do_not_request_a_transcript(self):
        for text in ("之前和你说过呀","我之前不是跟你说过吗？","你还记得吗？","记不记得呀",
                     "我说过不要替我做决定","之前跟你说过啦，这次去海边吧"):
            with self.subTest(text=text):
                self.assertEqual(old_quotes.intent(text),"context")
                packet=old_quotes.recall(text,"名字呢",[],1)
                self.assertIs(packet["待澄清"],True)
                self.assertTrue(packet["接续当前话题"])

    def test_genuine_history_and_attributed_instructions_still_search(self):
        for text in ("昨天我提过的手帐扉页是什么？","你答应我的呢","上回去车行聊了什么",
                     "你还记得我上次教你怎么钓鱼吗","还记得我说过的钓鱼方法吗",
                     "你还记得那次咱们说的名字吗","我之前跟你说过，原话是什么？",
                     "当时你是怎么说的？","你还记得那件事吗"):
            with self.subTest(text=text):
                self.assertEqual(old_quotes.intent(text),"quotes")
                self.assertFalse(old_quotes.context_first(text))

    def test_old_clarification_never_supplies_evidence_for_an_unrelated_quote(self):
        reply="指的是哪件事？给我一个人名或话题，我好翻到那段原话。"
        self.assertFalse(old_quotes.usable_reply(reply))
        self.assertTrue(old_quotes.usable_reply("你是问取名字的事呀？"))
        self.assertFalse(old_quotes.context_first("今天去哪里？"))
        rows=[dict(human="还记得蓝白手帐吗？",reply=reply,at=1)]
        answer=old_quotes.recall("我上次说的蓝白手帐呢？","",rows,2)
        self.assertIs(answer["待澄清"],True)
        self.assertNotIn(reply,str(answer))

    def test_dated_owner_memories_keep_a_good_answer_on_the_same_subject(self):
        rows=[dict(id=1,human="还记得鱼怎么钓吗？",at=8,importance=8,facet="钓鱼",
                   reply="指的是哪件事？给我一个人名或话题，我好翻到那段原话。"),
              dict(id=2,human="抛竿之后呢？",at=9,importance=8,facet="钓鱼",reply="等四分钟再看浮漂。")]
        with patch.object(owner_recall,"_read",return_value=rows):
            results=list(owner_recall.exchange_moments(".",10,0,ids=[1,2]))
        self.assertEqual([r.item.id for r in results],["exchange:2"])
        self.assertIn("等四分钟",results[0].words)

    def test_example_quoted_text_and_privacy_opt_out(self):
        for text in ("把“你还记得那天的事吗”翻译一下","他问我「上次聊了什么」",
                     "比如你还记得我的话吗","不用查之前的聊天记录","别翻旧账，你还记得那件事吗",
                     "假设我说过这句话","忘掉我之前说的事","那回家吧","路上回消息"):
            self.assertFalse(old_quotes.intent(text),text)


class PrivateReply(unittest.IsolatedAsyncioTestCase):
    setUp=fixture.Handover.setUp
    prompt=fixture.Handover.prompt
    turn=fixture.Handover.turn
    record=fixture.Handover.record

    def tools_unchanged(self,request):
        self.assertIs(request.func_tool,self.tools)
        for name in ("world_say","dafeiyu_draw","world_history"):
            self.assertIsNotNone(request.func_tool.get_tool(name))

    async def test_fishing_question_keeps_answer_even_when_old_chats_mention_fishing(self):
        self.record("之前说过钓鱼。","我早上还在码头呢。")
        with patch.object(old_quotes,"private_rows",side_effect=AssertionError("not a history request")):
            event,src=await self.turn("还记得鱼怎么钓吗？","嗯")
            request=await self.prompt(event,src)
            self.tools_unchanged(request)
            self.assertNotIn("WORLD_HANDOVER",request.system_prompt)
            draft="先带上竿和饵，抛竿以后等四分钟再看浮漂。"
            self.assertEqual(await fact_check.wording(self.p,event,draft),draft)

    async def test_reminder_keeps_the_current_subject_and_natural_reply(self):
        self.record("你的名字怎么来的？","是取自一句诗吗？")
        with patch.object(old_quotes,"private_rows",side_effect=AssertionError("no stale pair")):
            event,src=await self.turn("之前和你说过呀","你的名字怎么来的？")
            request=await self.prompt(event,src)
            self.tools_unchanged(request)
            self.assertIn("接续当前话题",request.system_prompt)
            self.assertNotIn("我好翻到那段原话",request.system_prompt)
            for draft in ("哦，你在说我名字的来历呀。","说的是听澜这两个字吧？"):
                self.assertEqual(await fact_check.wording(self.p,event,draft),draft)

    async def test_uncertain_private_history_does_not_turn_a_field_into_a_reply(self):
        event,src=await self.turn("还记得我上次说的那棵小树吗？","好")
        request=await self.prompt(event,src)
        self.tools_unchanged(request)
        packet=event.get_extra(handovers.KEY)["packet"]
        self.assertIs(packet["已找到原话"],False)
        self.assertIs(packet["待澄清"],True)
        self.assertIn("不编细节",request.system_prompt)
        for draft in ("小树那段我有点记岔了，你说的是哪一棵呀？","你讲到小树的时候，后来发生了什么？"):
            self.assertEqual(await fact_check.wording(self.p,event,draft),draft)

    async def test_multiple_possible_topics_leave_the_choice_of_words_to_her(self):
        with patch.object(old_quotes,"recall",return_value={"可能的话题":["蓝色手帐","海边的贝壳"]}):
            event,src=await self.turn("你答应我的那件事呢？")
            request=await self.prompt(event,src)
            self.tools_unchanged(request)
            self.assertIn("蓝色手帐",request.system_prompt)
            draft="是手帐的事，还是咱在海边聊的那个？"
            self.assertEqual(await fact_check.wording(self.p,event,draft),draft)

    async def test_real_quote_still_corrects_a_conflicting_draft(self):
        self.record("我给手帐封面选了蓝白色。","这页就用蓝白色。")
        event,src=await self.turn("我之前说过手帐封面用什么颜色？")
        request=await self.prompt(event,src)
        self.tools_unchanged(request)
        self.assertIn("以前的原话",request.system_prompt)
        corrected=await fact_check.wording(self.p,event,"你说过用绿色。")
        self.assertIn("蓝白色",corrected)
        self.assertNotIn("绿色",corrected)

    async def test_private_source_revoked_before_delivery_stays_private(self):
        self.record("我给手帐封面选了蓝白色。","这页就用蓝白色。")
        event,src=await self.turn("我之前说过手帐封面用什么颜色？")
        await self.prompt(event,src)
        with patch.object(handovers,"cutoff",return_value=self.at+1):
            text=await handovers.wording(self.p,event,"你选了蓝白色。")
            self.assertNotIn("蓝白",text)

    async def test_background_wake_and_ordinary_conversation_stay_independent(self):
        event,src=await self.turn("你还记得那件事吗",signals=[])
        request=await self.prompt(event,src)
        self.tools_unchanged(request)
        self.assertNotIn("quotes",request.system_prompt)
        self.assertIsNone(await handovers.wording(self.p,event,"想去码头吹吹风。"))
        follow,source=await self.turn("走，去北堤钓鱼。","之前和你说过呀")
        request=await self.prompt(follow,source)
        self.tools_unchanged(request)
        self.assertNotIn("WORLD_HANDOVER",request.system_prompt)


if __name__=="__main__":unittest.main()
