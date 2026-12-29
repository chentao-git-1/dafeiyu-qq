"""Private media turns and speaker attribution at the native hooks, with no external transports."""
import asyncio
import copy
import json
from pathlib import Path
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import test_cognition as base
from data.plugins.astrbot_plugin_fishworld.core import wake_prompt
from data.plugins.dafeiyu_companion import conversation_evidence as speakers
from data.plugins.dafeiyu_companion import spontaneous
from data.plugins.dafeiyu_dialogue import photo_reply
from data.plugins.dafeiyu_dialogue.provider_contract import ProviderContracts
from astrbot.core.agent.message import Message,AssistantMessageSegment,ToolCallMessageSegment
from astrbot.core.provider.entities import ToolCallsResult
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.pipeline.process_stage.method.agent_sub_stages import internal

f=base.fixture
RESULT={"status":"sent","presentation":"story_photo","production":"generated_image","generated":True,"delivery":"sent"}
WAKE=wake_prompt([{"item":{"kind":"done","t":200,"time":"19:03","from":None,"text":"吃白米饭结束了"}}])
NOTICE=ToolLoopAgentRunner.FOLLOW_UP_NOTICE_TEMPLATE


def history(note=None,kind="sent"):
    sent=json.dumps(dict(RESULT,status=kind),ensure_ascii=False)
    if note is not None:sent+=NOTICE.format(follow_up_lines=note)
    return [{"role":"user","content":"我想看看你"},
            {"role":"assistant","content":None,"tool_calls":[{"id":"draw_1","type":"function","function":{"name":"dafeiyu_draw","arguments":"{}"}}]},
            {"role":"tool","content":sent,"tool_call_id":"draw_1"}]


def wake_event():
    e=f.event(WAKE);e.message_obj.message_id="fishworld_"+"a"*32;e.set_extra("fishworld_wake_id","b"*32)
    return e


class PictureHooks(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=f.NativeHooks.asyncSetUp
    async def asyncTearDown(self):
        await self.plugin.terminate()
        await f.NativeHooks.asyncTearDown(self)

    async def ready(self,words,contexts):
        self.plugin.config.update(generation_contract=True,learning_v2=True,chat_model_verification=False,response_review="off")
        e=f.event(words);e.message_obj.message_id="817213"
        req=f.ProviderRequest(prompt=words,contexts=copy.deepcopy(contexts),system_prompt="trusted operator seed")
        self.context.get_using_provider_async=AsyncMock(return_value=NS(text_chat=AsyncMock()))
        await f.NativeHooks.run_hooks(self,e,req)
        return e,req

    async def test_legacy_image_ack_recovers_to_delivered_real_history(self):
        rows=history("1. "+WAKE)
        e,req=await self.ready("可以的",rows)
        self.assertTrue(e.get_extra(photo_reply.PRIOR));self.assertNotIn("[SYSTEM NOTICE]",req.contexts[-2]["content"])
        self.assertEqual(req.contexts[-1],{"role":"assistant","content":"[图片]"})
        self.assertIn("[SYSTEM NOTICE]",rows[-1]["content"])
        self.assertNotIn("吃白米饭结束了",req.system_prompt)
        self.enterContext(patch.object(self.plugin,'current_dialogue',return_value=self.plugin))
        voice=AsyncMock(side_effect=[NS(completion_text=json.dumps({"parts":[s]}))
                                     for s in ("那张你也喜欢呀？","我还挺喜欢这张的。")])
        req._dafeiyu_word_provider=NS(text_chat=voice)
        for raw,wanted in (("", "那张你也喜欢呀？"),("嘿嘿，谢谢呀。","嘿嘿，谢谢呀。"),("{broken","我还挺喜欢这张的。")):
            e.set_extra("dafeiyu_generation_final_text",None)
            response=NS(completion_text=raw,tools_call_name=[])
            await self.plugin.review_response(e,response)
            self.assertEqual(response.completion_text,wanted);self.assertTrue(e.get_extra("dafeiyu_generation_valid"))
        self.assertEqual(voice.await_count,2)
        self.assertIsNone(voice.await_args.kwargs['func_tool'])
        self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited();e.send.assert_not_awaited()
        self.assertEqual(self.natural.exchange_store().count(),0)
        e.set_extra("dafeiyu_confirmed_delivery",[dict(kind="reply",text=response.completion_text,at=base.time.time())])
        await self.natural.remember_delivered_reply(e)
        self.assertEqual(self.natural.exchange_store().count(),1)

    async def test_three_consecutive_acknowledgements_advance_the_conversation(self):
        rows=history("1. "+WAKE)
        for idx,draft in enumerate(("",'{"reply":"那就好。"}',"嘿嘿。")):
            e,req=await self.ready("可以的",rows)
            self.enterContext(patch.object(self.plugin,'current_dialogue',return_value=self.plugin))
            voice=AsyncMock(return_value=NS(completion_text=json.dumps({"parts":["这张倒是合你眼缘呀。"]})))
            req._dafeiyu_word_provider=NS(text_chat=voice)
            response=NS(completion_text=draft,tools_call_name=[])
            await self.plugin.review_response(e,response)
            self.assertTrue(e.get_extra("dafeiyu_generation_valid"))
            self.assertEqual(response.completion_text,("这张倒是合你眼缘呀。","那就好。","嘿嘿。")[idx])
            self.assertEqual(voice.await_count,int(idx==0))
            rows=req.contexts+[dict(role="user",content="可以的"),dict(role="assistant",content=response.completion_text)]
            self.assertEqual(sum(r.get("content")=="可以的" for r in rows),idx+1)
            self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited()
        other,_=await self.ready("我打算去吃饭",rows+[dict(role="user",content="明天呢？"),dict(role="assistant",content="明天你想做什么？")])
        self.assertFalse(other.get_extra(photo_reply.REACTION))

    async def test_new_image_turn_ends_with_media_only_in_native_storage(self):
        event,req=await self.ready("我想看看你",[])
        event.set_extra("dafeiyu_image_result",RESULT)
        event.set_extra("dafeiyu_confirmed_delivery",[dict(kind="reply",text="",media_types=["image"])])
        response=NS(completion_text="还在画",tools_call_name=[],role="assistant")
        await self.plugin.review_response(event,response)
        self.assertEqual(response.completion_text,"")
        rows=[Message(**m) for m in history()]+[Message(role="assistant",content="还在画")]
        run=NS(messages=rows);await self.plugin.save_native_context(event,run,response)
        self.assertEqual(run.messages[-1].content,"[图片]")
        manager=NS(update_conversation=AsyncMock())
        req.conversation=NS(cid="current")
        # The native tool runner appends this receipt before asking for its final text.
        native_call,native_result=history()[1:]
        req.append_tool_calls_result(ToolCallsResult(AssistantMessageSegment(**native_call),
                                                      [ToolCallMessageSegment(**native_result)]))
        await internal.InternalAgentSubStage._save_to_history(NS(conv_manager=manager),event,req,response,run.messages,None)
        saved=manager.update_conversation.await_args.kwargs["history"]
        self.assertEqual(saved[-1]["content"],"[图片]");self.assertNotIn("还在画",str(saved))
        e2,_=await self.ready("可以的",saved);self.assertTrue(e2.get_extra(photo_reply.PRIOR))
        event.send.assert_not_awaited()

    async def test_no_repeat_draw_on_ack_but_explicit_new_picture_still_allowed(self):
        e,_=await self.ready("可以的",history())
        draw=NS(name="dafeiyu_draw");other=NS(name="world_now")
        tools=NS(tools=[draw,other],get_tool=lambda k:draw if k==draw.name else other)
        req=NS(func_tool=tools)
        photo_reply.restrict_redraw(e,req,"可以的");self.assertEqual(req.func_tool.tools,[other])
        self.assertEqual(tools.tools,[draw,other])
        req.func_tool=tools;photo_reply.restrict_redraw(e,req,"可以的，再拍一张");self.assertIs(req.func_tool,tools)

    async def test_mixed_and_pure_human_followups_survive(self):
        for note in ("1. 还想看看窗外", "1. "+WAKE+"\n2. 还想看看窗外", "1. 还想看看窗外\n2. "+WAKE):
            e,req=await self.ready("可以的",history(note))
            tool=req.contexts[-2]["content"]
            self.assertIn("还想看看窗外",tool);self.assertFalse(e.get_extra(photo_reply.PRIOR))
            self.assertNotIn("吃白米饭结束了",tool)
            photo_reply.prepare(e,req);self.assertFalse(e.get_extra(photo_reply.PRIOR))
        e,req=await self.ready("可以的",history("1. 我在引用这句话："+photo_reply.WAKE))
        self.assertIn("我在引用这句话",req.contexts[-2]["content"])

    async def test_no_picture_attribution_to_foreign_or_incomplete_calls(self):
        bad=history();bad[1]["tool_calls"][0]["function"]["name"]="world_say"
        duplicate=history();duplicate[1]["tool_calls"]*=2
        orphan=history();orphan[-1]["tool_call_id"]="unrelated"
        for rows in [history(kind="error"),bad,duplicate,orphan,history()+[dict(role="assistant",content="还有别的事吗？")],
                     [dict(role="user",content="刚才发了：[图片]")]]:
            e,req=await self.ready("可以的",rows)
            self.assertFalse(e.get_extra(photo_reply.PRIOR))
        real=f.event("取消");real.set_extra("dafeiyu_semantic_forgetting",True)
        req=NS(contexts=history());photo_reply.prepare(real,req);self.assertFalse(real.get_extra(photo_reply.PRIOR))

    async def test_other_question_has_one_tool_free_form_recovery(self):
        e,_=await self.ready("刚才那张竖图是怎么拍的？",history())
        self.plugin.provider_call=AsyncMock(return_value=base.envelope("我刚给你发了图。"))
        response=NS(completion_text="invalid",tools_call_name=[])
        await self.plugin.review_response(e,response)
        self.assertTrue(e.get_extra("dafeiyu_generation_valid"));self.plugin.provider_call.assert_awaited_once()
        packet=json.loads(self.plugin.provider_call.await_args.args[1])
        self.assertIn("上轮QQ回执",packet);self.assertEqual(packet["human"],e.message_str)
        self.assertIsNone(e.get_extra("fishworld_plan_change"))
        self.assertFalse(e.get_extra("dafeiyu_learning_pending"))

    async def test_normal_valid_draft_keeps_its_own_voice(self):
        e,_=await self.ready("可以的",history())
        response=NS(completion_text=base.envelope("那我收下这句夸啦。"),tools_call_name=[])
        await self.plugin.review_response(e,response)
        self.assertEqual(response.completion_text,"那我收下这句夸啦。")
        self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited()


class NativeQueue(unittest.IsolatedAsyncioTestCase):
    async def test_wake_and_owner_reach_separate_native_turns(self):
        from astrbot.core.pipeline.process_stage import follow_up
        owner=f.event("看看窗边");wake=wake_event();calls=[]
        def ordinary(*,message_text):calls.append(message_text);return None
        runner=NS(run_context=NS(context=NS(event=owner)),follow_up=ordinary)
        prior=internal.try_capture_follow_up;binding=ProviderContracts()
        try:
            binding.install_runner()
            follow_up._ACTIVE_AGENT_RUNNERS[owner.unified_msg_origin]=runner
            self.assertIsNone(internal.try_capture_follow_up(wake));self.assertEqual(calls,[])
            runner.run_context.context.event=wake
            self.assertIsNone(internal.try_capture_follow_up(owner));self.assertEqual(calls,[])
            runner.run_context.context.event=owner
            quoted=f.event(WAKE);internal.try_capture_follow_up(quoted)
            self.assertEqual(calls,[WAKE])
        finally:
            follow_up._ACTIVE_AGENT_RUNNERS.pop(owner.unified_msg_origin,None);binding.close()
        self.assertIs(internal.try_capture_follow_up,prior)


class ConversationOwner(unittest.IsolatedAsyncioTestCase):
    async def test_bad_reviewer_results_fall_back_then_recover_without_bypassing_review(self):
        engine = spontaneous.InitiativeEngine(NS(context=None), None)
        engine.review_provider = "dedicated"
        controller = NS(metered_provider=lambda provider, kind: provider)
        responses = iter([ValueError(), ValueError(), False, True])
        async def review(provider, *args):
            if provider == "session":
                return False
            result = next(responses)
            if isinstance(result, Exception):
                raise result
            return result
        with (patch.object(spontaneous, "review_initiative", side_effect=review) as judge,
              patch.object(spontaneous, "time", Mock(monotonic=Mock(return_value=1000))) as clock):
            for _ in range(3):
                self.assertFalse(await engine.review("session", {}, "一条草稿", [], [], controller))
            self.assertEqual([call.args[0] for call in judge.await_args_list],
                             ["dedicated", "session", "dedicated", "session", "session"])
            clock.monotonic.return_value += 601
            self.assertFalse(await engine.review("session", {}, "另一条草稿", [], [], controller))
            self.assertTrue(await engine.review("session", {}, "再一条草稿", [], [], controller))
            self.assertEqual([call.args[0] for call in judge.await_args_list[-2:]], ["dedicated", "dedicated"])

    def source(self,human,reply):
        return dict(kind="conversation",id="conversation:abc",day="2026-11-25",evidence=human,
                    evidence_speaker="主人，对听澜说",tinglan_reply=reply)
    def review(self,text,subject,quote):
        return json.dumps(dict(facts_supported=True,worth_sending=True,new_information=text,comparisons=[],
                  reason="本轮所说的话支持这个接续。",attribution={"subject":subject,"owner_quote":quote}),ensure_ascii=False)

    async def test_chase_for_tinglans_own_plan_rejected_before_send(self):
        source=self.source("你出吃点东西吧","我把外套穿上，去看看楼下小馆子。")
        mock=NS(text_chat=AsyncMock())
        self.assertFalse(await speakers.review_initiative(mock,source,"爸，外套穿上是真出门了？点好了跟我说一声。",[],[]))
        mock.text_chat.assert_not_awaited()
        text="我记着你刚才的关心。"
        mock.text_chat.return_value=NS(completion_text=self.review(text,"tinglan",""))
        self.assertTrue(await speakers.review_initiative(mock,source,text,[],[]))
        self.assertIn("attribution",mock.text_chat.await_args.kwargs["system_prompt"])

    async def test_accepts_genuine_owner_plans_and_rejects_false_quotes(self):
        text="爸，面试还顺利吗？"
        source=self.source("我下午去面试","好，我一会儿去买菜。")
        for quote,expected in [("我下午去面试",True),("我一会儿去买菜",False),("我",False)]:
            self.assertEqual(speakers.verdict(self.review(text,"owner_action",quote),source,text,[]),expected)
        source=self.source("她说“我下午去面试”","我给你讲讲。")
        self.assertFalse(speakers.verdict(self.review(text,"owner_action","我下午去面试"),source,text,[]))
        source=self.source("你出门吃点东西，我下午去面试。","我一会儿出门。")
        self.assertTrue(speakers.verdict(self.review(text,"owner_action","我下午去面试"),source,text,[]))

    async def test_recent_turns_are_attributed_and_private(self):
        def item(owner,uid,human,reply,origin="qq:private"):
            return NS(id="exchange:"+uid,kind="exchange",origin=origin,owner=owner,recorded_at=2,
                      text=json.dumps({"human":human,"reply":reply},ensure_ascii=False))
        rows=[item("owner","1","你去吃饭吧","我打算穿外套"),item("other","2","不是这个人","无"),
              item("owner","3","别的群","无","qq:group"),item("owner","4",photo_reply.WAKE,"后台")]
        recent=speakers.recent_interactions(rows,"owner","qq:private")
        self.assertEqual([(v["主人原话"],v["听澜当时的回复"]) for v in recent],[("你去吃饭吧","我打算穿外套")])


if __name__=="__main__":unittest.main(argv=["qq_followup"])
