"""Offline replay of owner QQ delivery paths, with short synthetic messages and dummy IDs."""
import json
from datetime import datetime
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

import test_independent_topics as independent
import test_semantic_dialogue as f
from data.plugins.dafeiyu_dialogue import turn_progress, world_activity
from data.plugins.dafeiyu_runtime.private_outbound import PrivateOutbound
from dafeiyu.dialogue.long_tools import DRAW_FRAMING, DRAW_INTERIM
from dafeiyu.initiative import continuity as speech
from dafeiyu.initiative.spontaneous_policy import choose_initiative
from dafeiyu.memory.exchanges import ExchangeStore
from dafeiyu.runtime.outbound import OutboundStore
from dafeiyu.runtime.share_receipts import capture


ARRIVAL = '到车行啦，车插在门口插座上充着，不要钱，十六点十九能充满'
REPHRASED = '到车行啦！\n门口就有插座，车插上了，不要钱\n四点十九左右能充满～'


class NoEcho(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.now = time.time()
        self.file = self.root/'plugin_data/dafeiyu_runtime/outgoing.db'
        self.out = OutboundStore(self.file, lambda:self.now)
        self.mid = 10000

    def said(self, text, *, source='fishworld',tag='world:test',peer=f.OWNER):
        self.mid += 1
        with capture(peer,tag):
            self.assertTrue(self.out.record(peer,text,dict(message_id=self.mid),source=source,at=self.now-2))

    async def test_world_group_then_chat_and_true_change(self):
        self.said(ARRIVAL)
        self.said('门边有两只猫。')
        history = speech.recent(self.root,self.now)
        self.assertEqual(len(history),1)
        self.assertEqual(speech.fresh_text(REPHRASED,history),'')
        self.assertEqual(speech.fresh_text('终于推到车行了，正插上电慢慢等。',history),'')
        self.assertEqual(speech.fresh_text('车插在车行门口充上啦，16:19满～我给那幅画起好名字了。',history),'我给那幅画起好名字了。')
        for update in ('车已经充满啦！','充电器坏了，没充上。','改到16:40能充满','还要等到16:40才充满','我把车骑回家了'):
            self.assertTrue(speech.fresh_text(update,history),update)
        self.assertTrue(speech.explicit_question('几点能充满呀'))
        self.assertEqual(speech.fresh_text(ARRIVAL,history,direct=True),ARRIVAL)
        self.assertEqual(speech.recent(self.root,self.now,exclude='world:test'),())

    async def test_private_reply_is_a_source_but_owner_input_is_not(self):
        exchanges = ExchangeStore(self.root/'plugin_data/dafeiyu_natural_chat/interaction.db',clock=lambda:self.now-1)
        exchanges.record(f.OWNER,f.ORIGIN,'a','我刚去了书店','车在充电，下午四点十九能充满',confirmed=True)
        exchanges.record(f.OWNER,f.ORIGIN,'b','别催','已经到图书馆了',confirmed=False)
        self.said('我买到一瓶牛奶了',peer=f.FRIEND)
        prior=speech.recent(self.root,self.now)
        self.assertEqual(len(prior),1)
        self.assertEqual(speech.fresh_text('车正充着电，16:19能充满。',prior),'')
        for new in ('我刚去了书店','我买到一瓶牛奶了','已经到图书馆了'):
            self.assertEqual(speech.fresh_text(new,prior),new)
        exchanges.forget(f.OWNER,f.ORIGIN,'充电')
        self.assertEqual(speech.recent(self.root,self.now),())

    async def test_author_can_repeat_or_choose_another_source_without_an_extra_call(self):
        self.said(ARRIVAL)
        history=speech.recent(self.root,self.now)
        other='我读到一个把月亮比作橘子的句子。'
        candidates=[dict(id=k,kind='life',note=t,day='2026-12-18') for k,t in [('trip',REPHRASED),('read',other)]]
        def draft(item):
            return dict(candidate_id=item['id'],text=item['note'],activity_day=item['day'],reason='新话题',
                        source_quote=item['note'][:4],related_message_ids=[],await_reply=False)
        answer=dict(draft(candidates[0]),alternate=draft(candidates[1]))
        model=AsyncMock(return_value=NS(completion_text=json.dumps(answer,ensure_ascii=False)))
        provider=NS(text_chat=model)
        selected,body,_,_=await choose_initiative(provider,candidates,[],[],'2026-12-18',include_reply_intent=True,shared_history=history)
        self.assertEqual((selected['id'],body),('trip',REPHRASED))
        model.assert_awaited_once()
        answer['alternate']['source_quote']='编造的回忆'
        model.return_value=NS(completion_text=json.dumps(answer))
        selected,body=await choose_initiative(provider,candidates,[],[],'2026-12-18',shared_history=history)
        self.assertEqual((selected['id'],body),('trip',REPHRASED))
        model.reset_mock()
        model.side_effect=[NS(completion_text=json.dumps(draft(candidates[1])))]
        selected,body=await choose_initiative(provider,candidates,[],[],'2026-12-18',shared_history=history)
        self.assertEqual((selected['id'],body),('read',other))
        model.assert_awaited_once()
        last=model.await_args.kwargs
        self.assertIsNone(last['func_tool'])
        self.assertEqual({v['id'] for v in json.loads(last['prompt'])['candidates']},{'read','trip'})
        self.assertIn('shared_updates',json.loads(last['prompt']))
        silent=dict(draft(candidates[0]),candidate_id='',text='',source_quote='')
        model.reset_mock()
        model.side_effect=[NS(completion_text=json.dumps(silent))]
        self.assertEqual(await choose_initiative(provider,candidates,[],[],'2026-12-18',shared_history=history),(None,''))
        model.assert_awaited_once()

    async def test_quoted_rent_new_shift_and_duplicate_status_tails(self):
        now=datetime.fromisoformat('2026-12-20T16:27:25+08:00').timestamp()
        price='到海星置业了，低层一月一千，高层每月一千五'
        old='到海星置业招商中心啦，这会儿正推门进去，有点好奇里头会报出什么价～看完跟你讲。'
        prior=[speech.Said(now-22,price,'fishworld')]
        self.assertEqual(speech.fresh_text(old,prior,now=now),'')
        for s in ('另一套房子还没问价','到新城置业了，准备去问价','海星置业刚改价，月租一千二',
                  '海星置业的租金怎么这么贵？','我还记得上次去问价时有多紧张'):
            self.assertEqual(speech.fresh_text(s,prior,now=now),s)
        report=speech.review_context(prior,old,now-240)
        self.assertNotIn('低层',str(report))
        self.assertEqual(speech.review_context(prior,old,now),{})
        shift='到店里了，十五点三十九这班已经开上，十六点三十九下'
        history=[speech.Said(now-45,'四件活全接住，十六点三十九下班～','fishworld'),
                 speech.Said(now-2800,shift,'fishworld')]
        for text,expected in (
                ('到小岛汉堡啦，已经开始打零工～骑过来一路顺风，就是想跟你说一声到了。','骑过来一路顺风'),
                ('还有十二分钟下工～',''),
                ('听你夸我真开心！四件活一口气全接住，手都忙热了\n还有十二分钟下工～','听你夸我真开心！手都忙热了'),
                ('小猫趴在门边。还有十来分钟下班','小猫趴在门边。')):
            self.assertEqual(speech.fresh_text(text,history,now=now),expected)
        for update in ('这班上到17:05','五件活全接住了','终于下班啦','换班啦，开始打零工','另一家店也开工了'):
            self.assertEqual(speech.fresh_text(update,history,now=now),update)
        self.assertTrue(speech.explicit_question('再说一遍几点下班'))
        self.assertEqual(speech.fresh_text('还有十二分钟下工～',history,now=now,direct=True),'还有十二分钟下工～')
        update='这次不是收钱，是退款\n一百贝已经退回来\n我还在班上，十六点三十九下，下班再慢慢消化吧'
        self.assertEqual(speech.fresh_text(update,history,now=now),
                         '这次不是收钱，是退款\n一百贝已经退回来\n下班再慢慢消化吧')
        mixed='我还在班上，十六点三十九下。换班啦，开始打零工。'
        self.assertEqual(speech.fresh_text(mixed,history,now=now),'换班啦，开始打零工。')
        later=datetime.fromisoformat('2026-12-20T17:20:49+08:00').timestamp()
        reports=[speech.Said(later-51,'等十七点四十八下了班，我再去看看。','reply'),
                 speech.Said(later-750,'四件活办了两件，还差两件。','fishworld'),
                 speech.Said(later-880,'刚那四件活干完手都忙热了。','private_api'),
                 speech.Said(later-1000,'这班上到17:48。','fishworld')]
        self.assertEqual(speech._reported(reports,later).jobs,2)
        idea='今晚想给面里加个蛋，你觉得呢？'
        self.assertEqual(speech.fresh_text('有点饿，其实还有半小时就下工啦。'+idea,reports,now=later),
                         '有点饿。'+idea)
        self.assertEqual(speech.fresh_text('还有一刻钟就下班。'+idea,reports,now=later+13*60),idea)
        for new in ('等十七点四十八下了班，我想试试煮面。','还有一个半小时才下工。','临时加班，还有半个小时下班。'):
            self.assertEqual(speech.fresh_text(new,reports,now=later),new)
        progress='刚那四件活干完手都忙热了，这会儿倒有点闲不住，想找点新事做～'
        live={'current':{'activities':[{'name':'打零工'}]}}
        self.assertEqual(speech.conversation_progress(progress,live),'这会儿倒有点闲不住，想找点新事做～')
        self.assertEqual(speech.conversation_progress('四件活全做完啦',live),'')
        self.assertEqual(speech.conversation_progress('等四件活干完再想想',live),'等四件活干完再想想')
        live['current']['activities'][0]['name']='打零工，处理了4件活'
        self.assertEqual(speech.conversation_progress(progress,live),progress)
        status='我在小岛汉堡，正在吃一个汉堡。'
        self.said('先看价签。'+status)
        e=f.event('好呀')
        self.assertEqual(await speech.prepare(self.root,e,'我觉得蓝色好看。\n'+status,direct=True),'我觉得蓝色好看。')
        self.assertEqual(await speech.prepare(self.root,e,status,direct=True),status)
        self.assertEqual(await speech.prepare(self.root,e,'我在小岛汉堡，正在喝果汁。',direct=True),'我在小岛汉堡，正在喝果汁。')

    async def test_world_alternate_never_turns_quiet_into_delivery(self):
        e=f.event('模拟自主活动')
        e.set_extra('fishworld_wake_id','a'*32)
        e.set_extra(world_activity.FLOW,{'auto':True})
        old='到海星置业了，月租一千五'
        prior=[speech.Said(self.now-20,old,'reply')]
        idea='我忽然觉得浅蓝色配白色很好看。'
        def decide(share,other,reply='到海星置业啦，准备去问价',covered='alternate'):
            raw=dict(reply=reply,focus=['social'],expression='neutral',learning={},claims=[],
                     fishworld=dict(share=share,alternate=other,if_covered=covered))
            draft=world_activity.parse_scoped(e,json.dumps(raw,ensure_ascii=False))
            return world_activity.choose_alternate(e,draft,prior,self.now)
        self.assertEqual(decide('progress',idea,covered='').reply,'到海星置业啦，准备去问价')
        self.assertEqual(decide('progress',idea).reply,idea)
        self.assertEqual(e.get_extra(world_activity.EXT)['share'],'chat')
        self.assertTrue(world_activity.is_internal_reply(decide('quiet',idea,'').reply))
        self.assertEqual(e.get_extra(world_activity.EXT)['share'],'quiet')
        self.assertEqual(decide('chat',idea,'今天换了一个新想法').reply,'今天换了一个新想法')
        for invalid in (old,{'tool':'world_do'},'【当前消息】'+idea,'我已发送照片','我买了两套房，好开心'):
            self.assertNotEqual(decide('chat',invalid).reply,invalid)
        e.set_extra('dafeiyu_confirmed_delivery',[{'kind':'reply'}])
        self.assertNotEqual(decide('chat',idea).reply,idea)
        e.send.assert_not_awaited()

    async def test_inflight_race_no_cooldown_and_independent_topics(self):
        async with speech.dispatch(self.root,ARRIVAL) as first:
            self.assertTrue(first)
            async with speech.dispatch(self.root,REPHRASED) as repeated:
                self.assertTrue(repeated)
            async with speech.dispatch(self.root,'我在看一本侦探小说') as different:
                self.assertTrue(different)
        async with speech.dispatch(self.root,REPHRASED) as unconfirmed:
            self.assertTrue(unconfirmed)
        await independent.IndependentTopics.asyncSetUp(self)
        await independent.IndependentTopics.test_upgrade_with_pending_conversation_and_no_timed_share(self)

    async def test_interim_and_onebot_marker_never_reach_wire_twice(self):
        line='这张我横着拍，找个合适的角度'
        self.said(line,source='interim',tag='a')
        sender=AsyncMock(return_value=True)
        adapter=NS(replies=NS(send_interim=sender))
        plugin=NS(root=self.root,config={},context=NS(get_registered_star=lambda _:NS(star_cls=adapter)))
        event=f.event('再拍张照片')
        event.message_obj.raw_message['message_type']='private'
        tool=NS(name='dafeiyu_draw',parameters={'properties':{}})
        req=NS(func_tool=NS(tools=[tool]))
        event.set_extra('dafeiyu_native_request',req)
        turn_progress.prepare(event,req,5)
        await turn_progress.before(plugin,event,tool,{})
        event.set_extra(DRAW_FRAMING,line)
        await event.get_extra(DRAW_INTERIM)(event)
        sender.assert_not_awaited()
        self.assertTrue(await turn_progress._send(plugin,event,'我想把窗边的光拍进去'))
        sender.assert_awaited_once()
        marker='【听澜已于2026-12-18 09:25:31主动发出】'
        original=AsyncMock(return_value={'message_id':900})
        bot=NS(call_action=original)
        platform=NS(bot=bot,meta=lambda:NS(id='dafeiyu-qq'))
        context=NS(get_platform=lambda _:platform,get_config=lambda *_:{'platform_settings':{'id_whitelist':[f.OWNER]}})
        observer=PrivateOutbound(context,self.root)
        await observer.observe_bot()
        try:
            msg=[dict(type='text',data=dict(text=marker)),dict(type='text',data=dict(text='快到站啦'))]
            await bot.call_action('send_private_msg',user_id=f.OWNER,message=msg)
            self.assertEqual(original.call_args.kwargs['message'],msg[1:])
            self.assertEqual(speech.public_text(marker+'\n快到站啦'),'快到站啦')
            await bot.call_action('send_private_msg',user_id=f.OWNER,message=marker)
            original.assert_awaited_once()
        finally:
            observer.close()

    async def test_world_change_ignores_old_digit_blind_word_hash(self):
        self.said('车已经插上电，16:19能充满')
        event=f.event('后台')
        event.set_extra('fishworld_wake_id','different')
        state=dict(auto=True,facts={},shares=[])
        event.set_extra(world_activity.FLOW,state)
        choice=dict(share='progress',topic='车辆电量')
        old=world_activity.proposed_share(event,'车已经插上电，16:19能充满',choice)
        state['shares'].append(old)
        revised=await speech.prepare(self.root,event,'车已经插上电，16:40能充满')
        self.assertIn('16:40',revised)
        self.assertTrue(world_activity.proposed_share(event,revised,choice))
        self.assertEqual(await speech.prepare(self.root,event,'车已经插上电，16:19能充满'),'车已经插上电，16:19能充满')
        self.assertTrue(await speech.prepare(self.root,event,'晚上我给你讲个新故事呀'))


    async def test_private_drafts_and_receipts_do_not_cross_epochs(self):
        a=speech.open_draft(self.root,1,'城市',(),self.now)
        b=speech.open_draft(self.root,1,'空间留言后的私聊',(),self.now)
        stale=speech.open_draft(self.root,2,'主动联系',(),self.now)
        for view in (a,b,stale):self.addCleanup(speech.finish_draft,view)
        speech.drafting(b,'你更想聊哪一本书呀？')
        speech.drafting(stale,'去钓鱼吗？')
        cues=speech.sharing_cues((),self.now,a)
        self.assertNotIn('上次已送达',cues)
        self.assertEqual(len(cues['同时构思，未确认发送']),1)
        self.assertNotIn('哪一本书',str(cues))
        speech.initiative_confirmed(b,'我刚到家，还要推车去补胎。',self.now+1)
        self.assertFalse(stale.history)
        cues=speech.sharing_cues(a.history,self.now+2,a,['done'])
        self.assertTrue(cues['上次已送达']['提过打算'])
        self.assertIn('车况',cues['上次已送达']['话题'])
        self.assertEqual(cues['本次通知类型'],['done'])


if __name__=='__main__':
    unittest.main()
