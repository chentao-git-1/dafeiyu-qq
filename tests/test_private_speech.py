"""Owner-chat regressions for the fridge, bedtime and the actual provider-wire boundary."""
import asyncio
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import test_cognition as base
import test_recent_dialogue_repair as receipts
from data.plugins.dafeiyu_dialogue import provider_contract as contract
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner


class PrivateSpeech(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.fixture.NativeHooks.asyncSetUp
    asyncTearDown = base.fixture.NativeHooks.asyncTearDown
    ready = base.SingleGeneration.ready
    run_hooks = base.fixture.NativeHooks.run_hooks
    bind_fish = receipts.RecentDialogueRepair.bind_fish
    observe = receipts.RecentDialogueRepair.observe_fish_tool

    async def turn(self, human):
        self.plugin.config.update(chat_model_verification=False, response_review='off')
        event, req = await self.ready(human)
        self.bind_fish(event)
        return event, req

    async def say(self, event, text, span, source='world_do'):
        claim = dict(kind='external_action', span=span, evidence_ids=['tool:'+source])
        result = NS(completion_text=base.envelope(text,claims=[claim]), tools_call_name=[])
        with patch.object(self.plugin,'current_dialogue',return_value=self.plugin):
            await self.plugin.review_response(event,result)
        self.assertTrue(event.get_extra('dafeiyu_generation_valid'))
        return result.completion_text

    async def stock(self,event):
        for i,(code,item) in enumerate([('pork','1 份猪肉'),('egg','1 个鸡蛋'),('scallion','1 把葱')]):
            receipt=f'好的，你把 {item}放进了冰箱。冰箱放了 {8+i} 格，最多 25 格。'+'身上带着其他东西。'*19
            args={'id':'fridge-'+code}
            tool=NS(name='world_do',mcp_server_name='fish-world')
            ledger_for(self.plugin).pending(self.context,event,tool,args,time.time())
            await self.observe(event,'world_do',args,receipt)

    async def test_three_completed_items_keep_original_casual_reply(self):
        event,_=await self.turn('把容易坏的东西放进冰箱吧')
        await self.stock(event)
        span='我把猪肉、鸡蛋和葱都放进冰箱了'
        text=span+'，外头还有一把青菜。'
        self.assertEqual(await self.say(event,text,span),text)
        for colloquial in ('猪肉、鸡蛋和葱都塞进冰箱啦。','猪肉、鸡蛋和葱一起搁回冰箱里了。'):
            self.assertEqual(await self.plugin.grounded_wording(event,colloquial,final=True),colloquial)
        self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited()

    async def test_unproved_summary_recovers_only_actual_items(self):
        event,_=await self.turn('把容易坏的东西放进冰箱吧')
        await self.stock(event)
        span='冰箱里的东西我全收拾好了'
        text=await self.say(event,span+'。我先歇会儿。',span)
        for item in ('猪肉','鸡蛋','葱'):self.assertIn(item,text)
        self.assertIn('我先歇会儿',text)
        self.assertNotIn('全收拾好',text)
        self.assertNotIn('拿到确认',text)
        span='我把猪肉、鸡蛋和辣椒都放进冰箱了'
        reply=await self.plugin.grounded_wording(event,span+'。',final=True)
        self.assertRegex(reply,'冰箱存入.*猪肉.*鸡蛋')
        self.assertNotIn('辣椒',reply)
        exaggerated='我把两份猪肉放进冰箱了。'
        self.assertNotEqual(await self.plugin.grounded_wording(event,exaggerated,final=True),exaggerated)
        counted='我把一份猪肉放进冰箱了。'
        self.assertEqual(await self.plugin.grounded_wording(event,counted,final=True),counted)

    async def test_starting_a_meal_is_not_finishing_it(self):
        event,_=await self.turn('快去吃吧')
        await self.observe(event,'world_do',{'id':'eat-bread'},'好的，你开始吃面包，00:53 吃完。')
        span='这片面包我已经吃完了'
        reply=await self.say(event,span+'。你呢？',span)
        self.assertRegex(reply,'用餐.*面包.*开始吃.*你呢？')
        self.assertNotIn('吃完',reply)
        self.assertNotIn('⟦',reply)

    async def test_sleep_receipt_confirms_bedtime(self):
        event,_=await self.turn('去鱼世界床上睡觉')
        await self.observe(event,'world_do',{'id':'sleep'},'好的，你开始睡觉了。')
        span='我已经上床躺好了'
        reply=await self.say(event,span+'。晚安。',span)
        self.assertRegex(reply,'睡眠.*开始睡觉.*晚安。')
        self.assertNotIn('⟦',reply)

    async def test_offered_sleep_action_does_not_confirm_bedtime(self):
        other,_=await self.turn('准备睡了吗')
        span='我已经上床躺好了'
        await self.observe(other,'world_now',{},'现在 00:54 · 在家\n在这里能做：\n· 上床睡觉 sleep')
        self.assertEqual(await self.say(other,span+'。我也困了。',span,'world_now'),'我也困了。')

    async def test_budget_wire_receives_every_actual_ack_only_at_the_native_limit(self):
        event,req=await self.turn('把菜收进冰箱吧')
        await self.stock(event)
        req.func_tool=None
        provider=WireProvider('aliyun-bailian','deepseek-v4.1-flash',{})
        runner=NS(req=req,provider=provider,_step_budget_max=4,_step_budget_used=4)
        original=[{'role':'system','content':req.system_prompt},{'role':'user','content':contract.PRIVATE_LIMIT_NOTICE}]
        closing=ToolLoopAgentRunner._sanitize_contexts_for_provider(runner,original)
        self.assertEqual(len(closing.final_acks),3)
        wire=(await provider.text_chat(contexts=closing)).wire
        tail=wire['messages'][-1]['content']
        self.assertIn('本轮鱼世界已确认的各项操作',tail)
        self.assertLess(tail.index('1 份猪肉'),tail.index('1 个鸡蛋'))
        self.assertLess(tail.index('1 个鸡蛋'),tail.index('1 把葱'))
        self.assertEqual(original[-1]['content'],contract.PRIVATE_LIMIT_NOTICE)
        runner._step_budget_used=1
        self.assertFalse(ToolLoopAgentRunner._sanitize_contexts_for_provider(runner,original).final_acks)
        runner._step_budget_used=4
        self.context.get_registered_star('astrbot_plugin_fishworld').star_cls.store.data['key_hash']='changed'
        self.assertFalse(ToolLoopAgentRunner._sanitize_contexts_for_provider(runner,original).final_acks)

    async def test_private_cap_applies_only_to_this_run(self):
        _,req=await self.turn('把菜收起来')
        self.assertTrue(req._dafeiyu_generation_binding[3])
        class Runner:
            MAX_STEPS_REACHED_PROMPT=ToolLoopAgentRunner.MAX_STEPS_REACHED_PROMPT
            def done(self):return False
            async def step(self):
                yield self.MAX_STEPS_REACHED_PROMPT
        runner=Runner()
        runner.req=req
        runner.run_context=NS(messages=[])
        notices=[s async for s in ToolLoopAgentRunner.step_until_done(runner,1)]
        self.assertEqual(notices,[contract.PRIVATE_LIMIT_NOTICE]*2)
        self.assertEqual(runner.run_context.messages[-1].content,contract.PRIVATE_LIMIT_NOTICE)
        self.assertNotIn('MAX_STEPS_REACHED_PROMPT',vars(runner))
        req._dafeiyu_generation_binding=None
        notices=[s async for s in ToolLoopAgentRunner.step_until_done(runner,1)]
        self.assertEqual(notices, [ToolLoopAgentRunner.MAX_STEPS_REACHED_PROMPT]*2)


class WireProvider:
    def __init__(self,source,model,extra):
        self.provider_config=dict(provider_source_id=source,model=model)
        self.extra=extra

    def _finally_convert_payload(self,payload):pass
    def _apply_provider_specific_request_overrides(self,payload,extra):pass

    async def text_chat(self,**kwargs):
        payload={'messages':list(kwargs.get('contexts',[])),'model':self.provider_config['model']}
        extra=dict(self.extra)
        self._finally_convert_payload(payload)
        await asyncio.sleep(0)
        self._apply_provider_specific_request_overrides(payload,extra)
        return NS(wire={**payload,**extra},tools_call_name=[],usage=None)


class PrivateReasoningWire(unittest.IsolatedAsyncioTestCase):
    async def test_expression_follows_the_provider_that_actually_succeeded(self):
        from test_provider_rebind import primary_contexts
        owner=contract.ProviderContracts()
        self.addCleanup(owner.close)
        fallback=WireProvider('deepseek','deepseek-flash',{})
        self.assertTrue(owner.install(fallback))
        contexts=primary_contexts()
        contexts.request=NS(_dafeiyu_word_provider=object())
        await fallback.text_chat(contexts=contexts)
        self.assertIs(contexts.request._dafeiyu_word_provider,fallback)
        await fallback.text_chat(contexts=[])
        self.assertIs(contexts.request._dafeiyu_word_provider,fallback)

    async def test_scopes_and_provider_protocols(self):
        from test_provider_rebind import primary_contexts
        owner=contract.ProviderContracts()
        self.addCleanup(owner.close)
        for source,model,initial,switch in [
            ('aliyun-bailian','deepseek-v4.1-flash',{'enable_thinking':False},('enable_thinking',True)),
            ('opendesign','deepseek-v4.1-flash-1214',{'thinking':{'type':'disabled'}},('thinking',{'type':'enabled'})),
            ('deepseek','deepseek-flash',{'thinking':{'type':'disabled'}},('thinking',{'type':'enabled'}))]:
            provider=WireProvider(source,model,initial)
            self.assertTrue(owner.install(provider))
            human=primary_contexts()
            human.private_chat=True
            auto=primary_contexts()
            private,background,aux=await asyncio.gather(provider.text_chat(contexts=human),
                provider.text_chat(contexts=auto),provider.text_chat(contexts=list(human)))
            self.assertEqual(private.wire['reasoning_effort'],'low')
            self.assertEqual(private.wire[switch[0]],switch[1])
            for nonprivate in (background,aux):
                self.assertNotIn('reasoning_effort',nonprivate.wire)
                self.assertEqual(nonprivate.wire[switch[0]],initial[switch[0]])
            self.assertEqual(provider.extra,initial)
        self.assertEqual(owner.private_low_requests,3)


if __name__=='__main__':
    unittest.main(argv=[__file__])
