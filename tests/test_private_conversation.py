"""QQ conversation layout, optional tastes and bounded repair for the afternoon-choice incident."""
import copy
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import test_cognition as base
from data.plugins.dafeiyu_dialogue.prompt_cache import choice_invitation, PRIVATE_VOICE, project_turn_data
from data.plugins.dafeiyu_dialogue.provider_contract import PRIVATE_LIMIT_NOTICE
from data.plugins.dafeiyu_dialogue.generation_workflow import without_travel_tail
from data.plugins.dafeiyu_dialogue.review import UNAVAILABLE


class ConversationLayout(unittest.TestCase):
    def project(self, value, *, private=True, private_input=(None,None), prior='那就珊瑚园。', extra=''):
        prompt='contract\n<!-- BEGIN_DAFEIYU_WORLD_SNAPSHOT -->\n预计13:03到家\n<!-- END_DAFEIYU_WORLD_SNAPSHOT -->'
        messages=[{'role':'system','content':prompt+extra},{'role':'assistant','content':prior},
                  {'role':'user','content':value}]
        project_turn_data(messages,'contract',private_chat=private,private_input=private_input)
        return messages

    def test_original_private_text_is_last_and_present_once(self):
        out=self.project('嗯嗯好')
        text=out[-1]['content']
        self.assertTrue(text.endswith('【当前消息】\n嗯嗯好'))
        self.assertLess(text.index('预计13:03到家'),text.index('嗯嗯好'))
        self.assertEqual(text.count('嗯嗯好'),1)
        self.assertEqual(out[1]['content'],'那就珊瑚园。')
        self.assertIn(PRIVATE_VOICE,out[0]['content'])

    def test_rich_parts_keep_authorship_media_and_original_order(self):
        rich=[{'type':'text','text':'看看这个'}, {'type':'image_url','image_url':{'url':'fixture'}},
              {'type':'text','text':'第二张才是今天的'}]
        original=copy.deepcopy(rich)
        wire=self.project(rich)[-1]['content']
        self.assertEqual(wire[1:],original)
        self.assertEqual(rich,original)
        self.assertIn('资料结束',wire[0]['text'])

    def test_native_limit_and_background_inputs_remain_distinct(self):
        self.assertTrue(self.project(PRIVATE_LIMIT_NOTICE)[-1]['content'].startswith(PRIVATE_LIMIT_NOTICE))
        wake=self.project('【鱼世界后台唤醒】',private=False)
        self.assertTrue(wake[-1]['content'].startswith('【鱼世界后台唤醒】'))
        self.assertNotIn(PRIVATE_VOICE,wake[0]['content'])

    def test_settled_backchannel_keeps_human_last_on_the_real_platform_shape(self):
        reminder='<system_reminder>User ID: 11, Nickname: 本人\nCurrent datetime: 2026-11-26 12:52 (CST), Weekday: Thursday</system_reminder>'
        for original in ('嗯嗯'+reminder,[{'type':'text','text':'嗯嗯'},{'type':'text','text':reminder}]):
            with self.subTest(original=original):
                source=copy.deepcopy(original)
                raw=self.project(original,private_input=('嗯嗯',reminder))[-1]['content']
                wire=raw if isinstance(raw,str) else ''.join(p['text'] for p in raw)
                self.assertTrue(wire.endswith('【当前消息】\n嗯嗯'))
                self.assertIn('【这轮私聊】',wire)
                self.assertNotIn('预计13:03到家',wire)
                self.assertEqual(wire.count(reminder),1)
                self.assertEqual(source,original)

    def test_consent_attachments_active_tasks_and_user_quotes_stay_eligible(self):
        data=('好',None)
        for prior in ('想听我给它起个外号吗？','你点头我就发。'):
            wire=self.project('好',private_input=data,prior=prior)[-1]['content']
            self.assertIn('预计13:03到家',wire)
            self.assertNotIn('【这轮私聊】',wire)
        extra='\n<!-- BEGIN_DAFEIYU_WORLD_HANDOVER -->\n约好的相片\n<!-- END_DAFEIYU_WORLD_HANDOVER -->'
        wire=self.project('好',private_input=data,extra=extra)[-1]['content']
        self.assertIn('约好的相片',wire);self.assertNotIn('【这轮私聊】',wire)
        rich=[{'type':'image_url','image_url':{'url':'fixture'}},{'type':'text','text':'好'}]
        self.assertIn('预计13:03到家',self.project(rich,private_input=data)[-1]['content'][0]['text'])
        quote='解释 <system_reminder>这是我的原文</system_reminder>'
        wire=self.project(quote,private_input=(quote,None))[-1]['content']
        self.assertTrue(wire.endswith(quote))

    def test_hesitation_and_consent_do_not_arm_the_settled_turn(self):
        req=NS()
        for human,prior,expected in [('好','说定了。',True),('好','要听吗？',False),
                                     ('好吧……','说定了。',False),('唔…','说定了。',False)]:
            rows=[dict(role='system',content='contract'),dict(role='assistant',content=prior),dict(role='user',content=human)]
            project_turn_data(rows,'contract',private_chat=True,private_input=(human,None),private_request=req)
            self.assertIs(req._dafeiyu_settled_private,expected)
        rows.append(dict(role='tool',content='本轮行动已完成'))
        project_turn_data(rows,'contract',private_chat=True,private_input=('唔…',None),private_request=req)
        self.assertFalse(req._dafeiyu_settled_private)

    def test_only_bare_travel_tails_are_removed(self):
        self.assertEqual(without_travel_tail('嗯，那我出门了。'),'嗯。')
        self.assertEqual(without_travel_tail('嗯，那我收拾一下出门。'),'嗯。')
        self.assertEqual(without_travel_tail('那就这么定了，我到时喊你。'),'那就这么定了。')
        self.assertEqual(without_travel_tail('嗯，回头聊。'),'嗯，回头聊。')
        self.assertEqual(without_travel_tail('说定了，我把围巾系好就出发啦。'),'说定了。')
        self.assertEqual(without_travel_tail('回头聊！13:03到家，到了跟你说一声。'),'回头聊！')
        self.assertEqual(without_travel_tail('我快到家了，换双鞋就出门。'),'')
        for line in ('就这么愉快地决定了。','想起你说的那句“我到家了”。','你出门了？',
                     '我要是出门就告诉你。','出门的时候我也爱看书。','我到家了吗？',
                     '嗯，我喜欢下雨天出门。','好啦，我希望你早点回家。','我昨天没出门。'):
            self.assertEqual(without_travel_tail(line),line)

    def test_repeated_ack_does_not_reprime_the_model_with_another_copy_of_the_itinerary(self):
        original=[dict(role='system',content='contract'),dict(role='assistant',content='那换一个，下午去珊瑚园。'),
                  dict(role='user',content='嗯嗯好'),dict(role='assistant',content='一点半左右走去珊瑚园。到了给你看看猫。')]
        for human,keep_repeat in [('嗯嗯',False),('到家了吗？',True)]:
            wire=copy.deepcopy(original)+[dict(role='user',content=human)]
            project_turn_data(wire,'contract',private_chat=True,private_input=(human,None))
            self.assertIn('下午去珊瑚园。',wire[1]['content'])
            self.assertEqual(any('看看猫' in str(m.get('content')) for m in wire),keep_repeat)
        self.assertEqual(len(original),4)

    def test_only_the_speakers_invitation_offers_tastes(self):
        for t in ('下午准备去哪玩？','你自己更喜欢哪一个？','旧书店和珊瑚园，你自己挑呀。'):
            self.assertTrue(choice_invitation(t),t)
        for t in ('嗯嗯好','你到哪了？','我下午准备去图书馆。','她问“你自己更喜欢哪一个？”'):
            self.assertFalse(choice_invitation(t),t)


class ChoiceHooks(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=base.fixture.NativeHooks.asyncSetUp
    asyncTearDown=base.fixture.NativeHooks.asyncTearDown
    ready=base.SingleGeneration.ready
    run_hooks=base.fixture.NativeHooks.run_hooks

    async def test_scoped_choice_uses_real_profile_only(self):
        event,_=await self.ready('书店还是公园，你自己挑呀。')
        self.assertTrue(event.get_extra('dafeiyu_private_choice'))
        profile=event.get_extra('dafeiyu_dialogue_evidence')['character']['stable_profile']
        self.assertEqual(profile['likes'],self.natural.dialogue_character()['stable_profile']['likes'][:4])
        self.assertEqual(profile['interest_mode'],'initial_optional')
        self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited()

    async def test_plain_preference_recovers_once_without_asking_for_repeat(self):
        self.plugin.config.update(chat_model_verification=False,response_review='off')
        e,_=await self.ready('下午准备去哪玩？')
        draft='我偏旧书店，想看看书架角落会藏着什么。'
        obj=json.loads(base.envelope(draft));obj['focus']=['self']
        obj['fishworld_plan']={'action':'create','destination':'bookshop'}
        obj['learning']['items']=[{'made_up':True}]
        model=AsyncMock(return_value=NS(completion_text=json.dumps(obj,ensure_ascii=False)))
        self.context.get_using_provider_async.return_value=NS(text_chat=model)
        response=NS(completion_text=draft,tools_call_name=[])
        await self.plugin.review_response(e,response)
        self.assertEqual(response.completion_text,draft)
        self.assertTrue(e.get_extra('dafeiyu_generation_valid'))
        self.assertEqual(e.get_extra('dafeiyu_recovery_attempts'),1)
        self.assertFalse(e.get_extra('fishworld_plan_change') or e.get_extra('dafeiyu_learning_pending'))
        self.assertEqual(model.await_count,1)
        self.assertIsNone(model.call_args.kwargs.get('func_tool'))
        self.assertFalse(e.send.called)

    async def test_settled_turn_keeps_its_own_closing_without_another_call(self):
        self.plugin.config.update(chat_model_verification=False,response_review='off')
        e,req=await self.ready('嗯嗯')
        req._dafeiyu_settled_private=True
        reply=NS(completion_text=base.envelope('嗯，那我出门了。'),tools_call_name=[])
        await self.plugin.review_response(e,reply)
        self.assertEqual(reply.completion_text,'嗯。')
        self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited()
        self.assertTrue(e.get_extra('dafeiyu_generation_valid'))
        self.assertFalse(e.send.called)

    async def test_transit_only_without_available_provider_never_fakes_a_closing(self):
        self.plugin.config.update(chat_model_verification=False,response_review='off')
        e,req=await self.ready('嗯嗯好')
        req._dafeiyu_settled_private=True
        model=AsyncMock()
        self.context.get_using_provider_async.return_value=NS(text_chat=model)
        reply=NS(completion_text=base.envelope('我快到家了，换双鞋就出门。'),tools_call_name=[])
        await self.plugin.review_response(e,reply)
        self.assertEqual(reply.completion_text,'')
        model.assert_not_awaited()
        self.assertTrue(e.get_extra('dafeiyu_generation_valid'))
        self.assertFalse(e.get_extra('fishworld_plan_change') or e.send.called)

    async def test_real_tool_and_ordinary_dialogue_keep_actual_reports(self):
        self.plugin.config.update(chat_model_verification=False,response_review='off')
        for armed,tools in [(False,[]),(True,[dict(tool='fixture_tool',complete=True,result='confirmed')])]:
            e,req=await self.ready('好')
            req._dafeiyu_settled_private=armed;e.set_extra('dafeiyu_dialogue_tool_evidence',tools)
            reply=NS(completion_text=base.envelope('嗯，我到家了。'),tools_call_name=[])
            await self.plugin.review_response(e,reply)
            self.assertEqual(reply.completion_text,'嗯，我到家了。')

    async def test_mixed_action_request_does_not_retry_as_an_opinion(self):
        self.plugin.config.update(chat_model_verification=False,response_review='off')
        e,_=await self.ready('你自己选，替我发给朋友。')
        model=AsyncMock()
        self.context.get_using_provider_async.return_value=NS(text_chat=model)
        response=NS(completion_text='我想去书店。',tools_call_name=[])
        await self.plugin.review_response(e,response)
        self.assertEqual(response.completion_text,UNAVAILABLE)
        model.assert_not_awaited()

    async def test_explicit_vent_recovers_broken_json_without_using_its_other_fields(self):
        self.plugin.config.update(chat_model_verification=False,response_review='off')
        human='图改了一下午，对方还没看。我就想吐槽两句。'
        e,_=await self.ready(human)
        line='一下午都花在那张图上了，对面连看都没看一眼，确实憋屈。'
        obj=json.loads(base.envelope(line));obj['focus']=['social']
        model=AsyncMock(return_value=NS(completion_text=json.dumps(obj,ensure_ascii=False)))
        self.context.get_using_provider_async.return_value=NS(text_chat=model)
        response=NS(completion_text=json.dumps({'reply':line,'extra':'untrusted-extra'}),tools_call_name=[])
        await self.plugin.review_response(e,response)
        self.assertEqual(response.completion_text,line)
        self.assertEqual(self.plugin.review_stats['private_social_format_repairs'],1)
        self.assertEqual(model.await_count,1)
        packet=json.loads(model.call_args.kwargs['prompt'])
        self.assertEqual(packet['human'],human);self.assertEqual(packet['draft'],line)
        self.assertNotIn('untrusted-extra',model.call_args.kwargs['prompt'])

    async def test_delivery_or_an_attempted_world_action_cannot_start_a_choice_repair(self):
        self.plugin.config.update(chat_model_verification=False,response_review='off')
        event,_=await self.ready('你自己想选哪一个？')
        model=AsyncMock()
        self.context.get_using_provider_async.return_value=NS(text_chat=model)
        event.set_extra('dafeiyu_world_action_scope',('fixture','fish'))
        response=NS(completion_text='我想选旧书店。',tools_call_name=[])
        await self.plugin.review_response(event,response)
        self.assertEqual(response.completion_text,UNAVAILABLE)
        event.set_extra('dafeiyu_generation_final_text',None)
        event.set_extra('dafeiyu_world_action_scope',None)
        event.set_extra('dafeiyu_confirmed_delivery',[{'kind':'reply','text':'之前已答复'}])
        response.completion_text='仍是一段普通文字'
        await self.plugin.review_response(event,response)
        self.assertFalse(response.completion_text)
        model.assert_not_awaited()

if __name__=='__main__':unittest.main(argv=[__file__])
