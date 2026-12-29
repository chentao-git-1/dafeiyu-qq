"""The fish's own tool responses are not instructions or old conversations."""
import asyncio
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_heartbeat_scheduler as fixture
from data.plugins.astrbot_plugin_fishworld import city_mail as mail, heartbeat_scheduler as scheduler
from data.plugins.astrbot_plugin_fishworld.city_overview import output
from data.plugins.astrbot_plugin_fishworld.core import StateStore

SPEECH=fixture.SPEECH
BODY="你到了吗？"


class Incoming(unittest.IsolatedAsyncioTestCase):
    finish=fixture.HeartbeatScheduler.finish
    notification=fixture.HeartbeatScheduler.notification

    def setUp(self):
        fixture.HeartbeatScheduler.setUp(self)
        self.enterContext(patch.object(mail,"time",NS(time=lambda:self.now)))
        self.client=NS(call_tool_with_reconnect=AsyncMock(return_value=output("办好了。\n\n"+SPEECH)))
        self.original=self.client.call_tool_with_reconnect
        self.fish.mcp_recovery.client=self.client
        self.bridge=self.fish.tool_mail=mail.ToolMail(self.fish)
        self.bridge.sync(self.binding,self.client)
        self.addCleanup(self.bridge.unbind)
        self.direct=fixture.Event("private")
        self.direct.is_private_chat=lambda:True
        self.direct.unified_msg_origin=self.binding["umo"]
        self.direct.get_sender_id=lambda:self.binding["sender_id"]
        self.state["heartbeat"]=dict(scope=[self.binding["umo"],self.state["key_hash"]],at=self.now,
                                     slot=int(self.now//300),status='continuing',inbox=[])
        self.fish._save()

    def envelope(self):
        return self.state["heartbeat"]["inbox"]

    def notify(self,*items):
        self.fish.accept_notice(self.fish._settings(),{"cursor":"news","items":list(items)})

    async def call(self,name='world_do'):
        return await self.client.call_tool_with_reconnect(tool_name=name,arguments={},read_timeout_seconds=9)

    async def test_direct_system_calls_capture_even_without_agent_hooks(self):
        for name in ('world_do','world_say','world_friends','world_find','world_go','world_update','world_now'):
            result=await self.call(name)
            self.assertIs(result,self.original.return_value)
            self.assertIn(BODY,result.content[0].text)
        self.assertEqual(self.original.await_count,7)
        self.assertEqual(len(self.envelope()),1)
        self.assertIn('2026-12-01 10:00',self.envelope()[0]['text'])
        self.assertEqual(self.envelope(),StateStore(self.fish.path,self.now).data["heartbeat"]["inbox"])
        self.now+=3
        await self.fish.check()
        self.assertEqual(len(self.queue),1)
        self.assertEqual(self.prompts[0].count(BODY),1)
        await self.finish()
        self.assertFalse(self.envelope())
        await self.call()
        self.now+=4
        await self.fish.check()
        self.assertEqual(len(self.queue),1)
        self.context.send_message.assert_not_awaited()

    async def test_in_flight_visible_reply_and_late_notice_do_not_repeat(self):
        record=self.state['heartbeat']
        await self.call()
        self.bridge.presenting(self.direct,[SPEECH])
        self.now+=5
        self.notify(dict(self.notification(),t=int((self.now-5)*1000)))
        self.assertTrue(self.bridge.receiving(record,self.state["pending"][0]))
        await self.fish.check()
        self.assertFalse(self.queue)
        self.direct.set_extra('dafeiyu_generation_valid',True)
        await self.fish.heartbeat_finished(self.direct,None,NS())
        await self.fish.check()
        self.assertFalse(self.queue)
        self.assertFalse(self.envelope())
        self.assertFalse(self.state['pending'])
        self.now+=1
        self.notify(self.notification())
        await self.fish.check()
        self.assertEqual(len(self.queue),1)

    async def test_a_different_sender_minute_channel_or_larger_batch_is_not_consumed(self):
        for key,alt in (('from','同名#54'),('t',int((self.now-60)*1000)),('kind','talk'),('text','她说了 2 句话')):
            item=self.notification()
            item[key]=alt
            self.notify(item)
        self.bridge.presenting(self.direct,[SPEECH])
        self.bridge.finish(self.direct,True)
        self.bridge.reconcile(self.now)
        self.assertEqual(len(self.state['pending']),4)

    async def test_a_failed_turn_does_not_consume_its_tool_mail(self):
        self.bridge.presenting(self.direct,[SPEECH])
        self.bridge.finish(self.direct,False)
        self.assertEqual(len(self.envelope()),1)
        self.now+=4
        await self.fish.check()
        self.assertEqual(len(self.queue),1)
        self.assertIn(BODY,self.prompts[0])

    async def test_midnight_delivery_and_restart(self):
        self.now+=14*3600-60
        await self.call()
        self.fish.store=StateStore(self.fish.path,self.now)
        self.state=self.fish.store.data
        self.now+=62
        await self.fish.check()
        self.assertIn("2026-12-01 10:00",self.prompts[0])
        self.assertEqual(self.prompts[0].count(BODY),1)

    async def test_historical_and_quoted_words_are_not_new_messages(self):
        for name in ('world_history','world_guide','world_profile','world_feed'):
            self.assertFalse(mail.incoming(name,output(SPEECH)))
            self.assertEqual(mail.incoming(name,output("记录\n新消息：\n"+SPEECH)),[SPEECH])
        for raw in ("> "+SPEECH,SPEECH.replace("消息","消息，已经看到过"),
                    "小鱼#123（消息，今天 10:00）：\n没有引用符号","未读：2 条"):
            self.assertFalse(mail.incoming('world_do',output(raw)))
        self.assertFalse(mail.incoming('outside',output(SPEECH)))
        self.assertFalse(mail.incoming('world_do',dict(_meta={'dafeiyu_local_action_notice':True},
                                                      content=[dict(type='text',text=SPEECH)])))

    async def test_multiple_parts_and_explicit_inbox_on_a_denied_command(self):
        raw={'isError':True,'content':[dict(type='text',text='[E_RULE] 条件不够'),
                                        dict(type='text',text='新消息：\n'+SPEECH)]}
        self.assertEqual(mail.incoming('world_do',raw),[SPEECH])
        raw['isError']=False
        raw['content'][1]['text']=SPEECH
        self.assertEqual(mail.incoming('world_history',raw),[SPEECH])

    async def test_caller_arguments_are_not_reinterpreted_and_no_side_effect_is_replayed(self):
        kwargs=dict(tool_name="world_now",arguments={"after":"caller-token","wait":20},read_timeout_seconds=23)
        self.fish.resident_link=Mock()
        await self.client.call_tool_with_reconnect(**kwargs)
        self.original.assert_awaited_once_with(**kwargs)
        self.fish.resident_link.reset.assert_called_once()
        self.original.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):await self.call("world_do")
        self.assertEqual(self.original.await_count,2)

    async def test_mcp_rotation_and_late_response_are_isolated(self):
        async def stale(*args,**kwargs):
            self.state["binding"]=dict(self.binding,umo='other')
            return output(SPEECH)
        self.original.side_effect=stale
        await self.call()
        self.assertFalse(self.envelope())
        replacement=NS(call_tool_with_reconnect=AsyncMock(return_value=output("完成")))
        self.bridge.sync(self.state["binding"],replacement)
        self.assertIs(self.client.call_tool_with_reconnect,self.original)
        custom=AsyncMock()
        replacement.call_tool_with_reconnect=custom
        self.bridge.unbind()
        self.assertIs(replacement.call_tool_with_reconnect,custom)

    async def test_parallel_arrivals_under_lock_survive_without_deadlock(self):
        async with self.fish.lock:
            await asyncio.wait_for(asyncio.gather(self.call("world_go"),self.call("world_do")),1)
            self.assertFalse(self.envelope())
            self.assertEqual(len(self.bridge.buffer),1)
        self.now+=4
        await self.fish.check()
        self.assertEqual(len(self.envelope()),1)
        self.assertEqual(len(self.queue),1)

    async def test_pending_read_and_native_overview_are_exposed_once(self):
        self.bridge.capture([SPEECH],self.now)
        self.bridge.flush()
        self.now+=5
        self.incoming=SPEECH
        await self.fish.check()
        turn=self.queue[-1]
        snapshot=turn.get_extra('fishworld_heartbeat_snapshot')
        combined=self.prompts[-1]+scheduler.overview_text(snapshot['result'])
        self.assertEqual(combined.count(BODY),1)
        await self.finish()
        self.assertFalse(self.envelope())


if __name__=='__main__':
    unittest.main(argv=[__file__])
