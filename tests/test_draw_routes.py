"""No real network, generation, timers longer than milliseconds, or QQ delivery."""
import asyncio
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, MagicMock, patch

import test_story_photography as native
from dafeiyu.media.drawing import drawing, routes
from data.plugins.dafeiyu_runtime.reliability import ReplyReliability


PROXY = ('172.20.0.1', 'a' * 64)


class Selection(IsolatedAsyncioTestCase):
    async def test_fast_node_with_broken_api_does_not_win(self):
        chooser = routes.JapanRoutes()
        http = MagicMock()
        http.head.return_value.__aenter__.side_effect = [
            MagicMock(status=401), ConnectionResetError(), MagicMock(status=403)]
        with patch.object(routes, 'measure', AsyncMock(side_effect=[50000, 900000, 110000])), \
                patch.object(routes.aiohttp, 'ClientSession') as factory:
            factory.return_value.__aenter__.return_value = http
            self.assertEqual(await chooser.select(PROXY), 1)
            self.assertEqual(chooser.speeds, {1: 50000})
            self.assertEqual(http.head.call_count, 3)
            for call in http.head.call_args_list:
                self.assertEqual(call.args, ('https://api.openai.com/v1/models',))
                self.assertNotIn('headers', call.kwargs)
                self.assertFalse(call.kwargs['allow_redirects'])

    async def test_completed_download_required_and_credentials_scoped(self):
        body = b'x' * routes.SAMPLE_BYTES
        response = MagicMock(status=206, headers={'Content-Range':'bytes 0-131071/1681126'})
        response.content.readexactly = AsyncMock(return_value=body)
        http = MagicMock()
        http.get.return_value.__aenter__.return_value = response
        with patch.object(routes.aiohttp, 'ClientSession') as factory, \
                patch.object(routes, 'SAMPLE_SHA', hashlib.sha256(body).hexdigest()):
            factory.return_value.__aenter__.return_value = http
            self.assertGreater(await routes.measure(PROXY, 2), 0)
            req = http.get.call_args
            self.assertEqual(req.args, (routes.SAMPLE_URL,))
            self.assertEqual(req.kwargs['proxy_auth'].login, 'tinglan-draw-jp2')
            self.assertNotIn('Authorization', req.kwargs['headers'])
            self.assertFalse(req.kwargs['allow_redirects'])
            response.content.readexactly.return_value = b'y' * len(body)
            self.assertEqual(await routes.measure(PROXY, 1), 0)
            response.content.readexactly.side_effect = asyncio.IncompleteReadError(b'x', len(body))
            self.assertEqual(await routes.measure(PROXY, 3), 0)
            response.status = 403
            self.assertEqual(await routes.measure(PROXY, 1), 0)
            http.post.assert_not_called()
        with self.assertRaises(drawing.DrawingError):
            drawing._openai_transport(PROXY, 4)

    async def test_throughput_cache_bad_real_transfers_and_recovery(self):
        chooser = routes.JapanRoutes()
        with patch.object(routes, 'usable_rate', AsyncMock(side_effect=[50000, 220000, 100000,
                                                                   0, 80000, 300000])) as probe, \
                patch.object(routes, 'time', NS(monotonic=lambda: now)):
            now = 100
            self.assertEqual(await chooser.select(PROXY), 2)
            now += 40
            self.assertEqual(await chooser.select(PROXY), 2)
            self.assertEqual(probe.await_count, 3)
            chooser.record(250000, 35)
            self.assertEqual(await chooser.select(PROXY), 3)
            chooser.avoid()
            self.assertEqual(await chooser.select(PROXY), 1)
            now += 901
            self.assertEqual(await chooser.select(PROXY), 3)
            self.assertEqual(probe.await_count, 6)
            self.assertEqual(drawing._openai_transport(PROXY, chooser.selected)['proxy_auth'].login,
                             'tinglan-draw-jp3')

    async def test_no_sample_keeps_standard_japan_pool(self):
        chooser = routes.JapanRoutes()
        with patch.object(routes, 'usable_rate', AsyncMock(return_value=0)):
            self.assertEqual(await chooser.select(PROXY), 0)
            self.assertEqual(drawing._openai_transport(PROXY, chooser.selected)['proxy_auth'].login,
                             'tinglan-draw')

    async def test_no_hidden_240_limit_and_single_direct_fallback(self):
        chooser = routes.JapanRoutes()
        chooser.selected = 2
        chooser.speeds = {2: 400000}
        http = MagicMock()
        http.post.return_value.__aenter__.side_effect = [MagicMock(status=429), MagicMock(status=503)]
        with patch.object(drawing.aiohttp, 'ClientSession') as factory, \
                patch.object(drawing.aiohttp, 'TCPConnector'), patch.object(drawing, 'PublicResolver'):
            factory.return_value.__aenter__.return_value = http
            with self.assertRaises(drawing.DrawingError):
                await drawing.generate('primary', 'fixture', 300, openai_model=drawing.OPENAI_MODELS[0],
                                       openai_proxy=PROXY, openai_routes=chooser, sheapi_fallback_key='backup')
            self.assertEqual(http.post.call_count, 2)
            for call in factory.call_args_list:
                self.assertGreaterEqual(call.kwargs['timeout'].total, 298)
            first, second = http.post.call_args_list
            self.assertEqual(first.kwargs['proxy_auth'].login, 'tinglan-draw-jp2')
            self.assertNotIn('proxy_auth',second.kwargs)
            self.assertEqual(second.kwargs['headers']['Authorization'],'Bearer backup')

    async def test_unknown_timeout_penalizes_route_but_does_not_repeat_post(self):
        chooser = routes.JapanRoutes()
        chooser.selected = 1
        chooser.speeds = {1: 300000, 2: 200000}
        http = MagicMock()
        http.post.return_value.__aenter__.side_effect = asyncio.TimeoutError()
        with patch.object(drawing.aiohttp,'ClientSession')as factory:
            factory.return_value.__aenter__.return_value = http
            with self.assertRaises(drawing.DrawingError):
                await drawing.generate('primary','test',300,openai_model=drawing.OPENAI_MODELS[0],
                                       openai_proxy=PROXY,openai_routes=chooser,sheapi_fallback_key='backup')
            http.post.assert_called_once()
            self.assertIn(1,chooser.blocked_until)


class DrawingBudget(IsolatedAsyncioTestCase):
    async def test_tool_and_reply_grant_full_render_without_extending_resend(self):
        with TemporaryDirectory() as folder:
            draw = native.PhotoTool.drawing(self, Path(folder))
            draw.config.update(timeout_seconds=300,quality='high',provider='openai',measure_japan_routes=True,
                               openai_via_mihomo=True,sheapi_fallback=True)
            event = native.f.event('拍一张海边的日常照')
            for name, action in [('other','generate'),('dafeiyu_draw','resend')]:
                options={'action':action}
                await draw.drawing_timeout(event,NS(name=name),options)
                self.assertNotIn('tool_call_timeout',options)
            options={}
            await draw.drawing_timeout(event,NS(name='dafeiyu_draw'),options)
            self.assertEqual(options['tool_call_timeout'],420)
            now=native.adapter.time.monotonic()
            event.set_extra('dafeiyu_draw_started',now)
            event.set_extra('dafeiyu_reply_delivery',{'deadline':now+405})
            self.assertEqual(native.adapter._generation_budget(None,event,300,{'scene':1},now+19),300)
            self.assertEqual(native.adapter._generation_budget(None,event,999,{},now+19),300)
            self.assertEqual(native.adapter._generation_budget(None,event,300,{},now+404),0)
            with patch.object(native.adapter,'_private_drawing_access',return_value=('primary',PROXY)), \
                    patch.object(routes,'usable_rate',AsyncMock(side_effect=[70000,90000,45000])), \
                    patch.object(native.adapter,'generate',AsyncMock(side_effect=drawing.DrawingError('test'))) as call:
                await draw._draw(event,'海边散步','story_photo')
                self.assertEqual(call.await_args.args[2],300)
                self.assertEqual(call.await_args.kwargs['quality'],'high')
                self.assertEqual(call.await_args.kwargs['openai_routes'].selected,2)
                self.assertEqual(call.await_args.kwargs['sheapi_fallback_key'],'synthetic')
                event.send.assert_not_awaited()

    async def test_reply_wait_rechecks_only_the_drawing_turn(self):
        guard = ReplyReliability(AsyncMock(), timeout=.04)
        normal = native.f.event('你好')
        drawing_event = native.f.event('拍一张照片')
        async def incoming(_,event):
            state=event.get_extra('dafeiyu_reply_delivery')
            if event is drawing_event:
                state['reserve_drawing'](300)
                original=state['deadline']
                state['reserve_drawing'](300)
                self.assertEqual(state['deadline'],original)
            await asyncio.sleep(.08)
            state['completed']=True
        await asyncio.gather(*(guard.execute(incoming,None,e)for e in (normal,drawing_event)))
        self.assertTrue(normal.get_extra('dafeiyu_reply_delivery')['expired'])
        self.assertFalse(drawing_event.get_extra('dafeiyu_reply_delivery')['expired'])
        self.assertEqual(guard.stats['timeouts'],1)
        self.assertEqual(guard.stats['completed'],1)
        self.assertNotIn('reserve_drawing',drawing_event.get_extra('dafeiyu_reply_delivery'))


if __name__=='__main__':
    main()
