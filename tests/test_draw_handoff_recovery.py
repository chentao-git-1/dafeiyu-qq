"""Offline SDK failures after an admitted photo. No rendering, delivery or network."""
import copy
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import openai
import test_fallback_recovery as native
from astrbot.core.agent.message import Message, TextPart
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.provider.sources import openai_source
from data.plugins.dafeiyu_dialogue import owner_window as ow, photo_reply, provider_contract as pc
from openai.types.chat import ChatCompletion
from openai.types.completion_usage import CompletionUsage


DRAW = 'dafeiyu_draw'


def rejection(status, message, **metadata):
    response = httpx.Response(status, request=httpx.Request('POST', 'https://fixture.invalid/'))
    kind = {400: openai.BadRequestError, 401: openai.AuthenticationError,
            403: openai.PermissionDeniedError, 422: openai.UnprocessableEntityError,
            429: openai.RateLimitError}.get(status, openai.APIStatusError)
    return kind(message, response=response, body=dict(message=message, **metadata))


def proposed(kind):
    """SDK choices that can be lost when a text-only adapter parses the reply."""
    name = dict(name='world_now', arguments='{}')
    message = dict(role='assistant', content=native.base.envelope('discard-this'))
    choice = dict(index=0, finish_reason='stop', message=message)
    choices = [choice]
    if kind in ('mixed', 'other', 'alternate'):
        message['tool_calls'] = [dict(id='other', type='function', function=name)]
        if kind == 'mixed':
            message['tool_calls'].append(dict(id='again', type='function',
                                              function=dict(name=DRAW, arguments='{}')))
        if kind == 'alternate':
            choice['index'] = 1
            choices.insert(0, dict(index=0, finish_reason='stop',
                                   message=dict(role='assistant', content='discard-this-too')))
    elif kind == 'legacy':
        message['function_call'] = name
    elif kind == 'finish':
        choice['finish_reason'] = 'tool_calls'
    elif kind == 'empty':
        message['content'] = ''
    elif kind == 'no_choices':
        choices = []
    else:
        raise ValueError(kind)
    return ChatCompletion(id='fixture', created=0, object='chat.completion',
                          model='synthetic', choices=choices)


def provider(key=ow.PRIMARY):
    source, model = ow.ROUTES[key]
    return native.ProviderOpenAIOfficial(dict(
        id=key, provider_source_id=source, model=model, max_context_tokens=ow.CONTEXT,
        type='openai_chat_completion', key=['synthetic'], modalities=['text', 'tool_use'],
        api_base='http://127.0.0.1:1/v1'), {})


class HandoffRecovery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.p = provider()
        self.addAsyncCleanup(self.p.terminate)
        self.hooks = pc.ProviderContracts()
        self.addCleanup(self.hooks.close)
        self.addCleanup(pc.arm_contract, False)
        self.assertTrue(self.hooks.install(self.p))
        self.enterContext(patch.object(self.p.client.chat.completions, 'create',
                                       new=AsyncMock(side_effect=self.complete)))

    async def complete(self, **packet):
        self.packets.append(copy.deepcopy(packet))
        self.frames.append(getattr(pc.WIRE_PREFIX.get(), 'mode', None))
        action = self.responses.pop(0) if self.responses else 'text'
        if isinstance(action, Exception):
            raise action
        if isinstance(action, ChatCompletion):
            return action
        call = action == DRAW
        message = (dict(role='assistant', content=None, tool_calls=[self.draw_call]) if call else
                   dict(role='assistant', content=native.base.envelope('好')))
        return ChatCompletion(id='fixture', created=0, object='chat.completion', model=packet['model'],
                              choices=[dict(index=0, finish_reason='tool_calls' if call else 'stop',
                                            message=message)],
                              usage=dict(prompt_tokens=125333, completion_tokens=20, total_tokens=125353))

    def install_backup(self):
        other = provider(ow.BACKUP)
        self.addAsyncCleanup(other.terminate)
        self.assertTrue(self.hooks.install(other))
        self.enterContext(patch.object(other.client.chat.completions, 'create',
                                       new=AsyncMock(side_effect=self.complete)))
        return other

    async def prepare(self, *responses, rounds=12, words='给我一张你的自拍', guarded=False, backup=None):
        self.packets, self.frames = [], []
        self.responses = [DRAW, *responses]
        self.draw_call = dict(id='render', type='function', function=dict(name=DRAW, arguments='{}'))
        tools = ToolSet(tools=[FunctionTool(name=name, description='fixture',
                                           parameters={'type': 'object', 'properties': {}})
                              for name in (DRAW, 'world_now')])
        history = []
        for i in range(rounds):
            history.extend([dict(role='user', content=f'q{i}'), dict(role='assistant', content=f'a{i}')])
        nonce = pc.arm_contract(True)
        req = native.ProviderRequest(prompt=words, func_tool=tools, contexts=history,
                                     system_prompt=native.request_contract('test', {}, True, nonce=nonce))
        req.conversation = NS(cid='fixture', token_usage=0)
        req._owner_private_memory = True
        fields = dict(dafeiyu_generation_contract=True, dafeiyu_context_epoch=2,
                      dafeiyu_native_request=req, dafeiyu_draw_request=req)
        event = NS(get_extra=fields.get, set_extra=fields.__setitem__, is_private_chat=lambda: True,
                   is_stopped=lambda: False, get_sender_id=lambda: 'test', message_str=words,
                   unified_msg_origin='fixture:FriendMessage:test', message_obj=NS(message_id='42'))
        req._dafeiyu_progress_event = event
        self.hooks.bind_request(req, nonce, private_chat=True, human=words, owner_cache_window=True)
        runner = self.runner = native.ToolLoopAgentRunner()
        await runner.reset(self.p, req, native.ContextWrapper(context=None), None,
                           native.BaseAgentRunHooks(), enforce_max_turns=48, truncate_turns=5,
                           fallback_providers=[backup] if backup else [])
        self.assertEqual((await self.send(guarded)).tools_call_name, [DRAW])
        tools.remove_tool(DRAW)
        job = NS(event=event, admitted=True, detached=True, state='rendering', mid='', live=lambda: True,
                 epoch=2, work_epoch=1, cancelled=False,
                 ready=NS(done=lambda: True, cancelled=lambda: False, result=lambda: True))
        job.plugin = NS(pending=job)
        receipt = photo_reply._PENDING_RECEIPT
        fields.update(dafeiyu_background_picture=job, dafeiyu_draw_tool_called=True,
                      dafeiyu_draw_outcome=receipt)
        runner.run_context.messages.extend([
            Message(role='assistant', content='', tool_calls=[self.draw_call]),
            Message(role='tool', tool_call_id='render', content=[
                TextPart(text=receipt), TextPart(text=photo_reply._HANDOFF_NOTE)])])
        self.original = copy.deepcopy(runner.run_context.messages)

    async def send(self, guarded=False):
        runner = self.runner
        runner.run_context.messages = await runner.request_context_manager.process(
            runner.run_context.messages, runner.req.conversation.token_usage)
        responses = (runner._iter_llm_responses_with_fallback() if guarded
                     else runner._iter_llm_responses())
        replies = [r async for r in responses]
        self.assertIsNone(pc.DRAW_INFERENCE.get())
        self.assertEqual(len(replies), 1)
        return replies[0]

    def assert_text_retry(self, guarded=False):
        self.assertEqual(self.frames, ['draw_last', 'draw_pending', 'draw_text'])
        first, pending, fallback = self.packets
        self.assertEqual(pending['tool_choice'], 'auto' if guarded else 'none')
        self.assertEqual(first['tools'], pending['tools'])
        self.assertNotIn('tools', fallback)
        self.assertNotIn('tool_choice', fallback)
        self.assertEqual(fallback['messages'], pending['messages'])
        self.assertIn('给我一张你的自拍', str(fallback['messages'][-3]['content']))
        self.assertEqual(fallback['messages'][-1]['tool_call_id'], 'render')
        self.assertEqual(fallback['messages'][-2]['tool_calls'][0]['id'], 'render')
        self.assertNotIn('DAFEIYU_CAP:', json.dumps(fallback['messages']))
        self.assertEqual(self.runner.run_context.messages, self.original)
        self.assertIsNone(self.runner.req.func_tool.get_tool(DRAW))

    async def test_guarded_auto_uses_original_schema_on_primary_and_backup(self):
        for route in (self.p, self.install_backup()):
            with self.subTest(route=route.provider_config['id']):
                self.p = route
                await self.prepare(guarded=True)
                result = await self.send(True)
                self.assertFalse(result.tools_call_name)
                self.assertIn('好', result.completion_text)
                self.assertEqual(self.frames, ['draw_last', 'draw_pending'])
                first, pending = self.packets
                self.assertEqual(first['tool_choice'], 'auto')
                self.assertEqual(pending['tool_choice'], first['tool_choice'])
                self.assertEqual(pending['tools'], first['tools'])
                self.assertIsNone(self.runner.req.func_tool.get_tool(DRAW))

    async def test_guarded_rejects_whole_proposal_and_spends_one_text_attempt(self):
        for kind in (DRAW, 'mixed', 'other', 'legacy', 'finish', 'alternate', 'empty', 'no_choices'):
            with self.subTest(kind=kind):
                await self.prepare(DRAW if kind == DRAW else proposed(kind), guarded=True)
                result = await self.send(True)
                self.assertFalse(result.tools_call_name)
                self.assertIn('好', result.completion_text)
                self.assertNotIn('discard-this', result.completion_text)
                self.assert_text_retry(guarded=True)
                with self.assertRaisesRegex(ValueError, 'exhausted'):
                    await self.runner.req._dafeiyu_retry_format()
                self.assertEqual(len(self.packets), 3)

    async def test_bad_text_attempt_never_reopens_tools_or_runs_a_fourth_packet(self):
        backup = self.install_backup()
        for kind in (DRAW, 'mixed', 'other', 'legacy', 'finish', 'alternate', 'empty', 'no_choices'):
            with self.subTest(kind=kind):
                await self.prepare(proposed('mixed'), DRAW if kind == DRAW else proposed(kind),
                                   proposed('other'), guarded=True, backup=backup)
                result = await self.send(True)
                self.assertEqual(result.role, 'err')
                self.assertFalse(result.tools_call_name)
                self.assertNotIn('discard-this', result.completion_text)
                self.assert_text_retry(guarded=True)
                backup.client.chat.completions.create.assert_not_awaited()

    async def test_no_retry_or_alternate_route_for_denied_handoff(self):
        backup = self.install_backup()
        for status, detail in ((401, 'tools unsupported'), (403, 'tool_choice unsupported'),
                               (429, 'tools unsupported'), (400, 'tools permission denied'),
                               (422, 'tools quota exceeded')):
            with self.subTest(status=status):
                await self.prepare(rejection(status, detail), proposed('other'), guarded=True, backup=backup)
                result = await self.send(True)
                self.assertEqual(result.role, 'err')
                self.assertFalse(result.tools_call_name)
                self.assertEqual(self.frames, ['draw_last', 'draw_pending'])
                self.assertEqual(self.packets[1]['tool_choice'], 'auto')
                backup.client.chat.completions.create.assert_not_awaited()

    async def test_format_repair_has_only_one_tool_free_attempt(self):
        for kind in ('text', 'mixed', 'empty'):
            with self.subTest(kind=kind):
                second = 'text' if kind == 'text' else proposed(kind)
                await self.prepare('text', second, proposed('other'), guarded=True)
                self.assertIn('好', (await self.send(True)).completion_text)
                retry = self.runner.req._dafeiyu_retry_format
                if kind == 'text':
                    self.assertIn('好', await retry())
                else:
                    with self.assertRaises(ValueError):
                        await retry()
                with self.assertRaisesRegex(ValueError, 'exhausted'):
                    await retry()
                self.assert_text_retry(guarded=True)

    async def test_pure_tool_in_text_reply_does_not_hit_native_empty_output_log(self):
        await self.prepare(DRAW, DRAW, guarded=True)
        parse = self.p._parse_openai_completion
        with patch.object(self.p, '_parse_openai_completion', wraps=parse) as parser, \
                patch.object(openai_source.logger, 'error') as errors:
            result = await self.send(True)
        self.assertEqual(result.role, 'err')
        self.assertFalse(result.tools_call_name)
        self.assert_text_retry(guarded=True)
        self.assertNotIn('completion has no usable output', str(errors.call_args_list))
        parser_tools = parser.await_args.args[1]
        self.assertIsInstance(parser_tools, ToolSet)
        self.assertTrue(parser_tools.empty())
        self.assertIsNot(parser_tools, self.runner.req.func_tool)

    async def test_empty_raw_proposal_keeps_metering_without_logging_its_body(self):
        for kind in ('legacy', 'finish', 'alternate'):
            for last in (False, True):
                with self.subTest(kind=kind, last=last):
                    raw = proposed(kind)
                    for choice in raw.choices:
                        choice.message.content = None
                    raw.usage = CompletionUsage(prompt_tokens=3210, completion_tokens=25, total_tokens=3235)
                    await self.prepare(*([DRAW, raw] if last else [raw]), guarded=True)
                    with patch.object(openai_source.logger, 'error') as errors, \
                            patch.object(pc, '_log_usage', wraps=pc._log_usage) as usage:
                        result = await self.send(True)
                    self.assertEqual(result.role, 'err' if last else 'assistant')
                    self.assertFalse(result.tools_call_name)
                    self.assertNotIn('completion has no usable output', str(errors.call_args_list))
                    self.assertEqual(usage.call_args_list[int(last)].args[0].usage.input, 3210)
                    self.assert_text_retry(guarded=True)

    async def test_content_filter_and_foreign_parser_calls_preserve_native_behavior(self):
        refused = proposed('legacy')
        refused.choices[0].message.content = None
        refused.choices[0].finish_reason = 'content_filter'
        await self.prepare(refused, guarded=True)

        async def nested(**packet):
            other = proposed('legacy')
            other.choices[0].message.content = None
            with patch.object(openai_source.logger, 'error') as errors:
                with self.assertRaises(openai_source.EmptyModelOutputError):
                    await self.p._parse_openai_completion(other, ToolSet())
                self.assertTrue(errors.called)
            return await self.complete(**packet)

        self.p.client.chat.completions.create.side_effect = nested
        result = await self.send(True)
        self.assertEqual(result.role, 'err')
        self.assertEqual(self.frames, ['draw_last', 'draw_pending'])

    async def test_retired_pending_proposal_cannot_start_an_unprojected_retry(self):
        await self.prepare(proposed('mixed'), guarded=True)

        async def retire(**packet):
            result = await self.complete(**packet)
            self.hooks.close()
            return result

        self.p.client.chat.completions.create.side_effect = retire
        result = await self.send(True)
        self.assertEqual(result.role, 'err')
        self.assertEqual(self.frames, ['draw_last', 'draw_pending'])
        self.assertNotIn('discard-this', result.completion_text)

    async def test_retired_native_error_cannot_pop_history_or_reenter_the_adapter(self):
        for status, message in ((400, 'maximum context length exceeded'), (403, 'tools unsupported'),
                                (429, 'tools unsupported')):
            with self.subTest(status=status):
                if self.hooks.closed:
                    self.hooks = pc.ProviderContracts()
                    self.addCleanup(self.hooks.close)
                    self.assertTrue(self.hooks.install(self.p))
                self.p.client.chat.completions.create.side_effect = self.complete
                error = rejection(status, message)
                await self.prepare(error)

                async def retire(**packet):
                    self.hooks.close()
                    return await self.complete(**packet)

                self.p.client.chat.completions.create.side_effect = retire
                with self.assertRaises(type(error)) as raised:
                    await self.send()
                self.assertIs(raised.exception, error)
                self.assertEqual(self.frames, ['draw_last', 'draw_pending'])
                self.assertEqual(self.runner.run_context.messages, self.original)

    async def test_format_repair_cannot_outlive_the_request_or_provider_binding(self):
        for change in ('binding', 'window', 'owner'):
            with self.subTest(change=change):
                await self.prepare('text', guarded=True)
                self.assertIn('好', (await self.send(True)).completion_text)
                req = self.runner.req
                if change == 'binding':
                    req._dafeiyu_generation_binding = tuple(list(req._dafeiyu_generation_binding))
                elif change == 'window':
                    req._dafeiyu_history_window = None
                else:
                    self.hooks.close()
                with self.assertRaises(ValueError):
                    await req._dafeiyu_retry_format()
                self.assertEqual(self.frames, ['draw_last', 'draw_pending'])

    async def test_native_context_rejection_never_resends_unprojected_messages(self):
        for rounds in (0, 12, 477):
            with self.subTest(rounds=rounds):
                await self.prepare(rejection(400, 'maximum context length exceeded'), rounds=rounds)
                self.assertFalse((await self.send()).tools_call_name)
                self.assert_text_retry()
                self.assertLessEqual(len(self.packets[-1]['messages']), ow.MAX_ITEMS)

    async def test_only_a_clear_rejection_gets_one_clean_text_attempt(self):
        for error in (rejection(400, 'tool_choice unsupported'),
                      rejection(400, 'invalid tool_choice'),
                      rejection(422, 'tools are not supported'),
                      rejection(400, "tool_choice does not support 'none'"),
                      rejection(422, 'Unsupported value for tool_choice'),
                      rejection(400, 'bad input', code='context_length_exceeded')):
            with self.subTest(error=error.message):
                await self.prepare(error)
                self.assertFalse((await self.send()).tools_call_name)
                self.assert_text_retry()

    async def test_permission_rate_limits_and_unrelated_errors_propagate(self):
        for status, message in ((401, 'tools unsupported'), (403, 'tools unsupported'),
                                (429, 'tool_choice unsupported'), (400, 'tools permission denied'),
                                (400, 'invalid tool_choice: access denied'), (422, 'tools quota exceeded'),
                                (400, 'unsupported tools: rate limit'), (422, 'tools error'),
                                (400, 'invalid JSON in tool arguments'), (500, 'context length exceeded')):
            with self.subTest(status=status, message=message):
                error = rejection(status, message)
                await self.prepare(error)
                with self.assertRaises(type(error)) as raised:
                    await self.send()
                self.assertIs(raised.exception, error)
                self.assertEqual(self.frames, ['draw_last', 'draw_pending'])
                self.assertEqual(self.runner.run_context.messages, self.original)

    async def test_structured_rejection_must_name_the_disabled_tool_setting(self):
        for error in (rejection(400, 'unsupported', code='unsupported_value', param='tool_choice'),
                      rejection(422, 'bad parameter', code='unsupported_parameter', param='tools'),
                      rejection(400, 'unsupported value for tool_choice',
                                code='unsupported_value', param='tool_choice')):
            with self.subTest(code=error.code, param=error.param, message=error.message):
                await self.prepare(error)
                self.assertFalse((await self.send()).tools_call_name)
                self.assert_text_retry()

    async def test_nested_arguments_or_permission_errors_are_not_schema_rejections(self):
        for error in (rejection(400, 'bad value', code='unsupported_value', param='tools'),
                      rejection(400, 'tool_choice unsupported', code='unsupported_value', param='temperature'),
                      rejection(422, 'tools not supported', code='unsupported_parameter',
                                param='tools[0].function.parameters'),
                      rejection(400, 'invalid tools arguments', code='invalid_function_arguments'),
                      rejection(400, 'invalid function arguments', code='unsupported_value', param='tool_choice'),
                      rejection(422, 'invalid JSON schema', code='unsupported_parameter', param='tools'),
                      rejection(400, 'tools unsupported', code='unsupported_value', param='tools'),
                      rejection(400, 'invalid tools schema'),
                      rejection(400, 'permission denied', code='unsupported_value', param='tool_choice'),
                      rejection(400, 'not authorized', code='unsupported_parameter', param='tools'),
                      rejection(422, 'unknown argument', code='invalid_parameter', param='tool_choice'),
                      rejection(400, 'unsupported tools', code='rate_limit_exceeded', param='tools')):
            with self.subTest(code=error.code, param=error.param):
                await self.prepare(error)
                with self.assertRaises(type(error)) as raised:
                    await self.send()
                self.assertIs(raised.exception, error)
                self.assertEqual(self.frames, ['draw_last', 'draw_pending'])

    async def test_second_failure_stops_including_after_an_ignored_none(self):
        for initial in (rejection(400, 'maximum context length exceeded'), DRAW):
            with self.subTest(ignored=initial == DRAW):
                final = rejection(400, 'tools unsupported')
                await self.prepare(initial, final)
                with self.assertRaises(type(final)) as raised:
                    await self.send()
                self.assertIs(raised.exception, final)
                self.assert_text_retry()

    async def test_mixed_request_keeps_native_error_handling(self):
        await self.prepare(rejection(400, 'tools not supported'), words='给我一张你的自拍，再查天气')
        self.assertFalse((await self.send()).tools_call_name)
        self.assertEqual(len(self.packets), 3)
        self.assertEqual(self.packets[1]['tool_choice'], 'auto')
        self.assertEqual([t['function']['name'] for t in self.packets[1]['tools']], ['world_now', 'dafeiyu_draw'])
        self.assertNotIn('tools', self.packets[-1])
        self.assertNotIn('draw_pending', self.frames)
        self.assertEqual(self.frames[1], 'draw_receipt')

    async def test_unrelated_packet_and_backup_use_native_handler_inside_pending_call(self):
        await self.prepare()
        other = provider(ow.BACKUP)
        self.addAsyncCleanup(other.terminate)
        self.assertTrue(self.hooks.install(other))
        observed = []
        original = self.p.client.chat.completions.create

        async def nested(**packet):
            self.assertEqual(pc.WIRE_PREFIX.get().mode, 'draw_pending')
            self.assertEqual(packet['tool_choice'], 'none')
            for candidate in (self.p, other):
                # A nested provider call inherits contextvars, but neither the
                # unrelated packet nor the backup belongs to this SDK attempt.
                foreign = dict(tools=[{'type': 'function'}])
                value = await candidate._handle_api_error(
                    rejection(400, 'tools not supported'), foreign, [], object(),
                    'synthetic', [], 0, 1)
                observed.append(('tools' in foreign, value[5]))
            return await self.complete(**packet)

        original.side_effect = nested
        self.assertFalse((await self.send()).tools_call_name)
        self.assertEqual(observed, [(False, None), (False, None)])
        self.assertEqual(len(self.packets), 2)

    async def test_live_replacement_owns_only_its_own_error_wrapper(self):
        other = provider(ow.BACKUP)
        self.addAsyncCleanup(other.terminate)
        original = other._handle_api_error
        self.hooks.is_current = lambda: False
        self.assertTrue(self.hooks.install(other))
        previous = other._handle_api_error
        live = pc.ProviderContracts(is_current=lambda: True)
        self.addCleanup(live.close)
        self.assertTrue(live.install(other))
        self.assertTrue(self.hooks.closed)
        self.assertIs(other._dafeiyu_generation_json_owner, live)
        self.assertIsNot(other._handle_api_error, previous)
        self.assertEqual(other._handle_api_error.__wrapped__, original)
        self.hooks.close()
        self.assertIs(other._dafeiyu_generation_json_owner, live)
        live.close()
        self.assertEqual(other._handle_api_error, original)

    async def test_unbinding_rebinding_and_other_providers(self):
        other = provider(ow.BACKUP)
        self.addAsyncCleanup(other.terminate)
        original = other._handle_api_error
        self.assertTrue(self.hooks.install(other))
        self.assertNotEqual(other._handle_api_error, original)
        self.hooks.close()
        self.assertEqual(other._handle_api_error, original)
        new = pc.ProviderContracts()
        self.addCleanup(new.close)
        self.assertTrue(new.install(other))
        foreign = AsyncMock(return_value='outer hook')
        other._handle_api_error = foreign
        new.close()
        self.assertIs(other._handle_api_error, foreign)


if __name__ == '__main__':
    unittest.main()
