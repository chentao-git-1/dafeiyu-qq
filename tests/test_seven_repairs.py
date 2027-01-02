"""Focused offline replays. QQ, model, route and MCP calls are in-process fakes."""
import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_initiative_fallback as fixture
from data.plugins.astrbot_plugin_fishworld import mcp_recovery as mcp
from dafeiyu.life.photo_album import recent_shares, view_row
from dafeiyu.media.drawing import routes
from dafeiyu.runtime.qq_connection import ConnectionGate, NotSubmitted, BOT, PREFIX, receipt_for
from dafeiyu.world import event_receipts as feast
from dafeiyu.world.action_checks import Options, Conditions, Bag


class Replay(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_before_send_and_uncertain_after_send(self):
        with TemporaryDirectory() as d:
            gate=ConnectionGate(Path(d)/'maintenance.lock')
            bot=NS(_wsr_api_clients={})
            wire=AsyncMock(return_value={'message_id':77})
            verify=AsyncMock(return_value=True)
            async def call():
                return await gate.deliver(bot,wire,'send_private_msg',{'user_id':'12345'},still_current=verify)
            with receipt_for(NS(unified_msg_origin=PREFIX+'12345')) as receipt:
                pending=asyncio.create_task(call())
                await asyncio.sleep(0)
                wire.assert_not_called()
                bot._wsr_api_clients[BOT]=object()
                await pending
                self.assertEqual(str(receipt['mid']),'77')
                self.assertEqual(gate.resumed,1)
            wire.side_effect=TimeoutError
            with self.assertRaises(TimeoutError):await call()
            self.assertEqual(wire.await_count,2)
            verify.return_value=False
            bot._wsr_api_clients.clear()
            pending=asyncio.create_task(call())
            await asyncio.sleep(0)
            bot._wsr_api_clients[BOT]=object()
            with self.assertRaises(NotSubmitted):await pending
            self.assertEqual(wire.await_count,2)

    def test_album_uses_first_receipt_without_inventing_a_resend(self):
        row=dict(id='drawing:1',date='2026-12-28 23:00',at=1798470000,last=0,
                 shares=0,title='',version='QQ 预览版')
        now=row['at']+16
        self.assertEqual(recent_shares([row],now)[0]['距今秒'],16)
        self.assertEqual(view_row(row,now)['重发成功次数'],0)
        self.assertEqual(view_row(row,now)['最近送达方式'],'新图首发')
        row.update(last=now,shares=1)
        self.assertEqual(recent_shares([row],now+1)[0]['这次是'],'相册重发')

    def test_receipts_are_per_occurrence_and_account(self):
        now=datetime(2026,12,28,23,tzinfo=feast.SHANGHAI).timestamp()
        menu="城里请的席：12-31 周四 20:00 跨年夜，world_do 填 feast-signup 报名"
        slot=feast.invitation(menu,now)
        self.assertEqual(slot,feast.receipt('好的，报上名了：12-31 周四 20:00 铜炉记开席。',now))
        self.assertEqual(slot,feast.receipt('[E_RULE] 你报过名了，12-31 周四 20:00 开席',now))
        self.assertIsNone(feast.receipt('好友说：报上名了：12-31 周四 20:00 开席',now))
        with TemporaryDirectory() as d:
            p=Path(d)/'events.db'
            feast.EventReceipts(p,'a').save(slot,now)
            events=feast.EventReceipts(p,'a')
            self.assertTrue(events.prior(None,now+4,now-5))
            self.assertFalse(events.prior(feast.invitation(menu.replace('12-31','01-01'),now),now+6))
            self.assertFalse(feast.EventReceipts(p,'b').prior(slot,now+4))

    def test_field_keeps_intended_quantities_and_checks_bag(self):
        prefs=Options('')
        sow=dict(id='sow-2-carrot',count=1)
        self.assertFalse(prefs.validate(sow,None,10))
        self.assertNotIn('count',sow)
        self.assertTrue(prefs.validate(dict(sow,count=2),None,10))
        fertilise=dict(id='fert-2',count=2)
        self.assertFalse(prefs.validate(fertilise,None,10))
        self.assertEqual(fertilise['count'],2)
        state=Conditions(bag=Bag(10))
        self.assertIn('农家肥',state.check('world_do',fertilise,11))
        state.bag.complete=False
        self.assertFalse(state.check('world_do',fertilise,11))
        state.bag=Bag(12,{'manure':2},{'manure':'农家肥'})
        self.assertFalse(state.check('world_do',fertilise,13))

    async def test_cached_draw_route_and_early_handoff(self):
        pool=routes.JapanRoutes()
        with patch.object(routes,'probe_slot',AsyncMock(return_value=routes.Probe(200000, 90))) as probe:
            chosen=await pool.select('proxy-a')
            pool.record(200000,2)
            self.assertNotEqual(await pool.select('proxy-a'),chosen)
            self.assertEqual(pool.speeds[chosen],100000)
            self.assertEqual(probe.await_count,len(routes.SLOTS))
            await pool.select('proxy-b')
            self.assertEqual(probe.await_count,2*len(routes.SLOTS))
        first=fixture.model('one',TimeoutError())
        alt=fixture.model('two',[NS(completion_text='quiet')])
        ctx=NS()
        fixture.configured(ctx,first,alt)
        writer=fixture._InitiativeText(ctx,NS(metered_provider=Mock(side_effect=lambda p,k:p)),first)
        self.assertEqual(writer.decision_timeout(),38)
        with patch.object(asyncio,'wait_for',wraps=asyncio.wait_for) as timer:
            response=await writer.text_chat(contexts=[],func_tool=None,prompt='x',request_max_retries=0)
            self.assertEqual(timer.await_args_list[0].args[1],12)
        self.assertEqual(response.completion_text,'quiet')
        self.assertEqual(first.text_chat.await_args,alt.text_chat.await_args)

    async def test_only_fishworld_owner_is_observed(self):
        async def handshake():
            raise TimeoutError('dial')
        client=NS(_run_connection=handshake,_connection_task=None)
        real=mcp._finished
        with patch.object(mcp,'_finished',wraps=real) as observer:
            restore=mcp._observe_owner(client)
            client._connection_task=asyncio.create_task(client._run_connection())
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            observer.assert_called_once_with(client._connection_task)
            with self.assertRaises(TimeoutError):await client._connection_task
            restore()
            self.assertIs(client._run_connection,handshake)
        self.assertEqual(mcp.retry_delay(ExceptionGroup('connect',[TimeoutError()]),1),4)
        limited=TimeoutError('HTTP 429')
        limited.response=NS(headers={'Retry-After':'90'})
        self.assertGreaterEqual(mcp.retry_delay(limited,1),90)


if __name__=='__main__':
    unittest.main()
