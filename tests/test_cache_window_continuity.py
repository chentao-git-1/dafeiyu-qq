"""Synthetic tool continuations. Compare wire prefixes, never provider cache hits."""
import copy
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import test_fallback_recovery as native
from astrbot.core.agent.message import Message
from astrbot.core.agent.tool import FunctionTool, ToolSet
from dafeiyu.dialogue import turn_audit
from data.plugins.dafeiyu_dialogue import owner_window as ow, provider_contract as pc
from openai.types.chat import ChatCompletion


PRIMARY = ow.ROUTES[ow.PRIMARY][1]
BACKUP = ow.ROUTES[ow.BACKUP][1]


def result(key, width=160):
    call = dict(id=key, type='function', function=dict(name='world_now', arguments='{}'))
    return [dict(role='assistant', content='', reasoning_content='ask', tool_calls=[call]),
            dict(role='tool', tool_call_id=key, content='证' * width)]


def history(count=100, width=1250, bubbles=1):
    rows = [dict(role='system', content='字' * 5500)]
    for i in range(count - 1):
        rows.append(dict(role='user', content=f'question-{i}'))
        for j in range(1 + int(i % 5 == 0)):
            rows.extend(result(f't{i}-{j}', 32))
            rows[-1]['content'] = '页' * 32
        rows.append(dict(role='assistant', content='字' * width))
        rows.extend(dict(role='assistant', content=f'ok{j}') for j in range(1, bubbles))
    rows.append(dict(role='user', content='now'))
    return rows


def packet(window, rows, *, schema=9200, model=PRIMARY, closing=False):
    wire = list(rows)
    payload = dict(model=model, messages=wire)
    if schema:
        payload['tools'] = [dict(type='function', function=dict(
            name='world_now', description='示' * schema, parameters=dict(type='object', properties={})))]
    window.fit(payload, wire, closing=closing)
    window.verify(payload, {})
    return wire


def acknowledge(window, ratio=.80):
    actual = int(window.wire_tokens * ratio)
    window.observe_usage(NS(input=actual, total=actual + 20))


def encoded(rows):
    return json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode()


class WorldContinuity(unittest.TestCase):
    def setUp(self):
        self.w = ow.WorldWindow(NS())

    def unrestricted(self, rows, **kwargs):
        # Ordinary maximum under exactly the same last usage and model.
        fresh = ow.WorldWindow(NS())
        if 'last' in self.w._feedback:
            fresh._feedback['last'] = self.w._feedback['last']
        wire = packet(fresh, rows, **kwargs)
        return fresh.wire_kept, wire

    def test_calibration_does_not_reopen_older_turns_on_small_receipts(self):
        rows = history(421)
        original = copy.deepcopy(rows)
        first = packet(self.w, rows)
        self.assertEqual((self.w.wire_kept, self.w.wire_items, self.w.limit), (50, 274, 'tokens'))
        self.assertEqual(self.w.deferred_turns, 0)
        self.assertEqual(first, self.unrestricted(rows)[1])
        self.assertFalse(self.w.calibrated)
        acknowledge(self.w)
        previous = first
        for key in ('one', 'two'):
            rows = rows + result(key)
            maximum, _ = self.unrestricted(rows)
            sent = packet(self.w, rows)
            self.assertTrue(self.w.calibrated)
            self.assertGreater(maximum, 50)
            self.assertEqual((self.w.wire_kept, self.w.deferred_turns), (50, maximum - 50))
            self.assertEqual(encoded(sent), encoded(previous + result(key)))
            self.assertLessEqual(self.w.wire_tokens + ow.OUTPUT, ow.LEGACY)
            previous = sent
            acknowledge(self.w)
        notice = dict(role='user', content='closing')
        closing = rows + [notice]
        maximum, _ = self.unrestricted(closing, schema=0, closing=True)
        sent = packet(self.w, closing, schema=0, closing=True)
        self.assertEqual(sent, previous + [notice])
        self.assertGreater(self.w.deferred_turns, 1)
        self.assertEqual(self.w.deferred_turns, maximum - 50)
        self.assertEqual(rows[:-4], original)
        self.assertNotIn('question-', repr(self.w._feedback))
        self.assertNotIn('question-', repr(self.w._pending_history))

    def test_oversized_result_advances_only_as_much_as_needed(self):
        rows = history()
        first = packet(self.w, rows)
        acknowledge(self.w)
        bigger = rows + result('large', 9800)
        maximum, reference = self.unrestricted(bigger)
        sent = packet(self.w, bigger)
        self.assertEqual(sent, reference)
        self.assertEqual((self.w.wire_kept, self.w.deferred_turns), (maximum, 0))
        self.assertLess(len(sent), len(first))
        self.assertEqual(sent[-3:], bigger[-3:])
        self.assertEqual(sent[1]['role'], 'user')
        acknowledge(self.w)
        following = packet(self.w, bigger + result('small'), schema=0)
        self.assertEqual(following, sent + result('small'))
        self.assertEqual(self.w.wire_kept, maximum)
        with self.assertRaises(ValueError):
            packet(self.w, bigger + result('too-large', 140000))

    def test_no_usage_failed_attempts_and_previews_do_not_commit(self):
        rows = history()
        initial = packet(self.w, rows)
        self.w.observe_usage(NS(input=0, total=0))
        unlimited = packet(self.w, rows, schema=0)
        self.assertGreater(len(unlimited), len(initial))
        self.assertFalse(self.w.calibrated)
        self.assertEqual(self.w.deferred_turns, 0)
        current = packet(self.w, rows)
        acknowledge(self.w)
        self.assertEqual(current, initial)
        # An unacknowledged, shortened preview and an invalid completion do
        # not displace the successful boundary.
        preview = packet(self.w, rows + result('preview', 12000))
        self.assertLess(len(preview), len(initial))
        self.w.observe_usage(NS(input=90000, total=80000))
        with self.assertRaises(ValueError):
            packet(self.w, rows + result('failed', 140000))
        self.assertEqual(packet(self.w, rows + result('ok')), initial + result('ok'))

    def test_new_wake_model_switch_and_new_input_choose_freely(self):
        rows = history()
        first = packet(self.w, rows)
        acknowledge(self.w)
        for model in (BACKUP, 'other'):
            fresh = ow.WorldWindow(NS())
            expected = packet(fresh, rows, schema=0, model=model)
            self.assertGreater(len(expected), len(first))
            current = packet(self.w, rows, schema=0, model=model)
            self.assertEqual(current, expected)
            self.assertFalse(self.w.calibrated)
            self.assertEqual(self.w.deferred_turns, 0)
        other = ow.WorldWindow(NS())
        self.assertGreater(len(packet(other, rows, schema=0)), len(first))
        self.assertEqual(other.deferred_turns, 0)
        changed = rows[:-1] + [dict(role='user', content='different task')]
        self.assertEqual(packet(self.w, changed, schema=0), self.unrestricted(changed, schema=0)[1])
        packet(self.w, rows, schema=8000, model=BACKUP)
        acknowledge(self.w)
        self.assertEqual(packet(self.w, rows, schema=0), packet(other, rows, schema=0))
        self.assertFalse(self.w.calibrated)

    def test_edit_delete_and_clear_are_rebuilt_from_current_rows(self):
        rows = history()
        first = packet(self.w, rows)
        acknowledge(self.w)
        edited = copy.deepcopy(rows)
        edited[-2]['content'] = '改' * 1250
        deleted = rows[:1] + rows[ow._starts(rows)[1]:]
        for source in (edited, deleted, rows + [dict(role='user', content='next')], rows[:1] + rows[-1:]):
            maximum, reference = self.unrestricted(source, schema=0)
            sent = packet(self.w, source, schema=0)
            self.assertEqual(sent, reference)
            self.assertEqual((self.w.wire_kept, self.w.deferred_turns), (maximum, 0))
            if source is edited:
                self.assertGreater(len(sent), len(first))
                self.assertEqual(sent[-2]['content'], '改' * 1250)
        self.w.fit(dict(model=PRIMARY), [])
        self.assertEqual((self.w.wire_kept, self.w.deferred_turns), (0, 0))

    def test_dense_folding_survives_tool_free_close_without_new_edits(self):
        rows = history(bubbles=3)
        first = packet(self.w, rows)
        old = (self.w.folded, self.w.wire_kept)
        self.assertGreater(old[0], 0)
        acknowledge(self.w)
        tail = result('done') + [dict(role='user', content='closing')]
        final = packet(self.w, rows + tail, schema=0, closing=True)
        self.assertEqual(final, first + tail)
        self.assertEqual((self.w.folded, self.w.wire_kept), old)
        self.assertEqual(first[-(len(rows) - ow._starts(rows)[-16]):], rows[ow._starts(rows)[-16]:])

    def test_unencodable_row_outside_the_budget_disables_only_the_anchor(self):
        rows = history()
        original = packet(self.w, rows)
        acknowledge(self.w)
        # A malformed surrogate from a discarded turn cannot reach the wire.
        rows[1] = dict(role='user', content='\ud800')
        maximum, fresh = self.unrestricted(rows, schema=0)
        sent = packet(self.w, rows, schema=0)
        self.assertGreater(len(sent), len(original))
        self.assertEqual(sent, fresh)
        self.assertEqual((self.w.wire_kept, self.w.deferred_turns), (maximum, 0))
        acknowledge(self.w)
        self.assertIsNone(self.w._feedback.get('history'))

    def test_positive_correction_and_item_pressure_still_win(self):
        rows = history()
        first = packet(self.w, rows)
        acknowledge(self.w, 1.14)
        larger = rows + result('positive')
        maximum, reference = self.unrestricted(larger)
        self.assertEqual(packet(self.w, larger), reference)
        self.assertLess(len(reference), len(first))
        self.assertEqual((self.w.wire_kept, self.w.deferred_turns), (maximum, 0))
        rows = [dict(role='system', content='s')]
        for i in range(470):
            rows.extend([dict(role='user', content=str(i)), dict(role='assistant', content='a')])
        rows.append(dict(role='user', content='current'))
        w = ow.WorldWindow(NS())
        packet(w, rows, schema=0)
        self.assertEqual(w.wire_items, 942)
        acknowledge(w)
        sent = packet(w, rows + result('last'), schema=0)
        self.assertEqual((w.wire_items, w.limit), (943, 'items'))
        self.assertEqual(sent[1:], rows[3:] + result('last'))
        sent.append(dict(role='user', content='retry'))
        w.verify(dict(model=PRIMARY, messages=sent), {})
        self.assertEqual(w.wire_items, 944)


class ToolBudget(unittest.TestCase):
    def test_text_only_schema_budget_on_both_lanes(self):
        tools = [dict(type='function', function=dict(name='sample', description='短'))]
        messages = [dict(role='user', content='q') for _ in range(942)]
        messages.append(dict(role='assistant', content='a', reasoning_content='reason'))
        owner, world = ow.OwnerWindow(NS()), ow.WorldWindow(NS())
        for w in (owner, world):
            body = dict(model=PRIMARY, messages=list(messages))
            self.assertTrue(w.can_restore_tools(body, {}, tools))
            self.assertFalse(w.can_restore_tools(body, dict(max_completion_tokens=w.context_tokens), tools))
            body['messages'].append(dict(role='user', content='retry'))
            self.assertFalse(w.can_restore_tools(body, {}, tools))
            body['messages'][-2] = dict(role='assistant', content='a', reasoning_content='')
            self.assertTrue(w.can_restore_tools(body, {}, tools))
            with patch.object(ow, 'MAX_BYTES', 4000):
                self.assertFalse(w.can_restore_tools(body, {}, tools))
        body = dict(model=PRIMARY, messages=[dict(role='user', content='q')])
        large = [dict(description='字' * 128000)]
        self.assertFalse(world.can_restore_tools(body, {}, large))
        self.assertTrue(owner.can_restore_tools(body, {}, large))
        with patch.object(ow.world_count, 'estimate', wraps=ow.world_count.estimate) as estimate:
            owner.can_restore_tools(body, {}, tools)
            world.can_restore_tools(dict(body, model=BACKUP), {}, tools)
            estimate.assert_not_called()
            world.can_restore_tools(body, {}, tools)
            estimate.assert_called_once()


class NativeWakeContinuity(unittest.IsolatedAsyncioTestCase):
    async def test_current_adapter_projects_the_same_history_before_tools_and_close(self):
        source, model = ow.ROUTES[ow.PRIMARY]
        provider = native.ProviderOpenAIOfficial(dict(
            id=ow.PRIMARY, provider_source_id=source, model=model, max_context_tokens=ow.CONTEXT,
            type='openai_chat_completion', key=['synthetic'], modalities=['text', 'tool_use'],
            api_base='http://127.0.0.1:1/v1'), {})
        hooks = pc.ProviderContracts()
        self.addCleanup(hooks.close)
        self.addCleanup(pc.arm_contract, False)
        self.addAsyncCleanup(provider.terminate)
        self.assertTrue(hooks.install(provider))
        packets = []

        async def complete(**packet):
            packets.append(copy.deepcopy(packet))
            return ChatCompletion(id='fixture', created=0, object='chat.completion', model=model,
                                  choices=[dict(index=0, finish_reason='stop',
                                                message=dict(role='assistant', content=native.base.envelope('好')))],
                                  usage=dict(prompt_tokens=69000, completion_tokens=50, total_tokens=69050))

        self.enterContext(patch.object(provider.client.chat.completions, 'create',
                                       new=AsyncMock(side_effect=complete)))
        nonce = pc.arm_contract(True)
        fields = dict(fishworld_wake_id='a' * 32)
        event = NS(message_obj=NS(message_id='fishworld_' + 'b' * 32),
                   get_extra=fields.get, set_extra=fields.__setitem__)
        turn_audit.arm(event, nonce)
        history_rows = []
        for i in range(125):
            history_rows.extend([dict(role='user', content=f'question-{i}'),
                                 dict(role='assistant', content='字' * 1200)])
        req = native.ProviderRequest(prompt='current', contexts=copy.deepcopy(history_rows),
                                     system_prompt=native.request_contract('test', {}, True, nonce=nonce))
        req.func_tool = ToolSet(tools=[FunctionTool(
            name='world_now', description='示' * 4500, parameters=dict(type='object', properties={}))])
        req.conversation = NS(cid='synthetic', token_usage=111694)
        hooks.bind_request(req, nonce, private_chat=False, owner_cache_window=True)
        runner = native.ToolLoopAgentRunner()
        await runner.reset(provider, req, native.ContextWrapper(context=None), None, native.BaseAgentRunHooks(),
                           enforce_max_turns=48, truncate_turns=5, fallback_providers=[])
        w = runner.request_context_manager
        self.assertIsInstance(w, ow.WorldWindow)
        runner._step_budget_max = 3
        counts = []
        for step in range(4):
            runner._step_budget_used = min(step + 1, 3)
            if step in (1, 2):
                runner.run_context.messages.extend(Message(**r) for r in result(f'call-{step}', 40))
            elif step == 3:
                req.func_tool = None
                runner.run_context.messages.append(Message(role='user', content=runner.MAX_STEPS_REACHED_PROMPT))
            runner.run_context.messages = await w.process(runner.run_context.messages, 111694)
            responses = [m async for m in runner._iter_llm_responses()]
            self.assertEqual(responses[-1].role, 'assistant')
            counts.append(w.wire_kept)
            self.assertEqual(w.calibrated, step != 0)
            self.assertLessEqual(w.wire_tokens + ow.OUTPUT, ow.LEGACY)
            self.assertLessEqual(w.wire_items, ow.MAX_ITEMS)
        self.assertEqual(len(packets), 4)
        self.assertEqual(counts, [counts[0]] * 4)
        self.assertLess(counts[0], 126)
        self.assertGreater(w.deferred_turns, 0)
        self.assertEqual(req.contexts, history_rows)
        first_input = len(packets[0]['messages']) - 1
        initial = packets[0]['messages'][first_input]
        self.assertEqual(initial['role'], 'user')
        self.assertIn('current', str(initial['content']))
        before, close = packets[-2], packets[-1]
        self.assertIsNone(req.func_tool)
        self.assertTrue(w.can_restore_tools(close, {}, before['tools']))
        self.assertEqual(close.get('tool_choice'), 'none')
        self.assertEqual(len(close['messages']), len(before['messages']) + 1)
        self.assertIn(runner.MAX_STEPS_REACHED_PROMPT, str(close['messages'][-1]))
        self.assertEqual([r['tool_call_id'] for r in close['messages'] if r['role'] == 'tool'],
                         ['call-1', 'call-2'])
        for a, b in zip(packets, packets[1:]):
            left, right = a['messages'], b['messages']
            self.assertIs(type(right[first_input]['content']), type(initial['content']))
            self.assertEqual(encoded(right[first_input]), encoded(initial))
            self.assertEqual(encoded(b['tools']), encoded(a['tools']))
            self.assertEqual(encoded(right[:len(left)]), encoded(left))


if __name__ == '__main__':
    unittest.main()
