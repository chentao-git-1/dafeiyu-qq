"""Replay actual QQ/FishWorld arrival orders without sending messages or running world actions."""
import asyncio
from collections import Counter, OrderedDict
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

import test_verified_fish_dialogue as verified
from data.plugins.astrbot_plugin_fishworld.core import wake_prompt
from data.plugins.astrbot_plugin_fishworld.main import FishWorldPlugin
from data.plugins.dafeiyu_dialogue import fact_check
from data.plugins.dafeiyu_natural_chat.main import NaturalChat
from dafeiyu.runtime.flow import ChatFlow
from dafeiyu_runtime.main import DafeiyuRuntime


class WakeChatBoundary(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f=verified.base.fixture
        adapter=NS(meta=lambda:self.f.PlatformMetadata('aiocqhttp','fixture','dafeiyu-qq'),get_client=lambda:object())
        binding=dict(umo=self.f.ORIGIN,platform_id='dafeiyu-qq',session_id=self.f.OWNER,sender_id=self.f.OWNER,
                     self_id=self.f.BOT,group_id='',message_type=self.f.MessageType.FRIEND_MESSAGE.value)
        self.fish=NS(_adapter=lambda:adapter,config={},store=NS(data=dict(binding=binding,key_hash='test',talk_at={'青禾#4242':1})))
        self.plugin=NS(context=NS(get_registered_star=lambda name:NS(activated=True,star_cls=self.fish)),review_stats=Counter())
        self.runtime=NS(allowed=lambda event:True,replies=NS(admit=Mock()),flow=ChatFlow(quiet=.035,maximum=.2))
        self.natural=object.__new__(NaturalChat)
        self.natural.inputs=OrderedDict()
        self.serial=0

    def wake(self):
        _,event=FishWorldPlugin._make_event(self.fish,wake_prompt([],idle=True,free_time=True))
        event.send=AsyncMock()
        return event

    def human(self,text):
        self.serial+=1
        event=self.f.event(text)
        event.message_obj.message_id=str(self.serial)
        return event

    async def arrive(self,*events):
        tasks=[]
        for event in events:
            tasks.append(asyncio.create_task(DafeiyuRuntime.incoming(self.runtime,event)))
            await asyncio.sleep(0)
        await asyncio.gather(*tasks)

    async def inspect(self,event,tools):
        source=self.natural.input_snapshot(event)
        req=NS(system_prompt='',func_tool=tools,contexts=[])
        await fact_check.prepare(self.plugin,event,req,source)
        return source,req

    async def test_book_compliment_after_idle_wake_and_opening_time_before_wake(self):
        cases=[('你看到真认真','这页挺有意思的。',True),('九点开门的话最好九点中过来哦','好，明天九点过去。',False)]
        for words,reply,wake_first in cases:
            with self.subTest(words=words):
                bg=self.wake();human=self.human(words);prompt=bg.message_str
                self.assertEqual((bg.unified_msg_origin,bg.get_sender_id()),(human.unified_msg_origin,human.get_sender_id()))
                await self.arrive(*( (bg,human) if wake_first else (human,bg) ))
                self.assertFalse(bg.is_stopped());self.assertFalse(human.is_stopped())
                self.assertEqual(bg.message_str,prompt);self.assertEqual(human.message_str,words)
                self.assertNotEqual(bg.get_extra('dafeiyu_flow_key'),human.get_extra('dafeiyu_flow_key'))
                tools=verified.Tools(verified.HISTORY)
                source,req=await self.inspect(human,tools)
                self.assertEqual(source['text'],words);self.assertFalse(fact_check.private_inspection(human))
                self.assertIsNotNone(req.func_tool.get_tool('world_say'))
                self.assertEqual(await fact_check.wording(self.plugin,human,reply),reply)
                tools.history.call.assert_not_awaited()
                bg.send.assert_not_awaited();human.send.assert_not_awaited()

    async def test_human_burst_across_two_standalone_wakes_and_redelivery(self):
        a,b=self.human('先说一件事'),self.human('还有后半句')
        first,second=self.wake(),self.wake()
        await self.arrive(a,first,b,second)
        self.assertTrue(a.is_stopped());self.assertFalse(b.is_stopped())
        self.assertEqual(b.message_str,'先说一件事\n还有后半句')
        self.assertFalse(first.is_stopped());self.assertFalse(second.is_stopped())
        self.assertEqual(self.runtime.flow.stats['merged_messages'],1)
        count=self.runtime.flow.stats['standalone_world_wakes'];self.assertEqual(count,2)
        duplicate=self.wake();duplicate.message_obj.message_id=second.message_obj.message_id
        await self.arrive(duplicate)
        self.assertTrue(duplicate.is_stopped());self.assertEqual(self.runtime.flow.stats['duplicate_events'],1)
        self.assertEqual(self.runtime.flow.stats['standalone_world_wakes'],count)
        self.assertTrue(DafeiyuRuntime.fresh(self.runtime,b))

    async def test_quoted_wake_text_remains_human_input(self):
        quoted=self.wake().message_str
        first,second=self.human(quoted),self.human('这是我粘贴的文字')
        await self.arrive(first,second)
        self.assertTrue(first.is_stopped());self.assertEqual(second.message_str,quoted+'\n这是我粘贴的文字')
        self.assertFalse(second.get_extra('fishworld_wake_id'))

    async def test_an_actual_peer_followup_survives_an_intervening_wake(self):
        human=self.human('青禾回消息了吗？')
        tools=verified.Tools(verified.HISTORY)
        await self.inspect(human,tools)
        self.assertTrue(fact_check.private_inspection(human))
        bg=self.wake();bg_source,_=await self.inspect(bg,tools)
        self.assertEqual(bg_source['previous_text'],'')
        other=self.human('那她回了吗？')
        owner_source,_=await self.inspect(other,tools)
        self.assertEqual(owner_source['previous_text'],human.message_str)
        self.assertEqual(other.get_extra(fact_check.KEY)['social']['id'],'4242')
        answer=await fact_check.wording(self.plugin,other,'她没回。')
        self.assertIn('地图柜旁边',answer)

    async def test_delivered_world_share_is_outgoing_without_an_invented_owner_message(self):
        history,exchanges=Mock(),Mock()
        self.natural.actor=lambda ev:ev.get_sender_id()
        self.natural.interaction_store=lambda:history
        self.natural.exchange_store=lambda:exchanges
        bg=self.wake();human=self.human('你看到真认真')
        for event in (bg,human):
            event.set_extra('jingjing_style_prepared',True)
            event.set_extra('dafeiyu_confirmed_delivery',[{'kind':'reply','text':'这是实际送达的回话。'}])
            await self.natural.remember_delivered_reply(event)
            await self.natural.remember_delivered_reply(event)
        self.assertEqual(history.record_reply.call_count,2)
        self.assertEqual(exchanges.record.call_count,1)
        self.assertEqual(exchanges.record.call_args.args[3],human.message_str)


if __name__=='__main__':unittest.main(argv=[__file__])
