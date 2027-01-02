"""A private reply can accept a FishWorld action, defer it, or ask what actually happened."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, patch

import test_fishworld_followthrough as native
from data.plugins.dafeiyu_dialogue import fact_check, personal_actions
from data.plugins.dafeiyu_dialogue.provider_contract import NativeContexts
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for
from data.plugins.dafeiyu_dialogue.world_observation import SHANGHAI


class PrivateActions(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.plugin, self.fish, self.world = native.app(self.root)
        self.plugin.root = self.root
        self.now = datetime(2026, 12, 2, 22, 19, tzinfo=SHANGHAI)
        self.enterContext(patch.object(personal_actions, "local_now", side_effect=lambda: self.now))
        self.view = dict(time=datetime.now(SHANGHAI).isoformat(), kind='place', text='家', activities=[],
                         outfit={'id': 'wear-sweater', 'name': '粗针毛衣', 'look': '砖红色粗针毛衣'})
        self.enterContext(patch.object(fact_check, 'current_route', AsyncMock(side_effect=lambda *a, **kw: dict(self.view))))

    async def request(self, human, previous='', *, structured=True, contexts=None, minutes=None):
        event = native.Event(human)
        event.set_extra('dafeiyu_provider_json_mode', structured)
        if minutes is not None:
            event.set_extra('dafeiyu_clock_snapshot', ('turn', ({'听澜上条消息': {'距本条分钟':minutes}}, False)))
        if contexts is None:
            contexts = [{'role':'assistant', 'content':[{'type':'text', 'text':previous}]}] if previous else []
        req = NS(func_tool=native.toolset(self.world), contexts=contexts, system_prompt='')
        await fact_check.prepare(self.plugin, event, req, {'text':human})
        return event, req

    async def test_go_ahead_uses_last_offer_and_a_real_outfit_receipt(self):
        event, req = await self.request('去吧', '还没换，回来一躺就忘了。我这就起来翻衣柜，换上睡衣再躺。')
        self.assertIn('world_update', req.system_prompt)
        unsupported = '得嘞，翻出睡衣换上了，整个人松下来。'
        self.assertNotIn('换上了', await fact_check.wording(self.plugin, event, unsupported))
        self.assertNotIn('正在换', await fact_check.wording(self.plugin, event, '我正在换睡衣。'))
        later = '我还想赖两分钟，等会儿再换睡衣。'
        self.assertEqual(await fact_check.wording(self.plugin, event, later), later)
        tool = req.func_tool.get_tool('world_update')
        args = {'outfit':'wear-pajamas'}
        fact_check.observe(self.plugin, event, tool, args, native.result('换不了这件。', True))
        self.assertNotIn('换上了', await fact_check.wording(self.plugin, event, unsupported))
        fact_check.observe(self.plugin, event, tool, args, native.result('开始换上格子睡衣，2 分钟后换好。'))
        checked = await fact_check.wording(self.plugin, event, unsupported)
        self.assertIn('换', checked)
        self.assertNotIn('换上了', checked)
        self.assertEqual(await fact_check.wording(self.plugin, event, '我正在换睡衣。'), '我正在换睡衣。')
        fact_check.observe(self.plugin, event, tool, args, native.result('好的，你换上了格子棉睡衣。'))
        self.assertEqual(await fact_check.wording(self.plugin, event, unsupported), unsupported)

    async def test_private_wear_success_uses_the_same_item_and_completion_stage(self):
        event, req = await self.request("换上厚外套吧")
        tool = req.func_tool.get_tool("world_update")
        args = {"outfit":"wear-coat"}
        draft = "我穿上了厚外套。"
        for reply in ("你穿上了格子睡衣。", "你没穿上厚外套。", "你穿上了厚外套失败了。", "开始换上厚外套，2 分钟后换好。"):
            fact_check.observe(self.plugin, event, tool, args, native.result(reply))
            self.assertNotEqual(await fact_check.wording(self.plugin, event, draft), draft, reply)
        fact_check.observe(self.plugin, event, tool, args, native.result("好的，你穿上了厚外套。"))
        self.assertEqual(await fact_check.wording(self.plugin, event, draft), draft)

    async def test_sleep_query_uses_world_dates_instead_of_the_chat_clock(self):
        self.world.history = ('21:00  开始：睡觉\n22:11  完成：睡觉，睡了一觉，醒来时眼睛还有点睁不开\n'
                              '22:15  和小蓝#888当面说：22:12 我睡了，22:19 才醒。')
        event, req = await self.request('你没有在鱼世界里面睡觉')
        checked = await fact_check.wording(self.plugin, event, '睡了呀，22:12 躺下真睡了一觉，22:19 才醒。')
        self.assertIn('21:00', checked)
        self.assertIn('22:11', checked)
        self.assertNotIn('22:19', checked)
        self.assertNotIn('22:12', checked)
        self.assertNotIn('world_do', [t.name for t in req.func_tool.tools])

    async def test_sleep_command_requires_success_even_if_claims_are_empty(self):
        event, req = await self.request('好，去睡吧')
        self.assertIn('world_do', req.system_prompt)
        draft = '好，我钻进被子里啦。晚安，你也早点关灯。'
        self.assertNotIn('钻进被子里啦', await fact_check.wording(self.plugin, event, draft))
        fact_check.observe(self.plugin, event, req.func_tool.get_tool('world_do'), {'id':'sleep'},
                           native.result('好的，你开始睡觉了。'))
        self.assertEqual(await fact_check.wording(self.plugin, event, draft), draft)

    async def test_she_can_reply_to_a_new_suggestion_without_taking_the_action(self):
        for human, reply, action in (('好，去睡吧', '我不想睡，想再自己待会儿。', 'world_do'),
                                     ('换上睡衣吧', '不换，今天我喜欢这件。', 'world_update')):
            with self.subTest(human=human):
                with patch.dict(native.NAMES, {'wear-pajamas':'格子棉睡衣'}):
                    event, req = await self.request(human)
                wire = NativeContexts([{'role':'user','content':human}], 'fixture', private_chat=True, private_request=req)
                kwargs = dict(contexts=wire, func_tool=req.func_tool)
                choices = personal_actions.personal_tools(kwargs)
                self.assertEqual(choices.get('tool_choice', 'auto'), 'auto')
                self.assertIsNotNone(choices['func_tool'].get_tool(action))
                self.assertFalse(any(name == action for name, _ in self.world.log))
                self.assertEqual(await fact_check.wording(self.plugin, event, reply), reply)
                invented = '我已经钻进被窝啦。' if action == 'world_do' else '我已经换好睡衣啦。'
                self.assertNotEqual(await fact_check.wording(self.plugin, event, invented), invented)

    async def test_unrelated_assent_and_hypotheticals_do_not_authorize_writes(self):
        for human, previous in (('去吧','你先睡吧，我再看会儿书。'), ('晚安',''), ('你帮我写一段睡着的故事',''),
                                ('我去换睡衣了',''), ('去吧','我不想去换睡衣。'), ('小蓝睡了吗？',''),
                                ('你朋友几点醒的？',''), ('去吧','你说“我准备睡觉”。'), ('去换吧','我准备睡觉。')):
            with self.subTest(human=human, previous=previous):
                event, req = await self.request(human, previous)
                self.assertNotIn('WORLD_FACT_CHECK', req.system_prompt)
                draft = '困得我都快吐泡泡了。'
                self.assertEqual(await fact_check.wording(self.plugin,event,draft), draft)
        offer = {'role':'assistant', 'content':'{"reply":"我这就去睡觉。"}'}
        for contexts, minutes in (([offer, {'role':'user','content':'先聊别的'}], None), ([offer], 180)):
            _, req = await self.request('去吧', contexts=contexts, minutes=minutes)
            self.assertNotIn('WORLD_FACT_CHECK', req.system_prompt)

    async def test_real_tool_choice_can_change_or_defer_without_mutating_shared_tools(self):
        self.enterContext(patch.dict(native.NAMES, {'wear-pajamas':'格子棉睡衣'}))
        event, req = await self.request('去吧', '我这就翻衣柜换上睡衣。')
        wire = NativeContexts([{'role':'user','content':'去吧'}], 'fixture', private_chat=True, private_request=req)
        original = req.func_tool
        args = dict(contexts=wire, func_tool=original)
        choices = personal_actions.personal_tools(args)
        self.assertEqual(choices['tool_choice'], 'required')
        self.assertEqual({t.name for t in choices['func_tool'].tools}, {'world_update','world_now'})
        self.assertEqual(choices['func_tool'].get_tool('world_update').parameters['properties']['outfit']['enum'], ['wear-pajamas'])
        self.assertNotIn('enum', original.get_tool('world_update').parameters['properties']['outfit'])
        self.assertFalse(any(n == 'world_update' for n, _ in self.world.log))
        await native.call(self.plugin, event, req, 'world_update', {'outfit':'wear-pajamas'})
        self.assertEqual(self.world.changing, 'wear-pajamas')
        self.assertIn('还没换好', await fact_check.wording(self.plugin,event,'换好啦。'))
        wire.append({'role':'tool','content':'开始换'})
        self.assertIsNone(personal_actions.personal_tools(args)['func_tool'].get_tool('world_update'))
        self.world.worn = 'wear-pajamas'
        self.enterContext(patch.dict(native.LOOKS, {'wear-pajamas':'格子棉睡衣'}))
        await native.call(self.plugin, event, req, 'world_now', {})
        self.assertEqual(await fact_check.wording(self.plugin,event,'睡衣换好啦。'),'睡衣换好啦。')
        self.assertNotIn('红毛衣', await fact_check.wording(self.plugin,event,'我换上红毛衣啦。'))

    async def test_early_message_send_and_fallback_use_same_scope_and_receipts(self):
        event, req = await self.request('好，去睡吧', structured=False)
        self.plugin.reviewed = AsyncMock(side_effect=lambda event,text,audience: NS(segments=text))
        tool = NS(name='send_message_to_user')
        args = {'messages':[{'type':'plain','text':'我已经钻进被窝啦。'}, {'type':'plain','text':'你也早点关灯。'}]}
        await native.Dialogue.review_tool_message(self.plugin, event, tool, args)
        body = ''.join(m['text'] for m in args['messages'])
        self.assertNotIn('钻进被窝', body)
        self.assertIn('早点关灯', body)
        foreign = {'session':'other:GroupMessage:test', 'messages':[{'type':'plain','text':body}]}
        await native.Dialogue.review_tool_message(self.plugin, event, tool, foreign)
        self.assertEqual(foreign['messages'], [])
        self.assertIn('world_do', req.system_prompt)

    async def test_dated_start_and_delayed_system_wake_survive_restart(self):
        start = self.now.replace(hour=21, minute=0)
        wake = self.now.replace(minute=11)
        seen = self.now.replace(minute=12)
        store = self.fish.store
        store.use_key('fwr_offline_sleep_fixture', (start - timedelta(hours=1)).timestamp())
        store.ingest({'cursor':'baseline','items':[]}, set(), start.timestamp())
        event = native.Event('晚安')
        tool = native.toolset(self.world).get_tool('world_do')
        ledger = ledger_for(self.plugin)
        ledger.pending(self.plugin.context, event, tool, {'id':'sleep'}, start.timestamp())
        ledger.observe(self.plugin.context, event, tool, {'id':'sleep'},
                       '好的，你开始睡觉了。\n—— 现在 21:00 · 在家 · 在做：睡觉', False, start.timestamp()+16)
        item = {'kind':'done','text':'睡觉：睡了一觉，醒来时眼睛还有点睁不开','from':None,
                't':int(wake.timestamp()*1000), 'time':'22:11'}
        store.ingest({'cursor':'spoof','items':[dict(item, **{'from':'一只鱼#123'}), dict(item, kind='talk'),
                                               dict(item, t=int((seen.timestamp()+240)*1000))]}, set(), seen.timestamp())
        self.assertIsNone(store.last_sleep_wake())
        with patch.object(store, 'save', side_effect=OSError('fixture')), self.assertRaises(OSError):
            store.ingest({'cursor':'wake','items':[item]}, set(), seen.timestamp())
        self.assertIsNone(store.last_sleep_wake())
        store.ingest({'cursor':'wake','items':[item]}, set(), seen.timestamp())
        self.fish.store = native.StateStore(store.path, self.now.timestamp())
        del self.plugin.world_receipts
        event, _ = await self.request('你真的睡了吗？')
        body = await fact_check.wording(self.plugin,event,'22:12 躺下睡了，22:19 才醒。')
        self.assertIn('21:00', body)
        self.assertIn('22:11', body)
        self.assertNotIn('22:12', body)
        self.assertNotIn('22:19', body)
        self.fish.store.use_key('fwr_replaced', self.now.timestamp())
        self.assertIsNone(self.fish.store.last_sleep_wake())
        self.assertNotIn('22:11', await fact_check.wording(self.plugin,event,'我刚醒。'))

    async def test_active_sleep_never_uses_estimated_end_as_wake_or_starts_again(self):
        self.view['activities'] = [dict(name='睡觉', since=self.now.replace(hour=21, minute=0).isoformat(),
                                       until=self.now.replace(hour=22, minute=12).isoformat())]
        event, req = await self.request('你几点醒的？')
        body = await fact_check.wording(self.plugin,event,'我22:12醒啦。')
        self.assertIn('21:00', body)
        self.assertIn('还没醒', body)
        self.assertNotIn('22:12', body)
        _, req = await self.request('去睡吧')
        self.assertIsNone(req.func_tool.get_tool('world_do'))

    async def test_sleep_history_crosses_midnight_and_ignores_peer_quotes_and_future_rows(self):
        self.now = self.now.replace(hour=0, minute=10)
        history = {'2026-12-01':'23:03  开始：睡觉（23:03–00:20）',
                   '2026-12-02':'00:04  完成：睡觉，醒来了\n00:05  小蓝#123说：00:05 开始：睡觉\n00:20  结束：睡觉'}
        original = self.world.call_tool_with_reconnect
        async def called(tool_name, arguments, **kwargs):
            if tool_name == 'world_history':
                return native.result(history[arguments['date']])
            return await original(tool_name, arguments, **kwargs)
        self.world.call_tool_with_reconnect = called
        event, _ = await self.request('你什么时候醒的？')
        body = await fact_check.wording(self.plugin,event,'睡着了，00:20才醒。')
        self.assertIn('12月01日 23:03', body)
        self.assertIn('00:04', body)
        self.assertNotIn('00:20', body)


if __name__ == '__main__':
    main(argv=[__file__])
