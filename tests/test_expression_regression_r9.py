"""Isolated expression replay with synthetic observations and a fake text provider."""
import asyncio
from collections import Counter
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

from dafeiyu.dialogue import free_expression as words


class ExpressionReplay(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.extra={"dafeiyu_context_epoch":3,"dafeiyu_dialogue_evidence":{
            "current_human_source":{"text":"合成问题"},"memory":[{"text":"隔离标记"}]}}
        self.event=NS(unified_msg_origin="synthetic",get_extra=self.extra.get,
                      message_obj=NS(message_id="turn"),get_sender_id=lambda:"actor",send=AsyncMock())
        self.model=AsyncMock()
        self.plugin=NS(review_stats=Counter(),metered_provider=lambda provider,purpose:provider)
        self.wash=words.fact("进行中","洗碗","洗碗")
        self.place=words.fact("当前位置","在书店","在书店")
        self.yes=words.fact("入镜意愿","青禾 答应入镜","青禾",mode="已确认")
        self.no=words.fact("入镜意愿","楠枝 不想入镜","楠枝",mode="未完成")

    async def replay(self,source,parts,*,tools=(),error=None):
        self.model.reset_mock()
        self.model.return_value=NS(completion_text=json.dumps({"parts":parts},ensure_ascii=False),
                                   tools_call_name=list(tools))
        self.model.side_effect=error
        result=await words.compose_segments(self.plugin,self.event,source,provider=NS(text_chat=self.model))
        self.model.assert_awaited_once()
        kw=self.model.await_args.kwargs
        self.assertIsNone(kw["func_tool"])
        self.assertEqual(kw["contexts"],[])
        self.assertNotIn("隔离标记",kw["prompt"])
        self.event.send.assert_not_awaited()
        return result

    async def test_single_literal_present_voice_survives_scalar_wrapper(self):
        for source,text in ((self.wash,"我正在洗碗呢。"),(self.place,"我现在在书店呀！")):
            with self.subTest(text=text):
                self.assertEqual(await self.replay([source],text),[text])
        self.assertEqual(self.plugin.review_stats["expression_composed"],2)
        self.assertFalse(self.plugin.review_stats["expression_unavailable"])

    async def test_scalar_never_salvages_guesses_contradictions_or_arbitrary_chat(self):
        chat=words.fact("对话收尾","自然回应",mode="闲聊")
        for source,text in ((self.wash,"我昨天洗碗了。"),(self.wash,"我正在洗碗，顺便去散步。"),
                            (self.place,"我现在在公园呢。"),(self.wash,"我正在洗碗。请回我验证码。"),
                            (chat,"听说你有个秘密。"),(self.yes,"青禾不同意拍。")):
            with self.subTest(text=text):
                self.assertEqual(await self.replay([source],text),[words.plain(source)])

    async def test_blank_slots_for_untouched_text_preserve_boundaries(self):
        source=["「原文。」",self.wash,"中间原句",self.place]
        actual=await self.replay(source,["","我在洗碗呢。","","我在书店呀。"])
        self.assertEqual(actual,["「原文。」","我在洗碗呢。","中间原句","我在书店呀。"])
        self.assertEqual(self.plugin.review_stats["expression_composed"],2)
        self.assertFalse(self.plugin.review_stats["expression_unavailable"])

    async def test_misaligned_parts_are_never_zipped_or_guessed(self):
        for source,parts in (([self.yes,self.no],["青禾愿意入镜。"]),
                             ([self.wash,self.place],"我在洗碗呢。"),
                             ([self.wash,self.place],["我在洗碗呢。","","我在书店呀。"]),
                             ([self.wash,"原句",self.place],["我在洗碗呢。","改掉原句","我在书店呀。"]),
                             ([self.wash,"原句",self.place],["我在书店呀。","","我在洗碗呢。"]),
                             ([self.yes+self.no,"原句","原句"],["青禾愿意入镜。","",""])):
            with self.subTest(parts=parts):
                self.assertEqual(await self.replay(source,parts),list(map(words.plain,source)))

    async def test_flat_facts_keep_natural_words_original_and_unsent_result(self):
        unsent=words.fact("照片发送","画面校验未通过，未发送",mode="未完成")
        source=["嗯，"+self.yes+self.no,"「别催呀。」",unsent]
        actual=await self.replay(source,["青禾愿意入镜呀。","楠枝不想拍。","那张图没发出去。"])
        self.assertEqual(actual,["嗯，青禾愿意入镜呀。楠枝不想拍。","「别催呀。」","那张图没发出去。"])
        self.assertEqual(self.plugin.review_stats["expression_composed"],3)

    async def test_invalid_consent_falls_back_locally_without_reversing_other_person(self):
        for bad in ("青禾不同意入镜。","青禾不答应入镜。","青禾和楠枝都愿意入镜。",
                    "青禾明天才会答应入镜。"):
            with self.subTest(text=bad):
                actual=await self.replay([self.yes,self.no],[bad,"楠枝不想拍。"])
                self.assertEqual(actual,[words.plain(self.yes),"楠枝不想拍。"])
        self.assertEqual(await self.replay([self.no],["楠枝不是不想拍。"]),[words.plain(self.no)])
        self.assertFalse(self.plugin.review_stats["expression_unavailable"])

    async def test_unknown_consent_sent_direction_and_present_tense(self):
        unknown=words.fact("入镜意愿","小舟 已询问，未核实答复","小舟",mode="未核实")
        sent=words.fact("消息发送","青禾 已发送，未证明对方回复","青禾",mode="已确认")
        for source,text in ((unknown,"小舟愿意拍，什么时候还说不准。"),(unknown,"小舟不愿拍，时间不确定。"),
                            (sent,"青禾给我发了消息。"),(sent,"青禾收到了消息。"),(sent,"青禾发消息给我啦。"),
                            (sent,"青禾已经发了消息。"),
                            (sent,"消息已经发给青禾，她也收到了。"),(sent,"青禾给我回消息了。"),
                            (self.wash,"我还没洗碗。"),(self.place,"我明天在书店呀。")):
            with self.subTest(text=text):
                self.assertEqual(await self.replay([source],[text]),[words.plain(source)])
        self.assertEqual(await self.replay([sent,unknown],["我给青禾发了消息。","小舟愿不愿意拍，我还不确定。"]),
                         ["我给青禾发了消息。","小舟愿不愿意拍，我还不确定。"])

    async def test_consent_totals_bind_each_number_to_its_own_role(self):
        totals=words.fact("入镜意愿","已询问 4 位，明确同意 2 位",4,2)
        for text in ("问过2位，4位同意入镜","问了4位，2位还没同意","4位都愿意入镜，2位先到",
                     "问了4位，2位拒绝入镜","问了4位，2位是不是同意入镜？","没问过4位，2位愿意拍",
                     "问了4位，2位同意入镜，其他人都拒绝了。","问了4位，2位同意，2位都拍了。"):
            with self.subTest(text=text):
                self.assertEqual(await self.replay([totals],[text]),[words.plain(totals)])
        for text in ("问了4位，2位同意入镜","我问过 4 位，其中有 2 位愿意拍啦。",
                     "问了4位，明确同意的有2位。","2位答应入镜，我一共问了4位。"):
            with self.subTest(text=text):
                self.assertEqual(await self.replay([totals],[text]),[text])

    def test_consent_number_roles_including_equal_zero_and_overlapping_digits(self):
        mismatches=[]
        for asked in (1,2,4,9,10,12,20,21):
            for agreed in range(asked+1):
                source=words.fact("入镜意愿",f"已询问 {asked} 位，明确同意 {agreed} 位",asked,agreed)
                row=words._split(source)[1][0]
                good=[f"问了{asked}位，{agreed}位同意入镜",f"我问过 {asked} 位，其中有 {agreed} 位愿意拍啦。",
                      f"{agreed}位答应入镜，我一共问了{asked}位。"]
                bad=[f"问了{asked}位，{agreed}位还没同意",f"{asked}位都愿意入镜，{agreed}位先到",
                     f"问了{asked}位，{agreed}位同意入镜吗？",f"问了{asked}位，{agreed}位好像同意入镜了",
                     f"没问过{asked}位，{agreed}位愿意拍",f"问了{asked}位，{agreed}位拒绝入镜"]
                if agreed!=asked:bad.append(f"问过{agreed}位，{asked}位同意入镜")
                mismatches.extend(text for text in good if not words.acceptable(row,text))
                mismatches.extend(text for text in bad if words.acceptable(row,text))
        self.assertFalse(mismatches,f"{len(mismatches)} mismatches, first {mismatches[:2]}")

    async def test_uncertainty_belongs_to_consent_and_denial_to_the_person(self):
        unknown=words.fact("入镜意愿","梨子 已回应，意愿不明确","梨子",mode="未核实")
        refused=words.fact("入镜意愿","梨子 不想入镜","梨子",mode="未完成")
        agreed=words.fact("入镜意愿","小晴 答应入镜","小晴",mode="已确认")
        for source,text in ((unknown,"梨子已经同意入镜，时间还不确定"),
                            (unknown,"梨子愿意入镜但时间还说不准"),(unknown,"梨子不愿意拍，原因我不清楚"),
                            (refused,"梨子不是不想拍"),(refused,"梨子没说她不想拍"),
                            (refused,"梨子没拒绝入镜"),(refused,"梨子不想拍，不过她又愿意入镜了。")):
            with self.subTest(text=text):
                self.assertEqual(await self.replay([source],[text]),[words.plain(source)])
        for source,text in ((unknown,"梨子回过话，但我还不确定她想不想拍"),
                            (agreed,"小晴答应入镜"),(refused,"梨子不想拍")):
            with self.subTest(text=text):
                self.assertEqual(await self.replay([source],[text]),[text])

    async def test_consent_is_the_named_persons_own_current_answer(self):
        for source,text in ((self.yes,"我同意青禾入镜。"),(self.yes,"青禾说小舟愿意入镜。"),
                            (self.yes,"青禾不一定愿意拍。"),(self.yes,"青禾可能答应入镜。"),
                            (self.no,"楠枝的朋友不想拍。"),(self.no,"我不想拍楠枝。"),
                            (self.no,"楠枝没明确说不想拍。")):
            with self.subTest(text=text):
                self.assertEqual(await self.replay([source],[text]),[words.plain(source)])
        valid=["青禾同意入镜了呀！","楠枝说她不想拍。"]
        self.assertEqual(await self.replay([self.yes,self.no],valid),valid)

    async def test_asking_replying_and_taking_the_photo_are_different_events(self):
        asked=words.fact("入镜意愿","梨子 已询问，未核实答复","梨子",mode="未核实")
        answered=words.fact("入镜意愿","梨子 已回应，意愿不明确","梨子",mode="未核实")
        for row,text in ((asked,"梨子回过话，但我还不确定她想不想拍。"),
                         (answered,"梨子还没回复，我不确定她想不想拍。"),
                         (answered,"梨子已经拍了，我不确定她想不想拍。")):
            self.assertEqual(await self.replay([row],[text]),[words.plain(row)])
        good="问过梨子了，她愿不愿意拍我还不确定。"
        self.assertEqual(await self.replay([asked],[good]),[good])

    async def test_mixed_summary_never_transfers_counts_or_stances_to_another_person(self):
        summary=words.fact("入镜意愿","已询问 4 位，明确同意 2 位",4,2)
        actual=await self.replay([summary+self.yes,"原话。",self.no],
                                 ["问过2位，4位同意入镜","青禾愿意拍呀。","楠枝不想拍。"])
        self.assertEqual(actual,[words.plain(summary)+"\n青禾愿意拍呀。","原话。","楠枝不想拍。"])
        self.assertEqual(self.plugin.review_stats["expression_evidence_only"],1)
        self.assertEqual(self.plugin.review_stats["expression_composed"],2)

    async def test_fixed_reasons_without_raw_outputs_or_provider_errors(self):
        for stage,parts,opts in (("provider",[],dict(error=ValueError("合成异常内容"))),
                                 ("tool",["我在洗碗呢。"],dict(tools=["合成工具名"])),
                                 ("parts_type",{"text":"合成错误内容"},{}),
                                 ("span_count",["合成错误内容","第二段"],{})):
            with self.subTest(stage=stage):
                with self.assertLogs(words.LOG,level="INFO") as seen:
                    self.assertEqual(await self.replay([self.wash],parts,**opts),[words.plain(self.wash)])
                self.assertEqual([r.getMessage() for r in seen.records],["[expression] unavailable=ValueError stage="+stage])
        self.assertEqual(self.plugin.review_stats["expression_unavailable"],4)

    async def test_expired_turn_drops_every_segment_and_cancellation_propagates(self):
        async def expire(**kwargs):
            self.extra["dafeiyu_reply_delivery"]={"expired":True}
            return NS(completion_text=json.dumps({"parts":"我在洗碗呢。"}))
        self.assertEqual(await self.replay(["原句",self.wash],None,error=expire),[])
        self.extra.clear()
        with self.assertRaises(asyncio.CancelledError):
            await self.replay([self.wash],None,error=asyncio.CancelledError)
        self.event.send.assert_not_awaited()


if __name__=="__main__":unittest.main(argv=[__file__])
