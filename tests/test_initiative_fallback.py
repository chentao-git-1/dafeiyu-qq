"""Only the current session's tool-free generation can use the configured fallback."""
import asyncio
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import test_initiative_progress as progress
from astrbot.core.provider import Provider
from data.plugins.dafeiyu_companion.spontaneous import _InitiativeText, SESSION


class Denied(Exception):
    status_code=400


def model(name,call):
    p=Mock(spec=Provider)
    p.provider_config={'id':name}
    p.text_chat=AsyncMock(side_effect=call)
    return p


def configured(context,primary,backup,ids=('backup',)):
    context.get_using_provider_async=AsyncMock(return_value=primary)
    context.get_config=Mock(return_value={'agent_runner':{'config':{'model':{'fallback_provider_ids':list(ids)}}}})
    context.get_provider_by_id=Mock(side_effect={'primary':primary,'backup':backup}.get)


class ProviderChoice(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.primary=model('primary',Denied('Access denied'))
        self.backup=model('backup',[NS(completion_text='first'),NS(completion_text='next')])
        self.context=NS()
        self.controller=NS(metered_provider=Mock(side_effect=lambda p,k:p))
        self.writer=_InitiativeText(self.context,self.controller,self.primary)
        configured(self.context,self.primary,self.backup,('primary','unknown','backup','backup'))

    async def test_provider_change_is_scoped_to_current_plain_text_evaluation(self):
        kw=dict(prompt="本次候选资料",system_prompt="author",func_tool=None,contexts=[])
        self.assertEqual((await self.writer.text_chat(**kw)).completion_text,'first')
        self.assertIs(self.writer.provider,self.backup)
        self.assertEqual((await self.writer.text_chat(**dict(kw,prompt='评估草稿'))).completion_text,'next')
        self.primary.text_chat.assert_awaited_once_with(**kw)
        self.context.get_config.assert_called_once_with(SESSION)
        self.assertEqual(self.backup.text_chat.await_count,2)
        self.assertEqual(self.backup.text_chat.await_args_list[0].kwargs,kw)
        self.assertIs(await self.context.get_using_provider_async(SESSION),self.primary)
        next_turn=_InitiativeText(self.context,self.controller,self.primary)
        self.assertIs(next_turn.provider,self.primary)

    async def test_does_not_use_unconfigured_provider_or_retry_a_failing_chain(self):
        self.backup.text_chat.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):
            await self.writer.text_chat(func_tool=None,contexts=[])
        self.primary.text_chat.assert_awaited_once()
        self.backup.text_chat.assert_awaited_once()
        configured(self.context,self.primary,self.backup,())
        with self.assertRaises(Denied):
            await _InitiativeText(self.context,self.controller,self.primary).text_chat(func_tool=None,contexts=[])
        self.context.get_provider_by_id.assert_not_called()
        self.backup.text_chat.assert_awaited_once()

    async def test_no_fallback_for_a_tool_call_or_a_completed_model_decision(self):
        for extra in (dict(func_tool=object()),dict(contexts=[{'role':'tool'}])):
            with self.assertRaises(Denied):await self.writer.text_chat(**extra)
        self.primary.text_chat.side_effect=Denied('invalid request data')
        with self.assertRaises(Denied):await self.writer.text_chat(func_tool=None,contexts=[])
        self.primary.text_chat.side_effect=asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):await self.writer.text_chat(func_tool=None,contexts=[])
        self.primary.text_chat.side_effect=None
        answer=NS(completion_text='{"candidate_id":"","text":""}')
        self.primary.text_chat.return_value=answer
        self.assertIs(await self.writer.text_chat(func_tool=None,contexts=[]),answer)
        self.backup.text_chat.assert_not_awaited()
        self.context.get_config.assert_not_called()


class ProactiveDelivery(unittest.IsolatedAsyncioTestCase):
    initiative_fixture=progress.InitiativeProgress.initiative_fixture
    asyncSetUp=progress.InitiativeProgress.asyncSetUp
    iso=progress.InitiativeProgress.iso
    fetch=progress.InitiativeProgress.fetch
    model=progress.InitiativeProgress.model

    async def test_denied_author_does_not_lose_the_chance_to_speak(self):
        primary=model('primary',Denied('Access denied'))
        backup=model('backup',self.model)
        configured(self.engine.context,primary,backup)
        await self.engine.tick_semantic()
        primary.text_chat.assert_awaited_once()
        self.assertEqual(backup.text_chat.await_count,2)
        self.assertIn('candidates',self.packets[0])
        self.assertIn('draft',self.packets[1])
        self.assertEqual(self.send.await_count,1)
        self.assertEqual(self.send.await_args.args[1].chain[0].text,self.draft)
        for attempt in backup.text_chat.await_args_list:
            self.assertIsNone(attempt.kwargs['func_tool'])

    async def test_declined_initiative_is_not_retried_as_a_new_topic(self):
        quiet=NS(completion_text=json.dumps(dict(candidate_id='',source_quote='',text='',
                      reason='想安静一下',related_message_ids=[],activity_day='')))
        primary=model('primary',[quiet])
        backup=model('backup',self.model)
        configured(self.engine.context,primary,backup)
        await self.engine.tick_semantic()
        primary.text_chat.assert_awaited_once()
        self.assertEqual(self.store.status()['last_skip_reason'],'model_no_action')
        backup.text_chat.assert_not_awaited()
        self.send.assert_not_awaited()

    async def test_review_fallback_does_not_generate_a_second_draft(self):
        async def until_review(**kw):
            if 'draft' in json.loads(kw['prompt']):raise Denied('Access denied')
            return await self.model(**kw)
        primary=model('primary',until_review)
        backup=model('backup',self.model)
        configured(self.engine.context,primary,backup)
        await self.engine.tick_semantic()
        self.assertEqual(primary.text_chat.await_count,2)
        backup.text_chat.assert_awaited_once()
        self.assertIn('draft',json.loads(backup.text_chat.await_args.kwargs['prompt']))
        self.send.assert_awaited_once()

    async def test_incoming_during_recovery_supersedes_stale_draft(self):
        async def interrupted(**kwargs):
            self.store.observe_incoming('new-message',self.engine.clock())
            return await self.model(**kwargs)
        primary=model('primary',Denied('Access denied'))
        backup=model('backup',interrupted)
        configured(self.engine.context,primary,backup)
        await self.engine.tick_semantic()
        backup.text_chat.assert_awaited_once()
        self.send.assert_not_awaited()


if __name__=='__main__':
    unittest.main()
