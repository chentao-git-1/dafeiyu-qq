"""Private segment boundaries, using synthetic turns and an offline OpenAI adapter."""
import copy
import json
import random
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import test_fallback_recovery as native
from astrbot.core.agent.message import Message
from data.plugins.dafeiyu_dialogue import owner_window as ow, provider_contract as pc
from data.plugins.dafeiyu_dialogue.turn_history import DialogueTurnTruncator
from openai.types.chat import ChatCompletion


MODEL = ow.ROUTES[ow.PRIMARY][1]


def config():
    return NS(enforce_max_turns=48, truncate_turns=5, max_context_tokens=ow.CONTEXT)


def route(key):
    source, model = ow.ROUTES[key]
    return dict(id=key, provider_source_id=source, model=model, max_context_tokens=ow.CONTEXT,
                type='openai_chat_completion', key=['synthetic'], modalities=['text', 'tool_use'],
                api_base='http://127.0.0.1:1/v1')


def build(owner=None, cid='test-scope'):
    owner = owner or NS(closed=False)
    req = NS(_owner_private_memory=True, conversation=NS(cid=cid),
             _dafeiyu_generation_binding=(owner, 'test', [], True))
    runner = NS(req=req, provider=NS(provider_config=route(ow.PRIMARY)), fallback_providers=[],
                request_context_manager_config=config())
    req._dafeiyu_history_window = DialogueTurnTruncator.for_runner(runner, True)
    ow.configure(runner, owner)
    return runner.request_context_manager


def history(count, *, start=0, bubbles=1):
    messages = [dict(role='system', content='system')]
    for i in range(start, start+count):
        messages.append(dict(role='user', content='q'+str(i)))
        messages.extend(dict(role='assistant', content=f'a{i}-{j}') for j in range(bubbles))
    return messages


async def project(window, data, *, previous=0, model=MODEL, closing=False):
    rows = [Message(**r) for r in data]
    saved = await window.process(rows, previous)
    wire = [r.model_dump(exclude_none=True) for r in saved]
    window.fit(dict(model=model), wire, closing=closing)
    window.verify(dict(messages=wire, model=model), {})
    return wire


def questions(data):
    return [r['content'] for r in data if r['role']=='user']


class OwnerSegments(unittest.IsolatedAsyncioTestCase):
    async def test_full_until_pressure_then_advances_only_in_blocks(self):
        starts = []
        for count in range(470, 491):
            data = history(count)
            window = build()
            wire = await project(window, data)
            first = 0 if count <= 471 else ((count-471+7)//8)*8
            starts.append(questions(wire)[0])
            self.assertEqual(questions(wire), questions(data)[first:])
            self.assertEqual((window.kept, window.removed), (count, 0))
            self.assertEqual(window.wire_kept, count-first)
            self.assertEqual(window.segment_extra, min(471, count) - window.wire_kept)
            self.assertLessEqual(window.segment_extra, 7)
            self.assertEqual(window.segment_step, 8 if first else 0)
            self.assertLessEqual(window.wire_items, 943)
        self.assertEqual(starts, ['q0']*2 + ['q8']*8 + ['q16']*8 + ['q24']*3)

    async def test_pressure_first_combines_old_text_without_losing_rounds(self):
        window = build()
        data = history(200, bubbles=6)
        raw = copy.deepcopy(data)
        wire = await project(window, data)
        self.assertEqual(window.segment_step, 0)
        self.assertEqual(window.wire_kept, 200)
        self.assertEqual(window.folded, len(raw)-len(wire))
        self.assertEqual(wire[-16*7:], data[-16*7:])
        self.assertEqual(data, raw)

    async def test_segment_keeps_fold_count_for_retained_rows_only(self):
        data = history(520, bubbles=3)
        w = build()
        wire = await project(w, data)
        first = len(questions(data)) - w.wire_kept
        self.assertEqual(first % 8, 0)
        self.assertEqual(w.folded, 2*(w.wire_kept-16))
        self.assertEqual(w.wire_items, len(wire))
        self.assertEqual(questions(wire), questions(data)[first:])
        self.assertEqual(wire[-64:], data[-64:])

    async def test_short_history_and_oversize_turn_use_smaller_step(self):
        # Seven items per turn including the separate reasoning items.
        data = [dict(role='system', content='system')]
        for i in range(135):
            data.append(dict(role='user', content=str(i)))
            data.extend(dict(role='assistant', content='a', reasoning_content='b') for _ in range(3))
        w = build()
        # Reasoning is a separate field on the SDK payload after native conversion.
        await w.process([Message(**row) for row in data])
        wire = list(data)
        w.fit(dict(model=MODEL), wire)
        w.verify(dict(model=MODEL, messages=wire), {})
        self.assertEqual((w.segment_step, w.segment_extra), (4, 3))
        self.assertEqual(questions(wire)[0], '4')
        self.assertEqual(w.wire_items, 1+7*w.wire_kept)
        # With one heavy turn at the head the largest fitting suffix wins.
        data = history(472)
        data[3]['content'] = '字'*52000
        w = build()
        wire = await project(w, data)
        self.assertEqual((w.segment_step, w.segment_extra, w.wire_kept), (1, 0, 471))
        self.assertEqual(wire[1], data[3])

    async def test_bytes_and_tokens_never_force_an_extra_segment(self):
        data = history(80)
        data[1]['content'] = '字'*1010000
        w = build()
        wire = await project(w, data)
        self.assertEqual((w.limit, w.segment_step, w.segment_extra), ('tokens', 0, 0))
        self.assertEqual(wire[1:], data[3:])
        data[1]['content'] = 'data:image/png;base64,'+'A'*60000
        with patch.object(ow, 'MAX_BYTES', 30000):
            wire = await project(w := build(), data)
        self.assertEqual((w.limit, w.segment_step), ('bytes', 0))
        self.assertEqual(wire[1:], data[3:])

    async def test_unscoped_and_unverified_keep_the_dynamic_maximum(self):
        for cid, model in [('', MODEL), ('scope', 'unverified')]:
            w = build(cid=cid)
            wire = await project(w, history(472), model=model)
            self.assertEqual((w.wire_kept, w.segment_step), (471, 0))
            self.assertEqual(questions(wire)[0], 'q1')
        world = ow.WorldWindow(config())
        await project(world, history(472))
        self.assertEqual((world.wire_kept, world.segment_extra), (471, 0))

    async def test_rollover_preserves_absolute_boundary_and_stores_no_text(self):
        owner = NS(closed=False)
        firsts = []
        for index in range(11):
            w = build(owner)
            used = 0 if index == 0 else 85000 + index
            data = history(944 if index == 0 else 945, start=max(0, index-1))
            wire = await project(w, data, previous=used)
            firsts.append(questions(wire)[0])
            self.assertEqual(w.removed, int(index>0))
            self.assertEqual(w.kept, 944)
            self.assertEqual(w._phase, index % 8)
            w.observe_usage(NS(input=85000, total=85001+index))
        self.assertEqual(firsts, ['q480']*8 + ['q488']*3)
        feedback = owner._owner_window_feedback
        self.assertEqual(set(feedback), {'last','phase'})
        self.assertNotIn('test-scope', repr(feedback))
        self.assertNotIn('q480', repr(feedback))
        for cid, previous in [('elsewhere',85011), ('test-scope',0)]:
            w = build(owner,cid)
            await project(w, history(945), previous=previous)
            self.assertEqual(w._phase, 1)

    async def test_current_wire_always_reflects_corrections_and_removals(self):
        owner = NS(closed=False)
        rows = history(474)
        w = build(owner)
        await project(w, rows)
        w.observe_usage(NS(input=100, total=110))
        rows[35]['content'] = 'corrected'
        del rows[41:43]
        updated = await project(build(owner), rows, previous=110)
        self.assertIn('corrected', questions(updated))
        self.assertNotIn('q17', questions(updated))
        self.assertNotIn('q20', questions(updated))
        fresh = build(owner)
        short = history(50)
        self.assertEqual(await project(fresh, short, previous=110), short)
        self.assertEqual((fresh.segment_step, fresh.segment_extra), (0, 0))

    async def test_tool_loop_repair_and_closing_do_not_remove_extra_history_twice(self):
        w = build()
        data = history(474)
        original = [Message(**row) for row in data]
        saved = await w.process(original, 0)
        wire = list(data)
        w.fit(dict(model=MODEL), wire)
        self.assertIs(await w.process(saved, 3000), original)
        current = [dict(role='assistant', content='', tool_calls=[dict(id='call')]),
                   dict(role='tool', tool_call_id='call', content='done'),
                   dict(role='user', content='closing')]
        finishing = data + current
        w.fit(dict(model=MODEL), finishing, closing=True)
        self.assertEqual(finishing[:-3], wire)
        self.assertEqual(finishing[-3:], current)
        self.assertEqual(w.wire_kept, 466)
        finishing.append(dict(role='user', content='retry'))
        w.verify(dict(messages=finishing, model=MODEL), {})
        self.assertLessEqual(w.wire_items, 944)
        self.assertEqual(w.wire_kept, 466)

    async def test_mixed_histories_preserve_a_complete_recent_suffix(self):
        randomizer = random.Random(1231)
        for n in (170, 225, 315, 460):
            data = [dict(role='system', content='system')]
            for idx in range(n):
                data.append(dict(role='user', content=f'q{idx}'))
                if randomizer.random() < .8:
                    data.extend([dict(role='assistant', content='', tool_calls=[dict(id=str(idx))]),
                                 dict(role='tool', tool_call_id=str(idx), content='receipt')])
                data.extend(dict(role='assistant', content='bubble') for _ in range(randomizer.randint(1,7)))
            w = build()
            w.kept = n
            wire = list(data)
            w.fit(dict(model=MODEL), wire)
            w.verify(dict(model=MODEL,messages=wire), {})
            baseline = build(cid='')
            reference = list(data)
            baseline.fit(dict(model=MODEL),reference)
            self.assertEqual(baseline.wire_kept-w.wire_kept, w.segment_extra)
            self.assertLessEqual(w.segment_extra * 20, baseline.wire_kept)
            self.assertLessEqual(w.segment_extra, 7)
            self.assertLessEqual(w.wire_items, 944)
            self.assertEqual(questions(wire), questions(data)[-w.wire_kept:])
            self.assertEqual(wire[0], data[0])
            for i, row in enumerate(wire):
                if row['role']=='tool':
                    self.assertEqual(wire[i-1]['tool_calls'][0]['id'], row['tool_call_id'])


    async def test_protects_large_attachment_and_tool_heavy_boundary(self):
        data = history(472)
        data[3]['content'] = 'data:image/png;base64,' + 'A' * 1600000
        w = build()
        wire = await project(w, data)
        self.assertEqual((w.limit, w.segment_step, w.segment_extra), ('items', 1, 0))
        self.assertEqual(wire[1], data[3])
        data = history(442)
        calls = []
        for idx in range(30):
            calls.extend([dict(role='assistant', content='', tool_calls=[dict(id=str(idx))]),
                          dict(role='tool', tool_call_id=str(idx), content='receipt')])
        data[4:4] = calls
        w = build()
        w.kept = 442
        w.fit(dict(model=MODEL), data)
        self.assertEqual((w.limit, w.segment_step, w.wire_kept), ('items', 1, 441))
        self.assertEqual(data[2:62], calls)
        w.kept = 4
        w.fit(dict(model=MODEL), history(4))
        self.assertEqual((w.limit, w.segment_step, w.segment_extra), ('none', 0, 0))


class NativeOwnerSegments(unittest.IsolatedAsyncioTestCase):
    async def test_real_adapter_keeps_byte_identical_history_within_a_segment(self):
        hooks = pc.ProviderContracts()
        self.addCleanup(hooks.close)
        self.addCleanup(pc.arm_contract, False)
        provider = native.ProviderOpenAIOfficial(route(ow.PRIMARY), {})
        self.addAsyncCleanup(provider.terminate)
        self.assertTrue(hooks.install(provider))
        packets = []

        async def complete(**packet):
            packets.append(copy.deepcopy(packet['messages']))
            return ChatCompletion(id='fixture', created=0, object='chat.completion', model=packet['model'],
                                  choices=[dict(index=0, finish_reason='stop',
                                                message=dict(role='assistant', content=native.base.envelope('好')))],
                                  usage=dict(prompt_tokens=66000, completion_tokens=50, total_tokens=66050))

        self.enterContext(patch.object(provider.client.chat.completions, 'create',
                                       new=AsyncMock(side_effect=complete)))
        for n in (472, 473, 479, 480):
            nonce = pc.arm_contract(True)
            data = history(n-1)[1:]
            req = native.ProviderRequest(prompt=f'current{n}', contexts=copy.deepcopy(data),
                                         system_prompt=native.request_contract('test', {}, True, nonce=nonce))
            req.conversation = NS(cid='synthetic', token_usage=66050 if packets else 0)
            req._owner_private_memory = True
            hooks.bind_request(req, nonce, private_chat=True, owner_cache_window=True)
            runner = native.ToolLoopAgentRunner()
            await runner.reset(provider, req, native.ContextWrapper(context=None), None,
                               native.BaseAgentRunHooks(), enforce_max_turns=48, truncate_turns=5,
                               fallback_providers=[])
            w = runner.request_context_manager
            self.assertIsInstance(w, ow.OwnerWindow)
            runner.run_context.messages = await w.process(runner.run_context.messages, req.conversation.token_usage)
            answer = [r async for r in runner._iter_llm_responses()]
            self.assertEqual(answer[-1].role, 'assistant')
            self.assertEqual(w.segment_step, 8)
            self.assertLessEqual(w.wire_items, 944)
            self.assertEqual(w.wire_kept, n - (8 if n < 480 else 16))
            self.assertEqual(req.contexts, data)
            self.assertIn(f'current{n}', str(packets[-1][-1]))
        self.assertEqual(len(packets), 4)
        prefix = json.dumps(packets[0][:-1], ensure_ascii=False).encode()
        for packet in packets[1:3]:
            self.assertEqual(prefix, json.dumps(packet[:len(packets[0])-1], ensure_ascii=False).encode())
        self.assertNotEqual(packets[0][1], packets[3][1])


if __name__ == '__main__':
    unittest.main()
