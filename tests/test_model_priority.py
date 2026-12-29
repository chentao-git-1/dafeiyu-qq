"""No live transports, accounts or delivery."""
import asyncio
import io
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
import urllib.error
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from test_provider_rebind import Adapter, contract
from data.plugins.dafeiyu_companion.spontaneous import InitiativeEngine, _InitiativeText
from dafeiyu.runtime import model_routes as routes
from dafeiyu.runtime.provider_health import Routes

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/diary'))
import tinglan_scheduled as timer


def settings():
    return dict(agent_runner=dict(config=dict(model=dict(
        provider_id=routes.PRIMARY, fallback_provider_ids=[routes.BACKUP]))),
        provider=[dict(id=name, model=source + '-model', provider_source_id=source, enable=True)
                  for name, (source, _) in timer.SOURCES.items()],
        provider_sources=[dict(id=source, api_base=url, key=['fixture-' + source])
                          for source, url in timer.SOURCES.values()])


class Routing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = settings()
        self.primary, self.backup = Adapter(), Adapter()
        for p, row in zip((self.primary, self.backup), self.cfg['provider']):
            p.provider_config = row
        self.first = self.primary.text_chat = AsyncMock(side_effect=ConnectionError())
        self.second = self.backup.text_chat = AsyncMock(return_value=NS(completion_text='done'))
        self.context = NS(get_config=lambda *a: self.cfg, get_provider_by_id={
            routes.PRIMARY: self.primary, routes.BACKUP: self.backup}.get)
        self.owner = contract.ProviderContracts()
        self.addCleanup(self.owner.close)
        self.assertTrue(self.owner.bind_routes(self.context))

    async def test_background_only_retries_the_same_generation(self):
        args = dict(contexts=[], prompt='fixture', func_tool=None)
        response = await self.primary.text_chat(**args)
        self.assertEqual(response.completion_text, 'done')
        self.first.assert_awaited_once_with(**args)
        self.second.assert_awaited_once_with(**args)
        self.first.side_effect = None
        self.first.return_value = NS(completion_text='{"decision":false}')
        self.assertIs(await self.primary.text_chat(**args), self.first.return_value)
        self.second.assert_awaited_once()

    async def test_no_nested_fallback_for_native_loop_tools_or_dedicated_clients(self):
        for options in [dict(abort_signal=None), dict(func_tool=object()), dict(model='explicit')]:
            with self.assertRaises(ConnectionError):
                await self.primary.text_chat(**options)
        with routes.managed_fallback(), self.assertRaises(ConnectionError):
            await self.primary.text_chat(prompt='fixture')
        self.second.assert_not_called()

    async def test_no_policy_or_cancellation_retry(self):
        error = Exception('content_filter')
        error.status_code = 503
        for failure in (error, asyncio.CancelledError(), ValueError('invalid input')):
            self.first.side_effect = failure
            with self.assertRaises(type(failure)):
                await self.primary.text_chat(prompt='fixture')
        self.second.assert_not_called()

    async def test_no_infinite_fallback_and_respect_config_removal(self):
        self.second.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            await self.primary.text_chat(prompt='fixture')
        self.cfg['agent_runner']['config']['model']['fallback_provider_ids'] = []
        with self.assertRaises(ConnectionError):
            await self.primary.text_chat(prompt='fixture')
        self.second.assert_awaited_once()

    async def test_no_mimo_initialization_or_paid_promotion_after_timeout(self):
        engine = InitiativeEngine(NS(context=self.context), None)
        engine.load_review_provider()
        self.assertIsNone(engine.review_provider)
        health = Routes()
        for _ in range(2):
            health.failure(self.primary, TimeoutError(), 'initiative')
        self.assertTrue(health.avoid(self.primary))
        self.assertIs(health.order(self.primary, [self.backup])[0], self.primary)

    async def test_opendesign_gets_eighteen_seconds_without_double_handoff(self):
        writer = _InitiativeText(self.context, NS(metered_provider=lambda p, _: p), self.primary)
        writer.remaining = [self.backup]
        with patch.object(asyncio, 'wait_for', wraps=asyncio.wait_for) as deadline:
            response = await writer.text_chat(prompt='fixture', contexts=[], func_tool=None)
        self.assertEqual(deadline.await_args_list[0].args[1], 18)
        self.assertEqual(response.completion_text, 'done')
        self.first.assert_awaited_once()
        self.second.assert_awaited_once()


def answer(text):
    return io.BytesIO(json.dumps(dict(choices=[dict(message=dict(content=text))])).encode())


class Scheduled(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'cfg.json'
        self.cfg = settings()
        self.path.write_text(json.dumps(self.cfg))
        self.log = Mock()
        factory = patch.object(timer.urllib.request, 'build_opener')
        self.addCleanup(factory.stop)
        self.send = factory.start().return_value.open

    def run_call(self):
        return timer.complete(self.path, 'system', 'fixture', 600, self.log)

    def test_primary_and_no_key_or_content_in_logs(self):
        self.send.return_value = answer(' result ')
        self.assertEqual(self.run_call(), 'result')
        self.send.assert_called_once()
        req = self.send.call_args.args[0]
        self.assertEqual(req.full_url, 'https://amr-link.open-design.ai/v1/chat/completions')
        self.assertEqual(json.loads(req.data)['model'], 'opendesign-model')
        self.assertNotIn('fixture', str(self.log.mock_calls))

    def test_failures_use_backup_with_own_key_and_model_only_once(self):
        for failure in (TimeoutError(), answer(''), io.BytesIO(b'{'),
                        urllib.error.HTTPError('fixture', 429, '', {}, io.BytesIO(b''))):
            self.send.reset_mock()
            self.send.side_effect = [failure, answer('ok')]
            self.assertEqual(self.run_call(), 'ok')
            a, b = [call.args[0] for call in self.send.call_args_list]
            self.assertEqual(b.full_url, 'https://api.deepseek.com/v1/chat/completions')
            self.assertEqual(a.get_header('Authorization'), 'Bearer fixture-opendesign')
            self.assertEqual(b.get_header('Authorization'), 'Bearer fixture-deepseek')
            left, right = json.loads(a.data), json.loads(b.data)
            self.assertEqual(right, dict(left, model='deepseek-model'))
        self.send.reset_mock()
        self.send.side_effect = [ConnectionError(), TimeoutError()]
        with self.assertRaises(timer.Unavailable):
            self.run_call()
        self.assertEqual(self.send.call_count, 2)

    def test_no_redirect_wrong_host_or_policy_fallback(self):
        self.assertIsNone(timer.NoRedirect().redirect_request(None))
        self.send.side_effect = urllib.error.HTTPError('fixture', 400, '', {}, io.BytesIO(b'content_filter'))
        with self.assertRaises(urllib.error.HTTPError):
            self.run_call()
        self.send.assert_called_once()
        self.cfg['provider_sources'][0]['api_base'] = 'https://wrong.invalid/v1'
        self.path.write_text(json.dumps(self.cfg))
        with self.assertRaises(ValueError):
            self.run_call()
        self.send.assert_called_once()

    def test_both_scripts_generate_once_and_only_then_persist(self):
        writer = runpy.run_path(str(ROOT / 'scripts/diary/diary.py'))['main']
        digest = runpy.run_path(str(ROOT / 'services/dafeiyu-memory-digest/digest.py'))['main']
        for fn, target, limit in ((writer, 'write_diary', 700), (digest, 'store', 600)):
            persist = Mock(return_value=1)
            fake = dict(DATA=self.path.parent, DIARIES=self.path.parent, CONFIG=self.path,
                        log=self.log, world_history=Mock(return_value=''), world_now=lambda: '',
                        today_chat=lambda day: '', persona=lambda: '', reflections=lambda day: [],
                        read_today=lambda: 'fixture')
            fake[target] = persist
            with patch.dict(fn.__globals__, fake), patch.object(timer, 'complete', return_value='今天风吹了一整天') as model:
                self.assertEqual(fn(), 0)
                self.assertEqual(model.call_args.args[3], limit)
                model.assert_called_once()
                persist.assert_called_once()
                model.side_effect = timer.Unavailable()
                self.assertEqual(fn(), 1)
                persist.assert_called_once()


if __name__ == '__main__':
    unittest.main(argv=[__file__])
