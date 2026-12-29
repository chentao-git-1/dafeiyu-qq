"""Offline checks for provider request copies, using synthetic receipts only."""
import copy
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

import test_independent_topics as independent
import test_semantic_dialogue as f
import test_owner_memory as memory
from astrbot.core.agent.message import ImageURLPart, Message, TextPart, ThinkPart
from dafeiyu.dialogue import prompt_cache, turn_audit
from dafeiyu.dialogue.generation import request_contract
from data.plugins.dafeiyu_dialogue import provider_contract as pc, self_mood, world_activity, world_format
from data.plugins.dafeiyu_dialogue.generation_workflow import GenerationWorkflow
from data.plugins.dafeiyu_dialogue.turn_history import DialogueTurnTruncator


def tool(name):
    return dict(type='function',function=dict(name=name,parameters={'type':'object','properties':{}}))


class FakeProvider:
    provider_config = dict(provider_source_id='aliyun-bailian',model='deepseek-v4.1-flash',max_context_tokens=131072)

    def __init__(self, repeat=False):
        self.repeat = repeat
        self.calls = []

    def _finally_convert_payload(self, payload):
        pass

    def _apply_provider_specific_request_overrides(self, payload, extra):
        pass

    async def text_chat(self, *, contexts, func_tool, **kwargs):
        payload = dict(messages=copy.deepcopy(list(contexts)))
        self._finally_convert_payload(payload)
        payload.update(tools=copy.deepcopy(func_tool.tools),tool_choice='auto')
        self._apply_provider_specific_request_overrides(payload,{})
        self.calls.append(payload)
        draw = len(self.calls)==1 or (self.repeat and len(self.calls)==2)
        return NS(usage=NS(input=89000,input_cached=79000,input_other=10000),
                  tools_call_name=['dafeiyu_draw'] if draw else [],tools_call_ids=['picture'] if draw else [],
                  completion_text='' if draw else '接着聊')


def window(private, previous=90000, tools=None):
    request=NS(_owner_private_memory=private,conversation=NS(token_usage=previous),
               _dafeiyu_generation_binding=(None,'c'*32,[],private),func_tool=tools)
    return DialogueTurnTruncator.for_runner(NS(req=request,provider=FakeProvider(),fallback_providers=[]),True)


def history(count):
    rows=[Message(role='system',content='base')]
    for i in range(count-1):
        rows.extend((Message(role='user',content=f'第{i}条原话'),Message(role='assistant',content=f'第{i}条回答')))
    return rows+[Message(role='user',content='当前消息')]


class CacheLayout(unittest.IsolatedAsyncioTestCase):
    async def picture(self, *, confirmed=True, repeat=False, change=False, follow=False):
        provider=FakeProvider(repeat)
        hooks=pc.ProviderContracts()
        self.addCleanup(hooks.close)
        self.assertTrue(hooks.install(provider))
        e=f.event('给我看看')
        active=NS(tools=[tool('dafeiyu_draw'),tool('world_now')])
        req=NS(_dafeiyu_history_window=window(True),_dafeiyu_progress_event=e)
        req._dafeiyu_history_window.extended=True
        e.set_extra('dafeiyu_native_request',req)
        e.set_extra('dafeiyu_draw_request',req)
        nonce='c'*32
        ctx=pc.NativeContexts([dict(role='system',content=request_contract('',{},True,nonce=nonce)),
                               dict(role='user',content=e.message_str)],nonce,private_chat=True,private_request=req)
        ctx.request=req
        await provider.text_chat(contexts=ctx,func_tool=active)
        self.assertEqual(active.tools[0]['function']['name'],'dafeiyu_draw')
        active.tools.pop(0)
        if change:
            active.tools.append(tool('world_go'))
        e.set_extra('dafeiyu_draw_tool_called',True)
        e.set_extra('dafeiyu_image_result',dict(generated=True,delivery='sent'))
        if confirmed:
            e.set_extra('dafeiyu_confirmed_delivery',[dict(kind='reply',media_types=['image'])])
        call=dict(type='function',id='picture',function=dict(name='dafeiyu_draw',arguments='{}'))
        ctx.extend([dict(role='assistant',tool_calls=[call],content=''),
                    dict(role='tool',tool_call_id='picture',content='[SYSTEM NOTICE] User sent follow-up messages' if follow else '已发图')])
        answer=await provider.text_chat(contexts=ctx,func_tool=active)
        self.assertEqual(answer.tools_call_name,[])
        self.assertIsNone(req._dafeiyu_history_window._draw_wire)
        self.assertNotIn(tool('dafeiyu_draw'),active.tools)
        e.send.assert_not_awaited()
        return provider.calls

    async def test_delivered_frame_prefix_without_second_drawing(self):
        a,b=await self.picture()
        self.assertEqual(a['tools'],b['tools'])
        self.assertEqual(a['messages'],b['messages'][:2])
        self.assertEqual(b['messages'][-1]['tool_call_id'],'picture')
        a,b,c=await self.picture(repeat=True)
        self.assertEqual(a['tools'],b['tools'])
        self.assertEqual(c['tools'],[tool('world_now')])

    async def test_unconfirmed_changed_and_new_input_keep_native_tools(self):
        for case in (dict(confirmed=False),dict(change=True),dict(follow=True)):
            a,b=await self.picture(**case)
            self.assertNotIn(tool('dafeiyu_draw'),b['tools'])
            self.assertNotEqual(a['tools'],b['tools'])
            if case.get('change'):
                self.assertIn(tool('world_go'),b['tools'])

    async def test_private_window_keeps_turns_and_preserves_full_archive(self):
        await memory.OwnerMemory.test_recent_turns_keep_full_pairs_and_respect_model_capacity(self)
        rows=history(89)
        rows[0].content='人设'*4000
        receipts=[]
        for i in range(68,0,-1):
            call=dict(id=str(i),type='function',function=dict(name='world_now',arguments='{}'))
            receipt=Message(role='tool',content='原始回执'*455,tool_call_id=str(i))
            receipts.append(receipt)
            rows[2*i:2*i]=[Message(role='assistant',content='',tool_calls=[call]),receipt]
        original=copy.deepcopy(rows)
        w=window(True,91533)
        kept=w.truncate_by_turns(rows,48,5)
        self.assertEqual((w.kept,w.capacity,w.window_mode),(89,120,'private_stable'))
        self.assertGreater(w.saved_turns,0)
        self.assertEqual(rows,original)
        self.assertEqual(len(kept),len(rows))
        wire=[m.model_dump(exclude_none=True) for m in kept]
        w.compact_wire(wire)
        self.assertTrue(any('回执已省略' in str(r.get('content')) for r in wire))
        self.assertEqual(rows,original)
        too_big=window(True,105000)
        too_big.truncate_by_turns(rows,48,5)
        self.assertEqual(too_big.saved_turns,0)
        self.assertLess(too_big.kept,89)
        tools=NS(openai_schema=lambda **kw:[tool('world_now')])
        w=window(True,95172,tools)
        self.assertEqual(w.truncate_by_turns(rows,48,5),original)
        self.assertEqual((w.kept,w.capacity,w.window_mode),(89,120,'private_recheck'))
        self.assertGreater(w.saved_turns,0)
        for registry in (NS(),NS(openai_schema=lambda **kw:[{'description':'大'*170000}])):
            guarded=window(True,95172,registry)
            guarded.truncate_by_turns(rows,48,5)
            self.assertEqual(guarded.saved_turns,0)
        media=copy.deepcopy(rows)
        media[-1].content=[ImageURLPart(image_url={'url':'https://example.invalid/photo'})]
        guarded=window(True,95172,tools)
        guarded.truncate_by_turns(media,48,5)
        self.assertEqual(guarded.saved_turns,0)
        self.assertEqual(rows,original)

    def test_world_block_uses_only_this_request_and_keeps_at_least_old_window(self):
        for count in (84,85,87,88,92,93,94):
            rows=history(count)
            for row in rows:
                if row.role=='assistant':
                    row.content=[ThinkPart(think='fixture'),TextPart(text=row.content)]
            w=window(False)
            kept=w.truncate_by_turns(rows,48,5)
            self.assertEqual((w.removed,w.kept),(40,count-40) if count<94 else (50,44))
            self.assertEqual(kept[1].content,'第40条原话' if count<94 else '第50条原话')
            self.assertEqual(kept[-1].content,'当前消息')
            self.assertEqual(w.truncate_by_turns(kept,48,5),kept)
            self.assertEqual(kept[2].content,rows[w.removed*2+2].content)
        media=history(89)
        media[81].content=[ImageURLPart(image_url={'url':'https://example.invalid/pic'})]
        w=window(False)
        w.truncate_by_turns(media,48,5)
        self.assertEqual((w.kept,w.window_mode),(44,'world_media'))
        large=history(89)
        large[81].content='很大'*12000
        w=window(False)
        w.truncate_by_turns(large,48,5)
        self.assertEqual((w.kept,w.saved_turns),(44,0))
        isolated=DialogueTurnTruncator.for_runner(NS(req=NS(),provider=FakeProvider()),False)
        isolated.truncate_by_turns(large,48,5)
        self.assertFalse(isolated.extended)
        # The live tool registry gives us a bounded cost for a longer block.
        registry = NS(openai_schema=lambda **kw:[tool('world_now')])
        for count in (84, 93, 94, 98, 103, 104, 113):
            window_now = window(False, tools=registry)
            full = history(count)
            kept = window_now.truncate_by_turns(full,48,5)
            old = window(False).truncate_by_turns(full,48,5)
            self.assertEqual(window_now.removed, 40 if count<104 else 60)
            self.assertEqual(kept[-(len(old)-1):],old[1:])
            self.assertEqual(kept[-1].content, '当前消息')
        priced = window(False,tools=registry)
        rows = history(99)
        rows[89].content = [ImageURLPart(image_url={'url':'https://example.invalid/prior.jpg'})]
        rows[123].content = [ImageURLPart(image_url={'url':'https://example.invalid/current.jpg'})]
        kept = priced.truncate_by_turns(rows,48,5)
        self.assertEqual(priced.removed,45)
        self.assertIn(rows[123],kept)
        self.assertNotIn(rows[89],kept)
        expensive = window(False,tools=NS(openai_schema=lambda **kw:[{'description':'大'*170000}]))
        self.assertEqual(expensive.truncate_by_turns(rows,48,5),window(False).truncate_by_turns(rows,48,5))

    def test_fresh_wake_and_memory_follow_stable_context(self):
        def block(name,body):
            return f'\n<!-- BEGIN_{name} -->\n{body}\n<!-- END_{name} -->'
        def project(t,place,*,action=False,retry=False):
            nonce='b'*32
            e=f.event('通知'+t)
            e.message_obj.message_id='fishworld_'+'a'*32
            e.set_extra('fishworld_wake_id','a'*32)
            turn_audit.arm(e,nonce)
            packet=dict(identity=dict(observed_at=t),beijing_now=t,character={'id':'鱼'},
                        current_human_source=dict(text=e.message_str),memory=[{'id':'保留的记忆'}])
            prompt=request_contract('',{},True,nonce=nonce)
            prompt+=block('DAFEIYU_WORLD_PREFETCH',place)
            prompt+=block('DAFEIYU_SELF_MOOD','本轮心情')
            prompt+=block('DAFEIYU_WORLD_CONTINUITY','前一步的进展')
            prompt+=block('DAFEIYU_SENT_RECEIPTS','确认送达的旧话')
            prompt+=block('DAFEIYU_DIALOGUE_V2','policy'+prompt_cache.DIALOGUE_DATA+json.dumps(packet,ensure_ascii=False))
            prompt+=block('DAFEIYU_LEARNING_DATA','资料：'+json.dumps(['原文'],ensure_ascii=False))
            turn_audit.expect(e,'WORLD_PREFETCH',place)
            source=[dict(role='system',content=prompt),dict(role='user',content='昨天的话'),
                    dict(role='assistant',content='昨天的回复'),dict(role='user',content=e.message_str)]
            if action:
                call=dict(id='act',type='function',function=dict(name='world_do',arguments='{}'))
                source.extend([dict(role='assistant',tool_calls=[call],content=''),
                               dict(role='tool',tool_call_id='act',content='已完成操作')])
                mood=dict(receipts={'a':'world_do:1'},sources={'world_do:1':('k',0,'已完成操作')})
                source=self_mood.project_receipts(source,NS(_dafeiyu_mood_turn=mood),pc.MARKER)
            payload=dict(messages=copy.deepcopy(source))
            token=world_format.RETRY_NOTE.set('本轮格式修复' if retry else '')
            try:
                with turn_audit.provider_attempt(nonce):
                    pc.constrain_payload(payload,True,cache_window=True)
            finally:
                world_format.RETRY_NOTE.reset(token)
            rows=payload['messages']
            self.assertEqual(rows[3]['role'],'user')
            tail=rows[3]['content']
            self.assertTrue(tail.endswith(e.message_str))
            self.assertLess(tail.index('保留的记忆'),tail.index(t))
            self.assertLess(tail.index('保留的记忆'),tail.index(place))
            self.assertEqual(source[3]['content'],e.message_str)
            self.assertNotIn('确认送达的旧话',rows[0]['content'])
            self.assertIn('确认送达的旧话',tail)
            if action:
                self.assertEqual(rows[4:],source[4:])
                self.assertEqual(tail.count('world_do:1'),1)
            self.assertIn('"current_event_source": {"kind": "fishworld_wake"',tail)
            return rows
        a=project('16:00','测试旧地点-甲号书店')
        b=project('16:05','测试新地点-乙号车站')
        self.assertEqual(a[:-1],b[:-1])
        self.assertEqual(a[-1]['content'].partition('16:00')[0],b[-1]['content'].partition('16:05')[0])
        self.assertIn('测试旧地点-甲号书店',a[-1]['content'])
        self.assertIn('测试新地点-乙号车站',b[-1]['content'])
        self.assertNotIn('测试旧地点-甲号书店',str(b))
        self.assertNotIn('16:00',str(b))
        c=project('16:05','测试新地点-乙号车站',action=True)
        d=project('16:05','测试新地点-乙号车站',action=True,retry=True)
        self.assertEqual(b[:3],c[:3])
        self.assertEqual(b[3]['content'].partition('\n【资料结束】')[0],
                         c[3]['content'].partition('\n<!-- BEGIN_DAFEIYU_MOOD_RECEIPTS -->')[0])
        self.assertEqual(c[3]['content'].partition('【资料结束】')[0],
                         d[3]['content'].partition('【资料结束】')[0])
        self.assertNotIn('本轮格式修复',str(c))
        self.assertEqual(d[3]['content'].count('本轮格式修复'),1)
        self.assertLess(a[-1]['content'].index('DAFEIYU_DIALOGUE_BACKGROUND'),
                        a[-1]['content'].index('DAFEIYU_LEARNING_DATA'))
        def private_view(t, place):
            packet = dict(character={'id':'听澜'}, verified_self={'note':'旧的 <原文>'},
                          identity={'observed_at':t}, current_human_source={'text':'你好'},memory=[{'id':'昨夜'}])
            base = json.dumps(packet,ensure_ascii=False).replace('<','\\u003c')
            background, live = prompt_cache._background(base)
            self.assertEqual({**json.loads(background),**json.loads(live)},packet)
            self.assertNotIn('<',background)
            self.assertEqual(prompt_cache._background(base+' '),(None,base+' '))
            raw = request_contract('',{},True,nonce='c'*32)
            raw += block('DAFEIYU_WORLD_EXPERIENCE',place)
            raw += block('DAFEIYU_DIALOGUE_V2','policy'+prompt_cache.DIALOGUE_DATA+base)
            raw += block('DAFEIYU_OWNER_RECALL','旧事\n昨天说过的细节')
            msg = [dict(role='system',content=raw),dict(role='user',content='你好')]
            prompt_cache.project_turn_data(msg,pc.MARKER,private_chat=True,private_input=('你好',None),
                                           cache_window=True)
            self.assertNotIn(place,msg[0]['content'])
            self.assertTrue(msg[1]['content'].endswith('你好'))
            return msg[1]['content']
        old, new = private_view('10:30','旧地点'), private_view('10:31','新地点')
        self.assertEqual(old.partition('10:30')[0],new.partition('10:31')[0])
        self.assertLess(new.index('昨天说过的细节'),new.index('10:31'))
        self.assertNotIn('旧地点',new)
        self.assertIn('新地点',new)

    async def test_repair_reuses_only_same_request_schema_and_complete_tool_chain(self):
        nonce = 'e'*32
        provider = FakeProvider()
        w = window(True)
        w.extended = True
        req = NS(_dafeiyu_history_window=w)
        source = [dict(role='system',content=request_contract('',{},True,nonce=nonce))]
        for i in range(43):
            source.extend([dict(role='user',content=[dict(type='text',text=str(i))]),
                           dict(role='assistant',content='原始文字'+str(i))])
        source.append(dict(role='user',content='问天气'))
        call = dict(id='call-1',type='function',function=dict(name='world_now',arguments='{}'))
        source.extend([dict(role='assistant',tool_calls=[call],content=None),
                       dict(role='tool',tool_call_id='call-1',content='海边今天有雨')])
        original = copy.deepcopy(source)
        schemas = [tool('world_go'),tool('world_now'),tool('dafeiyu_draw'),tool('world_history')]

        def send(frame, *, retry=False, tools=None):
            payload = dict(messages=list(source))
            marker = pc.WIRE_PREFIX.set(frame)
            token = world_format.RETRY_NOTE.set('请重排 JSON' if retry else '')
            try:
                pc.constrain_payload(payload,True,private_chat=True,private_input=('问天气',None),
                                     private_request=req,cache_window=True)
                if tools:
                    payload.update(tools=tools,tool_choice='auto')
                frame.prepare(provider,payload,{},True)
                return payload
            finally:
                world_format.RETRY_NOTE.reset(token)
                pc.WIRE_PREFIX.reset(marker)
        first = pc._WirePrefix(w,nonce)
        a = send(first,tools=schemas)
        b = send(first,tools=schemas[::-1])
        self.assertEqual(a,b)
        self.assertEqual(a['messages'][1]['content'],'0')
        self.assertEqual(schemas[0]['function']['name'],'world_go')
        first.observe(NS(usage=NS(input=91000),tools_call_name=[]))
        repair = pc._WirePrefix(w,nonce,repair=True)
        c = send(repair,retry=True)
        self.assertEqual(c['messages'][:-1],a['messages'])
        self.assertEqual(c['messages'][-2],source[-1])
        self.assertIn('请重排 JSON',c['messages'][-1]['content'])
        self.assertEqual(c['tools'],a['tools'])
        self.assertEqual(c['tool_choice'],'none')
        with self.assertRaises(ValueError):
            repair.observe(NS(tools_call_name=['world_go']))
        self.assertNotIn('tools',send(pc._WirePrefix(w,'f'*32,repair=True),retry=True))
        self.assertFalse(pc._complete_tool_tail([*source[:-1],dict(source[-1],tool_call_id='other')]))
        self.assertEqual(source,original)
        # Only the copy of a complete previous plain text part is canonicalized.
        source[1]['content'][0]['annotation']='keep'
        self.assertEqual(send(first,tools=schemas)['messages'][1],source[1])
        e=f.event('检查天气')
        e.message_obj.message_id='fishworld_'+'b'*32
        e.set_extra('fishworld_wake_id','b'*32)
        turn_audit.arm(e,nonce)
        with turn_audit.provider_attempt(nonce):
            w.kept=44
            w._world_schema=(provider,('aliyun-bailian','deepseek-v4.1-flash'),nonce,schemas)
            w._world_schema_fits=True
            rows=pc.WireMessages(copy.deepcopy(source))
            rows[-3]['content']='"current_event_source": {"kind": "fishworld_wake"'
            rows.append(dict(role='user',content='收尾'))
            closing=pc._WirePrefix(w,nonce,closing=True)
            payload=dict(messages=rows)
            closing.prepare(provider,payload,{},False)
            self.assertEqual(payload['tool_choice'],'none')
            self.assertEqual(payload['messages'],rows)
            self.assertEqual(sum(r['role']=='user' for r in rows),45)

    async def test_format_fix_preserves_sharing_and_retries_ambiguous_text(self):
        e=f.event('模拟自主轮次')
        e.message_obj.message_id='fishworld_'+'a'*32
        e.set_extra('fishworld_wake_id','a'*32)
        turn_audit.arm(e,'d'*32)
        e.set_extra(world_activity.FLOW,{'auto':True})
        message='外面下雨啦，\n想起你了'
        base=dict(claims=[],focus=['social'],expression='neutral',learning={})
        shared=dict(base,reply=message,fishworld={'share':'chat','topic':'下雨'})
        retry=AsyncMock(return_value=json.dumps(shared))
        e.set_extra('dafeiyu_native_request',NS(_dafeiyu_retry_format=retry))
        workflow=NS(config={'format_recovery_retries':1})
        async def parse(raw):
            return await GenerationWorkflow.parse_generation_response(workflow,e,raw)
        for value in (None, [], '  '):
            result=await parse(json.dumps(dict(base,reply=value,fishworld={'share':'quiet'})))
            self.assertTrue(world_activity.is_internal_reply(result.reply))
            self.assertEqual(e.get_extra(world_activity.EXT)['share'],'quiet')
        for choice in ('chat','progress'):
            row=dict(shared,reply=[message],fishworld={'share':choice,'topic':'下雨'})
            result=await parse(json.dumps(row,ensure_ascii=False).replace('\\n','\n'))
            self.assertEqual(result.reply,message)
            self.assertEqual(e.get_extra(world_activity.EXT)['share'],choice)
        retry.assert_not_awaited()
        for extra in (dict(reply=['甲','乙']),dict(heartbeat={'todo_done':['X']}),
                      dict(learning={'privacy':{'action':'forget_all'}}),dict(claims=[{}]),
                      dict(fishworld={'share':'quiet'}),dict(fishworld_plan={'a':1})):
            raw=json.dumps(dict(row,**extra))
            self.assertIsNone(world_format.repair_envelope(e,raw))
            self.assertIsNone(world_format.quiet_repair(e,raw))
        result=await parse(json.dumps(dict(shared,reply=None)))
        self.assertEqual(result.reply,message)
        self.assertEqual(e.get_extra(world_activity.EXT)['share'],'chat')
        retry.assert_awaited_once()
        e.send.assert_not_awaited()

    async def test_no_wait_for_a_reply(self):
        await independent.IndependentTopics.asyncSetUp(self)
        await independent.IndependentTopics.test_upgrade_with_pending_conversation_and_no_timed_share(self)


if __name__=='__main__':
    unittest.main(argv=[__file__])
