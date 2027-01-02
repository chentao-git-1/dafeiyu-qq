"""Offline admission counters and private tool projections on a native photo handoff."""
import copy
import hashlib
import json
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import test_private_draw_cache_contract as native
from astrbot.api import logger
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.message import Message
from data.plugins.dafeiyu_dialogue import private_diary, provider_contract as pc
from mcp.types import Tool


def note(day='2026-12-30', *, text='合成页甲', mode='excerpt'):
    view = dict(date=day, scope='owner', text=text, mode=mode)
    digest = hashlib.sha256(json.dumps(view, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return dict(view, id='diary:' + day + ':' + digest[:16])


def hidden_tool():
    target = Tool(name='world.say', description='fixture', inputSchema={'type':'object', 'properties':{}})
    return MCPTool(target, NS(call_tool_with_reconnect=AsyncMock(side_effect=AssertionError)), 'fish-world')


class DiaryScope(unittest.TestCase):
    def setUp(self):
        self.hidden = hidden_tool()
        self.other = native.FunctionTool(name='world_now', description='fixture', parameters={})
        self.registry = native.ToolSet(tools=[self.hidden, self.other])
        self.req = NS(func_tool=self.registry, _dafeiyu_diary_pages=[note()])

    def stamp(self):
        shown = private_diary.private_tools({'func_tool':self.registry}, self.req)['func_tool']
        return pc._WirePrefix._diary_stamp(self.req, self.registry, shown)

    def test_only_the_draw_description_can_disappear_from_native_tools(self):
        self.registry.add_tool(native.FunctionTool(name=native.DRAW, description='fixture', parameters={}))
        first = self.stamp()
        self.assertIs(type(first), bytes)
        self.assertEqual(len(first), 32)
        self.registry.remove_tool(native.DRAW)
        self.assertEqual(self.stamp(), first)
        self.assertIs(self.registry.get_tool('world_say'), self.hidden)
        self.hidden.mcp_client.call_tool_with_reconnect.assert_not_awaited()

    def test_arbitrary_subset_same_name_replacement_and_unfiltered_copy_fail(self):
        test = pc._WirePrefix._diary_stamp
        shown = native.ToolSet(tools=[self.other])
        self.assertIs(test(self.req, shown, shown), False)
        self.assertIs(test(self.req, self.registry, self.registry), False)
        for tools in ([], [self.hidden], [copy.copy(self.other)], [self.other, self.other]):
            self.assertIs(test(self.req, self.registry, native.ToolSet(tools=tools)), False)
        self.registry.tools.append(copy.copy(self.hidden))
        self.assertIs(self.stamp(), False)

    def test_incomplete_unsigned_or_foreign_pages_cannot_authorize_a_subset(self):
        page = note()
        for notes in ([], [dict(page, scope='world')], [dict(page, text='另一个值')],
                      [dict(page, source='other')], [dict(page, id='diary:invalid')],
                      [dict(page, mode='entry')], [note(mode='missing')], [note('2026-02-31')],
                      [note(text=' ')], [note(text='x' * 24001)], [page, note()],
                      [page, note('2026-12-29'), note('2026-12-28')],
                      *[[{k:v for k,v in page.items() if k != missing}] for missing in page]):
            self.req._dafeiyu_diary_pages = notes
            self.assertIs(self.stamp(), False)

    def test_page_identity_mode_order_and_contents_are_bound_even_without_public_tools(self):
        self.registry.remove_tool(self.hidden.name)
        pages = self.req._dafeiyu_diary_pages
        pages.append(note('2026-12-29', mode='entry'))
        first = self.stamp()
        self.assertIs(type(first), bytes)
        pages.reverse()
        self.assertNotEqual(first, self.stamp())
        pages.reverse()
        self.assertEqual(first, self.stamp())
        for page in (note(), note(mode='entry'), note(text='合成页乙')):
            pages[0] = page
            self.assertNotEqual(first, self.stamp())

    def test_hidden_executable_target_must_match_even_if_the_sdk_name_is_unchanged(self):
        first = self.stamp()
        tool = self.hidden
        for obj, attr, changed in ((tool, 'active', False), (tool, 'handler', AsyncMock()),
                                   (tool, 'mcp_server_name', 'changed'), (tool, 'mcp_client', object()),
                                   (tool, 'mcp_tool', copy.copy(tool.mcp_tool)),
                                   (tool.mcp_tool, 'name', 'world:say'),
                                   (tool.mcp_tool, 'inputSchema', {'type':'integer'})):
            with self.subTest(attr=attr), patch.object(obj, attr, changed):
                self.assertEqual(tool.name, 'world_say')
                self.assertNotEqual(self.stamp(), first)
        self.assertEqual(self.stamp(), first)
        tool.parameters['properties']['new'] = {'type':'string'}
        self.assertNotEqual(self.stamp(), first)


class DiaryFinalCheck(native.DrawHandoff):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        prepare = self.drawer.prepare_drawing
        self.hidden = hidden_tool()

        async def with_page(event, req):
            req.func_tool.add_tool(self.hidden)
            req._dafeiyu_diary_pages = [note()]
            await prepare(event, req)

        self.enterContext(patch.object(self.drawer, 'prepare_drawing', with_page))
        self.fallback_providers = [self.providers[native.ow.BACKUP]]

    async def test_hidden_target_changed_during_native_rejection_retry_stops_before_sdk(self):
        await self.start()
        observe = self.hooks.observe_prefix
        attempted = []

        def change_after_conversion(frame, provider, packet, private):
            observe(frame, provider, packet, private)
            if frame.mode == 'draw_text':
                attempted.append(True)
                self.hidden.mcp_tool.name = 'world:say'

        self.reply = 400
        with patch.object(self.hooks, 'observe_prefix', change_after_conversion):
            second = await self.continue_turn()
        self.assert_aligned(second)
        self.assertEqual(attempted, [True])
        self.assertEqual(self.runner.get_final_llm_resp().role, 'err')
        self.assertEqual(self.executions, [native.DRAW])
        self.assertTrue(all('world_say' not in native.names(p) for p in self.packets))
        self.hidden.mcp_client.call_tool_with_reconnect.assert_not_awaited()
        await self.delivered_once()

    async def check_notice(self, replaced):
        from data.plugins.dafeiyu_dialogue.world_format import RETRY_NOTE
        await self.start()
        await self.continue_turn()
        retry = self.runner.req._dafeiyu_retry_format
        observe = self.hooks.observe_prefix
        notices = []

        def on_packet(frame, provider, packet, private):
            observe(frame, provider, packet, private)
            last = packet['messages'][-1]
            notices.append(last['role'])
            if replaced:
                last['content'] = native.FOLLOWUP

        token = RETRY_NOTE.set('仅修复合成输出')
        try:
            with patch.object(self.hooks, 'observe_prefix', on_packet):
                if replaced:
                    with self.assertRaisesRegex(ValueError, 'binding expired'):
                        await retry()
                else:
                    await retry()
                    self.assertNotIn('tools', self.packets[-1])
                    self.assertNotIn('tool_choice', self.packets[-1])
        finally:
            RETRY_NOTE.reset(token)
        self.assertEqual(notices, ['user'])
        with self.assertRaisesRegex(ValueError, 'fallback exhausted'):
            await retry()
        self.assertEqual(len(self.packets), 2 if replaced else 3)
        self.assertEqual(self.executions, [native.DRAW])
        await self.delivered_once()

    async def test_native_format_notice_is_allowed_once(self):
        await self.check_notice(False)

    async def test_another_question_cannot_replace_the_format_notice(self):
        await self.check_notice(True)


class AdmissionStats(native.DrawHandoff):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.rows = []
        self.enterContext(patch.object(logger, 'info', self.record))

    def record(self, template, *args, **kwargs):
        if not isinstance(template, str) or not template.startswith('[cache-round]'):
            return
        line = template % args
        self.assertNotRegex(line, 'fixture|call_1|dafeiyu_draw|world_now|tool_call_id|自拍|天气|后台生成中')
        row = dict(item.split('=', 1) for item in line.split() if '=' in item)
        self.assertLessEqual({k for k in row if k.startswith('draw_')},
                             {'draw_schema', 'draw_choice', 'draw_skip'})
        self.rows.append(row)

    def skips(self):
        return [row.get('draw_skip') for row in self.rows]

    async def test_wording_only_on_first_step_after_draw_and_other_actions_still_run(self):
        await self.start(words=native.REQUEST + '，' + native.FOLLOWUP)
        self.reply = 'world_now'
        with patch.object(self.job, 'live', wraps=self.job.live) as live, \
                patch.object(self.job, 'current_epoch', side_effect=AssertionError('storage')) as storage:
            second = await self.continue_turn(allow_tool=True)
            live.assert_called()
            storage.assert_not_called()
        self.assertEqual(second['tool_choice'], 'auto')
        self.assertIn(native.DRAW, native.names(second))
        self.reply = 'text'
        await self.continue_turn(calls=3, allow_tool=True)
        self.assertEqual(self.executions, [native.DRAW, 'world_now'])
        self.assertEqual(self.skips(), [None, None, None])
        self.assertEqual(self.rows[1]['prefix'], 'draw_receipt')
        self.assertEqual(self.rows[2]['prefix'], 'draw_receipt')
        await self.delivered_once()

    async def test_matching_request_with_disputed_receipt_is_not_a_wording_miss(self):
        await self.start(words=native.DIRECT)
        self.event.set_extra('dafeiyu_draw_outcome', 'unrelated')
        second = await self.continue_turn()
        self.assertEqual(self.skips(), [None, 'handoff'])
        self.assertEqual(second['tool_choice'], 'auto')
        self.assertNotIn(native.DRAW, native.names(second))
        self.event.set_extra('dafeiyu_draw_outcome', self.raw_draw)
        await self.delivered_once()

    async def test_changed_input_preserves_the_new_question(self):
        await self.start()
        self.runner.run_context.messages.insert(-2, Message(role='user', content=native.FOLLOWUP))
        second = await self.continue_turn()
        self.assertEqual(self.skips(), [None, 'input'])
        self.assertEqual(second['tool_choice'], 'auto')
        self.assertIn(native.FOLLOWUP, str(second['messages']))
        await self.delivered_once()

    async def test_changed_schema_counts_once_even_if_a_proposal_needs_text_recovery(self):
        await self.start()
        self.runner.req.func_tool.get_tool('world_now').description = 'changed'
        self.reply = native.DRAW
        second = await self.continue_turn(calls=3)
        self.assertEqual(self.skips(), [None, 'candidate', None])
        self.assertEqual(self.rows[1]['draw_schema'], 'live')
        self.assertEqual(second['tool_choice'], 'none')
        self.assertNotIn('tools', self.packets[-1])
        self.assertNotIn('tool_choice', self.packets[-1])
        await self.delivered_once()

    async def test_missing_offer_does_not_invent_an_extra_usage_row(self):
        self.input_tokens = None
        await self.start()
        self.input_tokens = 125333
        second = await self.continue_turn()
        self.assertEqual(self.skips(), ['no_offer'])
        self.assertEqual(second['tool_choice'], 'none')
        await self.delivered_once()

    async def test_retained_offer_records_no_skip(self):
        await self.start(route=native.ow.BACKUP)
        second = await self.continue_turn()
        self.assert_aligned(second)
        self.assertEqual(self.skips(), [None, None])
        self.assertEqual(self.rows[1]['draw_schema'], 'retained')
        await self.delivered_once()

    async def test_call_without_the_live_reservation_is_not_counted(self):
        await self.start()
        self.event.set_extra(native.photos.background.KEY, None)
        await self.continue_turn()
        self.assertEqual(self.skips(), [None, None])
        self.event.set_extra(native.photos.background.KEY, self.job)
        await self.delivered_once()

    async def test_wrong_call_id_is_not_evidence(self):
        await self.start()
        window = self.runner.request_context_manager
        window._draw_call_id = (window._draw_call_id[0], 'other')
        await self.continue_turn()
        self.assertEqual(self.skips(), [None, None])
        await self.delivered_once()

    async def test_missing_bound_words_are_not_a_wording_miss(self):
        await self.start()
        req = self.runner.req
        binding = req._dafeiyu_generation_binding
        req._dafeiyu_generation_binding = (*binding[:5], None)
        second = await self.continue_turn()
        self.assertEqual(self.skips(), [None, None])
        self.assertEqual(second['tool_choice'], 'auto')
        await self.delivered_once()

    async def test_native_followup_is_not_a_single_photo_receipt(self):
        self.follow = True
        await self.start()
        second = await self.continue_turn()
        self.assertEqual(self.skips(), [None, None])
        self.assertEqual(second['tool_choice'], 'auto')
        await self.delivered_once()

    async def test_diagnostic_failure_never_changes_a_rejection(self):
        await self.start()
        with patch.object(native.photo_reply, 'pending_photo_reply', return_value=False), \
                patch.object(native.photo_reply, 'standalone_photo_request',
                             side_effect=RuntimeError('fixture')) as diagnostic:
            second = await self.continue_turn()
            diagnostic.assert_called_once()
        self.assertEqual(self.skips(), [None, None])
        self.assertEqual(second['tool_choice'], 'auto')
        self.assertNotIn(native.DRAW, native.names(second))
        await self.delivered_once()

    def test_only_fixed_codes_on_private_nonrepair_steps(self):
        result = NS(usage=NS(input=14, input_cached=9, input_other=5))
        for scope, repair, reason in (('private', False, 'fixture'), ('private', True, 'wording'),
                                      ('world', False, 'wording')):
            pc._log_usage(result, 'fixture', time.perf_counter(), scope, repair=repair,
                          prefix=NS(mode='private', draw_skip=reason))
        self.assertEqual(self.skips(), [None, None, None])
        self.assertTrue(all(row['input'] == '14' and row['hit'] == '9' for row in self.rows))


if __name__ == '__main__':
    unittest.main(argv=[__file__])
