"""Offline checks for provider request copies, using synthetic receipts only."""
import asyncio
import copy
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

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
    async def launch_picture(self, event, tools):
        """Use the real draw tool, reservation and tool-result hook. Stub the paid render and QQ."""
        from data.plugins.astrbot_plugin_dafeiyu_draw import background as bg
        from data.plugins.astrbot_plugin_dafeiyu_draw.main import DafeiyuDraw
        from dafeiyu.media.drawing.works import WorkHistory
        from mcp.types import CallToolResult, TextContent
        folder=self.enterContext(TemporaryDirectory())
        works=WorkHistory(folder+'/images')
        bg.recover(works)
        epoch=works.begin(bg.OWNER,bg.ORIGIN)
        event.message_obj.message_id='100'
        event.set_extra('dafeiyu_context_epoch',2)
        controller=NS(learning_store=lambda:NS(context_epoch=lambda:2))
        platform=NS(bot=NS(call_action=NS(_dafeiyu_outbound_owner=True)))
        context=NS(get_registered_star=lambda _:NS(star_cls=controller,activated=True),
                   get_platform=lambda _:platform,send_message=AsyncMock(return_value={'message_id':111}))
        release=asyncio.Event()
        async def render(*args,**kwargs):
            job=event.get_extra(bg.KEY)
            self.assertTrue(await job.start(epoch))
            await release.wait()
            return await job.send([])
        drawer=NS(context=context,works=works,_allowed=lambda e:True,_intent=lambda e:{'mode':'new'},
                  pending=None,closing=False,background_tasks=set(),lock=asyncio.Lock(),
                  _draw=AsyncMock(side_effect=render))
        if not hasattr(tools,'remove_tool'):
            tools.remove_tool=lambda name:tools.tools.remove(tool(name))
        async def finish():
            release.set()
            await asyncio.gather(*drawer.background_tasks)
        self.addAsyncCleanup(finish)
        receipt=await DafeiyuDraw.draw_tool(drawer,event,'窗前的生活照','story_photo')
        result=CallToolResult(content=[TextContent(type='text',text=receipt)])
        await DafeiyuDraw.finish_drawing_tool(drawer,event,NS(name='dafeiyu_draw'),{},result)
        self.assertEqual(json.loads(receipt)['delivery'],'pending')
        content=[{'type':'text','text':part.text} for part in result.content]
        async def check():
            context.send_message.assert_not_awaited()
            self.assertEqual(bg.recent_status(works,2)['状态'],bg.STATE['rendering'])
            await finish()
            drawer._draw.assert_awaited_once()
            context.send_message.assert_awaited_once()
            self.assertEqual(bg.recent_status(works,2)['状态'],bg.STATE['sent'])
        return event.get_extra(bg.KEY),content,check

    async def background_turn(self, words='给我一张你的自拍', *, follow=False, mismatch=False,
                              active=True, offered=False, stale=False, rejection='', required=False,
                              notice=False, use_list=False, woke=False, actual=False, wrong_receipt=False,
                              wrong_call=False, stale_turn=False):
        """Replay a registered render, followed by an attempted call to the removed tool."""
        class RenderingProvider(FakeProvider):
            provider_config = dict(provider_source_id='opendesign',model='deepseek-v4.1-flash-1214',
                                   max_context_tokens=1048000)

            async def text_chat(self, *, contexts, func_tool, **kwargs):
                body = dict(messages=copy.deepcopy(list(contexts)))
                self._finally_convert_payload(body)
                if func_tool is not None:
                    body.update(tools=copy.deepcopy(func_tool.tools),tool_choice=kwargs.get('tool_choice','auto'))
                self._apply_provider_specific_request_overrides(body,{})
                self.calls.append(body)
                if rejection=='unsupported' and body.get('tool_choice')=='none':
                    error=ValueError('unsupported tool_choice')
                    error.status_code=400
                    raise error
                if rejection=='denied' and body.get('tool_choice')=='none':
                    error=ValueError('tool_choice access denied')
                    error.status_code=403
                    raise error
                if len(self.calls)>1 and func_tool is None:
                    assert kwargs['request_max_retries']==1
                draw=(body.get('tool_choice')=='auto' or rejection=='ignored' and 'tools' in body
                      or rejection=='always')
                return NS(usage=NS(input=125333,input_cached=116736,input_other=8597),
                          tools_call_name=['dafeiyu_draw'] if draw else [],tools_call_ids=['p'] if draw else [],
                          completion_text='' if draw else '接着聊')

        p=RenderingProvider()
        hooks=pc.ProviderContracts()
        self.addCleanup(hooks.close)
        self.assertTrue(hooks.install(p))
        e=f.event(words)
        tools=NS(tools=[tool('dafeiyu_draw'),tool('world_now')])
        req=NS(_dafeiyu_history_window=window(True),_dafeiyu_progress_event=e,func_tool=tools)
        req._dafeiyu_history_window.extended=True
        e.set_extra('dafeiyu_native_request',req)
        e.set_extra('dafeiyu_draw_request',req)
        e.set_extra('dafeiyu_generation_contract',True)
        nonce='b'*32
        ctx=pc.NativeContexts([dict(role='system',content=request_contract('',{},True,nonce=nonce)),
                               dict(role='user',content=words)],nonce,private_chat=True,
                              private_input=(words,None),private_request=req)
        ctx.request=req
        initial=await p.text_chat(contexts=ctx,func_tool=tools)
        self.assertEqual(initial.tools_call_name,['dafeiyu_draw'])
        if actual:
            job,content,check=await self.launch_picture(e,tools)
        else:
            if not offered:tools.tools.pop(0)
            job=NS(admitted=True,detached=True,event=e,state='rendering',mid='',live=lambda:active)
            e.set_extra('dafeiyu_background_picture',job)
            e.set_extra('dafeiyu_draw_tool_called',True)
            if stale:e.set_extra('dafeiyu_draw_request',object())
            if woke:e.set_extra('fishworld_wake_id','wake')
            receipt=json.dumps(dict(status='rendering',delivery='pending',generated=False,note='后台生成中'),ensure_ascii=False)
            e.set_extra('dafeiyu_draw_outcome',receipt)
            if follow:e.set_extra('dafeiyu_native_followups',{'f':object()})
            note='[SYSTEM NOTICE] User sent follow-up messages' if notice else '这轮已交给后台处理。'
            content=([dict(type='text',text=receipt),dict(type='text',text=note)] if use_list else receipt+'\n'+note)
        call_id='old' if wrong_call else 'p'
        if stale_turn:ctx.nonce='f'*32
        ctx.extend([dict(role='assistant',content='',tool_calls=[
                        dict(type='function',id=call_id,function=dict(name='dafeiyu_draw',arguments='{}'))]),
                    dict(role='tool',tool_call_id='other' if mismatch else call_id,
                         content='没有进行绘图' if wrong_receipt else content)])
        before=copy.deepcopy(list(ctx))
        native=copy.deepcopy(tools.tools)
        result=await p.text_chat(contexts=ctx,func_tool=tools,**({'tool_choice':'required'} if required else {}))
        self.assertEqual(tools.tools,native)
        self.assertEqual(list(ctx),before)
        self.assertEqual(job.state,'rendering')
        self.assertIsNone(e.get_extra('dafeiyu_image_result'))
        e.send.assert_not_awaited()
        if actual:await check()
        return result,p.calls

    async def test_single_pending_photo_gets_text_without_a_second_draw_proposal(self):
        for text in ('给我一张你的自拍','看看你在家的样子','拍张生活照吧','让我看看你现在的样子'):
            with self.subTest(text=text):
                answer,calls=await self.background_turn(text,use_list='样子' in text)
                self.assertEqual(answer.tools_call_name,[])
                self.assertEqual(len(calls),2)
                self.assertEqual(calls[-1]['tool_choice'],'none')
                self.assertEqual(calls[-1]['tools'],[tool('world_now')])
                self.assertEqual(calls[-1]['messages'][-1]['tool_call_id'],'p')

    async def test_mixed_or_unverified_photo_requests_keep_existing_choices(self):
        for opts in (dict(words='拍张自拍，再查一下今天的日程'),dict(words='看看你在家做饭的样子然后去上班'),
                     dict(follow=True),dict(notice=True),dict(mismatch=True),dict(active=False),
                     dict(stale=True),dict(woke=True),dict(offered=True),dict(required=True),
                     dict(wrong_call=True),dict(wrong_receipt=True),dict(stale_turn=True)):
            with self.subTest(opts=opts):
                _,calls=await self.background_turn(**opts)
                self.assertEqual(len(calls),2)
                self.assertEqual(calls[-1]['tool_choice'],'required' if opts.get('required') else 'auto')

    async def test_pending_photo_fallback_never_offers_another_render(self):
        for reason in ('unsupported','ignored'):
            with self.subTest(reason=reason):
                result,calls=await self.background_turn(rejection=reason)
                self.assertEqual(result.tools_call_name,[])
                self.assertEqual(len(calls),3)
                self.assertNotIn('tools',calls[-1])
                self.assertNotIn('tool_choice',calls[-1])
                self.assertEqual(calls[-1]['messages'][-1],calls[-2]['messages'][-1])

    async def test_background_reservation_and_delivery_are_independent_of_text(self):
        result,calls=await self.background_turn(actual=True)
        self.assertFalse(result.tools_call_name)
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[-1]['tool_choice'],'none')

    async def test_native_owner_adapter_after_background_photo_at_large_input(self):
        await self.native_owner_handoff()

    async def test_backup_owner_adapter_keeps_the_first_choice_without_an_extra_call(self):
        await self.native_owner_handoff(backup=True)

    async def test_direct_provider_iteration_without_runner_guard_keeps_none(self):
        await self.native_owner_handoff(guarded=False)

    async def test_native_pending_choice_unsupported_in_adapter_gets_one_text_fallback(self):
        await self.native_owner_handoff('unsupported')

    async def test_native_pending_choice_ignored_on_backup_cannot_propose_another_draw(self):
        await self.native_owner_handoff('ignored', backup=True)

    async def test_pending_mixed_text_and_tool_proposals_are_discarded_together(self):
        await self.native_owner_handoff('mixed')

    async def test_pending_proposal_for_a_remaining_tool_cannot_reach_runner(self):
        await self.native_owner_handoff('other', backup=True)

    async def native_owner_handoff(self, rejection='', *, backup=False, guarded=True):
        from astrbot.core.agent.hooks import BaseAgentRunHooks
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
        from astrbot.core.agent.tool import FunctionTool, ToolSet
        from astrbot.core.provider.entities import ProviderRequest
        from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
        from data.plugins.dafeiyu_dialogue import owner_window as ow
        from openai.types.chat import ChatCompletion

        route=ow.BACKUP if backup else ow.PRIMARY
        source,model=ow.ROUTES[route]
        provider=ProviderOpenAIOfficial(dict(id=route,provider_source_id=source,model=model,
            type='openai_chat_completion',max_context_tokens=ow.CONTEXT,key=['synthetic'],
            modalities=['text','tool_use'],api_base='http://127.0.0.1:1/v1'),{})
        self.addAsyncCleanup(provider.terminate)
        hooks=pc.ProviderContracts()
        self.addCleanup(hooks.close)
        self.addCleanup(pc.arm_contract,False)
        self.assertTrue(hooks.install(provider))
        packets=[]
        modes=[]
        call=dict(id='render',type='function',function=dict(name='dafeiyu_draw',arguments='{}'))
        async def complete(**packet):
            packets.append(packet)
            frame=pc.WIRE_PREFIX.get()
            modes.append((frame.mode,frame.draw_schema_reused))
            if len(packets)==2 and rejection=='unsupported':
                error=ValueError('tool_choice unsupported')
                error.status_code=400
                raise error
            proposal=len(packets)==1 or (len(packets)==2 and rejection in ('ignored','mixed','other'))
            message=dict(role='assistant',content=None,tool_calls=[call]) if proposal else dict(role='assistant',content='{}')
            if len(packets)==2 and rejection in ('mixed','other'):
                other=dict(id='other',type='function',function=dict(name='world_now',arguments='{}'))
                message.update(content='discard this text',tool_calls=[other,call] if rejection=='mixed' else [other])
            return ChatCompletion(id='fixture',created=0,object='chat.completion',model=model,
                choices=[dict(index=0,finish_reason='tool_calls' if proposal else 'stop',message=message)],
                usage=dict(prompt_tokens=125333,completion_tokens=20,total_tokens=125353))
        self.enterContext(patch.object(provider.client.chat.completions,'create',AsyncMock(side_effect=complete)))
        event=f.event('给我一张你的自拍')
        # Match the live runner: the message identity and privacy epoch already
        # exist before the initial model call and must not change at admission.
        event.message_obj.message_id='100'
        event.set_extra('dafeiyu_context_epoch',2)
        nonce=pc.arm_contract(True)
        tools=ToolSet()
        for name in ('world_now','dafeiyu_draw'):
            tools.add_tool(FunctionTool(name=name,description='fixture',parameters={'type':'object','properties':{}}))
        req=ProviderRequest(prompt=event.message_str,func_tool=tools,contexts=[],
                            system_prompt=request_contract('',{},True,nonce=nonce))
        req.conversation=NS(cid='synthetic',token_usage=0)
        req._owner_private_memory=True
        req._dafeiyu_progress_event=event
        for key in ('dafeiyu_draw_request','dafeiyu_native_request'):event.set_extra(key,req)
        event.set_extra('dafeiyu_generation_contract', True)
        hooks.bind_request(req,nonce,private_chat=True,owner_cache_window=True,human=event.message_str)
        runner=ToolLoopAgentRunner()
        await runner.reset(provider,req,ContextWrapper(context=None),None,BaseAgentRunHooks(),
                           enforce_max_turns=48,truncate_turns=5,fallback_providers=[])
        history=runner.run_context.messages
        window=runner.request_context_manager
        self.assertIsInstance(window,ow.OwnerWindow)
        runner.run_context.messages=await window.process(history,0)
        responses=runner._iter_llm_responses_with_fallback if guarded else runner._iter_llm_responses
        first=[part async for part in responses()][-1]
        self.assertEqual(first.tools_call_name,['dafeiyu_draw'])
        self.assertIsNone(window._draw_wire)
        job,content,check=await self.launch_picture(event,tools)
        self.assertIsNone(tools.get_tool('dafeiyu_draw'))
        runner.run_context.messages.extend([Message(role='assistant',content='',tool_calls=[call]),
            Message(role='tool',tool_call_id='render',content=[TextPart(text=p['text']) for p in content])])
        runner.run_context.messages=await window.process(runner.run_context.messages,125333)
        final=[part async for part in responses()][-1]
        self.assertFalse(final.tools_call_name)
        self.assertEqual(final.completion_text,'{}')
        self.assertEqual([p['tool_choice'] for p in packets[:2]],['auto','auto' if guarded else 'none'])
        self.assertEqual(modes[:2],[('draw_last',False),('draw_pending',True)])
        self.assertEqual(len(packets),3 if rejection else 2)
        if rejection:
            self.assertEqual(modes[-1],('draw_text',False))
            self.assertNotIn('tools',packets[-1])
            self.assertNotIn('tool_choice',packets[-1])
            self.assertEqual(packets[1]['messages'],packets[-1]['messages'])
        self.assertEqual(packets[0]['tools'],packets[1]['tools'])
        self.assertEqual(packets[0]['messages'],packets[1]['messages'][:-2])
        self.assertEqual([row['function']['name'] for row in packets[1]['tools']],['world_now','dafeiyu_draw'])
        self.assertIsNone(req.func_tool.get_tool('dafeiyu_draw'))
        self.assertIsNone(tools.get_tool('dafeiyu_draw'))
        self.assertIsNone(window._draw_wire)
        self.assertIsNone(window._pending_draw_schema)
        self.assertIsNone(window._private_retry)
        self.assertFalse(event.get_extra('dafeiyu_image_result'))
        self.assertEqual(job.state,'rendering')
        await check()

    async def test_pending_photo_never_retries_a_denial_or_accepts_a_second_invalid_proposal(self):
        with self.assertRaisesRegex(ValueError,'access denied'):
            await self.background_turn(rejection='denied')
        with self.assertRaisesRegex(ValueError,'Unexpected tool after background picture'):
            await self.background_turn(rejection='always')

    def pending_frames(self, change='', *, direct=False, guarded=None):
        """Exercise the adapter guards independently of the live admission helper."""
        from astrbot.core.agent.tool import FunctionTool, ToolSet
        from data.plugins.dafeiyu_dialogue import owner_window as ow, photo_reply

        def route(key):
            source,model=ow.ROUTES[key]
            return dict(id=key,provider_source_id=source,model=model,max_context_tokens=ow.CONTEXT)

        provider=NS(provider_config=route(ow.PRIMARY))
        hooks=NS(wire_signatures={},closed=False)
        nonce='a'*32
        human='我想看一张你的照片' if direct else '给我一张你的自拍'
        event=f.event(human)
        live=ToolSet()
        for name in ('world_now','dafeiyu_draw'):
            live.add_tool(FunctionTool(name=name,description='fixture',
                                       parameters={'type':'object','properties':{}}))
        w=ow.OwnerWindow(NS())
        req=NS(func_tool=live,conversation=NS(cid='local-owner'),_dafeiyu_history_window=w,_dafeiyu_progress_event=event,
               _owner_private_memory=True,_dafeiyu_owner_cache_window=True,
               _dafeiyu_generation_binding=(hooks,nonce,[],True,None,human))
        event.set_extra('dafeiyu_context_epoch',2)
        event.set_extra('dafeiyu_generation_contract',True)
        event.set_extra('dafeiyu_native_request',req)
        event.set_extra('dafeiyu_draw_request',req)
        messages=[dict(role='system',content='fixed'),dict(role='user',content=human)]

        def frame():
            ctx=pc.NativeContexts(messages,nonce,private_chat=True,private_request=req,private_input=(human,None))
            ctx.request=req
            options={} if guarded is None else dict(guarded_draw=guarded)
            return pc._WirePrefix(w,nonce,private_turn=ctx,**options)

        start=frame()
        if change=='no-cid':req.conversation.cid=None
        first=dict(messages=messages,tools=live.openai_schema(),tool_choice='auto')
        draw=next(row['function'] for row in first['tools'] if row['function']['name']=='dafeiyu_draw')
        if change=='oversized':draw['description']='x'*65537
        if change=='arguments':draw['arguments']='never retain model arguments'
        start.prepare(provider,first,{},True)
        pc.ProviderContracts.observe_prefix(hooks,start,provider,first,True)
        start.observe(NS(usage=NS(input=125333),tools_call_name=['dafeiyu_draw'],tools_call_ids=['p']))
        self.assertIsNone(w._draw_wire)
        if change in ('oversized','arguments','no-cid'):
            self.assertIsNone(getattr(w,'_pending_draw_schema',None))
        else:
            self.assertNotIn(human,repr(w._pending_draw_schema))
            self.assertNotIn('world_now',repr(w._pending_draw_schema))
        live.remove_tool('dafeiyu_draw')
        raw=photo_reply._PENDING_RECEIPT
        ready=asyncio.get_running_loop().create_future()
        ready.set_result(True)
        job=NS(event=event,admitted=True,detached=True,cancelled=False,epoch=2,work_epoch=1,ready=ready,
               plugin=NS(),state='rendering',mid='',live=lambda:True)
        job.plugin.pending=job
        event.set_extra('dafeiyu_background_picture',job)
        event.set_extra('dafeiyu_draw_tool_called',True)
        event.set_extra('dafeiyu_draw_outcome',raw)
        call=dict(type='function',id='p',function=dict(name='dafeiyu_draw',arguments='{}'))
        messages.extend([dict(role='assistant',tool_calls=[call],content=''),
                         dict(role='tool',tool_call_id='p',content=raw+'\n\n'+photo_reply._HANDOFF_NOTE)])
        if change=='provider':provider=copy.copy(provider)
        if change=='route':provider.provider_config=route(ow.BACKUP)
        if change=='definition':live.tools[0].description='changed'
        if change=='active':live.tools[0].active=False
        if change=='replaced':live.tools[0]=copy.copy(live.tools[0])
        if change=='handler':live.tools[0].handler=AsyncMock()
        if change=='epoch':event.set_extra('dafeiyu_context_epoch',3)
        if change=='other-name':messages[-1]['name']='world_now'
        if change=='call-type':call['type']='other'
        if change=='duplicate':messages.insert(2,dict(role='tool',tool_call_id='p',content='old'))
        if change=='cid':req.conversation.cid='changed'
        if change=='clear-cid':req.conversation.cid=''
        if change=='replace':messages[1]['content']='另查一下车次'
        if change=='insert':messages.insert(1,dict(role='user',content='新问题'))
        if change=='same-last':messages.insert(2,dict(role='user',content=human))
        if change=='part':messages[1]['content']=[dict(type='text',text=human),dict(type='text',text='还有一件事')]
        if change=='request':
            req=copy.copy(req)
            event.set_extra('dafeiyu_native_request',req)
            event.set_extra('dafeiyu_draw_request',req)
        if change=='window':
            w=copy.copy(w)
            req._dafeiyu_history_window=w
        if change=='nonce':nonce='b'*32
        if change=='follow':event.set_extra('dafeiyu_native_followups',{'f':object()})
        extra={}
        step=frame()
        if change=='input':step.private_turn.private_input=('拍张生活照吧',None)
        if change=='wire-only':messages[1]=dict(role='user',content='模型收到的新问题')
        if change=='native-only':step.private_turn[1]=dict(role='user',content='运行器收到的新问题')
        body=dict(messages=messages,tools=live.openai_schema(),tool_choice='auto')
        remaining=copy.deepcopy(body['tools'])
        if change=='budget':
            base=ow._size(dict(body,tool_choice='none',max_completion_tokens=ow.CONTEXT))[0]
            extra['max_completion_tokens']=ow.CONTEXT-base-8*ow.MAX_ITEMS
            self.assertTrue(w.can_restore_tools(body,extra,remaining))
            self.assertFalse(w.can_restore_tools(body,extra,first['tools']))
        with patch.object(photo_reply,'cacheable_photo_handoff',return_value=change!='unconfirmed',
                          side_effect=ImportError if change=='unavailable' else None):
            step.prepare(provider,body,extra,True)
        self.assertIsNone(getattr(w,'_pending_draw_schema',None))
        self.assertIsNone(live.get_tool('dafeiyu_draw'))
        self.assertEqual(live.openai_schema(),remaining)
        self.assertEqual(step.draw_schema_reused,not change)
        self.assertEqual(body['tools'],remaining if change else first['tools'])
        fresh=change in ('nonce','follow','replace','insert','same-last','part','wire-only','native-only')
        ordinary=fresh or (direct and change)
        self.assertEqual(step.mode,'private' if ordinary else 'draw_pending')
        self.assertEqual(body['tool_choice'],'auto' if ordinary or (not change and guarded is True) else 'none')
        if not ordinary:
            self.assertIsNone(step.private_offer)
        return step,provider,body

    async def test_pending_schema_rechecks_binding_permissions_budget_and_exact_call(self):
        for change in ('','provider','route','definition','active','replaced','handler','epoch','duplicate',
                       'other-name','call-type','input','request','window','nonce','follow','budget',
                       'unconfirmed','unavailable','oversized','arguments','cid','clear-cid','no-cid',
                       'insert','same-last','replace','part','wire-only','native-only'):
            with self.subTest(change=change):
                self.pending_frames(change)
                self.pending_frames(change,guarded=True)

    async def test_additional_photo_forms_never_disable_tools_without_full_proof(self):
        for change in ('','route','nonce','cid','clear-cid','no-cid','insert','same-last','replace',
                       'follow','active','replaced','budget','unavailable','unconfirmed'):
            with self.subTest(change=change):
                self.pending_frames(change,direct=True)
                self.pending_frames(change,direct=True,guarded=True)

    async def test_pending_auto_requires_explicit_runner_guard(self):
        for flag in (None,False,1,'true'):
            with self.subTest(flag=flag):
                self.pending_frames(guarded=flag)

    async def test_pending_reentry_is_forced_to_plain_text_at_most_once(self):
        for guarded in (False,True):
            with self.subTest(guarded=guarded):
                frame,provider,body=self.pending_frames(guarded=guarded)
                tools=body.pop('tools')
                extra=dict(tools=tools,tool_choice='auto') if guarded else {}
                frame.prepare(provider,body,extra,True)
                self.assertEqual(frame.mode,'draw_text')
                self.assertFalse(frame.draw_schema_reused)
                for packet in (body,extra):
                    self.assertNotIn('tools',packet)
                    self.assertNotIn('tool_choice',packet)
                with self.assertRaisesRegex(ValueError,'fallback exhausted'):
                    frame.prepare(provider,body,{},True)

    def test_delivered_picture_keeps_the_existing_98304_limit(self):
        from data.plugins.dafeiyu_dialogue import owner_window as ow
        source,model=ow.ROUTES[ow.PRIMARY]
        provider=NS(provider_config=dict(id=ow.PRIMARY,provider_source_id=source,model=model,
                                         max_context_tokens=ow.CONTEXT))
        for size in (98304,98305,125333):
            with self.subTest(size=size):
                w=ow.OwnerWindow(NS())
                start=pc._WirePrefix(w,'n')
                first=dict(tools=[tool('world_now'),tool('dafeiyu_draw')],tool_choice='auto')
                start.prepare(provider,first,{},True)
                start.observe(NS(usage=NS(input=size),tools_call_name=['dafeiyu_draw'],tools_call_ids=['p']))
                call=dict(type='function',id='p',function=dict(name='dafeiyu_draw',arguments='{}'))
                body=dict(tools=[tool('world_now')],tool_choice='auto',messages=[
                    dict(role='assistant',tool_calls=[call]),dict(role='tool',tool_call_id='p',content='已发图')])
                step=pc._WirePrefix(w,'n',picture=True)
                step.prepare(provider,body,{},True)
                self.assertFalse(step.draw_schema_reused)
                self.assertEqual(body['tool_choice'],'auto')
                self.assertEqual(step.mode,'draw_receipt' if size==98304 else 'private')
                self.assertEqual(body['tools'],first['tools'] if size==98304 else [tool('world_now')])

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
