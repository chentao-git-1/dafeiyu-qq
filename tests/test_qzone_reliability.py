"""Qzone background failures, notice cooldowns and bounded transport retries."""
import importlib
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

STAGE = Path(sys.argv.pop(1))
sys.path.insert(0, str(STAGE))
import data.plugins
data.plugins.__path__ = [str(STAGE), *list(data.plugins.__path__)]
operations = importlib.import_module('data.plugins.astrbot_plugin_qzone.core.operations')
replies = importlib.import_module('data.plugins.astrbot_plugin_qzone.core.auto_replies')
transport = importlib.import_module('data.plugins.astrbot_plugin_qzone.core.qzone.client')
from data.plugins.astrbot_plugin_qzone.core.model import Comment, Post
from data.plugins.astrbot_plugin_qzone.core.qzone.model import QzoneContext


class Notices(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'status.json'
        state_path = patch.object(operations._ops, 'state_path', return_value=self.path)
        state_path.start(); self.addCleanup(state_path.stop)
        self.clock = patch.object(operations.time, 'time', return_value=2000000000)
        self.time = self.clock.start(); self.addCleanup(self.clock.stop)
        self.client = NS(send_private_msg=AsyncMock())

    async def read_failures(self, category='qzone_replies'):
        for _ in range(3):
            await operations.problem(self.client, category, 'QZONE_READ')

    async def test_single_read_failure_is_quiet_and_recovers(self):
        await operations.problem(self.client, 'qzone_replies', 'QZONE_READ')
        self.client.send_private_msg.assert_not_awaited()
        self.assertEqual(operations._ops.load_state()['qzone_replies']['status'], 'error')
        operations.result('qzone_replies', 'no_new_comments', error_code=None)
        await operations.problem(self.client, 'qzone_replies', 'QZONE_READ')
        self.assertEqual(operations._ops.load_state()['qzone_replies']['consecutive_failures'], 1)
        self.client.send_private_msg.assert_not_awaited()

    async def test_cooldown_survives_success_and_deduplicates_other_tasks(self):
        await self.read_failures()
        self.assertEqual(self.client.send_private_msg.await_count, 1)
        operations.result('qzone_replies', 'no_new_comments', error_code=None)
        await self.read_failures()
        await self.read_failures('qzone_interactions')
        self.assertEqual(self.client.send_private_msg.await_count, 1)
        self.time.return_value += operations.NOTICE_COOLDOWN + 1
        await operations.problem(self.client, 'qzone_replies', 'QZONE_READ')
        self.assertEqual(self.client.send_private_msg.await_count, 2)

    async def test_existing_notice_is_preserved_after_old_success(self):
        operations._ops.save_state({'qzone_replies': {
            'status': 'no_new_comments', 'error_code': None,
            'last_notice': self.time.return_value - 600}})
        await self.read_failures()
        self.client.send_private_msg.assert_not_awaited()

    async def test_generation_is_quiet_and_write_errors_remain_actionable(self):
        for _ in range(4):
            await operations.problem(self.client, 'qzone_replies', 'QZONE_GENERATION')
        self.client.send_private_msg.assert_not_awaited()
        await operations.problem(self.client, 'qzone_replies', 'QZONE_WRITE')
        operations.result('qzone_replies', 'completed', error_code=None)
        await operations.problem(self.client, 'qzone_publish', 'QZONE_WRITE')
        self.assertEqual(self.client.send_private_msg.await_count, 1)
        await operations.problem(self.client, 'qzone_replies', 'QZONE_LOGIN')
        self.assertEqual(self.client.send_private_msg.await_count, 2)

    async def test_missing_client_does_not_consume_notice_cooldown(self):
        await operations.problem(None, 'qzone_replies', 'QZONE_LOGIN')
        await operations.problem(self.client, 'qzone_replies', 'QZONE_LOGIN')
        self.client.send_private_msg.assert_awaited_once()


class Response:
    def __init__(self, text, status=200):
        self.status = status
        self.text = AsyncMock(return_value=text)

    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass


class Transport(unittest.IsolatedAsyncioTestCase):
    def client(self, responses):
        obj = transport.QzoneHttpClient.__new__(transport.QzoneHttpClient)
        obj.cfg = NS(timeout=20)
        obj.session = NS(get_ctx=AsyncMock(return_value=QzoneContext(7000000002, 'old', 'old-p')))
        obj._session = NS(request=Mock(side_effect=responses))
        return obj

    async def test_empty_reads_retry_once_but_empty_writes_never_repeat(self):
        for method, bodies, count, code in (
                ('GET', ['', '{"code":0}'], 2, 0),
                ('GET', ['', ''], 2, -1),
                ('POST', [''], 1, -1)):
            with self.subTest(method=method, bodies=bodies):
                obj = self.client([Response(body) for body in bodies])
                result = await obj.request(method, 'https://example.invalid/qzone', timeout=31)
                self.assertEqual(obj._session.request.call_count, count)
                self.assertEqual(result['code'], code)
                self.assertEqual(obj._session.request.call_args.kwargs['timeout'].total, 31)

    async def test_login_refresh_updates_tokens_and_keeps_timeout(self):
        obj = self.client([Response('{"code":-3000}', 401), Response('{"code":0}')])
        new = QzoneContext(7000000002, 'new', 'new-p')
        async def login(): obj.session.get_ctx.return_value = new
        obj.session.login = AsyncMock(side_effect=login)
        params = {'g_tk': 'stale'}
        data = {'skey': 'stale', 'p_skey': 'stale', 'content': 'one comment'}
        await obj.request('POST', 'https://example.invalid/qzone', params=params, data=data, timeout=33)
        request = obj._session.request.call_args.kwargs
        self.assertEqual(request['params']['g_tk'], new.gtk2)
        self.assertEqual(request['data']['skey'], 'new')
        self.assertEqual(request['data']['p_skey'], 'new-p')
        self.assertEqual(request['cookies'], new.cookies())
        self.assertEqual(request['timeout'].total, 33)
        self.assertEqual(params['g_tk'], 'stale')
        self.assertEqual(data['skey'], 'stale')


class AutoReplies(unittest.IsolatedAsyncioTestCase):
    async def test_generation_timeout_is_not_an_uncertain_write_or_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'posts.db'
            comment = Comment(uin=7000000011, nickname='friend', content='hello',
                              create_time=2000000100, tid=8)
            post = Post(uin=7000000002, tid='post-1', comments=[comment])
            service = NS(session=NS(get_uin=AsyncMock(return_value=7000000002)),
                         query_feeds=AsyncMock(return_value=[post]),
                         qzone=NS(get_detail=AsyncMock(return_value=NS(ok=True, data={})), reply=AsyncMock()),
                         llm=NS(generate_reply=AsyncMock(side_effect=TimeoutError())))
            obj = replies.AutoReplies(NS(db_path=path, client=NS()), service)
            await obj.start(); await obj.terminate()
            obj.enabled_at = 2000000000
            with patch.object(replies.QzoneParser, 'parse_feeds', return_value=[post]), \
                    patch.object(replies, 'problem', new=AsyncMock()) as problem:
                result = await obj.run_once()
                self.assertEqual(problem.await_args.args[2], 'QZONE_GENERATION')
                self.assertEqual(result['generation_failures'], 1)
                self.assertEqual(result['reply_failures'], 0)
                self.assertEqual(result['status'], 'partial_failure')
                await obj.run_once()
            service.qzone.reply.assert_not_awaited()
            service.llm.generate_reply.assert_awaited_once()
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT status FROM qzone_auto_reply_comments').fetchone()[0], 'generation_failed')

    async def test_uncertain_reply_is_still_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'posts.db'
            comment = Comment(uin=7000000011, nickname='friend', content='hello',
                              create_time=2000000100, tid=8)
            post = Post(uin=7000000002, tid='post-1', comments=[comment])
            service = NS(session=NS(get_uin=AsyncMock(return_value=7000000002)),
                         query_feeds=AsyncMock(return_value=[post]),
                         qzone=NS(get_detail=AsyncMock(return_value=NS(ok=True, data={})),
                                  reply=AsyncMock(side_effect=TimeoutError())),
                         llm=NS(generate_reply=AsyncMock(return_value='hello back')))
            obj = replies.AutoReplies(NS(db_path=path, client=NS()), service)
            await obj.start(); await obj.terminate()
            obj.enabled_at = 2000000000
            with patch.object(replies.QzoneParser, 'parse_feeds', return_value=[post]), \
                    patch.object(replies, 'problem', new=AsyncMock()) as problem:
                result = await obj.run_once()
                self.assertEqual(problem.await_args.args[2], 'QZONE_WRITE')
                self.assertEqual(result['reply_failures'], 1)
                self.assertEqual(result['generation_failures'], 0)
                await obj.run_once()
            service.qzone.reply.assert_awaited_once()
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT status FROM qzone_auto_reply_comments').fetchone()[0], 'unknown')


if __name__ == '__main__': unittest.main()
