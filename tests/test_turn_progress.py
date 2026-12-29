import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import data.plugins

data.plugins.__path__.append(str(Path(sys.argv.pop(1))))
from data.plugins.dafeiyu_dialogue import turn_progress
from data.plugins.dafeiyu_dialogue.generation_workflow import GenerationWorkflow
from dafeiyu.dialogue.generation import empty_learning


class Event:
    unified_msg_origin = 'dafeiyu-qq:FriendMessage:7000000001'
    def __init__(self):
        self.values = {}
        self.message_obj = NS(raw_message={'post_type':'message','message_type':'private'})
        self.message_str = '给我看看你画的海边'
    def is_stopped(self):
        return False
    def get_extra(self, k, default=None):
        return self.values.get(k, default)
    def set_extra(self, k, v):
        self.values[k] = v


class Progress(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.event = Event()
        self.order = []
        async def send(event, text):
            self.order.append(text)
            return True
        runtime = NS(star_cls=NS(replies=NS(send_interim=send)))
        self.plugin = NS(config={}, context=NS(get_registered_star=lambda name:runtime))
        self.tool = NS(name='dafeiyu_draw', parameters={'properties':{}})
        self.req = NS(func_tool=NS(tools=[self.tool]))
        self.event.set_extra('dafeiyu_native_request', self.req)
        turn_progress.prepare(self.event, self.req, 5)

    async def test_confirmed_before_media_and_failure_context(self):
        args = {'interim_text':'我先调个颜色'}
        await turn_progress.before(self.plugin,self.event,self.tool,args)
        self.assertFalse(self.order)
        await self.event.get_extra(turn_progress.DRAW_INTERIM)(self.event)
        self.order.append('tool failed')
        self.assertEqual(self.order,['我先调个颜色','tool failed'])
        self.assertEqual(args,{})
        original=[{'role':'tool','tool_call_id':'draw','content':'tool failed'}]
        projected=turn_progress.project(original,self.req)
        self.assertIn(self.order[0],projected[0]['content'])
        self.assertIn('tool failed',projected[0]['content'])
        self.assertEqual(original[0]['content'],'tool failed')
        context=NS(messages=[])
        turn_progress.save(self.event,context)
        turn_progress.save(self.event,context)
        self.assertEqual([m.content for m in context.messages],self.order[:1])

    async def test_empty_or_exact_threshold_is_silent(self):
        for threshold,text in [(5,'  '),(30,'好呀'),(-1,'好呀')]:
            self.plugin.config['interim_min_expected_seconds']=threshold
            await turn_progress.before(self.plugin,self.event,self.tool,{'interim_text':text})
        self.assertFalse(self.order)
        self.assertNotIn('interim_text',self.tool.parameters['properties'])
        self.assertIn('interim_text',self.req.func_tool.tools[0].parameters['properties'])

    async def test_unconfirmed_text_never_becomes_history(self):
        self.plugin.context.get_registered_star=lambda _:NS(star_cls=NS(replies=NS(send_interim=AsyncMock(return_value=False))))
        await turn_progress.before(self.plugin,self.event,self.tool,{'interim_text':'我先调个颜色'})
        await self.event.get_extra(turn_progress.DRAW_INTERIM)(self.event)
        self.assertEqual(turn_progress.project([],self.req),[])

    async def test_format_retries_stop_at_budget_and_zero_preserves_legacy(self):
        self.plugin.natural=lambda:NS(input_snapshot=lambda _:dict(text='普通消息'))
        for budget in (0,1,3):
            self.event.values.pop('dafeiyu_format_retries',None)
            self.plugin.config['format_recovery_retries']=budget
            self.req._dafeiyu_retry_format=AsyncMock(return_value='bad')
            with self.assertRaises(ValueError):
                await GenerationWorkflow.parse_generation_response(self.plugin,self.event,'bad')
            self.assertEqual(self.req._dafeiyu_retry_format.await_count,budget)

    async def test_retry_reuses_native_final_context_without_replaying_tools(self):
        from data.plugins.dafeiyu_dialogue import provider_contract as contract
        calls=[]
        class Provider:
            def _finally_convert_payload(self,payload):
                pass
            async def text_chat(self, **kwargs):
                calls.append(kwargs)
                return NS(completion_text='draft' if len(calls)==1 else 'fixed',usage=None,tools_call_name=[])
        provider=Provider()
        owner=contract.ProviderContracts()
        self.addCleanup(owner.close)
        self.assertTrue(owner.install(provider))
        nonce=contract.arm_contract(True)
        self.addCleanup(contract.arm_contract,False)
        messages=contract.NativeContexts([
            {'role':'system','content':contract.MARKER+'<!-- DAFEIYU_CAP:'+nonce+' -->'},
            {'role':'user','content':'我的画呢'},
            {'role':'tool','tool_call_id':'1','content':'工具失败，过渡语已送达'}
        ],nonce)
        messages.request=self.req
        await provider.text_chat(contexts=messages,func_tool=NS(),session_id='synthetic')
        self.assertEqual(await self.req._dafeiyu_retry_format(),'fixed')
        self.assertIs(calls[0]['contexts'],calls[1]['contexts'])
        self.assertIsNone(calls[1]['func_tool'])
        self.assertEqual(calls[1]['session_id'],'synthetic')

    async def test_valid_retry_finishes_without_another_call(self):
        draft=json.dumps(dict(focus=['social'],claims=[],learning=empty_learning(),expression='neutral',reply='雨停啦'))
        self.req._dafeiyu_retry_format=AsyncMock(return_value=draft)
        generated=await GenerationWorkflow.parse_generation_response(self.plugin,self.event,'bad')
        self.assertEqual(generated.reply,'雨停啦')
        self.req._dafeiyu_retry_format.assert_awaited_once()


if __name__=='__main__':
    unittest.main()
