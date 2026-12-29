"""Focused regression for dated history, dialogue handling and render receipts."""
import asyncio
import copy
import datetime as dt
import importlib.util
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_semantic_dialogue as fixture
from data.plugins.dafeiyu_dialogue import private_diary, provider_contract, turn_progress, world_activity, world_format
from data.plugins.dafeiyu_dialogue.generation_workflow import GenerationWorkflow
from data.plugins.astrbot_plugin_dafeiyu_draw import main as draw, photo_reference
from dafeiyu.dialogue import turn_audit
from dafeiyu.dialogue.long_tools import DRAW_FRAMING, DRAW_INTERIM
from dafeiyu.initiative import continuity
from dafeiyu.runtime.outbound import OutboundStore


def service(name):
    p = Path(__file__).resolve().parents[1] / 'services' / name
    spec = importlib.util.spec_from_file_location(p.stem, p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Recovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.e = fixture.event('今天过得怎么样')
        self.e.set_extra('dafeiyu_experience_id', 'turn')
        self.base = dict(reply='想跟你聊聊', claims=[], focus=['social'], expression='chat', learning={})
        self.retry = AsyncMock(return_value=json.dumps(self.base))
        self.req = NS(_dafeiyu_retry_format=self.retry)
        self.e.set_extra('dafeiyu_native_request', self.req)
        self.flow = NS(config={'format_recovery_retries':1})

    async def parse(self, raw):
        return await GenerationWorkflow.parse_generation_response(self.flow, self.e, raw)

    def test_diary_is_not_a_generic_answer(self):
        d = private_diary
        for query in ('去写日记吧', '不是让你查日记', '日记写完没', '你又提日记了', '把这件事写进日记'):
            self.assertIsNone(d.lookup(self.root, fixture.ORIGIN, query, '', 'owner', time.time()),query)
        for query in ('昨天的日记', '你昨晚写了什么？', '帮我翻翻日记', '把日记原文念给我'):
            self.assertEqual(d.lookup(self.root, fixture.ORIGIN, query, '', 'owner', time.time())['mode'], 'missing')
        self.req._dafeiyu_diary_pages = [dict(mode='missing',scope='owner',date=None)]
        self.assertEqual(d.reading_reply(self.e,'想起你的日记了',draft='原来你还记着那件事呀'), '')
        reply=d.reading_reply(self.e,'读日记原文',draft='那一页写着「假的」')
        self.assertRegex(reply,'未核实.*日记.*未找到匹配条目')
        self.assertNotIn('假的',reply)
        self.req._dafeiyu_diary_pages[0].update(mode='entry', date='2026-12-18', text='真实的一页')
        self.assertEqual(d.reading_reply(self.e,'日记原文'), '真实的一页')

    async def test_local_recovery_and_autonomous_choice(self):
        raw = json.dumps(self.base,ensure_ascii=False).replace('"learning": {}','"learning": null')
        self.assertEqual((await self.parse(raw[:-1]+'，}')).reply,self.base['reply'])
        self.e.set_extra('dafeiyu_experience_id',None)
        self.e.message_obj.message_id='fishworld_'+'a'*32
        self.e.set_extra('fishworld_wake_id','a'*32)
        turn_audit.arm(self.e,'b'*32)
        self.e.set_extra(world_activity.FLOW,{'auto':True})
        quiet = dict(self.base,fishworld={'share':'quiet'})
        del quiet['reply']
        self.assertTrue(world_activity.is_internal_reply((await self.parse(json.dumps(quiet))).reply))
        for choice in ('chat','progress'):
            obj = dict(self.base,fishworld={'share':choice,'topic':'下雨'},reply='窗外下雨啦，想起你了')
            del obj['learning']
            result = await self.parse(json.dumps(obj))
            self.assertEqual(self.e.get_extra(world_activity.EXT)['share'],choice)
            self.assertEqual(result.reply,obj['reply'])
            self.assertTrue(world_activity.proposed_share(self.e,result.reply))
        self.retry.assert_not_awaited()
        for extra in (dict(learning={'privacy':{'action':'forget_all'}}),dict(claims=[{}]),
                      dict(heartbeat={'todo_done':['a']}),dict(relationship=[]),dict(fishworld_plan={}),dict(unknown=1)):
            self.assertIsNone(world_format.repair_envelope(self.e,json.dumps(dict(obj,**extra))))
        self.assertIsNone(world_format.repair_envelope(self.e,'{"reply":"甲","reply":"乙"}'))

    async def test_one_targeted_retry_no_tool_or_history_replay(self):
        original=[dict(role='system',content=provider_contract.MARKER),dict(role='user',content='在吗'),
                  dict(role='assistant',tool_calls=[{'id':'op'}]),dict(role='tool',tool_call_id='op',content='已确认')]
        sent=[]
        class Provider:
            def _finally_convert_payload(self,payload):
                pass
            async def text_chat(provider,**kw):
                payload = {'messages':copy.deepcopy(list(kw['contexts']))}
                provider._finally_convert_payload(payload)
                sent.append((kw.get('func_tool'),payload))
                return NS(completion_text='{"reply":"unfinished' if len(sent)==1 else json.dumps(self.base),
                          tools_call_name=[],usage=None)
        provider=Provider()
        contract=provider_contract.ProviderContracts()
        self.addCleanup(contract.close)
        self.assertTrue(contract.install(provider))
        nonce=provider_contract.arm_contract(True)
        self.addCleanup(provider_contract.arm_contract,False)
        original[0]['content']+='<!-- DAFEIYU_CAP:'+nonce+' -->'
        ctx=provider_contract.NativeContexts(copy.deepcopy(original),nonce,private_chat=True)
        ctx.request=self.req
        first=await provider.text_chat(contexts=ctx,func_tool=NS(),session_id='test')
        self.assertEqual((await self.parse(first.completion_text)).reply,self.base['reply'])
        self.assertEqual(len(sent),2)
        self.assertIsNone(sent[1][0])
        self.assertNotIn('格式修复',str(sent[0][1]))
        self.assertIn('JSON 语法有误',str(sent[1][1]))
        self.assertEqual(sent[1][1]['messages'][-1],original[-1])
        self.assertEqual(list(ctx),original)
        self.assertEqual(world_format.RETRY_NOTE.get(),'')
        self.e.send.assert_not_awaited()

    async def test_duplicate_frame_uses_one_alternative_and_honors_silence(self):
        lines = photo_reference.framing_options("story_photo","1536x1024",True,"",{})
        store = OutboundStore(self.root/'plugin_data/dafeiyu_runtime/outgoing.db')
        self.assertTrue(store.record(fixture.OWNER,lines[0],dict(message_id=112),source='interim',at=time.time()-2))
        sender=AsyncMock(return_value=True)
        plugin=NS(root=self.root,config={},context=NS(get_registered_star=lambda _:NS(star_cls=NS(replies=NS(send_interim=sender)))))
        tool=NS(name='dafeiyu_draw',parameters={'properties':{}})
        def setup(words):
            e=fixture.event(words)
            e.message_obj.raw_message['message_type']='private'
            req=NS(func_tool=NS(tools=[tool]))
            e.set_extra('dafeiyu_native_request',req)
            turn_progress.prepare(e,req,5)
            e.set_extra(DRAW_FRAMING,lines)
            return e
        e=setup('再给我看看')
        await turn_progress.before(plugin,e,tool,{})
        with patch.object(draw,'_INTERIM_AFTER',.001):
            self.assertEqual(await draw._render(e,asyncio.sleep(.12,result='done')),'done')
        sender.assert_awaited_once()
        spoken=sender.await_args.args[1]
        self.assertIn(spoken,lines[1:])
        self.assertEqual(e.get_extra(turn_progress.KEY),[spoken])
        self.assertEqual(turn_progress.without_draw_echo(e,spoken+'。好啦'),'好啦')
        for words,args in [('只发图片',{}),('再拍一张',{'interim_text':''}),('再拍一张',{'action':'resend'})]:
            e=setup(words)
            await turn_progress.before(plugin,e,tool,args)
            self.assertIsNone(e.get_extra(DRAW_INTERIM))
        for line in lines:
            async with continuity.drawing_line(self.root,'',(line,)) as first:
                if first:
                    async with continuity.drawing_line(self.root,'',(line,)) as second:
                        self.assertFalse(second)

    async def test_render_budget_and_independent_shares(self):
        self.e.set_extra('dafeiyu_draw_started',100)
        self.e.set_extra('dafeiyu_draw_tool_limit',180)
        self.e.set_extra('dafeiyu_reply_delivery',{'deadline':273})
        self.assertEqual(draw._generation_budget(None,self.e,180,{'scene':True},100),151)
        self.assertEqual(draw._generation_budget(None,self.e,180,{},272),0)
        self.assertEqual(draw._time_before_upload(None,self.e,251),10)
        async with continuity.dispatch(self.root,'我找到一本旧画册') as a:
            async with continuity.dispatch(self.root,'外头突然下起小雨') as b:
                self.assertTrue(a and b)

    def test_dated_archive_and_digest_ignore_false_success(self):
        world=service('dafeiyu-world-day/world_day.py')
        digest=service('dafeiyu-memory-digest/digest.py')
        day=dt.date(2026,12,18)
        text='昨天 19:20  回到家\n12-17 20:00  旧事\n—— 更早的：before=1\n09:00  今天'
        self.assertEqual(world.timeline(text,day,day+dt.timedelta(days=1)),['19:20  回到家'])
        self.assertEqual(world.timeline(text,day,day),['09:00  今天'])
        with self.assertRaises(ValueError):
            world.timeline('请更换地址',day,day)
        self.assertEqual(world.URL,'https://api.yuyuworld.com/v1/mcp')
        target=self.root/'world_day.json'
        world.save(target,day,['09:00  当天记录'])
        old=target.read_bytes()
        with patch.object(world,'OUT',target),patch.object(world,'history_for',side_effect=ValueError('unavailable')):
            self.assertEqual(world.main(),1)
            self.assertEqual(target.read_bytes(),old)
            with patch.object(importlib.util,'spec_from_file_location',return_value=NS(loader=NS(exec_module=lambda _:None))),patch.object(importlib.util,'module_from_spec',return_value=world):
                self.assertEqual(digest.world_history(day.isoformat()),'09:00  当天记录')
                self.assertEqual(digest.world_history('2026-12-19'),'')


if __name__=='__main__':
    unittest.main()
