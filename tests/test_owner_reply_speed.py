"""Small offline checks of the owner-only fast path. No QQ, network or real records."""
import asyncio
import copy
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import httpx
import test_evening_native
from data.plugins.dafeiyu_dialogue import action_continuity as actions, provider_contract as contract
from data.plugins.dafeiyu_dialogue import reply_transport, turn_progress, owner_window, owner_context
from data.plugins.astrbot_plugin_dafeiyu_draw import background
from dafeiyu.dialogue import free_expression, prompt_cache
from dafeiyu.memory.owner_days import OWNER, ORIGIN
from dafeiyu.runtime import diagnostics as diag, model_routes
from dafeiyu.world import prefetch


class Input:
    unified_msg_origin = ORIGIN
    message_str = '你现在在哪呀'
    def __init__(self):
        self.extra = dict(dafeiyu_generation_contract=True,dafeiyu_context_epoch=7)
        self.message_obj = NS(message_id='7',raw_message={'post_type':'message','message_type':'private'})
    def get_extra(self,k,default=None):return self.extra.get(k,default)
    def set_extra(self,k,v):self.extra[k]=v
    def get_group_id(self):return ''
    def get_sender_id(self):return OWNER
    def is_stopped(self):return False
    def is_private_chat(self):return True


class FastReply(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.event=Input()
        self.turn=diag.Turn(self.event)
        self.event.set_extra(diag.KEY,self.turn)

    async def test_same_decision_only_and_read_revision(self):
        self.assertTrue(prefetch.current_question('听澜，你现在在哪，正在做什么？'))
        for q in ('昨天你在哪里？','她说“你在哪”','如果你现在在家呢','去超市'):
            self.assertFalse(prefetch.current_question(q))
        scope=object()
        mem=NS(identity=(scope,7),revision=0,lock=asyncio.Lock())
        turn=dict(memory=mem,human=self.event.message_str)
        self.event.set_extra(actions.KEY,turn)
        batch=actions.StatusReads(NS(context=object(),world_action_memory=mem),self.event,turn)
        async def native(*args,**kwargs):
            await asyncio.sleep(0)
            return '11-25 周三 21:08 · 晴 2°C\n你在：家\n在做：读书'
        tool=NS(call=AsyncMock(side_effect=native))
        with patch.object(actions,'binding_scope',return_value=scope):
            results=await asyncio.gather(*(batch.fetch(tool,None,{}) for _ in range(2)))
            self.assertEqual(results[0],results[1])
            self.assertEqual(tool.call.await_count,1)
            await batch.fetch(tool,None,{'full':True})
            mem.revision+=1
            await batch.fetch(tool,None,{})
            batch.reset()
            await batch.fetch(tool,None,{})
            self.assertEqual(tool.call.await_count,4)
            batch.reset()
            tool.call=AsyncMock(return_value='[E_RATE] later')
            await batch.fetch(tool,None,{})
            await batch.fetch(tool,None,{})
            self.assertEqual(tool.call.await_count,2)

    async def test_keep_her_voice_only_for_verified_present_facts(self):
        e=self.event
        e.set_extra('dafeiyu_direct_now_question',True)
        voice=AsyncMock(return_value=NS(completion_text=json.dumps({'parts':['我现在在书店呢']})))
        p=NS(review_stats={},metered_provider=lambda *_:NS(text_chat=voice))
        source=free_expression.fact('当前位置','在书店','在书店')
        answer=await free_expression.compose(p,e,source,provider=object(),draft='我现在在公园呀')
        self.assertEqual(answer,'我现在在书店呀')
        voice.assert_not_awaited()
        await free_expression.compose(p,e,source,provider=object(),draft='今天我有点想家。')
        voice.assert_awaited_once()
        self.assertEqual(self.turn.calls['expression_skipped'],1)

    async def test_only_the_verified_optional_opening_is_projected(self):
        e=self.event
        tool=NS(name='world_go',mcp_server_name='fish-world',parameters={'properties':{}})
        req=NS(func_tool=NS(tools=[tool]))
        e.set_extra('dafeiyu_native_request',req)
        turn_progress.prepare(e,req,5)
        self.assertNotIn('interim_text',tool.parameters['properties'])
        tool=req.func_tool.tools[0]
        self.assertIn('interim_text',tool.parameters['properties'])
        send=AsyncMock(return_value=True)
        plugin=NS(config={},context=NS(get_registered_star=lambda _:NS(star_cls=NS(replies=NS(send_interim=send)))))
        with patch.object(turn_progress,'_send',new=AsyncMock(return_value=True)) as outgoing:
            await turn_progress.before(plugin,e,tool,{'interim_text':'我已经到了'})
            outgoing.assert_not_awaited()
            args={'place':'海边','interim_text':'我也想去吹吹风'}
            await turn_progress.before(plugin,e,tool,args)
            self.assertEqual(args,{'place':'海边'})
            outgoing.assert_awaited_once()
        self.assertFalse(e.get_extra(turn_progress.KEY))
        await turn_progress._deliver(plugin,e,'我也想去吹吹风')
        self.assertIn('first_interim',self.turn.phases)
        self.assertNotIn('first_reply',self.turn.phases)
        self.assertEqual(turn_progress.without_city_echo(e,'我也想去吹吹风。现在刚到'), '现在刚到')

    async def test_optional_drawing_reply_after_admission_and_separate_delivery(self):
        e=self.event
        e.message_str='拍张照片给我看看'
        ctrl=NS()
        worker=NS(context=NS(get_registered_star=lambda _:NS(star_cls=ctrl,activated=True)),closing=False,
                  background_tasks=set(),lock=asyncio.Lock(),pending=None,_allowed=lambda _:True)
        draw=NS(name='dafeiyu_draw',parameters={'properties':{}})
        req=NS(func_tool=NS(tools=[draw]))
        e.set_extra('dafeiyu_native_request',req)
        turn_progress.prepare(e,req,5)
        self.assertNotIn('interim_text',req.func_tool.tools[0].parameters['required'])
        done=asyncio.Event()
        async def render():
            job=e.get_extra(background.KEY)
            self.assertTrue(await job.start(1))
            await done.wait()
            job.archived=True
        async def speak(current):
            job=current.get_extra(background.KEY)
            self.assertTrue(job.admitted and job.detached and not job.mid)
        spoken=AsyncMock(side_effect=speak)
        e.set_extra(background.DRAW_INTERIM,spoken)
        with patch.object(background.Job,'current_epoch',return_value=True),patch.object(background.Job,'reserve',return_value=True):
            try:
                reply=await background.launch(worker,e,ctrl,None,render)
                self.assertEqual(json.loads(reply)['delivery'],'pending')
                spoken.assert_awaited_once()
                self.assertIn('picture_handoff',self.turn.phases)
                self.assertNotIn('first_reply',self.turn.phases)
            finally:
                done.set()
                await asyncio.gather(*worker.background_tasks)
        self.assertIsNone(worker.pending)

    def test_expanded_request_preserves_rounds_and_distinct_revisions(self):
        def block(name,body):
            return '\n<!-- BEGIN_DAFEIYU_'+name+' -->\n'+body+'\n<!-- END_DAFEIYU_'+name+' -->'
        a=block('WORLD_PREFETCH','{"version":1}')
        b=block('WORLD_PREFETCH','{"version":2}')
        pref=block('PREFERENCES','{"voice":true}')
        msg=[{'role':'system','content':contract.MARKER+a+pref+a+b},
             {'role':'user','content':'前一条'},{'role':'assistant','content':'原样保留'},
             {'role':'user','content':'嗯'}]
        before=copy.deepcopy(msg)
        req=NS(_dafeiyu_history_window=NS(wire_kept=2))
        with patch.object(prompt_cache,'_settled_ack',return_value=True),patch.object(prompt_cache,'_repeated_itinerary',return_value=True):
            prompt_cache.project_turn_data(msg,contract.MARKER,private_chat=True,private_request=req,cache_window=True)
        self.assertEqual(msg[1:3],before[1:3])
        self.assertEqual(msg[-1]['content'].count('"version":1'),1)
        self.assertEqual(msg[-1]['content'].count('"version":2'),1)
        self.assertLess(msg[-1]['content'].index('PREFERENCES'),msg[-1]['content'].index('WORLD_PREFETCH'))

        data=[{'role':'user','content':'旧记录'+str(i)} for i in range(20)]
        old=owner_window.OwnerWindow(NS())
        old._schema_tokens=10
        old.fit({},list(data))
        new=owner_window.OwnerWindow(NS())
        new._schema_tokens=210
        new._reply_overhead=200
        with patch.object(owner_window,'RECHECK',old.wire_tokens):
            kept=list(data)
            new.fit({},kept)
            self.assertEqual(kept,data)
            self.assertEqual(new.wire_tokens,old.wire_tokens+200)

    async def test_merge_preview_uses_no_early_input_and_ignores_changed_epoch(self):
        from collections import Counter
        e=self.event
        turn=NS(actor=OWNER,origin=ORIGIN,is_group=False)
        index=NS(preview=lambda *args:('ordering',),sync_and_rank=lambda *a,preview=None,**kw:preview)
        plugin=NS(_index=index,_learning=NS(context_epoch=lambda:7),feature=lambda name:True,
                  growth_enabled=lambda:True,identity=lambda event:turn,selected=lambda t:True,
                  catalog=lambda **kw:NS(read=lambda *a:NS(unavailable=False,items=[])),
                  _preview_jobs=set(),review_stats=Counter())
        task=owner_context.prewarm(plugin,e,None,query='你在哪')
        self.assertIsNotNone(task)
        await task
        self.assertNotIn('jingjing_original_input',e.extra)
        e.set_extra('dafeiyu_context_epoch',8)
        self.assertIsNone(await owner_context.rank_private(plugin,e,index,turn,'你在哪',[]))

    async def test_primary_and_backup_keep_sessions_independent(self):
        hooks=reply_transport.Connections()
        marker=diag.CURRENT.set(self.turn)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(200))) as client:
                for name in (model_routes.PRIMARY,model_routes.BACKUP):
                    p=NS(provider_config={'id':name},client=NS(_client=client,base_url=httpx.URL('https://invalid.test')))
                    hooks.attach(p)
                    with diag.phase('model'), hooks.attempt(p,True):
                        await client.post('https://invalid.test/',json={'note':'not-logged'})
                self.assertEqual(len(client.event_hooks['request']),1)
                hooks.close()
                self.assertFalse(client.event_hooks['request'])
            row=diag.clean_row(self.turn.finish(self.event))
            self.assertEqual(row['calls']['model'],2)
            self.assertEqual(row['calls']['http_requests'],2)
            self.assertTrue({'model_primary','model_backup','http_headers','first_model','next_model'}<=row['phases_ms'].keys())
            self.assertNotIn('not-logged',str(row))
        finally:
            hooks.close()
            diag.CURRENT.reset(marker)


if __name__=='__main__':
    unittest.main()
