"""Replay FishWorld's native speech receipts and the private QQ response checkpoints."""
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, TestCase, main
from unittest.mock import AsyncMock, patch

import test_autonomous_actions as native
from data.plugins.dafeiyu_dialogue import action_continuity as action, fact_check, speech_receipt as speech
from data.plugins.dafeiyu_dialogue.main import Dialogue


CONTACTS = ("楠枝#9103", "阿澄#9999")
GO = "16:52 从东操场出发，我步行送她回银杏里，17:03 到，她跟着我一起走。"
CLAIM = "我刚跟她说现在就走。"
PENDING = "对方已经在当前结伴名单里，本次没有重复邀请。"


class SpeechReceipts(TestCase):
    def setUp(self):
        self.turn = {"human": "现在就去吧", "previous": "楠枝就在你旁边"}

    def finish(self, name="楠枝#9103", words="我不绕圈了，现在就走，送你到银杏里楼下。", result=None):
        args = {"fish": name, "text": words}
        speech.begin(self.turn, args)
        speech.finish(self.turn, args, result if result is not None else native.native.result("已说出，楠枝现在就能听到。"))

    def say(self, draft):
        return speech.wording(self.turn, draft, CONTACTS)

    def test_skip_only_removes_new_speech_claim(self):
        self.finish(result=action.local_note(PENDING))
        answer = self.say("好，"+CLAIM+"\n"+GO)
        self.assertNotIn(CLAIM, answer)
        self.assertIn("发送没有成功", answer)
        self.assertIn(GO, answer)
        for untouched in ("我等会儿跟她说。", "我这就跟她说现在就走。", "我没跟她说过。", "昨天下午我跟她说过这件事。", "我刚跟你说现在就走。",
                          "她刚跟我说现在就走。", "以前，我跟她说了要早点回家。", "我跟她说过那天发生的事。", "我跟她说一声再出发。",
                          "如果要改时间，我刚跟她说的话还算数吗？", "你问：“我刚跟她说现在就走？”"):
            self.assertEqual(self.say(untouched),untouched)
        for claim in ("我刚告诉她现在就走。","我已经发消息给她了。","我告诉她了。","我刚刚问过她要去哪儿。"):
            self.assertNotEqual(self.say(claim),claim)

    def test_ambiguous_transport_and_mixed_outcomes(self):
        self.finish(result=action.local_note("这次邀请没有收到回执，可能已送出。"))
        self.finish(result=action.local_note(PENDING))
        self.assertIn("送达情况不明",self.say(CLAIM))
        self.finish()
        self.assertEqual(self.say(CLAIM),CLAIM)
        self.turn["speech_receipts"].clear()
        self.finish(result=native.native.result("已说出。",True))
        self.assertIn("送达情况不明",self.say(CLAIM))
        self.finish(result=native.native.result("[E_RULE] 已经不能这样做了",True))
        self.assertIn("送达情况不明",self.say(CLAIM))

    def test_recipient_and_words_both_have_to_match(self):
        self.finish(result=action.local_note(PENDING))
        self.finish(name="阿澄#9999",words="现在就走。")
        self.assertIn("发送没有成功",self.say(CLAIM))
        confirmed = "我刚跟阿澄说现在就走。"
        self.assertEqual(self.say(confirmed),confirmed)
        confirmed = "我刚告诉阿澄现在就走。"
        self.assertEqual(self.say(confirmed),confirmed)
        self.finish(words="等吃完饭再走。",result=native.native.result("消息已送到。"))
        self.assertIn("发送没有成功",self.say(CLAIM))
        confirmed = "我刚跟她说等吃完饭再走。"
        self.assertEqual(self.say(confirmed),confirmed)
        confirmed = "我刚刚给她发消息说等吃完饭再走。"
        self.assertEqual(self.say(confirmed),confirmed)
        self.assertNotIn("陪她过夜",self.say("我刚跟她说要陪她过夜。"))
        self.finish(words="我不想现在就走。")
        self.assertIn("发送没有成功",self.say(CLAIM))

    def test_only_moves_and_previous_turns_do_not_prove_new_speech(self):
        self.finish()
        new = {"speech_check_movement":True,"previous":"刚提到楠枝","human":"走吧"}
        out = speech.wording(new,CLAIM+GO,CONTACTS)
        self.assertNotIn(CLAIM,out)
        self.assertIn(GO,out)
        self.assertEqual(speech.wording({},CLAIM,CONTACTS),CLAIM)
        self.assertEqual(speech.wording(dict(new,auto=True),CLAIM,CONTACTS),CLAIM)

    def test_confirmed_walk_answers_go_but_is_not_a_delivery_ack(self):
        self.finish(result=action.local_note(PENDING))
        self.turn["speech_check_movement"]=True
        self.assertEqual(self.say("好，"+CLAIM+"\n"+GO),"好。\n"+GO)
        self.assertEqual(self.say(CLAIM+"\n"+GO),GO)
        self.turn["human"]="你跟她说现在就走了吗？"
        self.assertIn("发送没有成功",self.say(CLAIM+"\n"+GO))
        self.turn["human"]="你转告楠枝一声，再出发吧"
        self.assertIn("发送没有成功",self.say(CLAIM+"\n"+GO))
        self.turn["human"]="现在就去吧"
        self.assertIn("发送没有成功",self.say(CLAIM))

    def test_only_native_delivery_and_exact_id_are_positive(self):
        local = {"_meta":{action.LOCAL:True},"content":[{"type":"text","text":"已说出。"}]}
        self.finish(name="#9103",result=local)
        self.assertIn("发送没有成功", self.say("我刚告诉楠枝现在就走。"))
        self.finish(name="#9103",result=native.native.result("好的。\n> 已说出。"))
        self.assertIn("送达情况不明",self.say(CLAIM))
        self.finish(name="#9103",result=native.native.result("已说出。\n—— 现在 16:52 · 在东操场"))
        self.assertEqual(self.say(CLAIM), CLAIM)

    def test_parallel_same_words_and_missing_result_remain_separate(self):
        args={"fish":"#9103","text":"这就出发。"}
        other=args.copy()
        speech.begin(self.turn,args);speech.begin(self.turn,other)
        speech.finish(self.turn,other,action.local_note(PENDING))
        self.assertIn("送达情况不明",self.say(CLAIM))
        speech.finish(self.turn,args,native.native.result("消息已送到。"))
        self.assertEqual(self.say(CLAIM),CLAIM)


class Execution(IsolatedAsyncioTestCase):
    asyncSetUp = native.RequestHooks.asyncSetUp
    asyncTearDown = native.RequestHooks.asyncTearDown
    run_hooks = native.RequestHooks.run_hooks

    async def test_real_skipped_invite_is_silent_but_qq_movement_stays(self):
        f=native.base.fixture
        event=f.event("现在就去吧")
        fish=NS(config={},store=NS(data=dict(key_hash="fixture",talk_at=dict.fromkeys(CONTACTS,1),
                   binding=dict(umo=event.unified_msg_origin,group_id="",sender_id=str(event.get_sender_id())))))
        registered=self.context.get_registered_star
        self.context.get_registered_star=lambda n: (NS(activated=True,star_cls=fish) if n=="astrbot_plugin_fishworld" else
                                                    NS(activated=True,star_cls=self.plugin) if n=="dafeiyu_dialogue" else registered(n))
        self.context.get_using_provider_async=AsyncMock(return_value=NS(text_chat=AsyncMock()))
        self.plugin.config.update(generation_contract=True,chat_model_verification=False,response_review="off")
        world=native.Transport()
        tools=native.ToolSet()
        for name,keys in (("world_say",("fish","text","invite")),("world_go",("place","by"))):
            props={key:{"type":"boolean" if key=="invite" else "string"} for key in keys}
            tools.add_tool(native.MCPTool(native.Tool(name=name,description=name,inputSchema={"type":"object","properties":props}),world,"fish-world"))
        req=f.ProviderRequest(prompt=event.message_str,system_prompt="fixture",func_tool=tools)
        with patch.object(self.plugin.provider_contracts,"install",return_value=True):
            await self.run_hooks(event,req)
        with patch.object(action,"current_route",AsyncMock(return_value={"text":"东操场","kind":"place","crew":["楠枝#9103"]})):
            say=req.func_tool.get_tool("world_say")
            args=dict(fish="楠枝#9103",text="我不绕圈了，现在就走，送你到银杏里楼下。",invite=True)
            await self.plugin.review_tool_message(event,say,args)
            ctx=native.ContextWrapper(context=NS(event=event),tool_call_timeout=5)
            result=[out async for out in native.FunctionToolExecutor.execute(say,ctx,**args)][0]
            self.assertTrue(action.is_local(result)); self.assertEqual(world.calls,[])
            await self.plugin.collect_tool_evidence(event,say,args,result)
        self.assertFalse(event.get_extra("dafeiyu_dialogue_tool_evidence"))
        text=CLAIM+"\n"+GO
        self.assertIn(GO,await fact_check.wording(self.plugin,event,text))
        msg={"messages":[{"type":"plain","text":CLAIM},{"type":"plain","text":"已经出发了。"}]}
        await self.plugin.review_tool_message(event,NS(name="send_message_to_user"),msg)
        self.assertNotIn("刚跟她说",msg["messages"][0]["text"]);self.assertIn("发送没有成功",msg["messages"][0]["text"])
        response=NS(completion_text=native.base.envelope(CLAIM),tools_call_name=[])
        await self.plugin.review_response(event,response)
        self.assertIn("发送没有成功",response.completion_text)
        self.assertEqual(world.calls,[]);event.send.assert_not_awaited()


if __name__ == "__main__":
    main()
