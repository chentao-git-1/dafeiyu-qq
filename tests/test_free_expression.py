"""Exercise the actual QQ boundaries with in-memory providers and no real transports."""
import asyncio
from collections import Counter
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_cognition as base
import test_owner_followthrough as orders
from dafeiyu.dialogue import free_expression as words
from dafeiyu.dialogue.free_expression import fact, compose, compose_segments, plain
from data.plugins.dafeiyu_dialogue import action_continuity as action, photo_reply


def result(*parts):
    return NS(completion_text=json.dumps({"parts":parts},ensure_ascii=False),tools_call_name=[])


def voice(*parts):
    return NS(text_chat=AsyncMock(return_value=result(*parts)))


class Expression(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.identity=1
        self.provider=voice("我还在洗碗呢。")
        self.extra={
            "dafeiyu_context_epoch":1,
            "dafeiyu_native_request":NS(_dafeiyu_word_provider=self.provider),
            "dafeiyu_self_mood_turn":{"tone":"有点困，放松"},
            "dafeiyu_dialogue_evidence":{
                "current_human_source":{"text":"你忙什么呢？"},
                "character":{"stable_profile":{"name":"陈听澜","tone":"随性"},
                             "growth":{"global":{"tendencies":["语气轻松"]}}},
                "memory":[{"text":"别的私聊不可见"}],"tools":["world_say"]}}
        self.e=NS(unified_msg_origin="session",message_obj=NS(message_id="123"),get_extra=self.extra.get,
                  send=AsyncMock(),get_sender_id=lambda:"actor")
        self.p=NS(review_stats=Counter(),current_dialogue=lambda:self.p,
                  learning_store=lambda:NS(context_epoch=lambda:self.identity),
                  metered_provider=Mock(side_effect=lambda provider,purpose:provider))
        self.status=fact("进行中","洗碗","洗碗")

    async def say(self,text):
        return await compose(self.p,self.e,text)

    async def test_ordinary_text_and_user_quotes_do_not_create_a_request(self):
        for s in ("想说就说呀。","周五一起看海吗？\n我还惦记着海鲜排档呢。","「⟦假标签¦付款⟧」",""):
            self.assertEqual(await self.say(s),s)
        self.provider.text_chat.assert_not_awaited()
        self.assertFalse(self.p.review_stats)

    async def test_use_this_turn_voice_not_other_private_material_or_tools(self):
        answer=await self.say("嗯，"+self.status+"。你下班了没？")
        self.assertEqual(answer,"嗯，我还在洗碗呢。你下班了没？")
        self.p.metered_provider.assert_called_once_with(self.provider,"expression")
        kw=self.provider.text_chat.await_args.kwargs
        self.assertIsNone(kw["func_tool"])
        self.assertEqual(kw["contexts"],[])
        self.assertEqual(kw["request_max_retries"],1)
        self.assertNotIn("别的私聊",kw["prompt"]);self.assertNotIn("world_say",kw["prompt"])
        self.assertNotIn(words.OPEN,kw["prompt"])
        packet=json.loads(kw["prompt"])
        self.assertEqual(packet["性格和表达习惯"]["心情"],"有点困，放松")
        self.assertEqual(packet["性格和表达习惯"]["stable_profile"]["tone"],"随性")
        self.assertEqual(packet["本轮话题"],"你忙什么呢？")
        self.assertEqual(self.p.review_stats["expression_composed"],1)
        self.e.send.assert_not_awaited()

    async def test_different_voices_work_for_the_same_evidence(self):
        for text in ("还在洗碗呀。","洗碗呢，怎么啦？","还在洗碗。"):
            self.provider.text_chat.return_value=result(text)
            self.assertEqual(await self.say(self.status),text)
        self.assertEqual(self.provider.text_chat.await_count,3)

    async def test_incomplete_optional_facts_never_force_a_catchphrase(self):
        a=fact("对话收尾","自然回应",mode="闲聊")
        b=fact("本轮答复","未取得结果",mode="异常")
        self.provider.text_chat.side_effect=TimeoutError
        self.assertEqual(await self.say(a),"")
        self.assertEqual(await self.say(b),"")
        self.assertEqual(await self.say("你的意思我听明白啦。"+a),"你的意思我听明白啦。")
        self.assertEqual(await self.say(self.status),plain(self.status))
        self.assertEqual(self.p.review_stats["expression_unavailable"],4)

    async def test_untrusted_outputs_never_operate_or_leak(self):
        for invalid in (NS(completion_text="broken"),result("没有第一组","额外一组"),
                        result(words.OPEN+"洗碗⟧"),result("洗碗。[CQ:at,qq=all]"),
                        result("洗碗，去 https://example.invalid"),result("<tool>洗碗</tool>"),
                        result("洗碗。稍后我会帮你改道"),result("刚洗碗，还在等验证码"),
                        NS(completion_text=result("洗碗呢").completion_text,tools_call_name=["world_say"])):
            self.provider.text_chat.return_value=invalid
            with self.subTest(invalid=invalid):
                self.assertEqual(await self.say(self.status),plain(self.status))
        self.assertEqual(await self.say(self.status[:-1]),"")
        self.e.send.assert_not_awaited()

    async def test_two_part_photo_consent_and_original_quote(self):
        a=fact("入镜意愿","青禾 答应入镜","青禾",mode="已确认")
        b=fact("入镜意愿","楠枝 不想入镜","楠枝",mode="未完成")
        self.provider.text_chat.return_value=result("青禾愿意入镜。","楠枝不想拍。")
        source=["「明天再说。」",a,b+"你呢？"]
        self.assertEqual(await compose_segments(self.p,self.e,source),
                         ["「明天再说。」","青禾愿意入镜。","楠枝不想拍。你呢？"])
        self.provider.text_chat.assert_awaited_once()
        self.provider.text_chat.return_value=result("楠枝愿意入镜。","青禾不想拍。")
        self.assertEqual(await compose_segments(self.p,self.e,source),list(map(plain,source)))

    async def test_cannot_switch_outcome_or_invent_times_prices_or_actions(self):
        for source,falsehood in [
            (fact("购买","买了宽粉，12 贝","宽粉",12,"贝",mode="已确认"),"宽粉花了120贝。"),
            (fact("购买","买了宽粉，12 贝","宽粉",12,"贝",mode="已确认"),"宽粉花了12贝，还买了面包，另花三十贝。"),
            (fact("购买","买了宽粉，12 贝","宽粉",12,"贝",mode="已确认"),"宽粉没买，省了12贝。"),
            (fact("购买","未确认",mode="未核实"),"我买了，不确定哪天。"),
            (fact("商品在售","有宽粉，购买没有确认","宽粉",mode="部分"),"宽粉买到了，还没有吃。"),
            (fact("用餐","面包 开始吃","面包",mode="已确认"),"面包已经吃完了。"),
            (fact("睡眠","23:12 入睡，07:25 醒来","23:12","07:25",mode="已确认"),"07:25 睡，23:12 醒。"),
            (fact("睡眠","23:12 入睡，07:25 醒来","23:12","07:25",mode="已确认"),"23:12 睡，08:25 醒。"),
            (fact("照片发送","本次已发送 2 张 13:12、13:15","2","13:12","13:15",mode="已确认"),"13:12和13:15发了3张。"),
            (fact("照片发送","未发送",mode="未完成"),"照片发出去了，不过没拍全。"),
            (fact("结伴","青禾 已发正式邀请，名单中没有她","青禾",mode="部分"),"青禾接受了邀请，还没来。"),
            (fact("约见","青禾 18:20 已经说好见面","青禾","18:20",mode="已确认"),"18:20和青禾已经见过了。"),
            (fact("消息发送","送达未知",mode="未核实"),"我发过去了，收没收到说不准。"),
            (fact("冰箱现存","煎蛋","煎蛋",mode="已确认"),"煎蛋刚又放进冰箱了。"),
            (self.status,"洗碗刚洗完啦。"),
            (self.status,"洗碗呢，顺手扔了青菜。"),
            (fact("候车","等出租车","出租车"),"等到了，坐上出租车啦。"),
            (fact("入镜意愿","青禾 答应入镜","青禾",mode="已确认"),"青禾不肯拍，拒绝了。"),
            (fact("储物柜","竹竿 待确认是否全部存入储物柜","竹竿",mode="待澄清"),"只放竹竿，其他的都留着？"),
        ]:
            self.provider.text_chat.return_value=result(falsehood)
            with self.subTest(text=falsehood):
                self.assertEqual(await self.say(source),plain(source))

    async def test_correct_facts_still_allow_natural_words(self):
        for source,text in [
            (fact("照片发送","没有发送",mode="未完成"),"刚才那张图没发出去。"),
            (fact("消息发送","送达情况不明",mode="未核实"),"我也说不准那句发没发到。"),
            (fact("旧自行车交易","卖出，收入 100 贝","自行车",100,"贝",mode="已确认"),"那辆旧自行车卖了100贝。"),
            (fact("购买","宽粉，12 贝","宽粉",12,"贝",mode="已确认"),"买宽粉花了12贝。"),
            (fact("用餐","面包 开始吃","面包",mode="已确认"),"我正吃面包呢。"),
            (fact("睡眠","23:12 入睡，07:25 醒来","23:12","07:25",mode="已确认"),"23:12 睡的，07:25 醒啦。"),
            (fact("鱼友身份","名字匹配到多人",mode="待澄清"),"重名了，你指的是哪位呀？"),
            (fact("个人联想","芋泥","芋泥",mode="联想"),"我脑子里突然冒出芋泥来了。"),
            (fact("照片反馈","回应照片",mode="闲聊"),"听你这么夸，我都有点得意啦。"),
            (fact("消息发送","发送没有成功",mode="未完成"),"那句我没能发出去。"),
        ]:
            with self.subTest(text=text):
                self.provider.text_chat.return_value=result(text)
                self.assertEqual(await self.say(source),text)

    async def test_discard_if_actor_request_binding_or_permission_changes(self):
        for change in (lambda:setattr(self.e,"unified_msg_origin","other"),
                       lambda:setattr(self.e,"get_sender_id",lambda:"other"),
                       lambda:setattr(self.e.message_obj,"message_id","changed"),
                       lambda:setattr(self,"identity",2),
                       lambda:self.extra.update(dafeiyu_semantic_forgetting=True),
                       lambda:self.extra.update(dafeiyu_reply_delivery={"expired":True}),
                       lambda:setattr(self.p,"current_dialogue",lambda:None)):
            self.setUp()
            async def switching(**kw):
                change()
                return result("还在洗碗呢。")
            self.provider.text_chat.side_effect=switching
            self.assertEqual(await self.say(self.status),"")
            self.e.send.assert_not_awaited()
            self.assertEqual(self.p.review_stats["expression_expired"],1)

    async def test_cancellation_does_not_turn_into_an_extra_message(self):
        self.provider.text_chat.side_effect=asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):await self.say(self.status)
        self.e.send.assert_not_awaited()


class Locker(unittest.IsolatedAsyncioTestCase):
    setUp=orders.OwnerActions.setUp
    turn=orders.OwnerActions.turn
    call=orders.OwnerActions.call
    owner=orders.OwnerActions.owner
    overview=orders.OwnerActions.overview
    storage=orders.OwnerActions.storage
    stock_transport=orders.OwnerActions.stock_transport

    async def test_free_wording_tracks_what_the_owner_actually_saw(self):
        stock=self.stock_transport(fridge=False)
        event,request,offer=await self.owner("那就放进储物柜")
        asked="竹竿、活虾饵、折叠钓凳，这几样都收到柜里去吗？"
        provider=voice(asked)
        with patch.object(self.plugin,"metered_provider",return_value=provider,create=True):
            rendered=await compose(self.plugin,event,offer,provider=provider)
        self.assertEqual(rendered,asked)
        self.assertFalse(stock)
        self.assertEqual(event.get_extra(action.KEY)["memory"].locker_offer[3],asked)
        e,q,receipt=await self.owner("好",rendered)
        self.assertEqual(stock,{"rod-bamboo","bait-shrimp","fish-stool"})
        said="这回柜里收好了1根竹竿、2盒活虾饵、1张折叠钓凳。"
        provider.text_chat.return_value=result(said)
        with patch.object(self.plugin,"metered_provider",return_value=provider,create=True):
            self.assertEqual(await compose(self.plugin,e,receipt,provider=provider),said)
        writes=list(self.world.calls)
        _,_,again=await self.owner("放好了吗",said)
        self.assertEqual(again,receipt)
        self.assertEqual(writes,self.world.calls)

    async def test_live_fish_binding_change_cannot_answer_for_the_old_fish(self):
        stock=self.stock_transport(fridge=False)
        event,_,offer=await self.owner("那就放进储物柜")
        provider=voice()
        async def switch(**kwargs):
            self.plugin.world_action_memory=None
            return result("竹竿、活虾饵和折叠钓凳要一起收起来吗？")
        provider.text_chat.side_effect=switch
        with patch.object(self.plugin,"metered_provider",return_value=provider,create=True):
            self.assertEqual(await compose(self.plugin,event,offer,provider=provider),"")
        self.assertFalse(stock)
        provider.text_chat.assert_awaited_once()


class QQ(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=base.fixture.NativeHooks.asyncSetUp
    asyncTearDown=base.fixture.NativeHooks.asyncTearDown
    run_hooks=base.fixture.NativeHooks.run_hooks
    ready=base.SingleGeneration.ready

    async def fixture(self):
        self.enterContext(patch.object(self.plugin,"current_dialogue",return_value=self.plugin))
        self.plugin.config.update(chat_model_verification=False,response_review="off")
        e,req=await self.ready("可以呀")
        return e,req

    async def test_tool_keeps_picture_between_text_parts_and_one_expression_call(self):
        e,req=await self.fixture()
        provider=voice("我正洗碗呢。","你是说哪一位呀？")
        req._dafeiyu_word_provider=provider
        source=[fact("进行中","洗碗","洗碗"),fact("鱼友身份","有重名",mode="待澄清")]
        image={"type":"image","file":"local-test"}
        args={"messages":[{"type":"plain","text":"第一句"},image,{"type":"plain","text":"第二句"}]}
        with patch.object(self.plugin,"grounded_wording",AsyncMock(side_effect=source)):
            await self.plugin.review_tool_message(e,NS(name="send_message_to_user"),args)
        self.assertEqual(args["messages"],[{"type":"plain","text":"我正洗碗呢。"},image,
                                           {"type":"plain","text":"你是说哪一位呀？"}])
        provider.text_chat.assert_awaited_once()
        e.send.assert_not_awaited()

    async def test_tool_loses_whole_payload_after_binding_change(self):
        e,req=await self.fixture()
        async def stale(**kwargs):
            e.set_extra("dafeiyu_semantic_forgetting",True)
            return result("还在洗碗啦。")
        req._dafeiyu_word_provider=NS(text_chat=AsyncMock(side_effect=stale))
        args={"messages":[{"type":"plain","text":"正文"},{"type":"image","file":"local-test"}]}
        with patch.object(self.plugin,"grounded_wording",AsyncMock(return_value=fact("进行中","洗碗","洗碗"))):
            await self.plugin.review_tool_message(e,NS(name="send_message_to_user"),args)
        self.assertEqual(args["messages"],[])
        e.send.assert_not_awaited()

    async def test_settled_chat_uses_an_original_closing_only_if_needed(self):
        e,req=await self.fixture()
        req._dafeiyu_settled_private=True
        req._dafeiyu_word_provider=voice("听你这么一说，心里松快多了。")
        response=NS(completion_text=base.envelope("我快到家了，换双鞋就出门。"),tools_call_name=[])
        await self.plugin.review_response(e,response)
        self.assertEqual(response.completion_text,"听你这么一说，心里松快多了。")
        e.send.assert_not_awaited()
        req._dafeiyu_word_provider.text_chat.assert_awaited_once()

    async def test_ordinary_native_reply_keeps_her_voluntary_question_intact(self):
        e,req=await self.fixture()
        req._dafeiyu_word_provider=voice()
        body="那你呢，今天有没有什么好玩的事想说给我听？"
        answer=NS(completion_text=base.envelope(body),tools_call_name=[])
        await self.plugin.review_response(e,answer)
        self.assertEqual(answer.completion_text,body)
        e.send.assert_not_awaited()
        req._dafeiyu_word_provider.text_chat.assert_not_awaited()


if __name__=="__main__":
    unittest.main(verbosity=2)
