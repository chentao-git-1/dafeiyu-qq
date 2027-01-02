"""Synthetic FishWorld wakeups through the real runner and SDK adapter, without network."""
import asyncio
import copy
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import test_fallback_recovery as native
from astrbot.core.agent.context.manager import ContextManager
from astrbot.core.agent.message import Message
from astrbot.core.agent.tool import FunctionTool, ToolSet
from dafeiyu.dialogue import turn_audit
from data.plugins.dafeiyu_dialogue import owner_window as ow, provider_contract as pc
from openai.types.chat import ChatCompletion


def history(n, width=12, bubbles=1):
    rows = []
    for i in range(n):
        rows.append(dict(role='user', content=f'line-{i}'))
        for j in range(bubbles):
            rows.append(dict(role='assistant', content=f'{i}-{j}' + '字' * width))
    return rows


def provider(key):
    source, model = ow.ROUTES[key]
    config = dict(id=key, provider_source_id=source, model=model, type='openai_chat_completion',
                  max_context_tokens=ow.CONTEXT, key=['synthetic'], modalities=['text', 'tool_use'],
                  api_base='http://127.0.0.1:1/v1')
    return native.ProviderOpenAIOfficial(config, {})


def wake(nonce, **flags):
    fields = dict(fishworld_wake_id='a'*32, **flags)
    event = NS(message_obj=NS(message_id='fishworld_'+'b'*32),
               get_extra=fields.get, set_extra=fields.__setitem__)
    turn_audit.arm(event, nonce)
    return event


class NativeWakes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hooks = pc.ProviderContracts()
        self.addCleanup(self.hooks.close)
        self.addCleanup(pc.arm_contract, False)
        self.providers = [provider(key) for key in ow.ROUTES]
        self.packets = []
        self.events = []
        self.summary = NS(provider_config={'modalities':['text','tool_use']},
                          text_chat=AsyncMock(side_effect=AssertionError('Unexpected paid summary')))
        for p in self.providers:
            self.addAsyncCleanup(p.terminate)
            self.assertTrue(self.hooks.install(p))
            self.enterContext(patch.object(p.client.chat.completions, 'create',
                                           new=AsyncMock(side_effect=self.complete)))

    async def complete(self, **packet):
        self.packets.append(copy.deepcopy(packet))
        return ChatCompletion(id='fixture', created=0, object='chat.completion', model=packet['model'],
                              choices=[dict(index=0, finish_reason='stop',
                                            message=dict(role='assistant', content=native.base.envelope('好')))],
                              usage=dict(prompt_tokens=19000, completion_tokens=50, total_tokens=19050))

    async def build(self, usage, *, n=127, width=12, bubbles=1, nonce=None, flags=None,
                    enabled=True, private=False, model=None, tools=None, armed=True, turns=48):
        nonce = nonce or pc.arm_contract(True)
        if armed:
            self.events.append(wake(nonce, **(flags or {})))
        req = native.ProviderRequest(prompt='current', contexts=history(n, width, bubbles), model=model,
                                     system_prompt=native.request_contract('test', {}, True, nonce=nonce))
        req.func_tool = tools
        req.conversation = NS(cid='same-session', token_usage=usage)
        req._owner_private_memory = private
        self.hooks.bind_request(req, nonce, private_chat=private, owner_cache_window=enabled)
        runner = native.ToolLoopAgentRunner()
        await runner.reset(self.providers[0], req, native.ContextWrapper(context=None), None,
                           native.BaseAgentRunHooks(), enforce_max_turns=turns, truncate_turns=5,
                           llm_compress_provider=self.summary, llm_compress_keep_recent_ratio=.3,
                           fallback_providers=self.providers[1:])
        return runner

    async def send(self, runner):
        manager = runner.request_context_manager
        runner.run_context.messages = await manager.process(
            runner.run_context.messages, trusted_token_usage=runner.req.conversation.token_usage)
        answer = [r async for r in runner._iter_llm_responses()]
        self.assertEqual(answer[-1].role, 'assistant')
        self.assertIn('current', str(self.packets[-1]['messages'][-1]))
        return manager

    async def test_same_wake_is_independent_of_private_usage_through_real_step(self):
        # Replay both sides of 82% of 131072, including the observed trigger.
        nonce = pc.arm_contract(True)
        for value in (0, 107479, 107480, 111694, 999999):
            runner = await self.build(value, nonce=nonce)
            manager = runner.request_context_manager
            self.assertIsInstance(manager, ow.WorldWindow)
            self.assertEqual(manager.config.max_context_tokens, ow.LEGACY)
            before = copy.deepcopy(runner.req.contexts)
            steps = [part async for part in runner.step()]
            self.assertTrue(steps)
            self.assertEqual((manager.kept, manager.wire_kept, manager.limit), (128, 128, 'none'))
            self.assertFalse(manager.calibrated)
            self.assertEqual(runner.req.contexts, before)
            self.assertEqual(self.packets[-1]['messages'], self.packets[0]['messages'])
        self.assertEqual(len(self.packets), 5)
        self.summary.text_chat.assert_not_awaited()
        self.assertFalse(hasattr(self.hooks, '_owner_window_feedback'))

    async def test_only_genuine_automatic_wakes_on_the_verified_pair(self):
        for args in [dict(armed=False), dict(enabled=False), dict(turns=37), dict(model='manual'),
                     *[dict(flags={key: True}) for key in ('fishworld_manual_test',
                           'fishworld_manual_wake', 'cron_job', 'cron_payload')]]:
            with self.subTest(args=args):
                runner = await self.build(111694, n=2, **args)
                self.assertNotIsInstance(runner.request_context_manager, ow.WorldWindow)
        self.providers[1].provider_config['max_context_tokens'] = 64000
        runner = await self.build(111694, n=2)
        self.assertNotIsInstance(runner.request_context_manager, ow.WorldWindow)
        self.assertEqual(runner.request_context_manager_config.max_context_tokens, 64000)
        self.assertEqual(self.providers[0].provider_config['max_context_tokens'], ow.CONTEXT)

    async def test_wake_feedback_stays_inside_one_runner_and_model(self):
        runner = await self.build(111694, n=80)
        w = await self.send(runner)
        self.assertFalse(w.calibrated)
        self.assertTrue(w._feedback)
        self.assertFalse(hasattr(self.hooks, '_owner_window_feedback'))
        await self.send(runner)
        self.assertTrue(w.calibrated)
        runner.provider = self.providers[1]
        await self.send(runner)
        self.assertFalse(w.calibrated)
        await self.send(runner)
        self.assertTrue(w.calibrated)
        fresh = await self.send(await self.build(19050, n=80))
        self.assertFalse(fresh.calibrated)
        self.assertIsNot(w._feedback, fresh._feedback)
        self.assertNotIn('line-', repr(w._feedback))
        self.assertNotIn('same-session', repr(w._feedback))

    async def test_parallel_private_and_world_windows_do_not_share_feedback(self):
        private = await self.build(90000, armed=False, private=True)
        world = await self.build(111694)
        owner, city = await asyncio.gather(self.send(private), self.send(world))
        self.assertIsInstance(owner, ow.OwnerWindow)
        self.assertIsInstance(city, ow.WorldWindow)
        self.assertEqual((owner.config.max_context_tokens, city.config.max_context_tokens),
                         (ow.CONTEXT, ow.LEGACY))
        self.assertIsNot(owner._feedback, city._feedback)
        self.assertEqual(owner._feedback, self.hooks._owner_window_feedback)
        self.assertTrue(all(p.provider_config['max_context_tokens'] == ow.CONTEXT for p in self.providers))
        self.summary.text_chat.assert_not_awaited()

    async def test_real_adapter_recounts_tools_and_preserves_native_history(self):
        tools = ToolSet(tools=[FunctionTool(name='world_now', description='简短',
                                            parameters={'type':'object', 'properties':{}})])
        runner = await self.build(111694, n=96, width=510, tools=tools)
        original = copy.deepcopy(runner.req.contexts)
        w = await self.send(runner)
        self.assertEqual(w.wire_kept, 97)
        self.assertEqual(w.wire_items, len(self.packets[-1]['messages']))
        tools.tools[0].description = '工' * 52000
        await self.send(runner)
        self.assertLess(w.wire_kept, 97)
        self.assertEqual(w.limit, 'tokens')
        self.assertLessEqual(w.wire_tokens + ow.OUTPUT, ow.LEGACY)
        self.assertEqual(len(self.packets[-1]['tools'][0]['function']['description']), 52000)
        self.assertEqual(runner.req.contexts, original)
        self.assertEqual(w.kept, 97)
        self.summary.text_chat.assert_not_awaited()

    async def test_original_framework_reproduces_cross_lane_trigger(self):
        runner = await self.build(111694, n=43, width=420)
        config = runner.request_context_manager_config
        old = ContextManager(config)
        self.summary.text_chat.side_effect = None
        self.summary.text_chat.return_value = NS(completion_text='synthetic recap')
        original = runner.run_context.messages
        self.assertEqual(await old.process(original, trusted_token_usage=0), original)
        self.summary.text_chat.assert_not_awaited()
        compressed = await old.process(original, trusted_token_usage=111694)
        self.summary.text_chat.assert_awaited_once()
        self.assertLess(len(compressed), len(original))
        self.summary.text_chat.reset_mock()
        manager = await self.send(runner)
        self.summary.text_chat.assert_not_awaited()
        self.assertEqual((manager.wire_kept, manager.folded, manager.limit), (44, 0, 'none'))

    async def test_runner_updates_only_a_detached_conversation_meter(self):
        saved = NS(cid='bound', token_usage=111694)
        nonce = pc.arm_contract(True)
        self.events.append(wake(nonce))
        req = native.ProviderRequest(prompt='current', contexts=history(6),
                                     system_prompt=native.request_contract('test', {}, True, nonce=nonce))
        req.conversation = saved
        self.hooks.bind_request(req, nonce, owner_cache_window=True)
        runner = native.ToolLoopAgentRunner()
        await runner.reset(self.providers[0], req, native.ContextWrapper(context=None), None,
                           native.BaseAgentRunHooks(), enforce_max_turns=48, truncate_turns=5)
        self.assertIsNot(req.conversation, saved)
        self.assertEqual((req.conversation.cid, req.conversation.token_usage), ('bound', 0))
        self.assertTrue([part async for part in runner.step()])
        self.assertEqual(req.conversation.token_usage, 19050)
        self.assertEqual(saved.token_usage, 111694)

    async def test_failover_keeps_the_same_turn_and_does_not_run_a_summary(self):
        runner = await self.build(111694, n=139, bubbles=8)
        original = copy.deepcopy(runner.req.contexts)
        w = runner.request_context_manager
        runner.run_context.messages = await w.process(runner.run_context.messages, 111694)
        with patch.object(self.providers[0], '_query', new=AsyncMock(
                return_value=native.LLMResponse(role='err', completion_text='fixture'))):
            result = [r async for r in runner._iter_llm_responses_with_fallback()]
        self.assertEqual(result[-1].role, 'assistant')
        self.assertEqual(self.packets[-1]['model'], ow.ROUTES[ow.BACKUP][1])
        self.assertEqual((w.wire_kept, w.limit), (140, 'none'))
        self.assertGreater(w.folded, 0)
        self.assertLessEqual(w.wire_items, ow.MAX_ITEMS)
        self.assertEqual(runner.req.contexts, original)
        self.summary.text_chat.assert_not_awaited()

    async def test_expired_nonce_does_not_activate_world_window(self):
        nonce = pc.arm_contract(True)
        event = wake(nonce)
        event.get_extra(turn_audit.EVENT_KEY).finished = True
        runner = await self.build(111694, n=2, nonce=nonce, armed=False)
        self.assertNotIsInstance(runner.request_context_manager, ow.WorldWindow)


class WorldBudget(unittest.TestCase):
    def setUp(self):
        self.w = ow.WorldWindow(NS())
        self.model = ow.ROUTES[ow.PRIMARY][1]

    def check(self, original, **extra):
        wire = list(original)
        self.w.fit(dict(model=self.model, **extra), wire)
        self.w.verify(dict(model=self.model, messages=wire, **extra), {})
        self.assertLessEqual(self.w.wire_items, ow.MAX_ITEMS)
        self.assertLessEqual(self.w.wire_tokens + ow.OUTPUT, ow.LEGACY)
        return wire

    def test_retain_suffix_at_item_limit_without_dropping_any_extra_round(self):
        rows = [dict(role='system', content='system')] + history(510, width=1)
        wire = self.check(rows)
        self.assertEqual((self.w.limit, self.w.wire_items, self.w.wire_kept), ('items', 943, 471))
        self.assertEqual(wire, [rows[0]] + rows[-942:])
        self.assertEqual(len(rows), 1021)
        self.assertEqual(self.w.folded, 0)

    def test_dense_text_only_folds_if_it_saves_rounds_and_preserves_recent(self):
        small = history(76, bubbles=5)
        self.assertEqual(self.check(small), small)
        self.assertEqual(self.w.folded, 0)
        dense = history(180, bubbles=6)
        wire = self.check(dense)
        self.assertEqual(self.w.wire_kept, 180)
        self.assertEqual(self.w.folded, len(dense)-len(wire))
        self.assertGreater(self.w.folded, 0)
        self.assertEqual(wire[-16*7:], dense[-16*7:])
        # The large first round cannot be rescued by merging any bubbles.
        giant = [dict(role='user', content='大'*110000)] + small
        self.assertEqual(self.check(giant), small)
        self.assertEqual((self.w.limit, self.w.folded), ('tokens', 0))

    def test_reasoning_extra_items_and_tools_are_never_split(self):
        data = []
        for i in range(240):
            data.extend([dict(role='user', content=str(i)),
                         dict(role='assistant', content='', tool_calls=[dict(id=str(i))],
                              reasoning_content='consider'),
                         dict(role='tool', tool_call_id=str(i), content='result'),
                         dict(role='assistant', content='ok')])
        wire = self.check(data)
        self.assertEqual(self.w.limit, 'items')
        self.assertEqual(self.w.wire_kept, 188)
        self.assertEqual(wire, data[-4*188:])
        for i, r in enumerate(wire):
            if r['role']=='tool':
                self.assertEqual(wire[i-1]['tool_calls'][0]['id'], r['tool_call_id'])

    def test_new_large_tool_result_and_closing_notice_are_one_unit(self):
        current = [dict(role='user', content='current'),
                   dict(role='assistant', content='', tool_calls=[dict(id='now')]),
                   dict(role='tool', tool_call_id='now', content='证'*55000),
                   dict(role='user', content='closing')]
        data = history(92, 550) + current
        wire = list(data)
        self.w.fit(dict(model=self.model), wire, closing=True)
        self.w.verify(dict(model=self.model, messages=wire), {})
        self.assertEqual(self.w.limit, 'tokens')
        self.assertEqual(wire[-4:], current)
        self.assertEqual(self.w.wire_kept, 1 + (len(wire)-4)//2)
        self.assertGreater(self.w.wire_kept, 1)
        self.assertLess(self.w.wire_kept, 93)
        self.assertEqual(self.check(data[:-4]), data[:-4])
        self.assertEqual(self.w.limit, 'none')

    def test_media_and_protocol_guards_apply_to_the_converted_packet(self):
        photo = dict(type='image_url', image_url={'url':'data:image/png;base64,' + 'A'*90000})
        data = [dict(role='user', content=[photo])] + history(20)
        with patch.object(ow, 'MAX_BYTES', 35000):
            self.assertEqual(self.check(data), data[1:])
            self.assertEqual(self.w.limit, 'bytes')
            with self.assertRaises(ValueError):
                self.w.fit({}, data[:1])
        with self.assertRaises(ValueError):
            self.w.verify(dict(messages=history(3)), dict(messages=[]))
        with self.assertRaises(ValueError):
            self.w.verify(dict(messages=history(3)), dict(max_completion_tokens=131072))
        with self.assertRaises(ValueError):
            self.w.verify(dict(messages=history(500)), {})
        with self.assertRaises(ValueError):
            self.w.fit({}, [dict(role='user', content='字'*150000)])

    def test_previous_model_input_can_only_calibrate_the_same_wake_and_route(self):
        self.check(history(80, 470))
        self.w.observe_usage(NS(input=86000, total=86400))
        rows = history(112, 470)
        self.assertLess(len(self.check(rows)), len(rows))
        self.assertTrue(self.w.calibrated)
        self.assertEqual(self.w.limit, 'tokens')
        self.assertEqual(self.check(history(1)), history(1))
        wire = list(rows)
        self.w.fit(dict(model=ow.ROUTES[ow.BACKUP][1]), wire)
        self.assertFalse(self.w.calibrated)
        self.assertEqual(wire, rows)

    def test_optional_closing_tool_schema_cannot_exhaust_the_real_call(self):
        body = dict(model=self.model, messages=history(43, 1100))
        self.assertTrue(self.w.can_restore_tools(body, {}, [dict(description='small')]))
        self.assertFalse(self.w.can_restore_tools(body, {}, [dict(description='工'*60000)]))
        self.w.verify(body, {})


class FlashCounter(unittest.TestCase):
    def setUp(self):
        self.model = ow.ROUTES[ow.PRIMARY][1]
        self.example = '查看背包里的鱼饵，准备出门，确认到达后再告诉朋友。'

    def test_pinned_vocabulary_keeps_media_and_protocol_guards_separate(self):
        table = ow.world_count.vocabulary()
        self.assertEqual(tuple(map(len, table)), (5393, 20502, 64))
        self.assertNotIn('current', table[1])
        body = dict(role='user', content=self.example * 80)
        old, size = ow._size(body)
        new, new_size = ow._size(body, flash_text=True)
        self.assertLess(new, old)
        self.assertGreaterEqual(new, old - old//4)
        self.assertEqual(size, new_size)
        image = 'data:image/png;base64,' + 'A'*30000
        self.assertEqual(ow._size(image, flash_text=True), ow._size(image))
        self.assertGreaterEqual(ow._size(image, flash_text=True)[0], 2048)

    def test_numbers_and_rare_characters_do_not_get_a_blanket_discount(self):
        counter = ow.world_count
        raw = '123456.' * 1000
        self.assertGreaterEqual(counter.estimate(raw, (len(raw)+2)//3), 3000)
        rare = next(iter(counter.vocabulary()[2]))
        self.assertEqual(counter.estimate(rare * 140, 140), 420)
        self.assertEqual(counter.estimate('中文字', 400000), 400000)
        self.assertEqual(counter.estimate('abc', 1), 1)

    def test_bad_or_missing_vocabulary_falls_back_to_unchanged_estimates(self):
        counter = ow.world_count
        counter.vocabulary.cache_clear()
        self.addCleanup(counter.vocabulary.cache_clear)
        self.assertEqual(ow._size(self.example), ow._size(self.example, flash_text=False))
        for fault in (None, FileNotFoundError):
            with patch.object(counter.Path, 'read_bytes', return_value=b'{}', side_effect=fault):
                counter.vocabulary.cache_clear()
                self.assertIsNone(counter.vocabulary())
                self.assertEqual(ow._size(self.example, flash_text=True), ow._size(self.example))
        counter.vocabulary.cache_clear()
        self.assertTrue(counter.vocabulary())

    def test_more_complete_history_only_for_verified_world_model(self):
        original = history(165, width=0)
        for row in original[1::2]:
            row['content'] = self.example * 35
        def send(window, model):
            wire = list(original)
            window.fit(dict(model=model), wire)
            window.verify(dict(model=model, messages=wire), {})
            self.assertEqual(wire, original[-2*window.wire_kept:])
            self.assertLessEqual(window.wire_tokens + ow.OUTPUT, window.context_tokens)
            return window.wire_kept
        with patch.object(ow.world_count, 'vocabulary', return_value=None):
            old = send(ow.WorldWindow(NS()), self.model)
        recent = send(ow.WorldWindow(NS()), self.model)
        self.assertGreater(recent, old)
        self.assertEqual(send(ow.WorldWindow(NS()), ow.ROUTES[ow.BACKUP][1]), old)
        self.assertEqual(send(ow.WorldWindow(NS()), 'unknown'), old)
        private = ow.OwnerWindow(NS())
        self.assertEqual(send(private, self.model), 165)
        generic = ow._size(dict(model=self.model, messages=original))[0] + 8*len(original)
        self.assertEqual(private.wire_tokens, generic)

    def test_tool_measurement_is_selected_again_after_failover(self):
        w = ow.WorldWindow(NS())
        schema = [dict(description=self.example*1300)]
        w.measure_tools(NS(openai_schema=lambda **kw: schema))
        self.assertLess(w._flash_schema_tokens, w._schema_tokens)
        rows = history(110, width=600)
        w.fit(dict(model=self.model), list(rows))
        flash = w.wire_kept
        w.fit(dict(model=ow.ROUTES[ow.BACKUP][1]), list(rows))
        self.assertLess(w.wire_kept, flash)
        w.measure_tools(None)
        self.assertIsNone(w._flash_schema_tokens)
        w.fit(dict(model=self.model), list(rows))
        self.assertEqual(w.wire_kept, 110)


if __name__ == '__main__':
    unittest.main()
