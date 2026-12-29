"""Offline cases: no external chat, world actions, or paid completions."""
import asyncio
from contextlib import ExitStack
import copy
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_evening_native
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.message import Message
from astrbot.core.agent.tool import ToolSet
from astrbot.core.pipeline.process_stage.method.agent_sub_stages import internal
from mcp.types import CallToolResult, TextContent, Tool
from data.plugins.dafeiyu_runtime import main as runtime
from data.plugins.dafeiyu_dialogue import action_continuity as actions, turn_progress as progress
from data.plugins.dafeiyu_dialogue import provider_contract as contract
from data.plugins.dafeiyu_dialogue.turn_history import DialogueTurnTruncator
from dafeiyu.dialogue import prompt_cache
from dafeiyu.runtime import diagnostics
from data.plugins.dafeiyu_runtime.delivery import append_receipt


class Event:
    unified_msg_origin = progress.continuity.ORIGIN
    message_str = '附近能买到肥料吗'
    def __init__(self):
        self.extra = {}
        self.message_obj = NS(message_id='1', raw_message={'post_type':'message','message_type':'private'})
    def get_extra(self, k, default=None):
        return self.extra.get(k, default)
    def set_extra(self, k, v):
        self.extra[k] = v
    def is_stopped(self):
        return False


class Fast(unittest.IsolatedAsyncioTestCase):
    async def test_request_local_history_and_timing(self):
        from astrbot.core.agent.runners import tool_loop_agent_runner as core
        from pathlib import Path
        import tempfile
        import threading
        before=core.bind_checkpoint_messages
        original_reset=core.ToolLoopAgentRunner.reset
        owner=contract.ProviderContracts()
        loop_thread=threading.get_ident()
        seen=[]
        def binder(rows):
            seen.append(threading.get_ident())
            return before(rows)
        event=Event()
        event.get_group_id=lambda: ''
        row=diagnostics.Turn(event)
        token=diagnostics.CURRENT.set(row)
        raw=[{'role':'user','content':f'测试私信{i}','_no_save':i==2}for i in range(120)]
        req=NS(contexts=raw,_dafeiyu_generation_binding=(owner,))
        async def load(runner,provider,request):
            return core.bind_checkpoint_messages(request.contexts)
        try:
            with patch.object(core,'bind_checkpoint_messages',binder):
                owner.install_runner()
                replies=await contract._reset_with_history(owner,load,NS(),(None,req),{})
                self.assertEqual(len(seen),1)
                self.assertNotEqual(seen[0],loop_thread)
                self.assertEqual(replies,before(raw))
                self.assertTrue(replies[2]._no_save)
                self.assertIsNone(contract._PREPARED_HISTORY.get())
                owner.close()
                self.assertIs(core.bind_checkpoint_messages,binder)
                self.assertIs(core.ToolLoopAgentRunner.reset,original_reset)
        finally:
            owner.close()
            diagnostics.CURRENT.reset(token)
        row.calls['agent_runs']=1
        with tempfile.TemporaryDirectory()as folder:
            path=Path(folder)/'timing.json'
            journal=diagnostics.Journal(path)
            journal.append(row.finish(event))
            await journal.flush()
            daily=diagnostics.Journal(path).status()['daily']
            stats=next(iter(daily.values()))
            self.assertIn('history_bind',stats)
            self.assertIn('total',stats)
            self.assertNotIn('测试私信',path.read_text())

    async def test_schedule_preview_is_private_reused_and_invalidated(self):
        from data.plugins.dafeiyu_companion.main import Companion
        companion = object.__new__(Companion)
        companion.state = {'care_disabled': []}
        event = Event()
        uid = event.unified_msg_origin.split(':')[-1]
        event.get_sender_id = lambda: uid
        event.get_platform_name = lambda: 'aiocqhttp'
        event.get_platform_id = lambda: 'dafeiyu-qq'
        event.is_private_chat = lambda: True
        event.set_extra('dafeiyu_generation_contract', True)
        started = asyncio.Event()
        async def jobs():
            started.set()
            return []
        manager = NS(list_jobs=AsyncMock(side_effect=jobs))
        companion.context = NS(cron_manager=manager, get_config=lambda _: {
            'platform_settings': {'id_whitelist':[event.unified_msg_origin]}})
        req = NS(system_prompt='existing')
        await companion.begin_schedule_read(event,req)
        await asyncio.wait_for(started.wait(), 1)
        await companion.delivery_context(event,req)
        await companion.delivery_context(event,req)
        self.assertEqual(manager.list_jobs.await_count, 1)
        await companion.invalidate_schedule_context(event,NS(name='dafeiyu_tasks'),{},None)
        await companion.begin_schedule_read(event,req)
        await companion.invalidate_schedule_context(event,NS(name='future_task'),{},None)
        self.assertIsNone(event.get_extra('dafeiyu_schedule_read'))
        event.set_extra('fishworld_wake_id','background')
        await companion.begin_schedule_read(event,req)
        self.assertIsNone(event.get_extra('dafeiyu_schedule_read'))
        self.assertTrue(req.system_prompt.startswith('existing'))

    async def test_private_latency_keeps_only_numeric_stages_and_real_replies(self):
        event = Event()
        event.get_group_id = lambda: ''
        turn = diagnostics.Turn(event)
        event.set_extra(diagnostics.KEY, turn)
        token = diagnostics.CURRENT.set(turn)
        provider = NS(_finally_convert_payload=lambda _: None,
                      text_chat=AsyncMock(return_value=NS(completion_text='ok', tools_call_name=[])))
        adapter = contract.ProviderContracts()
        try:
            self.assertTrue(adapter.install(provider))
            with diagnostics.phase('merge_wait', event):
                await asyncio.sleep(0)
            nonce = 'local'
            contexts = contract.NativeContexts([{'role':'system','content':contract.MARKER +
                '<!-- DAFEIYU_CAP:' + nonce + ' -->'}], nonce)
            await provider.text_chat(contexts=contexts)
            await provider.text_chat(contexts=contexts)
            await provider.text_chat(contexts=[])
            append_receipt(event, 'progress', 'interim')
            self.assertNotIn('first_reply', turn.phases)
            append_receipt(event, 'private-test-string')
            first = turn.phases['first_reply']
            append_receipt(event, 'next')
            self.assertEqual(first, turn.phases['first_reply'])
            row = diagnostics.clean_row(turn.finish(event))
        finally:
            adapter.close()
            diagnostics.CURRENT.reset(token)
        self.assertEqual(row['calls']['model'], 2)
        self.assertTrue({'model','merge_wait','first_reply'} <= row['phases_ms'].keys())
        self.assertNotIn('private-test-string', json.dumps(row))

    async def test_queue_status_with_optional_timer_and_lost_hooks(self):
        rt = object.__new__(runtime.DafeiyuRuntime)
        rt.work_hooks = []
        rt.flow = NS(stats={})
        rt.space_state = lambda: {}
        rt.replies = NS(stats={}, timeout=180, progress_after=25, send_timeout=40, progress_cooldown=60)
        rt.loop_watchdog = NS(stats={}, thread=NS(is_alive=lambda: False))
        rt.outbound = NS(status=lambda: {})
        rt.inbox = NS(stats={}, enabled=True, live=set(), writes=set())
        rt.diagnostics = NS(status=lambda: {'retained_turns': 0})
        manager = runtime.session_lock_manager
        rt.original_session_lock = manager.acquire_lock

        async def check(expected):
            row = await rt.status()
            self.assertEqual(row['inbox_recovery'], dict(enabled=True, active=0, pending_writes=0))
            self.assertIs(row['isolated_work_queue'], expected)
            self.assertIs(row['isolated_world_queue'], expected)

        with ExitStack() as ctx:
            ctx.enter_context(patch.object(runtime, 'json_response', lambda payload: payload))
            ctx.enter_context(patch.object(runtime, 'load_state', return_value={}))
            ctx.enter_context(patch.object(manager, 'acquire_lock', rt.original_session_lock))
            for name in ('try_capture_follow_up','register_active_runner','unregister_active_runner',
                         'prepare_follow_up_capture'):
                ctx.enter_context(patch.object(internal, name, getattr(internal, name)))
            rt._install_world_queues()
            self.assertIn('prepare_follow_up_capture', {hook[1] for hook in rt.work_hooks})
            await check(True)
            with patch.object(internal, 'register_active_runner', None):
                await check(False)
            with patch.object(manager, 'acquire_lock', rt.original_session_lock):
                await check(False)

    async def test_background_cannot_absorb_followup_or_block_private(self):
        rt = object.__new__(runtime.DafeiyuRuntime)
        rt.work_hooks = []
        manager = runtime.session_lock_manager
        rt.original_session_lock = manager.acquire_lock
        bg, human = Event(), Event()
        session = human.unified_msg_origin
        wake = 'a'*32
        bg.message_obj.message_id = 'fishworld_'+'b'*32
        bg.extra.update(fishworld_background_scope=(session, wake), fishworld_wake_id=wake)
        self.assertTrue(runtime.world_session(bg, session))
        self.assertFalse(runtime.world_session(bg, 'other'))
        bg.extra['fishworld_manual_test'] = True
        self.assertFalse(runtime.world_session(bg, session))
        del bg.extra['fishworld_manual_test']
        self.assertFalse(runtime.world_session(human, session))
        with ExitStack() as ctx:
            hooks = [ctx.enter_context(patch.object(internal, name)) for name in
                     ('try_capture_follow_up', 'register_active_runner', 'unregister_active_runner')]
            ctx.enter_context(patch.object(internal, 'prepare_follow_up_capture', internal.prepare_follow_up_capture))
            ctx.enter_context(patch.object(manager, 'acquire_lock', rt.original_session_lock))
            rt._install_world_queues()
            self.assertTrue(rt.parallel_world_ready())
            token = runtime.WORLD_TURN.set(bg)
            async def chat():
                private = runtime.WORLD_TURN.set(None)
                try:
                    async with manager.acquire_lock(session):
                        internal.register_active_runner(session, 'private')
                        internal.try_capture_follow_up(human)
                        internal.unregister_active_runner(session, 'private')
                finally:
                    runtime.WORLD_TURN.reset(private)
            try:
                async with manager.acquire_lock(session):
                    internal.register_active_runner(session, 'wake')
                    self.assertIsNone(internal.try_capture_follow_up(bg))
                    await asyncio.wait_for(chat(), 1)
                    internal.unregister_active_runner(session, 'wake')
            finally:
                runtime.WORLD_TURN.reset(token)
            hooks[0].assert_called_once_with(human)
            for fn in hooks[1:]:
                fn.assert_called_once_with(session, 'private')

    async def test_batch_goes_through_native_reads_only(self):
        event = Event()
        log = []
        async def read(tool_name, arguments, **kw):
            self.assertEqual(tool_name, 'world_find')
            self.assertEqual(set(arguments), {'query'})
            word = arguments['query']
            log.append(word)
            text = {'农家肥':'农场有售', '限流':'[E_RATE] 稍后再查'}.get(word, '没找到')
            return CallToolResult(content=[TextContent(type='text', text=text)])
        native = MCPTool(Tool(name='world_find',inputSchema={'type':'object','properties':
                         {'query':{'type':'string'},'region':{'type':'string'}}}),
                         NS(call_tool_with_reconnect=read), 'fish-world')
        native.active = True
        req = NS(func_tool=ToolSet(tools=[native]))
        mem = NS(lock=asyncio.Lock(),recent_activity=NS(step=None),recent_meal=NS(step=None))
        turn = dict(memory=mem, auto=False, previous='', human=event.message_str)
        event.set_extra(actions.KEY,turn)
        ctx = NS(context=NS(event=event),tool_call_timeout=5)
        with patch.object(actions, 'still_bound', return_value=True):
            actions.attach(NS(), event, req)
            scoped=req.func_tool.get_tool('world_find')
            self.assertIn('also', scoped.parameters['properties'])
            self.assertNotIn('also', native.parameters['properties'])
            result = await scoped.call(ctx,query='肥料',also=['农资','肥料','农家肥'])
            self.assertEqual(log, ['肥料','农资','农家肥'])
            self.assertIn('农场有售',actions.raw_text(result))
            result = await scoped.call(ctx,query='肥料',also=['限流','下一项'])
            self.assertNotIn('下一项',log)
            self.assertIn('未能确认',actions.raw_text(result))
            result = await scoped.call(ctx,query='农家肥')
            self.assertEqual(actions.raw_text(result),'农场有售')

    async def test_optional_private_words_require_a_receipt(self):
        event = Event()
        send=AsyncMock(return_value=True)
        plugin=NS(config={},context=NS(get_registered_star=lambda k:NS(star_cls=NS(replies=NS(send_interim=send)))))
        fish=NS(name='world_find',mcp_server_name='fish-world',parameters={'properties':{'query':{'type':'string'}}})
        req=NS(func_tool=NS(tools=[fish]))
        event.set_extra('dafeiyu_native_request',req)
        progress.prepare(event,req,5)
        tool=req.func_tool.tools[0]
        self.assertIn('interim_text',tool.parameters['properties'])
        self.assertNotIn('interim_text',fish.parameters['properties'])
        for draft in ('','我已经找到了','验证码123456'):
            args={'query':'肥料','interim_text':draft}
            await progress.before(plugin,event,tool,args)
            self.assertEqual(args,{'query':'肥料'})
        send.assert_not_awaited()
        draft='我先瞅瞅附近的农场'
        args={'query':'肥料','also':['农资'],'interim_text':draft}
        await progress.before(plugin,event,tool,dict(args))
        send.assert_awaited_once_with(event,draft)
        send.return_value=False
        await progress.before(plugin,event,tool,dict(args,interim_text='我再看看街角那边'))
        self.assertEqual(event.get_extra(progress.KEY),[draft])
        calls=[dict(id='find',function=dict(name='world_find',arguments=json.dumps(args)))]
        src=[dict(role='assistant',tool_calls=calls),dict(role='tool',tool_call_id='find',content='返回记录')]
        out=progress.project(src,req)
        self.assertNotIn('interim_text',str(out))
        self.assertIn('interim_text',str(src))
        self.assertIn(draft,out[-1]['content'])
        self.assertEqual(progress.without_city_echo(event,draft+'。这是结果'),'这是结果')
        self.assertEqual(progress.without_city_echo(event,draft),draft)
        event.extra['fishworld_wake_id']='background'
        await progress.before(plugin,event,tool,dict(args))
        self.assertEqual(send.await_count,2)

    def test_recount_and_request_only_prefix(self):
        req=NS(_owner_private_memory=True,conversation=NS(token_usage=0),func_tool=None)
        provider=NS(provider_config={'max_context_tokens':131072})
        runner=NS(req=req,provider=provider,fallback_providers=[])
        win=DialogueTurnTruncator.for_runner(runner,True)
        rows=[Message(role='system',content='角色')]
        for i in range(119):
            rows += [Message(role='user',content='原话'+str(i)),Message(role='assistant',content='回答'+str(i))]
        rows.append(Message(role='user',content='眼前的问题'))
        source=copy.deepcopy(rows)
        self.assertEqual(win.truncate_by_turns(rows,48,5),source)
        self.assertEqual((win.kept,win.window_mode),(120,'private_counted'))
        wire=[dict(role=m.role,content=m.content) for m in rows]
        def project(changed):
            data=[dict(row) for row in wire]
            data[2]['content']=changed
            stats={}
            contract._project_examples(data,world_wake=False,cache_window=True,window=win,savings=stats)
            return data,stats
        first,_=project('甲')
        second,stats=project('乙')
        self.assertEqual(stats['reused'],118)
        self.assertEqual(json.loads(second[2]['content'])['reply'],'乙')
        self.assertEqual(first[3:],second[3:])
        self.assertEqual(rows,source)
        def packet(activity):
            content=json.dumps(dict(character='听澜',memory=['以前的成长'],verified_self=activity,
                         current_human_source={'text':'原话'},identity={'at':1}),ensure_ascii=False)
            return prompt_cache._background(content)
        a,b=packet('在家'),packet('出门')
        self.assertEqual(a[0],b[0])
        self.assertIn('出门',b[1])
        self.assertNotIn('在家',b[1])
        self.assertIn('以前的成长',b[1])


if __name__ == '__main__':
    unittest.main()
