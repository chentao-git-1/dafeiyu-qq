"""City v2 notification transport and event clock. No network requests."""
import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import test_heartbeat_scheduler as fixture
from data.plugins.astrbot_plugin_fishworld import city_notify as notify
from data.plugins.astrbot_plugin_fishworld.core import MAX_PENDING, StateStore


async def lines(*chunks):
    for chunk in chunks:
        yield chunk


def packet(cursor, *events):
    return json.dumps(dict(cursor=cursor, items=list(events)),ensure_ascii=False).encode()


def stream(cursor, *events):
    return b'id: '+cursor.encode()+b'\r\ndata: '+packet(cursor,*events)+b'\r\n\r\n'


def response(payload, media=notify.STREAM, status=200, retry=''):
    @asynccontextmanager
    async def get(*args,**kwargs):
        body = (lines(*payload.splitlines(keepends=True)) if media==notify.STREAM
                else NS(iter_chunked=lambda n:lines(payload)))
        yield NS(status=status,headers={'Content-Type':media+'; charset=utf-8','Retry-After':retry},content=body)
    return NS(get=Mock(side_effect=get))


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    notification=fixture.HeartbeatScheduler.notification
    finish=fixture.HeartbeatScheduler.finish

    def setUp(self):
        fixture.HeartbeatScheduler.setUp(self)
        self.link=self.fish.notifications=notify.NoticeListener(self.fish)
        self.link.state,self.link.binding=self.state,self.binding
        self.config=self.fish._settings()
        self.addAsyncCleanup(self.link.close)

    async def test_parser_handles_bom_heartbeat_multiline_and_retry(self):
        chunk=lines(b'\xef\xbb\xbf: ping\r\n',b'id: p\r\n',b'data: {"items":[],\r\n',
                    b'data: "cursor":"p"}\r\n',b'\r\n',b'retry: 3500\n',b'\n')
        self.assertEqual([r async for r in notify.frames(chunk)],
                         [('ping',None),('data',{'cursor':'p','items':[]}),('retry',3.5)])

    async def test_incomplete_invalid_and_oversize_never_advance(self):
        for raw in (b'id: c1\ndata: {"cursor":"c1"}\n',b'id: c1\ndata: {"cursor":"c2"}\n\n',
                    b'data: bad\n\n',b'data: '+b'a'*notify.MAX_FRAME+b'\n\n',
                    b'data: {"cursor":"p","items":[{"text":"bad"}]}\n\n'):
            self.fish.session=response(raw)
            with self.assertRaises(ValueError):
                await self.link.listen(self.config,"sse")
            self.assertEqual(self.state["cursor"],"fixture")

    async def test_reconnect_only_continues_committed_events(self):
        first=self.notification('work')
        self.fish.session=response(stream('x1',first)+b'id: x2\ndata: {')
        with self.assertRaises(ValueError):
            await self.link.listen(self.config,'sse')
        self.assertEqual(self.state['cursor'],'x1')
        self.assertTrue(self.link.signal.is_set())
        self.fish.session=response(stream('x2',first,self.notification())+b'retry: 2000\n\n')
        self.assertEqual(await self.link.listen(self.config,'sse'),2)
        kw=self.fish.session.get.call_args.kwargs
        self.assertEqual(kw['headers'],{'Authorization':'Bearer fwr_fixture','Accept':'text/event-stream'})
        self.assertEqual(kw['params'],{'cursor':'x1'})
        self.assertGreater(kw['timeout'].sock_read,20)
        self.assertFalse(kw['allow_redirects'])
        restored=StateStore(self.fish.path,self.now).data
        self.assertEqual(restored["cursor"],"x2")
        self.assertEqual([r['item']['kind'] for r in restored['pending']],['work','message'])
        self.assertNotIn('fwr_fixture',self.fish.path.read_text(encoding='utf8'))

    async def test_unexpected_json_downgrades_and_passes_cursor_to_one_long_wait(self):
        self.fish.session=response(packet('p1',self.notification()),'application/json')
        await self.link.listen(self.config,'sse')
        self.assertEqual(self.link.fallback,'wait')
        self.fish.session=response(packet('p2',self.notification('work')),'application/json')
        await self.link.listen(self.config,'wait')
        kw=self.fish.session.get.call_args.kwargs
        self.assertEqual(kw['params'],{'cursor':'p1','wait':25})
        self.assertNotIn('Accept',kw['headers'])
        self.assertGreater(kw['timeout'].total,25)
        self.assertEqual(len(self.state['pending']),2)
        self.fish.session=response(packet('p2'),'application/json')
        self.assertEqual(await self.link.listen(self.config,'wait'),30)
        self.assertEqual(self.link.fallback,'poll')

    async def test_wait_never_takes_timer_lock_or_starts_a_second_connection(self):
        waiting=asyncio.Event()
        release=asyncio.Event()
        @asynccontextmanager
        async def wait(*args,**kwargs):
            waiting.set()
            await release.wait()
            yield NS(status=200,headers={'Content-Type':notify.STREAM},
                     content=lines(*stream('w',self.notification('work')).splitlines(keepends=True)))
        self.fish.session=NS(get=Mock(side_effect=wait))
        await self.fish.check()
        await asyncio.wait_for(waiting.wait(),1)
        await self.finish()
        self.now+=300
        await asyncio.wait_for(self.fish.check(),1)
        self.assertEqual(len(self.queue),2)
        self.fish.session.get.assert_called_once()
        await self.finish()
        release.set()
        await asyncio.wait_for(self.link.signal.wait(),1)
        await self.fish.check()
        self.assertEqual(len(self.queue),3)
        self.assertEqual(self.state['cursor'],'w')
        self.assertEqual(self.state["idle_count"],2)
        self.context.send_message.assert_not_awaited()

    async def test_stale_scope_cursor_or_overfull_queue_never_consume(self):
        for field,value in [('paused',True),('binding',dict(self.binding)),('cursor','later'),
                            ('pending',[{}]*(MAX_PENDING-49)),('key_hash','other')]:
            original=self.state[field]
            self.state[field]=value
            with self.assertRaises(notify.Changed):
                await self.link.commit('fixture',{'cursor':'stale','items':[]})
            self.assertNotEqual(self.state['cursor'],'stale')
            self.state[field]=original

    async def test_disk_error_preserves_cursor_and_halts_listener(self):
        with patch.object(self.fish.store,'save',side_effect=OSError('full')):
            with self.assertRaises(OSError):
                await self.link.commit('fixture',{'cursor':'new','items':[self.notification()]})
        self.assertFalse(self.link.current())
        self.assertTrue(self.fish.storage_error)
        self.assertEqual(self.state['pending'],[])
        self.assertEqual(self.state['cursor'],'fixture')

    async def test_first_baseline_and_ping_do_not_wake_the_model(self):
        self.state['cursor']=''
        self.fish.session=response(b': ping\n\n'+stream('base',self.notification()))
        await self.link.listen(self.config,'sse')
        self.assertEqual(self.state["pending"],[])
        self.assertEqual(self.state["cursor"],'base')
        self.assertEqual(self.link.added,0)
        self.assertFalse(self.queue)

    async def test_throttling_and_no_redirect(self):
        self.fish.session=response(b'',status=429,retry='63')
        with self.assertRaises(notify.Rejected) as caught:
            await self.link.listen(self.config,'sse')
        self.assertEqual(caught.exception.retry,63)
        self.assertFalse(self.fish.session.get.call_args.kwargs['allow_redirects'])

    async def test_wake_hint_does_not_silence_work_or_let_unknown_events_through(self):
        batch=[dict(self.notification('note'),wake=True),dict(self.notification('work'),wake=False),
               dict(self.notification('unrecognized'),wake=True)]
        self.fish.accept_notice(self.config,dict(cursor='batch',items=batch))
        chosen,_=self.fish.store.choose(self.config,self.now)
        self.assertEqual([r['item']['kind'] for r in chosen],['work','note'])

    async def test_work_joins_first_batch_ahead_of_message_burst(self):
        for count in (0,50):
            items=[dict(self.notification(),t=int(self.now*1000)+count+i) for i in range(50)]
            self.fish.accept_notice(self.config,dict(cursor=str(count),items=items))
        self.fish.accept_notice(self.config,dict(cursor='work',items=[self.notification('work')]))
        chosen,_=self.fish.store.choose(self.config,self.now)
        self.assertEqual(len(chosen),50)
        self.assertEqual(chosen[0]['item']['kind'],'work')
        self.assertEqual(len(self.state['pending']),101)

    async def test_work_after_failed_routine_read_wakes_in_this_slot(self):
        self.fish.notifications=None
        self.error=True
        await self.fish.check()
        self.assertEqual(self.state['heartbeat']['status'],'failed')
        self.now+=3
        self.fish.accept_notice(self.config,dict(cursor='job',items=[self.notification('work')]))
        await self.fish.check()
        self.assertEqual(self.read.await_count,2)
        self.assertFalse(self.queue)
        self.now+=10
        await self.fish.check()
        self.assertEqual(self.read.await_count,2)
        self.now+=11
        self.error=False
        await self.fish.check()
        self.assertEqual(len(self.queue),1)
        self.assertEqual(self.read.await_count,3)
        self.assertIn("work",str(self.queue[-1].get_extra("fishworld_heartbeat_input")))
        await self.finish()
        await self.fish.check()
        self.assertEqual(len(self.queue),1)
        self.assertFalse(self.state['pending'])


if __name__=='__main__':
    unittest.main()
