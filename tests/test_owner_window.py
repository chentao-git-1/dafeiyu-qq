"""Synthetic owner windows. No saved chat, network, paid request or QQ transport."""
import copy
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import test_fallback_recovery as native
from data.plugins.dafeiyu_dialogue import owner_window as ow, provider_contract as pc
from data.plugins.dafeiyu_dialogue.turn_history import DialogueTurnTruncator
from astrbot.core.agent.message import Message


def config():
    return NS(enforce_max_turns=48, truncate_turns=5, max_context_tokens=ow.CONTEXT)


def provider(key, capacity=ow.CONTEXT):
    source, model = ow.ROUTES[key]
    return dict(id=key, model=model, provider_source_id=source, max_context_tokens=capacity,
                type='openai_chat_completion', key=['synthetic'], modalities=['text', 'tool_use'])


def rows(turns, per=2, width=8):
    data = [dict(role='system', content='system')]
    for i in range(turns):
        data.append(dict(role='user', content=f'u{i}'))
        data.extend(dict(role='assistant', content='答'*width) for _ in range(per-1))
    return data


def generated(request=None, private=True, enabled=True, backup=ow.CONTEXT):
    owner = NS(closed=False)
    req = request or NS(_owner_private_memory=True)
    req._dafeiyu_generation_binding = (owner,'nonce',[],private)
    r = NS(provider=NS(provider_config=provider(ow.PRIMARY)), req=req,
           fallback_providers=[NS(provider_config=provider(ow.BACKUP,backup))],
           request_context_manager_config=config(),request_context_manager=None)
    req._dafeiyu_history_window = DialogueTurnTruncator.for_runner(r,enabled)
    ow.configure(r, owner)
    return r


class OwnerWindows(unittest.IsolatedAsyncioTestCase):
    async def test_boundaries_and_native_preservation(self):
        for n, expected in [(95,95),(120,120),(121,121),(160,160),(161,161),(205,205),(944,944),(945,944)]:
            w=generated().request_context_manager
            data=[Message(**v) for v in rows(n,6)]
            original=list(data)
            kept=await w.process(data,88000)
            self.assertEqual(sum(v.role=='user' for v in kept),expected)
            self.assertEqual(kept[1].content,'u'+str(n-expected))
            self.assertEqual((w.capacity,w.kept,w.removed),(944,expected,n-expected))
            self.assertIs(await w.process(kept,999999),kept)
            self.assertEqual(data,original)

    async def test_dense_shape_preserves_turns_with_adjacent_assistant_text(self):
        w=generated().request_context_manager
        data=rows(160,8)
        native_rows=[Message(**v) for v in data]
        self.assertEqual(len(await w.process(native_rows)),1281)
        wire=list(data)
        w.fit({},wire)
        self.assertEqual((w.kept,w.wire_kept),(160,160))
        self.assertEqual(wire[1]['content'],'u0')
        self.assertEqual(w.folded,864)
        self.assertEqual(wire[2]['content'],'\n'.join(['答'*8]*7))
        self.assertEqual(wire[-128:],data[-128:])
        self.assertEqual(w.limit,'none')
        self.assertEqual(len(data),1281)
        self.assertEqual(wire[0],data[0])
        self.assertEqual(wire[-1],data[-1])

    def test_scope_capacity_and_fallback(self):
        for r in (generated(private=False),generated(enabled=False),
                  generated(NS(_owner_private_memory=False)),generated(backup=ow.LEGACY),
                  generated(NS(_owner_private_memory=True,model='explicit'))):
            self.assertIsNone(r.request_context_manager)
            self.assertEqual(r.request_context_manager_config.max_context_tokens,ow.LEGACY)
            self.assertEqual(r.provider.provider_config['max_context_tokens'],ow.CONTEXT)
        self.assertEqual(generated(backup=64000).request_context_manager_config.max_context_tokens,64000)
        self.assertIsInstance(generated().request_context_manager,ow.OwnerWindow)

    def test_loaded_status(self):
        pool={k:NS(provider_config=provider(k)) for k in ow.ROUTES}
        conf={'agent_runner':{'config':{'compression':dict(max_turns=48,trim_turns=5)}}}
        plugin=NS(model_routes_ready=True,config=dict(owner_cache_window=True),
                  context=NS(get_config=lambda:conf,get_provider_by_id=pool.get))
        self.assertTrue(ow.policy_status(plugin)['long_ready'])
        pool[ow.BACKUP].provider_config['model']='different'
        self.assertFalse(ow.policy_status(plugin)['long_ready'])

    def test_each_call_measures_actual_payload(self):
        w=ow.OwnerWindow(config())
        data=rows(160,2,1300)
        w._previous_usage=190000
        short=list(data)
        w.fit({},short)
        self.assertEqual(w.wire_kept,160)
        self.assertGreater(w.wire_tokens,192000)
        self.assertTrue(w.reviewed)
        large=list(data)
        w.fit(dict(tools=[{'description':'字'*860000}]),large)
        self.assertLess(len(large),len(short))
        self.assertEqual(w.limit,'tokens')
        self.assertEqual(large[-1],data[-1])
        tiny=rows(160)
        w._previous_usage=950000
        w.fit({},tiny)
        self.assertEqual(w.wire_kept,160)
        self.assertFalse(w.reviewed)

    def test_long_input_keeps_recent_rounds_and_hard_boundary(self):
        w=generated().request_context_manager
        self.assertEqual(w._schema_tokens,0)
        for n in (232000,512000,800000,970000):
            data=rows(60)
            data.append(dict(role='user',content='字'*n))
            w.fit({},data)
            self.assertEqual(w.wire_kept,61)
            self.assertEqual(data[-1]['content'],'字'*n)
            self.assertGreater(w.wire_tokens,n)
            w.verify(dict(messages=data),{})
        huge=[dict(role='user',content='字'*1050000)]
        with self.assertRaises(ValueError):
            w.fit({},huge)
        self.assertEqual(len(huge[0]['content']),1050000)

    def test_unmeasurable_schema_reserves_space_even_inside_recent_window(self):
        w=ow.OwnerWindow(config())
        self.assertIsNone(w._schema_tokens)
        data=rows(60)
        data.append(dict(role='user',content='字'*970000))
        w.fit({},data)
        self.assertLess(w.wire_kept,16)
        self.assertGreaterEqual(w.wire_kept,1)
        self.assertEqual(len(data[-1]['content']),970000)
        self.assertLessEqual(w.wire_tokens+ow.OUTPUT+16384,ow.CONTEXT)

    def test_closing_and_tools_never_split(self):
        w=ow.OwnerWindow(config())
        data=rows(140,6)
        data.extend([dict(role='user',content='active'),
                     dict(role='assistant',content='',tool_calls=[{'id':'q'}]),
                     dict(role='tool',tool_call_id='q',content='新'*210000),
                     dict(role='user',content='closing')])
        last=copy.deepcopy(data[-4:])
        w.fit({},data,closing=True)
        self.assertEqual(data[-4:],last)
        self.assertEqual(data[1]['role'],'user')
        self.assertEqual(w.wire_kept,141)

    async def test_only_old_receipts_in_copy(self):
        w=ow.OwnerWindow(config())
        data=[]
        for i in range(150):
            call=dict(type='function',id=str(i),function=dict(name='lookup',arguments='{}'))
            data.extend([dict(role='user',content=str(i)),dict(role='assistant',content='',tool_calls=[call]),
                         dict(role='tool',tool_call_id=str(i),content='t'*480),
                         dict(role='assistant',content='ok')])
        stored=[Message(**v)for v in data]
        await w.process(stored)
        wire=list(data)
        w.fit({},wire)
        self.assertEqual(sum(r['role']=='tool' and r['content']!='t'*480 for r in wire),134)
        self.assertEqual(wire[-64:],data[-64:])
        self.assertEqual(stored[2].content,'t'*480)
        self.assertEqual(data[2]['content'],'t'*480)

    def test_reasoning_media_and_final_sdk_limits(self):
        w=ow.OwnerWindow(config())
        data=rows(160,4)
        for row in data:
            if row['role']=='assistant':
                row['reasoning_content']='r'
        w.fit({},data)
        self.assertEqual(w.wire_items,939)
        self.assertEqual(w.limit,'items')
        self.assertFalse(w.folded)
        self.assertEqual(len(data)%4,1)
        image={'type':'image_url','image_url':{'url':'data:image/png;base64,'+'A'*1000000}}
        data.append(dict(role='user',content=[image]))
        w.fit({},data)
        self.assertLess(w.wire_tokens,192000)
        self.assertEqual(data[-1]['content'],[image])
        with self.assertRaises(ValueError):
            w.verify(dict(messages=rows(160,7)),{})
        with self.assertRaises(ValueError):
            w.verify(dict(messages=data),dict(max_tokens=1048000))
        with self.assertRaises(ValueError):
            w.verify(dict(messages=data),dict(messages=[]))

    def test_item_boundary_retains_longest_suffix_and_no_partial_turn(self):
        w=ow.OwnerWindow(config())
        data=rows(510)
        wire=list(data)
        w.fit({},wire)
        self.assertEqual((w.wire_kept,w.wire_items,w.limit),(471,943,'items'))
        self.assertEqual(wire,[data[0]]+data[-942:])
        self.assertEqual(w.folded,0)
        self.assertEqual(len(data),1021)
        w.fit({},wire)
        self.assertEqual((w.wire_kept,w.wire_items,w.limit),(471,943,'none'))

    def test_packing_respects_metadata_and_never_merges_people(self):
        pair=[dict(role='assistant',content='first'),dict(role='assistant',content='second')]
        fenced=[dict(role='user',content='other'),
                dict(role='assistant',content='by name',name='named'),
                dict(role='assistant',content='think',reasoning_content='more'),
                dict(role='assistant',content=[dict(type='image_url',image_url={'url':'placeholder'})]),
                dict(role='assistant',content='',tool_calls=[dict(id='call')]),
                dict(role='tool',content='receipt',tool_call_id='call'),
                dict(role='system',content='system')]
        for left in fenced:
            original=pair+[left]+pair
            wire=copy.deepcopy(original)
            self.assertEqual(ow._pack_bubbles(wire,0,len(wire)),2)
            self.assertEqual(wire,[dict(role='assistant',content='first\nsecond'),left,
                                   dict(role='assistant',content='first\nsecond')])
            self.assertEqual(len(original),5)

    def test_no_unnecessary_rewriting(self):
        w=ow.OwnerWindow(config())
        data=rows(180,5)
        before=copy.deepcopy(data)
        w.fit({},data)
        self.assertEqual(data,before)
        self.assertEqual((w.wire_kept,w.folded,w.limit),(180,0,'none'))

    def test_expansion_cannot_cross_byte_limit_or_split_a_tool_result(self):
        from unittest.mock import patch
        w=ow.OwnerWindow(config())
        media=dict(type='image_url',image_url={'url':'data:image/png;base64,'+'A'*30000})
        block=[dict(role='user',content=[media]),dict(role='assistant',content='',tool_calls=[{'id':'q'}]),
               dict(role='tool',tool_call_id='q',content='receipt')]
        recent=rows(40)[1:]
        wire=[dict(role='system',content='test')]+block+recent
        with patch.object(ow,'MAX_BYTES',12000):
            w.fit({},wire)
            self.assertEqual(w.limit,'bytes')
            self.assertEqual(wire[1:],recent)
            with self.assertRaises(ValueError):
                w.fit({},block)

    async def test_usage_calibrates_only_matching_owner_route_and_last_total(self):
        owner=NS(closed=False)
        def build(cid):
            req=NS(_owner_private_memory=True,conversation=NS(cid=cid),
                   _dafeiyu_generation_binding=(owner,'nonce',[],True))
            runner=NS(req=req,provider=NS(provider_config=provider(ow.PRIMARY)),fallback_providers=[],
                      request_context_manager_config=config())
            req._dafeiyu_history_window=DialogueTurnTruncator.for_runner(runner,True)
            ow.configure(runner,owner)
            return runner.request_context_manager
        model=ow.ROUTES[ow.PRIMARY][1]
        initial=build('current')
        small=rows(150,2,4000)
        initial.fit({'model':model},small)
        initial.verify(dict(messages=small),{})
        initial.observe_usage(NS(input=855000,total=855200))
        self.assertNotIn('current',repr(owner._owner_window_feedback))
        self.assertNotIn('答',repr(owner._owner_window_feedback))
        for cid,route,total,matched in [('current',model,855200,True),
                                        ('elsewhere',model,855200,False),
                                        ('current',ow.ROUTES[ow.BACKUP][1],855200,False),
                                        ('current',model,954000,False)]:
            w=build(cid)
            await w.process([Message(role='user',content='test')],total)
            wire=rows(200,2,4000)
            w.fit({'model':route},wire)
            self.assertEqual(bool(w._sample),matched)
            self.assertEqual(w.wire_kept<200,matched)
            self.assertEqual(wire[-2]['content'],'u199')
            tiny=rows(3)
            w.fit({'model':route},tiny)
            self.assertEqual(w.wire_kept,3)

    def test_feedback_credit_is_bounded_and_cannot_hide_new_data(self):
        w=ow.OwnerWindow(config())
        w._sample=(3000,300000,0)
        self.assertEqual(w._adjust(900000,300000),891808)
        self.assertEqual(w._adjust(900000,0),900000)
        w._sample=(320000,160000,0)
        self.assertEqual(w._adjust(140000,20000),160000)
        w._sample=(320000,160000,155000)
        self.assertEqual(w._adjust(140000,20000),145000)

    def test_varied_tool_histories_keep_exact_latest_suffix(self):
        import random
        rng=random.Random(20261229)
        for turns in (120,161,190,265,330,480):
            original=[dict(role='system',content='seed')]
            for n in range(turns):
                original.append(dict(role='user',content='question'+str(n)))
                if rng.choice([True,False]):
                    original.extend([dict(role='assistant',content='',tool_calls=[dict(id=str(n))]),
                                     dict(role='tool',tool_call_id=str(n),content='evidence'+str(n))])
                for j in range(rng.randint(1,6)):
                    original.append(dict(role='assistant',content=f'reply-{n}-{j}'))
            w=ow.OwnerWindow(config())
            wire=list(original)
            w.fit({},wire)
            w.verify(dict(messages=wire),{})
            labels=[m['content'] for m in wire if m['role']=='user']
            first=turns-len(labels)
            self.assertEqual(labels,['question'+str(n) for n in range(first,turns)])
            self.assertEqual(wire[0],original[0])
            current=next(i for i,r in enumerate(original) if r.get('content')==labels[0])
            def expand(seq):
                return [(row['role'],text) for row in seq for text in row['content'].split('\n')]
            self.assertEqual(expand(wire[1:]),expand(original[current:]))
            for i,row in enumerate(wire):
                if row['role']=='tool':
                    self.assertEqual(wire[i-1]['tool_calls'][0]['id'],row['tool_call_id'])
            self.assertLessEqual(w.wire_items,944)

    def test_tool_schema_reservation_and_explicit_output(self):
        w=ow.OwnerWindow(config())
        w.measure_tools(NS(openai_schema=lambda **kw:[dict(description='工'*90000)]))
        self.assertGreater(w._schema_tokens,90000)
        self.assertGreater(w._schema_bytes,260000)
        original=rows(190,2,4100)
        wire=list(original)
        w.fit({'max_completion_tokens':220000},wire)
        self.assertEqual(w.limit,'tokens')
        self.assertLess(w.wire_kept,190)
        w.fit({'tools':[{'type':'function'}]},original)
        self.assertEqual(w.wire_kept,190)
        w.measure_tools(NS(openai_schema=lambda **kw:None))
        self.assertIsNone(w._schema_tokens)

    async def test_real_reset_and_provider_projection(self):
        hooks=pc.ProviderContracts()
        self.addCleanup(hooks.close)
        providers=[native.ProviderOpenAIOfficial(provider(k),{}) for k in ow.ROUTES]
        for p in providers:
            self.addAsyncCleanup(p.terminate)
            self.assertTrue(hooks.install(p))
        nonce=pc.arm_contract(True)
        self.addCleanup(pc.arm_contract,False)
        from astrbot.core.provider.entities import TokenUsage
        data=rows(159,6)[1:]
        req=native.ProviderRequest(prompt='current',contexts=data,
              system_prompt=native.request_contract('test',{},True,nonce=nonce))
        req.conversation=NS(cid='test-bound-session',token_usage=0)
        req._owner_private_memory=True
        hooks.bind_request(req,nonce,private_chat=True,owner_cache_window=True)
        runner=native.ToolLoopAgentRunner()
        await runner.reset(providers[0],req,native.ContextWrapper(context=None),None,
                           native.BaseAgentRunHooks(),enforce_max_turns=48,truncate_turns=5,
                           fallback_providers=providers[1:])
        w=runner.request_context_manager
        self.assertIsInstance(w,ow.OwnerWindow)
        runner.run_context.messages=await w.process(runner.run_context.messages,88586)
        payloads=[]
        async def query(payload,*args,**kw):
            payloads.append(copy.deepcopy(payload))
            return native.LLMResponse(role='assistant',usage=TokenUsage(input_other=10000,input_cached=5000,output=45),
                                      completion_text=native.base.envelope('好'))
        for p in providers:
            p._query=AsyncMock(side_effect=query)
        for p in providers:
            runner.provider=p
            self.assertTrue([part async for part in runner._iter_llm_responses()])
            self.assertEqual(w._feedback['last'][2:4],(15045,15000))
        self.assertEqual(len(payloads),2)
        self.assertEqual(w.kept,160)
        self.assertEqual(w.wire_kept,160)
        self.assertGreater(w.folded,0)
        for payload in payloads:
            self.assertIn('current',str(payload['messages'][-1]))
            self.assertEqual(sum(m['role']=='user' for m in payload['messages']),160)
            self.assertEqual(len(payload['messages']),380)
            self.assertEqual(payload['response_format'],dict(type='json_object'))
        self.assertEqual(len(data),954)
        # Force the real runner's failover. The second inference must see the
        # same original turn and must not repeat native history truncation.
        runner.provider=providers[0]
        runner.fallback_providers=providers[1:]
        providers[0]._query=AsyncMock(return_value=native.LLMResponse(role='err',completion_text='fixture'))
        providers[1]._query.reset_mock()
        replies=[m async for m in runner._iter_llm_responses_with_fallback()]
        self.assertEqual(replies[-1].role,'assistant')
        providers[0]._query.assert_awaited_once()
        providers[1]._query.assert_awaited_once()
        self.assertEqual(payloads[1]['messages'],payloads[-1]['messages'])
        self.assertEqual(len(data),954)
        self.assertEqual(w.kept,160)


if __name__=='__main__':
    unittest.main()
