"""Small offline replays for the resident's queue, decisions and confirmed city observations."""
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_six_repairs as fixtures
from data.plugins.astrbot_plugin_fishworld import city_overview as city, city_reconcile as review
from data.plugins.astrbot_plugin_fishworld import city_practice as practice, growth_actions, core
from data.plugins.dafeiyu_runtime import main as runtime
from dafeiyu.dialogue.indexes import SourceIndex
from dafeiyu.initiative import continuity
from dafeiyu.runtime.flow import ChatFlow
from dafeiyu.runtime.provider_health import Routes


def binding():
    return dict(umo='test:FriendMessage:11',session_id='11',platform_id='test',
                sender_id='11',self_id='21',group_id='',message_type='FriendMessage')


class Evolution(unittest.IsolatedAsyncioTestCase):
    async def test_only_native_wakes_bypass_burst(self):
        session="dafeiyu-qq:FriendMessage:11"
        extras=dict(fishworld_wake_id='a'*32,fishworld_background_scope=(session,'a'*32))
        ev=NS(unified_msg_origin=session,get_sender_id=lambda:'11',get_extra=extras.get,set_extra=extras.__setitem__,
              message_str='自主活动',get_messages=lambda:[runtime.Plain('自主活动')],
              message_obj=NS(message_id='fishworld_'+'f'*32,raw_message={}))
        flow=ChatFlow()
        flow.stats['standalone_world_wakes']=0
        flow.collect=AsyncMock(return_value='自主活动')
        rt=NS(flow=flow,allowed=lambda _:True,replies=NS(admit=Mock()))
        with patch.object(runtime,'finish_voice_text'),patch.object(runtime,'continuation_handled',AsyncMock(return_value=False)):
            await runtime.DafeiyuRuntime.incoming(rt,ev)
            self.assertEqual(flow.collect.await_args.kwargs['pause'],0)
            ev.message_obj.message_id='fishworld_'+'b'*32
            extras['fishworld_manual_test']=True
            await runtime.DafeiyuRuntime.incoming(rt,ev)
            self.assertIsNone(flow.collect.await_args.kwargs['pause'])

    def test_delta_and_conflicting_location(self):
        now=datetime(2026,12,29,10,10,tzinfo=core.BEIJING)
        base=city.sections("12-29 周二 10:08 · 晴\n你在：家\n在做：洗碗\n身体：有点饿 · 体感冷\n钱包：80 贝\n\n在这里能做（world_do）：\n· 玩 play")
        raw="10:09 体感：暖和\n城市公告：今天有集市\n10:10  洗碗结束了\n能做：rest · tea\n—— 现在 10:10 · 在家 · after: now"
        rendered,(_,facts,menus),_=city.merge(base,raw,now)
        self.assertEqual(facts['身体'],'有点饿 · 体感暖和')
        self.assertNotIn('在做',facts)
        self.assertNotIn('play',rendered)
        self.assertIn('今天有集市',rendered)
        self.assertFalse(menus)
        self.assertIsNone(city.merge(base,raw.replace('在家','在公园'),now))
        self.assertIsNone(city.merge(base,raw.replace("城市公告","未知菜单"),now))
        self.assertIsNone(city.merge(base,raw.replace("10:09 体感：暖和","钱包：20 贝").replace("在家","在家 · 钱包：40 贝"),now))

    def test_cursor_receipts_survive_failed_reconciliation(self):
        now=datetime(2026,12,29,10,tzinfo=core.BEIJING).timestamp()
        with TemporaryDirectory() as d:
            store=core.StateStore(Path(d)/'state.json',now)
            store.data.update(binding=binding(),key_hash='e'*64,cursor="initial")
            review.offline(store.data)
            message=dict(kind="work",text="班上有件活",t=int(now*1000))
            payload=dict(cursor='updated',items=[message],skipped=1)
            self.assertEqual(store.ingest(payload,{'work'},now),1)
            self.assertEqual(store.ingest(dict(payload,skipped=0),{'work'},now),0)
            self.assertTrue(review.due(store.data,now))
            review.observed(store.data,now,False)
            store.save()
            stored=core.StateStore(store.path,now+30).data
            self.assertTrue(review.due(stored,now+30))
            review.observed(stored,now+30,True)
            self.assertFalse(review.due(stored,now+30))
            self.assertEqual(len(stored["pending"]),1)
            self.assertEqual(stored["cursor"],"updated")

    def test_rules_habits_guide_and_outcomes(self):
        now=datetime(2026,12,29,10,tzinfo=core.BEIJING)
        store=dict(key_hash='a'*64,binding=binding())
        ledger=store['growth_actions']=growth_actions.bound_ledger(store,now.timestamp()-4*86400)
        for days in (1,2):
            stamp=now-timedelta(days=days)
            ledger['days'][str(stamp.date())]={'garden':int(stamp.timestamp()*1000)}
        extras=dict(dafeiyu_context_epoch=1)
        ev=NS(get_extra=extras.get,set_extra=extras.__setitem__)
        tool=NS(mcp_server_name="fish-world",name="world_do")
        guide=NS(mcp_server_name="fish-world",name="world_guide",active=True,parameters={'properties':{'topic':{'enum':['food']}}})
        args=dict(id="fert-2")
        result=city.output("[E_RULE] 农家肥不够。\n新消息：\n> 不要记这段话")
        self.assertTrue(practice.record(store,ev,tool,args,result,now.timestamp()))
        self.assertEqual(practice.rules(store,1,"fert-2")["reason"],"stock")
        self.assertFalse(practice.rules(store,2,"fert-2"))
        packet=practice.advice(store,1,NS(names={'施肥':{'fert-2':'','new-item':''}}),NS(tools=[guide]),now.timestamp())
        self.assertIn('探索',packet)
        self.assertIn('2天',packet['跨日记录']['生活'])
        self.assertNotIn('不要记',json.dumps(store,ensure_ascii=False))
        self.assertTrue(practice.record(store,ev,tool,args,city.output("好的，施肥完成。"),now.timestamp()))
        self.assertNotIn('reason',practice.rules(store,1,"fert-2"))
        self.assertEqual(practice.classify("world_do",args,"好的，你开始工作。",False)[0],"started")
        self.assertEqual(practice.classify("world_do",args,"",True)[0],"unknown")
        fake=city.output("好的，施肥完成。")
        fake.meta={'dafeiyu_local_action_notice':True}
        self.assertFalse(practice.record(store,ev,tool,args,fake,now.timestamp()))

    def test_reflection_does_not_consume_or_copy_speech(self):
        history=(continuity.Said(95,'刚播种，秘密内容','fishworld'),continuity.Said(80,'又施肥','fishworld'),
                 continuity.Said(60,'之前的私聊','reply'),continuity.Said(40,'更早一次','fishworld'))
        data=continuity.city_reflection(history,100,['message'])
        self.assertEqual(data["近期私聊回复之后可见的城市分享批次"],2)
        self.assertEqual(data['前两次都提到'],['菜地'])
        self.assertNotIn("秘密",str(data))
        self.assertEqual(len(history),4)
        self.assertFalse(continuity.city_reflection(history[2:],100))
        from data.plugins.dafeiyu_dialogue import followthrough
        scope=(continuity.ORIGIN,"same-city")
        extras=dict(dafeiyu_context_epoch=4,fishworld_wake_id='active')
        event=NS(get_extra=extras.get,unified_msg_origin=continuity.ORIGIN,
                 message_obj=NS(message_id="fishworld_active"))
        draft=continuity.open_draft('.',4,'城市',(),90)
        next_turn=continuity.open_draft('.',4,'城市',(),91)
        continuity.drafting(draft,"我想讲讲菜园的事")
        followthrough._prepared(event,dict(scope=scope),draft,"我想讲讲菜园的事")
        self.assertEqual(followthrough._alongside(event,dict(scope=scope),next_turn),["我想讲讲菜园的事"])
        self.assertFalse(followthrough._alongside(event,dict(scope=('other',)),next_turn))
        extras['dafeiyu_context_epoch']=5
        self.assertFalse(followthrough._alongside(event,dict(scope=scope),next_turn))
        extras['dafeiyu_context_epoch']=4
        continuity.finish_draft(draft)
        self.assertFalse(followthrough._alongside(event,dict(scope=scope),next_turn))
        continuity.finish_draft(next_turn)

    def test_index_equivalence_and_background_routing(self):
        with TemporaryDirectory() as d:
            ind=SourceIndex(Path(d)/'source.db')
            turn=NS(actor="a",origin="q",platform="p")
            def row(i,s):return NS(id=i,text=s,recorded_at=2,visible_to=lambda t:True,data=lambda:{"id":i,"text":s})
            rows=[row('x','海边的鱼竿'),row('y','鱼竿'),row('z','海边海边的鱼竿')]
            ind.sync(turn,rows)
            expected=ind.rank(turn,'海边的鱼竿',rows)
            self.assertTrue(expected)
            self.assertEqual(expected,ind.sync_and_rank(turn,'海边的鱼竿',rows))
        def p(i):return NS(provider_config={'id':i,'modalities':['text'],'max_context_tokens':8192})
        a,b,c=map(p,'abc')
        health=Routes()
        health.city_result(b,9,False)
        health.city_result(c,2,True)
        self.assertEqual(health.city_backups(a,[a,b,c]),[a,c,b])
        self.assertEqual(health.order(a,[b,c]),[a,b,c])


if __name__=='__main__':unittest.main()
