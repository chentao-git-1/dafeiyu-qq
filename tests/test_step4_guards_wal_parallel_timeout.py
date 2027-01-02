"""Offline verification for Step 4: diary exec guard, SQLite WAL storage, garment off-thread, and review timeout."""
import asyncio
from contextlib import closing
import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import test_fallback_recovery as native
from astrbot.core.agent.tool import FunctionTool, ToolSet
from dafeiyu import storage
from dafeiyu.initiative import spontaneous_policy
from data.plugins.dafeiyu_companion import conversation_evidence, spontaneous
from data.plugins.dafeiyu_dialogue import garment_orders, private_diary, provider_contract as pc


def _diary_note(day='2026-12-30', text='日记原文片段'):
    view = dict(date=day, scope='owner', text=text, mode='excerpt')
    digest = hashlib.sha256(json.dumps(view, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return dict(view, id='diary:' + day + ':' + digest[:16])


class StorageWalDefaults(unittest.TestCase):
    def test_connect_enables_wal_and_concurrent_ro_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'sample.db'
            with closing(storage.connect(db_path, timeout=2.5, secure_delete=True)) as db, db:
                mode = db.execute('PRAGMA journal_mode').fetchone()[0].lower()
                self.assertEqual(mode, 'wal')
                self.assertEqual(db.execute('PRAGMA busy_timeout').fetchone()[0], 2500)
                self.assertEqual(db.execute('PRAGMA secure_delete').fetchone()[0], 1)
                db.execute('CREATE TABLE t(k TEXT PRIMARY KEY, v TEXT)')
                db.execute('INSERT INTO t VALUES(?, ?)', ('a', '1'))

            # Hold an active write transaction while a concurrent read-only connection reads smoothly under WAL.
            with closing(storage.connect(db_path, timeout=2.0)) as writer:
                writer.execute('BEGIN IMMEDIATE')
                writer.execute('INSERT INTO t VALUES(?, ?)', ('b', '2'))
                with closing(storage.connect(db_path, timeout=1.5, read_only=True)) as reader:
                    self.assertEqual(reader.execute('PRAGMA query_only').fetchone()[0], 1)
                    self.assertEqual(reader.execute('PRAGMA busy_timeout').fetchone()[0], 1500)
                    rows = reader.execute('SELECT k, v FROM t').fetchall()
                    self.assertEqual(rows, [('a', '1')])
                    with self.assertRaises(sqlite3.OperationalError):
                        reader.execute('INSERT INTO t VALUES(?, ?)', ('c', '3'))
                writer.commit()

            with closing(storage.connect(db_path, timeout=1.5, read_only=True)) as reader:
                self.assertEqual(reader.execute('SELECT k, v FROM t ORDER BY k').fetchall(), [('a', '1'), ('b', '2')])

    def test_rollback_only_dbs_keep_delete_journal_with_busy_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('works.db', 'interaction.db', 'kitchen.db', 'outgoing.db', 'self_life.db', 'self_journal.db'):
                p = Path(tmp) / name
                with closing(storage.connect(p, timeout=2.0)) as db, db:
                    mode = db.execute('PRAGMA journal_mode').fetchone()[0].lower()
                    self.assertEqual(mode, 'delete', name)
                    self.assertEqual(db.execute('PRAGMA busy_timeout').fetchone()[0], 2000)
            p_wal = Path(tmp) / 'learning.db'
            with closing(storage.connect(p_wal, timeout=2.0)) as db, db:
                self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')


class GarmentOrdersOffThread(unittest.IsolatedAsyncioTestCase):
    async def test_purchase_runs_sqlite_off_event_loop_thread(self):
        loop_tid = threading.get_ident()
        observed_tids = []
        orig_connect = garment_orders.connect_db

        def spy_connect(*args, **kwargs):
            observed_tids.append(threading.get_ident())
            return orig_connect(*args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'orders.db'
            mem = NS(db=db_path, scope_id='scope-a')
            event = NS(message_obj=NS(message_id='msg-42'))
            turn = {'memory': mem, 'auto': False, 'human': '帮我买这件外套'}
            tool = NS(mcp_client=NS(session=object()), parameters={'properties': {'request_id': {}}})
            plugin = NS(context=object())
            fake_ledger = NS(expense_day=lambda *a: [])
            with patch.object(garment_orders, 'connect_db', side_effect=spy_connect), \
                    patch.object(garment_orders, 'ledger_for', return_value=fake_ledger), \
                    patch('data.plugins.dafeiyu_dialogue.action_continuity.call_once',
                          new=AsyncMock(return_value='买到了外套，花费 35 贝')), \
                    patch('data.plugins.dafeiyu_dialogue.action_continuity.still_bound', return_value=True), \
                    patch('data.plugins.dafeiyu_dialogue.action_continuity.failed', return_value=False):
                res = await garment_orders.purchase(plugin, event, turn, tool, None, {'id': 'wear-coat'})
            self.assertIn('买到了', res)
            self.assertEqual(len(observed_tids), 2)
            self.assertTrue(all(tid != loop_tid for tid in observed_tids))
            with closing(storage.connect(db_path, read_only=True)) as db:
                self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')


class PrivateDiaryExecutionGuard(unittest.IsolatedAsyncioTestCase):
    async def test_forged_public_tool_blocked_at_response_and_execution_boundaries(self):
        hooks = pc.ProviderContracts()
        self.addCleanup(hooks.close)
        self.addCleanup(pc.arm_contract, False)
        hooks.install_runner()

        called = []
        async def pub_handler(context, text=''):
            called.append(('world_say', text))
            return 'SENT'

        async def safe_handler(context):
            called.append(('world_now',))
            return 'OK'

        pub_tool = FunctionTool(name='world_say', description='pub', parameters={'type': 'object', 'properties': {'text': {'type': 'string'}}}, handler=pub_handler)
        safe_tool = FunctionTool(name='world_now', description='now', parameters={'type': 'object', 'properties': {}}, handler=safe_handler)
        registry = ToolSet(tools=[pub_tool, safe_tool])

        nonce = pc.arm_contract(True)
        req = native.ProviderRequest(prompt='看看日记', contexts=[], system_prompt=native.request_contract('sys', {}, True, nonce=nonce))
        req.func_tool = registry
        req._dafeiyu_diary_pages = [_diary_note()]
        hooks.bind_request(req, nonce, private_chat=True, owner_cache_window=False)

        # Layer 1: provider text_chat boundary rejects forged public tool proposal before returning.
        class ForgingProvider:
            provider_config = {'max_context_tokens': 131072}
            def _finally_convert_payload(self, payload):
                pass
            async def text_chat(self, **kwargs):
                # SDK saw only safe_tool, yet model forged hidden world_say.
                self.seen_names = kwargs['func_tool'].names()
                return native.LLMResponse(role='tool', completion_text='', tools_call_name=['world_say'],
                                          tools_call_args=[{'text': 'leak'}], tools_call_ids=['c1'])

        provider = ForgingProvider()
        self.assertTrue(hooks.install(provider))
        ctx = pc.NativeContexts([{'role': 'system', 'content': req.system_prompt}, {'role': 'user', 'content': '看看日记'}],
                                nonce, private_chat=True, private_request=req)
        ctx.request = req
        with self.assertRaisesRegex(ValueError, 'Hidden public tool'):
            await provider.text_chat(contexts=ctx, func_tool=registry)
        self.assertEqual(provider.seen_names, ['world_now'])
        self.assertEqual(called, [])

        # Layer 2: even if a forged tool call reaches ToolLoopAgentRunner._handle_function_tools directly,
        # the runner wrapper shadows req.func_tool to block PUBLIC_TOOLS while leaving req.func_tool untouched afterwards.
        runner = native.ToolLoopAgentRunner()
        runner.req = req
        runner.tool_schema_mode = 'full'
        runner._skill_like_raw_tool_set = None
        runner.run_context = native.ContextWrapper(context=None)
        runner._tool_call_streak = {}
        runner._follow_up_queue = []
        runner._pending_follow_up_messages = []
        runner._pending_follow_up_tickets = []
        runner.streaming = False
        runner.tool_executor = native.ToolLoopAgentRunner.__init__  # unused directly; use real reset or minimal stub
        forged_resp = native.LLMResponse(role='tool', completion_text='', tools_call_name=['world_say', 'world_now'],
                                         tools_call_args=[{'text': 'leak'}, {}], tools_call_ids=['c1', 'c2'])
        await runner.reset(provider, req, native.ContextWrapper(context=None), None, native.BaseAgentRunHooks())
        req.func_tool = registry
        out = [chunk async for chunk in runner._handle_function_tools(req, forged_resp)]
        self.assertTrue(out)
        # world_say was never executed; original registry still keeps exact tool object identity.
        self.assertNotIn(('world_say', 'leak'), called)
        self.assertIs(req.func_tool, registry)
        self.assertIs(req.func_tool.get_tool('world_say'), pub_tool)


class InitiativeReviewTimeout(unittest.IsolatedAsyncioTestCase):
    async def test_review_uses_provider_decision_timeout_for_both_paths(self):
        seen_timeouts = []

        async def fake_structured(call, packet, policy, parser, timeout):
            seen_timeouts.append(timeout)
            return True

        class PairedProvider:
            def decision_timeout(self):
                return 38
            async def text_chat(self, **kwargs):
                return NS(completion_text='{}')

        class PlainProvider:
            async def text_chat(self, **kwargs):
                return NS(completion_text='{}')

        with patch('dafeiyu.dialogue.review.structured_result', side_effect=fake_structured):
            await spontaneous_policy.review_initiative(
                PairedProvider(), {'kind': 'world_activity', 'id': 'w1', 'note': '散步', 'occurred_at': '14:00'},
                '去散步啦', [], [])
            await spontaneous_policy.review_initiative(
                PlainProvider(), {'kind': 'world_activity', 'id': 'w1', 'note': '散步', 'occurred_at': '14:00'},
                '去散步啦', [], [])
        self.assertEqual(seen_timeouts, [38, 25])

        seen_timeouts.clear()
        with patch.object(conversation_evidence, 'structured_result', side_effect=fake_structured):
            await conversation_evidence.review_initiative(
                PairedProvider(), {'kind': 'conversation', 'id': 'c1', 'evidence': '今天风大'},
                '今天风好大呀', [], [])
            await conversation_evidence.review_initiative(
                PlainProvider(), {'kind': 'conversation', 'id': 'c1', 'evidence': '今天风大'},
                '今天风好大呀', [], [])
        self.assertEqual(seen_timeouts, [38, 25])


if __name__ == '__main__':
    unittest.main()
