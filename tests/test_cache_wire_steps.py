"""Synthetic SDK packets. No real provider, persisted conversation or live tools."""
import copy
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from test_world_window import ow, pc


def schema(name, text='local fixture'):
    return dict(type='function', function=dict(
        name=name, description=text, parameters={'type':'object', 'properties':{}}))


def response(size, names=()):
    return NS(role='assistant', tools_call_name=list(names),
              usage=NS(input=size, input_cached=size-1024, input_other=1024, total=size+10))


class TextPrefix(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(pc.turn_audit, 'is_world_attempt', return_value=True))
        self.route = ow.ROUTES[ow.PRIMARY]
        self.provider = NS(provider_config=dict(provider_source_id=self.route[0], model=self.route[1]))
        self.nonce = 'b'*32
        self.tools = [schema('world_now'), schema('world_do')]
        self.messages = [dict(role='system', content='稳定系统规则'),
                         dict(role='user', content='回放中的本轮输入')]

    def offered(self, private, size, tools=None):
        window = (ow.OwnerWindow if private else ow.WorldWindow)(NS())
        body = dict(model=self.route[1], messages=list(self.messages),
                    tools=self.tools if tools is None else tools, tool_choice='auto')
        step = pc._WirePrefix(window, self.nonce)
        step.prepare(self.provider, body, {}, private)
        step.observe(response(size))
        return window, body

    def finish(self, window, *, repair=True, nonce=None, provider=None, extra=None, **fields):
        step = pc._WirePrefix(window, nonce or self.nonce, closing=not repair, repair=repair)
        body = dict(model=self.route[1], messages=list(self.messages))
        body.update(fields)
        step.prepare(provider or self.provider, body, extra or {}, window.lane=='owner')
        return step, body

    def test_realistic_sizes_restore_only_a_text_schema_in_the_same_call(self):
        for private, size in ((True, 125340), (False, 68720)):
            with self.subTest(lane=private):
                w, source = self.offered(private, size)
                step, body = self.finish(w, repair=private)
                self.assertEqual(body.get('tool_choice'), 'none')
                self.assertEqual(body.get('tools'), source['tools'])
                self.assertIsNot(body['tools'], source['tools'])
                self.assertEqual(body['messages'], self.messages)
                w.verify(body, {})
                with self.assertRaisesRegex(ValueError, 'Unexpected tool'):
                    step.observe(response(size, ['world_do']))
                self.assertEqual(source['tool_choice'], 'auto')
                self.assertNotIn('tools', self.finish(w, nonce='x')[1])
                self.assertNotIn('tools', self.finish(w, provider=copy.copy(self.provider))[1])
                self.assertNotIn('tools', self.finish(w, model=ow.ROUTES[ow.BACKUP][1])[1])
                self.assertNotIn('tools', self.finish(w, extra={'tool_choice':'auto'})[1])
                self.assertNotIn('tools', self.finish(w, tool_choice='required')[1])
                self.assertEqual(self.finish(w, tools=[])[1]['tools'], [])
                if private:
                    self.assertNotIn('tools', self.finish(w, repair=False)[1])
                else:
                    self.assertEqual(self.finish(w)[1].get('tool_choice'), 'none')

    def test_oversized_or_unconfirmed_reuse_leaves_the_required_answer_intact(self):
        for private, size in ((True, 126000), (False, 70400)):
            w, _ = self.offered(private, size)
            for meta in ('max_tokens', 'max_completion_tokens'):
                step, body = self.finish(w, extra={meta:w.context_tokens-1})
                self.assertNotIn('tools', body)
                self.assertNotIn('tool_choice', body)
                with patch('astrbot.api.logger.info') as log:
                    pc._log_usage(response(size), self.nonce, time.perf_counter(), w.lane,
                                  window=w, prefix=step, repair=True)
                self.assertIn(' close_skipped=1', log.call_args.args[-1])
            full = [dict(role='user', content='a') for _ in range(ow.MAX_ITEMS)]
            full[-1] = dict(role='assistant', content='a', reasoning_content='one more')
            self.assertNotIn('tools', self.finish(w, messages=full)[1])
            w, _ = self.offered(private, size, [schema('world_now', '字'*w.context_tokens)])
            _, body = self.finish(w)
            self.assertNotIn('tools', body)
            w.verify(body, {})
            for bad in (0, -1, w.context_tokens):
                w, _ = self.offered(private, bad)
                self.assertNotIn('tools', self.finish(w)[1])

    def test_unmeasured_legacy_window_keeps_legacy_limits(self):
        for private, size in ((True, 98305), (False, 65537)):
            w = NS(extended=True)
            initial = pc._WirePrefix(w, self.nonce)
            initial.prepare(self.provider, dict(tools=self.tools), {}, private)
            initial.observe(response(size))
            step = pc._WirePrefix(w, self.nonce, repair=True)
            body = {}
            step.prepare(self.provider, body, {}, private)
            self.assertNotIn('tools', body)

    def test_disabled_drawing_does_not_return_after_an_unconfirmed_handoff(self):
        w = ow.OwnerWindow(NS())
        first = pc._WirePrefix(w, self.nonce)
        first.prepare(self.provider, dict(tools=self.tools+[schema('dafeiyu_draw')]), {}, True)
        reply = response(125340, ['dafeiyu_draw'])
        reply.tools_call_ids = ['call']
        first.observe(reply)
        follow = pc._WirePrefix(w, self.nonce)
        body = dict(tools=list(self.tools), messages=list(self.messages))
        follow.prepare(self.provider, body, {}, True)
        self.assertNotIn('dafeiyu_draw', [t['function']['name'] for t in body['tools']])
        self.assertIsNone(w._draw_wire)

    def test_stats_use_the_first_reported_call_and_distinguish_followup_changes(self):
        hooks = pc.ProviderContracts()
        self.addCleanup(hooks.close)
        w = ow.WorldWindow(NS())
        w._route = self.route[1]
        w.wire_kept, w.wire_tokens, w.wire_items = 49, 86000, 276
        w.deferred_turns = 2
        def record(provider, *, tools=None, system='synthetic-private', size=68720):
            frame = pc._WirePrefix(w, self.nonce)
            packet = dict(tools=tools or self.tools, messages=[dict(role='system', content=system)])
            hooks.observe_prefix(frame, provider, packet, False)
            with patch('astrbot.api.logger.info') as log:
                pc._log_usage(response(size), self.nonce, time.perf_counter(), 'world', window=w, prefix=frame)
            if size == 0:
                log.assert_not_called()
                return
            fmt, *fields = log.call_args.args
            text = fmt % tuple(fields)
            self.assertNotIn('synthetic-private', text)
            self.assertNotIn('local fixture', text)
            self.assertNotIn(self.nonce, text)
            return text
        record(self.provider, size=0)
        self.assertFalse(hooks.wire_signatures)
        first = record(self.provider)
        self.assertIn(' prefix_change=initial', first)
        self.assertIn(' deferred_turns=2', first)
        self.assertNotIn('step_change=', first)
        self.assertIn(' step_change=stable', record(self.provider))
        self.assertIn(' step_change=tools', record(self.provider, tools=[schema('world_do')]))
        self.assertIn(' step_change=both', record(self.provider, system='different'))
        self.assertIn(' step_change=system', record(self.provider))
        self.assertIn(' step_change=route', record(copy.copy(self.provider)))
        self.assertEqual(len(hooks.wire_signatures), 1)


if __name__ == '__main__':
    unittest.main(argv=[__file__])
