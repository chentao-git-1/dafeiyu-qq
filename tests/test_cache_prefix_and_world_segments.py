"""Offline checks for tool prefix telemetry, stable schemas, and WorldWindow cross-wake anchoring."""
import copy
import json
import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import test_fallback_recovery as native
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot_plugin_fishworld.tieba_idle import TiebaIdle
from dafeiyu.dialogue import turn_audit
from dafeiyu.memory.owner_days import ORIGIN, OWNER
from data.plugins.dafeiyu_dialogue import owner_window as ow, provider_contract as pc, turn_progress
from openai.types.chat import ChatCompletion


def _route(key):
    source, model = ow.ROUTES[key]
    return dict(id=key, provider_source_id=source, model=model, max_context_tokens=ow.CONTEXT,
                type='openai_chat_completion', key=['synthetic'], modalities=['text', 'tool_use'],
                api_base='http://127.0.0.1:1/v1')


def _history(count, width=1100):
    rows = []
    for i in range(count):
        rows.append(dict(role='user', content=f'wake-q-{i}'))
        rows.append(dict(role='assistant', content=f'wake-a-{i}-' + '字' * width))
    return rows


def _wake_event(nonce):
    fields = dict(fishworld_wake_id='a' * 32)
    event = NS(message_obj=NS(message_id='fishworld_' + 'b' * 32),
               get_extra=fields.get, set_extra=fields.__setitem__)
    turn_audit.arm(event, nonce)
    return event


class ToolSchemaStability(unittest.IsolatedAsyncioTestCase):
    async def test_turn_progress_keeps_schema_identical_across_no_text_wording(self):
        def make_event(text):
            extra = dict(dafeiyu_generation_contract=True, dafeiyu_context_epoch=3)
            return NS(
                unified_msg_origin=ORIGIN,
                message_str=text,
                message_obj=NS(message_id='10', raw_message={'post_type': 'message', 'message_type': 'private'}),
                is_stopped=lambda: False,
                get_extra=extra.get,
                set_extra=extra.__setitem__,
            )

        def base_tools():
            return ToolSet(tools=[
                FunctionTool(name='dafeiyu_draw', description='draw',
                             parameters={'type': 'object', 'properties': {'prompt': {'type': 'string'}}, 'required': ['prompt']}),
                FunctionTool(name='world_go', description='go',
                             parameters={'type': 'object', 'properties': {'place': {'type': 'string'}}}),
                FunctionTool(name='world_now', description='now',
                             parameters={'type': 'object', 'properties': {}}),
            ])

        schemas = []
        reqs = []
        events = []
        for wording in ('拍张窗边的照片看看', '只发图片', '不用发文字，直接发照片', '别废话'):
            ev = make_event(wording)
            tools = base_tools()
            for t in tools.tools:
                if t.name.startswith('world_'):
                    t.mcp_server_name = 'fish-world'
            req = NS(func_tool=tools)
            ev.set_extra('dafeiyu_native_request', req)
            turn_progress.prepare(ev, req, 5)
            schemas.append(json.dumps(req.func_tool.openai_schema(omit_empty_parameter_field=False), sort_keys=True))
            reqs.append(req)
            events.append(ev)
        # Every wording produces the exact same SDK tool schema.
        self.assertEqual(len(set(schemas)), 1)

        # Runtime silence still suppresses interim speech and strips interim_text from args.
        send = AsyncMock(return_value=True)
        plugin = NS(config={}, context=NS(get_registered_star=lambda _: NS(star_cls=NS(replies=NS(send_interim=send)))))
        silent_event = events[1]
        draw_tool = reqs[1].func_tool.get_tool('dafeiyu_draw')
        draw_args = {'prompt': 'window', 'interim_text': '我先找个角度'}
        await turn_progress.before(plugin, silent_event, draw_tool, draw_args)
        self.assertEqual(draw_args, {'prompt': 'window'})
        self.assertIsNone(silent_event.get_extra(turn_progress.DRAW_INTERIM))

        go_tool = reqs[1].func_tool.get_tool('world_go')
        go_args = {'place': '海边', 'interim_text': '这就出发'}
        await turn_progress.before(plugin, silent_event, go_tool, go_args)
        self.assertEqual(go_args, {'place': '海边'})
        send.assert_not_awaited()

    def test_tieba_idle_schema_is_static_while_runtime_still_validates_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = NS(
                path=root / 'state.json',
                config={'tieba_idle_enabled': True, 'tieba_idle_forums': ['天文']},
                store=NS(data={'heartbeat': {}}),
                _heartbeat_current=lambda ev, snap: True,
            )
            idle = TiebaIdle(plugin)
            schemas = []
            for day_idx, post_id in enumerate(('10001', '20002')):
                now = 1767225600 + day_idx * 90000
                self.assertIn('已加入待阅', idle.add('scope1', f'天文 | https://tieba.baidu.com/p/{post_id} | 标题{post_id} | 正文内容', now))
                extra = dict(fishworld_idle_turn=True, fishworld_heartbeat_admitted=True)
                ev = NS(get_extra=extra.get, set_extra=extra.__setitem__)
                req = NS(func_tool=ToolSet(tools=[]), system_prompt='')
                snap = {'scope': ('scope1', 'k'), 'wake_id': f'wake-{day_idx}',
                        'result': NS(isError=False, content=[NS(type='text', text='01-02 周五 14:00 · 晴 10°C\n你在：家\n在做：发呆')])}
                with patch('astrbot_plugin_fishworld.tieba_idle.time.time', return_value=now + 60):
                    idle.attach(ev, req, snap)
                tool = req.func_tool.get_tool('fishworld_tieba_pending')
                self.assertIsNotNone(tool)
                self.assertNotIn('enum', tool.parameters['properties']['choice'])
                schemas.append(json.dumps(tool.parameters, sort_keys=True))
                bad = idle._select('scope1', f'wake-{day_idx}', [post_id], '99999', '想看', now + 70)
                self.assertFalse(bad['ok'])
                good = idle._select('scope1', f'wake-{day_idx}', [post_id], post_id, '想看', now + 75)
                self.assertTrue(good['ok'])
            self.assertEqual(schemas[0], schemas[1])


class ToolsDiffTelemetry(unittest.TestCase):
    def test_tools_diff_reports_fixed_categories_and_counts_never_raw_names(self):
        base = [
            {'type': 'function', 'function': {'name': 'world_now', 'description': 'a', 'parameters': {}}},
            {'type': 'function', 'function': {'name': 'dafeiyu_draw', 'description': 'b', 'parameters': {}}},
        ]
        changed = [
            {'type': 'function', 'function': {'name': 'world_now', 'description': 'a2', 'parameters': {}}},
            {'type': 'function', 'function': {'name': 'fishworld_tieba_pending', 'description': 'g', 'parameters': {}}},
        ]
        m1 = pc._tool_schema_map(base)
        m2 = pc._tool_schema_map(changed)
        diff = pc._tools_diff(m2, m1)
        self.assertEqual(diff, 'add:1,del:1,mod:1,cat:draw+tieba+world')
        self.assertNotIn('world_now', diff)
        self.assertNotIn('dafeiyu_draw', diff)
        self.assertEqual(pc._tools_diff(m1, m1), 'order')

    def test_log_usage_emits_sanitized_tools_diff(self):
        sigs, tmaps = {}, {}
        w1 = NS(extended=True, capacity=944, kept=10, removed=0)
        w2 = NS(extended=True, capacity=944, kept=10, removed=0)
        m1 = pc._tool_schema_map([{'type': 'function', 'function': {'name': 'world_now', 'description': 'v1'}}])
        m2 = pc._tool_schema_map([
            {'type': 'function', 'function': {'name': 'world_now', 'description': 'v2'}},
            {'type': 'function', 'function': {'name': 'world_say', 'description': 'say'}},
        ])
        p1 = NS(mode='private', repair=False, closing=False, wire_signature=(sigs, ('p', True), (b't1', b's1'), tmaps, m1))
        p2 = NS(mode='private', repair=False, closing=False, wire_signature=(sigs, ('p', True), (b't2', b's1'), tmaps, m2))
        usage = NS(input=50000, input_cached=40000, input_other=10000)
        records = []
        with patch('astrbot.api.logger.info', side_effect=lambda fmt, *a: records.append(fmt % a)):
            pc._log_usage(NS(usage=usage, tools_call_name=[]), 'nonce1', 0.0, 'private', window=w1, prefix=p1)
            pc._log_usage(NS(usage=usage, tools_call_name=[]), 'nonce2', 0.0, 'private', window=w2, prefix=p2)
        self.assertIn('prefix_change=initial', records[0])
        self.assertNotIn('tools_diff=', records[0])
        self.assertIn('prefix_change=tools', records[1])
        self.assertIn('tools_diff=add:1,mod:1,cat:pub+world', records[1])
        self.assertNotIn('world_now', records[1])
        self.assertNotIn('world_say', records[1])
        self.assertNotIn('v2', records[1])


class WorldWindowCrossWakeAnchor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hooks = pc.ProviderContracts()
        self.addCleanup(self.hooks.close)
        self.addCleanup(pc.arm_contract, False)
        self.provider = native.ProviderOpenAIOfficial(_route(ow.PRIMARY), {})
        self.addAsyncCleanup(self.provider.terminate)
        self.assertTrue(self.hooks.install(self.provider))
        self.packets = []
        self.events = []
        self.enterContext(patch.object(self.provider.client.chat.completions, 'create',
                                       new=AsyncMock(side_effect=self.complete)))

    async def complete(self, **packet):
        self.packets.append(copy.deepcopy(packet))
        return ChatCompletion(id='fixture', created=0, object='chat.completion', model=packet['model'],
                              choices=[dict(index=0, finish_reason='stop',
                                            message=dict(role='assistant', content=native.base.envelope('好')))],
                              usage=dict(prompt_tokens=68000, completion_tokens=50, total_tokens=68050))

    async def run_wake(self, rows, prompt='current'):
        nonce = pc.arm_contract(True)
        self.events.append(_wake_event(nonce))
        req = native.ProviderRequest(prompt=prompt, contexts=copy.deepcopy(rows),
                                     system_prompt=native.request_contract('test', {}, True, nonce=nonce))
        req.conversation = NS(cid='bound-world-session', token_usage=111694)
        self.hooks.bind_request(req, nonce, private_chat=False, owner_cache_window=True)
        runner = native.ToolLoopAgentRunner()
        await runner.reset(self.provider, req, native.ContextWrapper(context=None), None,
                           native.BaseAgentRunHooks(), enforce_max_turns=48, truncate_turns=5,
                           fallback_providers=[])
        w = runner.request_context_manager
        self.assertIsInstance(w, ow.WorldWindow)
        runner.run_context.messages = await w.process(runner.run_context.messages, req.conversation.token_usage)
        res = [m async for m in runner._iter_llm_responses()]
        self.assertEqual(res[-1].role, 'assistant')
        return w, self.packets[-1]['messages']

    async def test_consecutive_trimmed_wakes_keep_byte_identical_history_start(self):
        rows = _history(120, width=1100)
        anchors = []
        first_users = []
        prefix_snapshots = []
        for step in range(5):
            w, msgs = await self.run_wake(rows, prompt=f'wake-turn-{step}')
            anchors.append(w.world_anchor)
            first_user = next(m['content'] for m in msgs if m['role'] == 'user')
            first_users.append(first_user)
            prefix_snapshots.append(msgs[:-1])
            rows.append(dict(role='user', content=f'wake-turn-{step}'))
            rows.append(dict(role='assistant', content=f'reply-{step}-' + '字' * 600))
        self.assertEqual(anchors[0], 'new')
        self.assertEqual(anchors[1:4], ['hit', 'hit', 'hit'])
        # First 4 wakes share the exact same starting turn and byte-identical history prefix.
        self.assertEqual(len(set(first_users[:4])), 1)
        base_prefix = json.dumps(prefix_snapshots[0], ensure_ascii=False, separators=(',', ':'))
        for snap in prefix_snapshots[1:4]:
            head = json.dumps(snap[:len(prefix_snapshots[0])], ensure_ascii=False, separators=(',', ':'))
            self.assertEqual(head, base_prefix)
        # Anchor store is completely separate from private feedback and retains no text.
        self.assertFalse(hasattr(self.hooks, '_owner_window_feedback'))
        self.assertNotIn('wake-q-', repr(self.hooks._world_window_anchor))
        self.assertNotIn('bound-world-session', repr(self.hooks._world_window_anchor))

    async def test_edit_or_deletion_of_anchored_turn_rebuilds_cleanly(self):
        rows = _history(120, width=1100)
        w1, msgs1 = await self.run_wake(rows, prompt='w1')
        self.assertEqual(w1.world_anchor, 'new')
        first_content = next(m['content'] for m in msgs1 if m['role'] == 'user')
        # Edit that exact anchored turn in native history -> must re-anchor and show edited content.
        for r in rows:
            if r.get('content') == first_content:
                r['content'] = first_content + '-edited'
                break
        w2, msgs2 = await self.run_wake(rows, prompt='w2')
        self.assertEqual(w2.world_anchor, 'new')
        self.assertNotIn(first_content, [m.get('content') for m in msgs2])


if __name__ == '__main__':
    unittest.main()
