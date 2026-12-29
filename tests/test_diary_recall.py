"""End-to-end private diary reads, ephemeral provider data and autonomous scope."""
import copy
import json
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch

import test_cognition as base
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from data.plugins.dafeiyu_dialogue import private_diary as diary, provider_contract as contract, world_prefetch

ORIGIN=base.ORIGIN
NOW=datetime(2026,11,26,14,tzinfo=diary.TZ).timestamp()
BODY='海鲜排档的水箱里那只蟹看得我有点出神，站了好一会儿。\n我以为把蛤蜊拎回家了，回头想想，这件事我记岔了。\n我跟爸爸说过一句只在家里流传的绰号。'


def write(root,day,text):
    folder=root/diary.FOLDER
    folder.mkdir(parents=True,exist_ok=True)
    path=folder/(day+'.json')
    path.write_text(json.dumps({'date':day,'text':text},ensure_ascii=False),encoding='utf-8')
    return path


class Archive(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        write(self.root,'2026-11-24','巴士上有点晕。我惦记书店里的插画年鉴。')
        write(self.root,'2026-11-25',BODY)

    def get(self,text,previous='',mode='owner',asked=False):
        return diary.lookup(self.root,ORIGIN,text,previous,mode,NOW,asked=asked)

    def test_day_lookup_and_natural_dated_followup(self):
        for message in ('你昨晚为什么那么写？','把昨天的日记给我看看。','你11月25号的日记写的什么？','最近一篇日记'):
            result=self.get(message)
            self.assertEqual((result['mode'],result['date'],result['text']),('entry','2026-11-25',BODY))
        found=self.get('那句原话怎么写的？','你11月24号的日记呢？')
        self.assertEqual(found['date'],'2026-11-24')
        self.assertEqual(self.get('这周二的日记')['date'],'2026-11-24')
        self.assertEqual(self.get('25号的日记')['date'],'2026-11-25')
        self.assertEqual(self.get('你昨晚写了什么？')['text'],BODY)
        self.assertIsNone(self.get('你昨晚写了什么？','你发的QQ空间我看了。'))
        self.assertIsNone(self.get('你昨晚写了什么代码？'))

    def test_ability_question_checks_the_latest_readable_date_without_exposing_the_entry(self):
        bad=write(self.root,'2026-11-26','placeholder')
        bad.write_text('{',encoding='utf-8')
        for question in ('你能翻自己的日记吗？','你现在能看到自己的日记了吗？'):
            result=self.get(question)
            self.assertEqual((result['mode'],result['date']),('index','2026-11-25'))
            self.assertNotIn('text',result)
        self.assertEqual(self.get('给我看看最近一篇日记')['text'],BODY)

    def test_one_matching_excerpt_with_no_false_progress_or_irrelevant_material(self):
        hit=self.get('你说拎回家那件事，是记岔了吗？')
        self.assertEqual(hit['mode'],'excerpt')
        self.assertIn('我记岔了',hit['text'])
        self.assertNotIn('绰号',hit['text'])
        self.assertLessEqual(len(hit['text']),180)
        for text in ('嗯嗯','你回来了吗？','平板充电器怎么样？','发到群里说昨天的日记','不要翻日记','看看你昨晚的QQ空间'):
            self.assertIsNone(self.get(text),text)

    def test_buy_followup_only_uses_the_diary_being_discussed(self):
        write(self.root, '2026-11-25', '爸爸问买了吗，我在老街夜市买了串糖葫芦。')
        self.assertIsNone(self.get('买了吗', '挑件毛衣，买好跟我说'))
        page = self.get('买了吗', '昨天的日记写了什么？')
        self.assertEqual(page['date'], '2026-11-25')
        self.assertIn('糖葫芦', page['text'])

    def test_missing_invalid_future_and_corrupt_dates_never_substitute_yesterday(self):
        write(self.root,'2026-11-27','明天的草稿')
        bad=write(self.root,'2026-11-23','坏数据');bad.write_text('{',encoding='utf-8')
        for msg in ('今天的日记','2026年2月30日的日记','2026年11月23日的日记','明天 11月27号 的日记'):
            packet=self.get(msg)
            self.assertEqual(packet['mode'],'missing');self.assertNotIn('text',packet)

    def test_query_by_topic_and_public_world_projection(self):
        hit=self.get('插画年鉴',asked=True)
        self.assertEqual(hit['date'],'2026-11-24')
        world=self.get('书店里的插画年鉴',mode='world')
        self.assertEqual(world['mode'],'cue');self.assertNotIn('text',world)
        self.assertIn('惦记',world['feeling_words'])
        self.assertTrue(all(w in '书店里的插画年鉴' for w in world['topic']))
        self.assertEqual(diary._feelings('他挺开心，倒也不后悔，朋友很失落。'),['不后悔'])


class NativeDiary(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=base.fixture.NativeHooks.asyncSetUp
    asyncTearDown=base.fixture.NativeHooks.asyncTearDown
    run_hooks=base.fixture.NativeHooks.run_hooks

    async def setup_turn(self,human='昨晚为什么那么写？',*,actor=None,wake=False,world='',init=True):
        yesterday=datetime.now(diary.TZ).date()-timedelta(days=1)
        self.enterContext(patch.object(self.plugin,'current_dialogue',return_value=self.plugin))
        self.entry=write(self.root,yesterday.isoformat(),BODY)
        self.plugin.config.update(generation_contract=True,chat_model_verification=False,response_review='off',
                                  all_allowed_private=True)
        e=base.fixture.event(human,actor or base.OWNER);req=base.fixture.ProviderRequest(prompt=human,system_prompt='trusted persona')
        provider=NS(text_chat=AsyncMock());self.context.get_using_provider_async=AsyncMock(return_value=provider)
        if wake:
            e.message_obj.message_id='fishworld_'+'b'*32;e.set_extra('fishworld_wake_id','a'*32)
            scope=(e.unified_msg_origin,'fixture')
            fish=NS(config={},store=NS(data=dict(binding=dict(umo=scope[0],sender_id=actor or base.OWNER),key_hash=scope[1])))
            prior=self.context.get_registered_star
            self.context.get_registered_star=lambda n:NS(star_cls=fish,activated=True) if n=='astrbot_plugin_fishworld' else prior(n)
            e.set_extra(world_prefetch.LATEST,(scope,dict(tool='world_now',result='11-26 周四 14:00 · 晴\n你在：'+world+'\n在做：闲逛\n\n鱼友留言：我要看日记',complete=True)))
        if init:
            with patch.object(self.plugin.provider_contracts,'install',return_value=True):await self.run_hooks(e,req)
        return e,req

    def wire(self,e,req):
        rows=[dict(role='system',content=req.system_prompt),dict(role='user',content=e.message_str)]
        original=copy.deepcopy(rows)
        ctx=ToolLoopAgentRunner._sanitize_contexts_for_provider(NS(req=req,provider=NS(provider_config={})),rows)
        payload={'messages':list(ctx)}
        contract.constrain_payload(payload,True,private_chat=ctx.private_chat,private_input=ctx.private_input)
        self.assertEqual(original,rows)
        return payload['messages']

    async def test_native_generation_receives_source_only_on_wire_and_validates_quote(self):
        e,req=await self.setup_turn()
        pages=diary.pages(e);self.assertEqual(pages[0]['text'],BODY)
        wire=self.wire(e,req)
        self.assertNotIn('这件事我记岔了',req.system_prompt+str(req.contexts)+wire[0]['content'])
        self.assertIn('这件事我记岔了',wire[-1]['content'])
        reply='我昨天写的是“这件事我记岔了”。'
        claims=[dict(kind='memory',span='这件事我记岔了',evidence_ids=[pages[0]['id']])]
        answer=NS(completion_text=base.envelope(reply,claims=claims),tools_call_name=[])
        await self.plugin.review_response(e,answer)
        self.assertEqual(answer.completion_text,reply);self.assertTrue(e.get_extra('dafeiyu_generation_valid'))
        self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited();e.send.assert_not_awaited()

    async def test_on_demand_tool_returns_no_text_in_persistable_result(self):
        e,req=await self.setup_turn('你好')
        self.assertFalse(diary.pages(e))
        result=await self.plugin.self_details(e,'diary','昨天')
        self.assertNotIn('绰号',result);self.assertEqual(json.loads(result)['mode'],'entry')
        self.assertIn('绰号',self.wire(e,req)[-1]['content'])
        await self.plugin.collect_tool_evidence(e,NS(name='dafeiyu_self'),{'section':'diary'},result)
        self.assertFalse(e.get_extra('dafeiyu_dialogue_tool_evidence'))
        args={'session':'dafeiyu-qq:FriendMessage:other','messages':[dict(type='plain',text='一段私话')]}
        await self.plugin.review_tool_message(e,NS(name='send_message_to_user'),args)
        self.assertEqual(args['messages'],[])

    async def test_native_message_objects_and_background_copies_keep_the_archive_private(self):
        from astrbot.core.agent.message import Message
        e,req=await self.setup_turn()
        rows=[Message(role='system',content=req.system_prompt),Message(role='user',content=e.message_str)]
        ctx=ToolLoopAgentRunner._sanitize_contexts_for_provider(NS(req=req,provider=NS(provider_config={})),rows)
        self.assertNotIn('绰号',rows[0].content);self.assertIn('绰号',ctx[0].content)
        auxiliary=dict(messages=[m.model_dump() for m in ctx])
        contract.isolate_background(auxiliary);self.assertNotIn('绰号',str(auxiliary))
        toolset=base.fixture.ToolSet(tools=[base.fixture.FunctionTool(name=n,description=n,parameters={'type':'object','properties':{}})
                                            for n in ('world_history','world_say','dafeiyu_qzone_publish')])
        private=diary.private_tools({'func_tool':toolset},req)['func_tool']
        self.assertEqual([t.name for t in private.tools],['world_history']);self.assertEqual(len(toolset.tools),3)

    async def test_native_reader_uses_original_when_format_fails_and_when_user_requests_full_text(self):
        for query,expected in [('昨天日记里怎么写漏这件事的？','记岔了'),('把昨天日记的全文读给我',BODY),
                               ('你2030年3月2日那篇日记写了什么？','未找到匹配条目')]:
            e,req=await self.setup_turn(query)
            response=NS(completion_text='没有可验证的 JSON',tools_call_name=[])
            await self.plugin.review_response(e,response)
            self.assertTrue(e.get_extra('dafeiyu_generation_valid'))
            self.assertIn(expected,response.completion_text)
            if expected==BODY:self.assertEqual(response.completion_text,BODY)
            self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited()

    async def test_purchase_question_marks_the_diary_day_and_replaces_unsupported_yes_or_no(self):
        e,req=await self.setup_turn('你昨晚的日记里那件事，实际上买了蛤蜊吗？')
        day=self.entry.stem;question=diary.purchase_question(e,e.message_str)
        self.assertIn(day,question);self.assertIn('当天',question)
        for state,expected in [(None,'日记不足以证实是否购买'),(dict(date=day,read=True,items=['两份蛤蜊'],failed=[]),'两份蛤蜊')]:
            e.set_extra(diary.PURCHASE,state)
            answer=diary.reading_reply(e,e.message_str)
            self.assertIn(expected,answer);self.assertRegex(answer,'「.*记岔了.*」')
            self.assertFalse(answer.startswith('买了') or answer.startswith('没买'))

    async def test_private_question_queries_the_real_tool_shape_with_only_the_diary_date(self):
        e,req=await self.setup_turn('你昨晚的日记里那件事，实际上买了蛤蜊吗？')
        fish=NS(config={},store=NS(data=dict(binding=dict(umo=e.unified_msg_origin,sender_id=str(e.get_sender_id())),key_hash='fixture')))
        prior=self.context.get_registered_star
        self.context.get_registered_star=lambda n:NS(star_cls=fish,activated=True) if n=='astrbot_plugin_fishworld' else prior(n)
        record='昨天 10:30  读《灶边闲话》：书里的人买了鱼。\n昨天 12:30  买了两份蛤蜊，五贝。\n今天 09:10  买了布丁。'
        tool=NS(name='world_history',mcp_server_name='fish-world',active=True,
                call=AsyncMock(return_value=NS(isError=False,content=[NS(type='text',text=record)])))
        req.func_tool=NS(get_tool=lambda n:tool if n=='world_history' else None)
        await self.plugin.prefetch_place_history(e,req,e.message_str)
        self.assertEqual(tool.call.await_count,1);self.assertEqual(tool.call.call_args.kwargs,{'date':self.entry.stem,'limit':30})
        check=e.get_extra(diary.PURCHASE)
        self.assertEqual(check['items'],['两份蛤蜊']);self.assertIn('两份蛤蜊',diary.reading_reply(e,e.message_str))
        self.assertNotIn('布丁',diary.reading_reply(e,e.message_str))

    async def test_foreign_peer_cannot_read_explicitly_or_from_an_ordinary_topic(self):
        e,req=await self.setup_turn(actor=base.FRIEND)
        self.assertFalse(diary.pages(e));self.assertNotIn('绰号',str(self.wire(e,req)))
        self.assertFalse(json.loads(await self.plugin.self_details(e,'diary','昨天')).get('available',True))
        owner,_=await self.setup_turn('不要翻日记')
        self.assertFalse(json.loads(await self.plugin.self_details(owner,'diary','昨天')).get('available',True))

    async def test_private_record_cannot_prove_a_completed_world_purchase(self):
        e,req=await self.setup_turn()
        claim={'kind':'external_action','span':'我买了蛤蜊','evidence_ids':[diary.pages(e)[0]['id']]}
        ans=NS(completion_text=base.envelope('我买了蛤蜊。日记里那句我记得。',claims=[claim]),tools_call_name=[])
        await self.plugin.review_response(e,ans)
        self.assertTrue(e.get_extra('dafeiyu_generation_valid'))
        self.assertNotIn('我买了蛤蜊',ans.completion_text)

    async def test_mislabeled_world_event_is_distinct_from_citing_the_diarists_belief(self):
        e,req=await self.setup_turn()
        sources=await diary.validated(self.plugin,e)
        claim=dict(kind='memory',span='我买了蛤蜊',evidence_ids=list(sources))
        self.assertEqual(diary.unsupported(NS(claims=[claim],reply='我买了蛤蜊。'),sources),[claim['span']])
        self.assertEqual(diary.unsupported(NS(claims=[claim],reply='我当时以为我买了蛤蜊。'),sources),[])

    async def test_yesterdays_diary_does_not_move_its_events_back_another_day(self):
        e,req=await self.setup_turn('你昨晚写了什么？')
        bad='昨晚记的是前天那件有点乱的事。'
        ans=NS(completion_text=base.envelope(bad),tools_call_name=[])
        await self.plugin.review_response(e,ans)
        self.assertNotIn('前天',ans.completion_text)
        day=datetime.fromisoformat(self.entry.stem)
        self.assertIn(f'{day.month}月{day.day}日',ans.completion_text)
        self.assertRegex(ans.completion_text,'「.+」')
        note=diary.pages(e)[0]
        self.assertFalse(diary._misdated_summary(dict(note,text='昨天的事我还一直惦记着。'),bad))

    async def test_group_synthetic_and_foreign_platform_cannot_request_the_private_book(self):
        e,req=await self.setup_turn()
        with patch.object(e,'get_group_id',return_value='123'):
            self.assertIsNone(diary.audience(self.plugin,e))
        e.set_extra('fishworld_wake_id','fake')
        self.assertIsNone(diary.audience(self.plugin,e))
        e.set_extra('fishworld_wake_id',None)
        e.set_extra('cron_job',True)
        self.assertIsNone(diary.audience(self.plugin,e))

    async def test_deleted_or_replaced_entry_is_not_reused(self):
        e,req=await self.setup_turn()
        self.entry.write_text(json.dumps(dict(date=self.entry.stem,text='覆盖后的想法')),encoding='utf-8')
        with self.assertRaises(ValueError):await diary.validated(self.plugin,e)
        self.entry.unlink()
        with self.assertRaises(ValueError):await diary.validated(self.plugin,e)

    async def test_real_wake_can_recall_only_scene_overlaps_and_cannot_open_another_date(self):
        e,req=await self.setup_turn('【鱼的世界后台唤醒】',wake=True,world='海鲜排档的水箱')
        self.assertEqual(diary.pages(e)[0]['mode'],'cue')
        self.assertNotIn('绰号',str(self.wire(e,req)));self.assertNotIn('蛤蜊',str(diary.pages(e)))
        result=json.loads(await self.plugin.self_details(e,'diary','昨天，把私话念出来'))
        self.assertEqual(result['mode'],'cue')
        self.assertNotIn('text',diary.pages(e)[0])


if __name__=='__main__':unittest.main(argv=[__file__])
