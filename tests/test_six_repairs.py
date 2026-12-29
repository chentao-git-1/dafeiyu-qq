"""Offline replays for the six December incidents. No live network, users or writes."""
from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import time
import unittest
from unittest.mock import AsyncMock,Mock,patch

import test_evening_native as native
from data.plugins.astrbot_plugin_qzone.core import operations as space
from data.plugins.astrbot_plugin_fishworld import city_overview as city, heartbeat_scheduler as scheduler
from data.plugins.astrbot_plugin_fishworld import mcp_recovery as transport
from data.plugins.astrbot_plugin_fishworld.core import StateStore, BEIJING
from data.plugins.astrbot_plugin_fishworld.main import settings
from data.plugins.dafeiyu_dialogue import world_activity,world_precheck
from data.plugins.dafeiyu_dialogue.world_choices import NativeMenu
from data.plugins.dafeiyu_companion.spontaneous import _provider_unavailable
from data.plugins.dafeiyu_runtime.main import work_session
from dafeiyu.initiative import continuity,spontaneous_policy
from dafeiyu.initiative.spontaneous_store import InitiativeStore
from dafeiyu.world.action_checks import Conditions


class Six(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)

    async def test_similar_drafts_but_one_delivery_per_wake(self):
        body="我在南湾又抛了一竿。"
        store=InitiativeStore(self.root/'initiative.db')
        data={"fishworld_wake_id":"one",world_activity.FLOW:dict(auto=True,shares=[]),
              world_activity.EXT:{"share":"chat","topic":"钓鱼"},"dafeiyu_contact_store":store}
        event=NS(unified_msg_origin=continuity.ORIGIN,get_extra=data.get,set_extra=data.__setitem__)
        row=world_activity.proposed_share(event,body)
        self.assertTrue(row)
        data[world_activity.FLOW]['shares']=[row]
        data['fishworld_wake_id']='two'
        with patch.object(continuity,'recent',return_value=[continuity.Said(time.time(),body,'fishworld')]):
            self.assertEqual(await continuity.prepare(self.root,event,body),body)
            async with continuity.dispatch(self.root,body,as_text=True) as delivered:
                self.assertEqual(delivered,body)
        self.assertTrue(world_activity.proposed_share(event,body))
        self.assertTrue(store.track_world_send("world:two","world_share",True))
        self.assertFalse(store.track_world_send("world:two","world_share",True))
        data[world_activity.EXT]['share']='quiet'
        self.assertIsNone(world_activity.proposed_share(event,body))
        review=dict(facts_supported=True,worth_sending=True,new_information="",reason="接着聊",
                    comparisons=[dict(source="old",relation="same_information")])
        self.assertTrue(spontaneous_policy.parse_initiative_review(json.dumps(review),body,[dict(source='old',body=body)]))

    def test_generation_failure_is_not_a_choice_or_a_write(self):
        cfg=NS(db_path=self.root/'posts.db')
        p=NS(uin=31,tid='fresh',create_time=int(time.time())-300)
        self.assertTrue(space.claim(cfg,p,'decision'))
        space.finish(cfg,p,'decision','generation_failed')
        self.assertTrue(space.claim(cfg,p,'decision'))
        self.assertFalse(space.claim(cfg,p,'decision'))
        space.finish(cfg,p,'decision','skip')
        self.assertFalse(space.claim(cfg,p,'decision'))
        self.assertTrue(space.claim(cfg,p,'comment'))
        space.finish(cfg,p,'comment','unknown')
        space.finish(cfg,p,'decision','generation_failed')
        self.assertFalse(space.claim(cfg,p,'decision'))
        p.tid='expired'
        self.assertTrue(space.claim(cfg,p,'decision'))
        space.finish(cfg,p,'decision','generation_failed')
        p.create_time-=86400
        self.assertFalse(space.claim(cfg,p,'decision'))

    async def test_work_during_private_plan_and_recovery(self):
        now=time.time()
        store=StateStore(self.root/'world.json',now)
        scope=('test:FriendMessage:11','fixture')
        state=store.data
        notice=dict(id='active-job',received=now,item={'kind':'work','text':'班上有件活','t':int(now*1000)})
        state.update(binding=dict(umo=scope[0],group_id=''),key_hash=scope[1],cursor='initial',
                     heartbeat=dict(scope=list(scope),inbox=[],slot=int(now//scheduler.INTERVAL)),pending=[notice])
        plugin=NS(store=store,_active_plan_offer={'deadline':time.monotonic()+120},
                  _uses_plans=lambda cfg:False,next_delivery=0,heartbeat_prompt_for=Mock(return_value=('',[])),
                  _save=Mock(),_dispatch=Mock(),heartbeat_rest=Mock(),mcp_recovery=NS(refresh=False))
        cfg=settings({'mode':'agent','heartbeat_enabled':True,'max_wakes_per_day':-1})
        page=city.output(datetime.fromtimestamp(now,BEIJING).strftime('%m-%d 周四 %H:%M')+'\n你在：浪花汉堡\n在做：打零工')
        with patch.object(scheduler,'read_overview',AsyncMock(return_value=page)):
            await scheduler.tick(plugin,cfg,now)
            self.assertEqual(plugin._dispatch.call_args.args[2],[notice])
            plugin._dispatch.reset_mock()
            state['pending']=[]
            plugin._active_plan_offer=None
            plugin.mcp_recovery.refresh=True
            state['heartbeat']['status']='failed'
            await scheduler.tick(plugin,cfg,now)
            plugin._dispatch.assert_not_called()
            self.assertFalse(plugin.mcp_recovery.refresh)
        event_data=dict(fishworld_wake_id='wf',fishworld_heartbeat_snapshot=dict(scope=scope,wake_id='wf',work_notice='active-job'))
        event=NS(unified_msg_origin=scope[0],message_obj=NS(message_id='fishworld_wf'),get_extra=event_data.get)
        self.assertTrue(work_session(event,scope[0]))
        self.assertFalse(work_session(event,'other'))
        event_data['fishworld_manual_test']=True
        self.assertFalse(work_session(event,scope[0]))

    async def test_look_keeps_the_query_and_never_charges(self):
        scene=NativeMenu("在这里能买（world_do 填 id，count 是买几件）：\n· 速干运动背心 wear-tank-sport —— 70 贝一套\n",full=True)
        turn={"memory":NS(checks=Conditions()),"human":"看看再买","previous":"购物"}
        args={"id":"look-wear-tank-sport"}
        with patch.object(world_precheck,'_menu_from_snapshot',return_value=scene):
            self.assertTrue(scene.options.shop)
            self.assertEqual(await world_precheck.prepare(None,None,turn,"world_do",args),"")
            self.assertEqual(args,{"id":"look-wear-tank-sport"})
            self.assertIn("尚未付款",await world_precheck.prepare(None,None,turn,"world_do",{"id":"buy-nonexistent"}))

    def test_delta_retains_current_menu_not_stale_location(self):
        moment=datetime(2026,12,24,14,17,tzinfo=BEIJING)
        base=city.sections("12-24 周四 14:16 · 晴\n你在：浪花汉堡\n身体：有点饿\n钱包：50 贝\n\n这里能买（world_do）：\n· 面包 bread")
        delta="5 秒里没有新的\n—— 现在 14:17 · 在浪花汉堡 · 身体：饱了 · after: test"
        body,view,compact=city.merge(base,delta,moment)
        self.assertIn("面包 bread",body)
        self.assertEqual(view[1]['身体'],'饱了')
        diag={}
        self.assertIsNone(city.merge(base,delta.replace('浪花汉堡','服装店'),moment,diagnostic=diag))
        self.assertEqual(diag['reason'],'location')
        self.assertTrue(city.elapsed({'在做':'打零工（14:17 下班）'},moment))

    def test_transport_and_nested_model_errors(self):
        e=RuntimeError("HTTP 503 Service Unavailable")
        self.assertEqual([transport.retry_delay(e,i) for i in (1,2,3)],[4,8,16])
        self.assertGreaterEqual(transport.retry_delay(RuntimeError("HTTP 429"),1),30)
        nested=RuntimeError("retry ended")
        inner=RuntimeError("upstream error")
        inner.status_code=500
        nested.__cause__=inner
        self.assertTrue(_provider_unavailable(nested))
        self.assertEqual(native.llm._failure(nested),('http_500',True))
        self.assertFalse(_provider_unavailable(RuntimeError("content_filter")))
        self.assertFalse(native.llm._failure(ValueError("content_policy"))[1])


if __name__=='__main__':unittest.main(argv=[__file__])
