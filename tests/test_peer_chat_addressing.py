"""QQ small talk and FishWorld correspondent lookups through the private chat hooks."""
from collections import Counter
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

import test_verified_fish_dialogue as fixture
from data.plugins.dafeiyu_dialogue import fact_check


class PeerChatAddressing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tools = fixture.Tools(fixture.HISTORY)
        self.directory = AsyncMock(return_value=NS(
            content=[NS(type='text', text='青禾#4242、云笙#4243')], isError=False))
        self.tools.tools.append(NS(name='world_friends', active=True, mcp_server_name='fish-world',
                                   call=self.directory))
        self.contacts = {'青禾#4242': 1}
        self.fish = NS(config={}, store=NS(data=dict(key_hash='one', talk_at=self.contacts,
            binding=dict(umo=fixture.Event.unified_msg_origin, group_id='', sender_id='owner'))))
        self.plugin = NS(context=NS(get_registered_star=lambda n: NS(activated=True, star_cls=self.fish)),
                         review_stats=Counter())

    async def request(self, words, previous='', contexts=()):
        event = fixture.Event(words)
        req = NS(system_prompt='', func_tool=self.tools, contexts=list(contexts))
        await fact_check.prepare(self.plugin, event, req, {'text': words, 'previous_text': previous})
        return event, req

    async def test_owner_chat_does_not_ask_for_fish_identity(self):
        for words in ('刚才为什么没回复？', '你回复得好认真呀', '明天有约吗？', '你怎么还没回复呀？',
                      '她回复了吗？', '我同事回复了吗？', '你还没回消息吗？', '看看我们的聊天记录吧',
                      '会回复吗？', '能回复一下吗？', '慢慢回复就好呀', '你见到啥了没？', '她怎么说的？'):
            with self.subTest(words=words):
                event, req = await self.request(words)
                self.assertFalse(fact_check.private_inspection(event))
                self.assertIsNotNone(req.func_tool.get_tool('world_say'))
                self.assertEqual(await fact_check.wording(self.plugin, event, '在呢。'), '在呢。')
        self.directory.assert_not_awaited()
        self.tools.history.call.assert_not_awaited()

    async def test_shared_peer_name_and_pronoun_followup(self):
        previous = '刚才在看书。'
        event, _ = await self.request('那她回你了吗？', previous,
                                     [{'role': 'assistant', 'content': '青禾在图书馆给我留了言。'}])
        self.assertEqual(event.get_extra(fact_check.KEY)['social']['id'], '4242')
        self.assertIn('地图柜旁边', await fact_check.wording(self.plugin, event, '没回。'))
        self.directory.assert_not_awaited()
        self.tools.history.call.assert_awaited_once()

    async def test_name_new_to_local_contacts_resolves_through_the_directory(self):
        self.tools.history.call.return_value = NS(content=[NS(type='text',
            text=fixture.HISTORY.replace('青禾#4242', '云笙#4243'))], isError=False)
        for words in ('云笙回复了吗？', '你和云笙约好了没？', '看看云笙的聊天记录吧'):
            with self.subTest(words=words):
                event, _ = await self.request(words)
                self.assertEqual(event.get_extra(fact_check.KEY)['social']['id'], '4243')
                self.assertEqual(self.tools.history.call.await_args.kwargs['fish'], '#4243')
        self.assertEqual(self.directory.await_count, 3)

    async def test_followup_distinguishes_what_the_friend_said_from_the_bots_reply(self):
        share = [{'role': 'assistant', 'content': '青禾刚给我回了消息。'}]
        for text, topic, expected in [('那她怎么说的？', 'reply', '地图柜旁边'), ('你怎么回她的？', 'sent', '我步行过去')]:
            with self.subTest(text=text):
                event, _ = await self.request(text, contexts=share)
                self.assertEqual(event.get_extra(fact_check.KEY)['social']['topic'], topic)
                self.assertIn(expected, await fact_check.wording(self.plugin, event, '我记不清了。'))
        self.directory.assert_not_awaited()

    async def test_unconfirmed_new_name_stays_in_chat_and_directory_homonyms_get_clarified(self):
        for listing in (None, TimeoutError()):
            self.directory.side_effect = listing
            event, req = await self.request('云杉回复了吗？')
            self.assertFalse(fact_check.private_inspection(event))
            self.assertNotIn('鱼友往来', req.system_prompt)
            self.assertIsNotNone(req.func_tool.get_tool('world_say'))
            self.assertEqual(await fact_check.wording(self.plugin, event, '你刚说的云杉是谁呀？'), '你刚说的云杉是谁呀？')
        self.directory.side_effect = None
        self.directory.return_value = NS(content=[NS(type='text', text='云杉#4211、云杉#4212')], isError=False)
        event, _ = await self.request('云杉回复了吗？')
        self.assertIn('匹配到多人', await fact_check.wording(self.plugin, event, '没回。'))
        self.tools.history.call.assert_not_awaited()

    async def test_explicit_missing_and_ambiguous_peer(self):
        missing, _ = await self.request('鱼友回你了吗？')
        self.assertIn('缺少姓名', await fact_check.wording(self.plugin, missing, '回了。'))
        self.contacts['青禾#5111'] = 1
        ambiguous, _ = await self.request('青禾回消息了吗？')
        self.assertTrue(ambiguous.get_extra(fact_check.KEY)['social']['ambiguous'])
        self.assertIn('匹配到多人', await fact_check.wording(self.plugin, ambiguous, '回了。'))
        self.directory.assert_awaited_once()
        self.tools.history.call.assert_not_awaited()


if __name__ == '__main__':
    unittest.main(argv=[__file__])
