"""Run native decoration and QQ sending with captured OneBot calls; no external services."""
import asyncio
from contextlib import asynccontextmanager
import copy
import importlib
import inspect
import json
import re
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock,Mock,patch

import test_cognition as base
f=base.fixture
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.agent.message import Message
from astrbot.core.message.components import Plain,Record
from astrbot.core.message.message_event_result import ResultContentType
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import AiocqhttpMessageEvent
from data.plugins.dafeiyu_runtime.reliability import ReplyReliability
from data.plugins.dafeiyu_runtime.main import DafeiyuRuntime
from dafeiyu.dialogue.bubbles import INTERRUPTIBLE_TAIL, OWNER_BUBBLES, reply_text
from dafeiyu.runtime.flow import ChatFlow
from data.plugins.dafeiyu_companion.main import Companion
voice=importlib.import_module('data.plugins.astrbot_plugin_dafeiyu_voice_request.main')
decorate=importlib.import_module('astrbot.core.pipeline.result_decorate.stage')
respond=importlib.import_module('astrbot.core.pipeline.respond.stage')


async def run_stage(stage,event):
    result=stage.process(event)
    if inspect.isasyncgen(result):
        async for _ in result:pass
    else:await result


class NativeTextDelivery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.config=copy.deepcopy(DEFAULT_CONFIG)
        self.config['platform_settings']['id_whitelist']=[f.OWNER,'dafeiyu-qq:GroupMessage:7000000101']
        self.config['platform_settings']['enable_id_white_list']=True
        self.config['platform_settings']['reply_with_quote']=False
        self.config['platform_settings']['reply_with_mention']=False
        self.config['platform_settings']['segmented_reply'].update(enable=True,only_llm_result=True,
            split_mode='regex',regex=r'.*?[。？！~…\r\n]+|.+$',words_count_threshold=150,interval='0,0')
        self.config['provider_tts_settings'].update(enable=True,trigger_probability=1,dual_output=False)
        self.config['t2i']=False
        self.tts=NS(get_audio=AsyncMock(return_value='/tmp/synthetic.wav'))
        self.service=NS(get_config=lambda *args:self.config,get_using_tts_provider_async=AsyncMock(return_value=self.tts))
        self.ctx=NS(astrbot_config=self.config,plugin_manager=NS(context=self.service))
        self.original_check=AsyncMock(return_value=True)
        self.check_patch=patch.object(voice.SessionServiceManager,'should_process_tts_request',new=self.original_check)
        self.check_patch.start();self.addCleanup(self.check_patch.stop)
        self.original_decorator = decorate.ResultDecorateStage.process
        self.v=voice.DafeiyuVoiceRequest(self.service);await self.v.initialize();self.addAsyncCleanup(self.v.terminate)
        async def voice_hook(event):
            await self.v.honor_delivery(event)
            self.before_native_type = event.get_result().result_content_type
        handler = NS(handler=voice_hook, handler_module_path='voice-fixture', handler_name='honor_delivery')
        self.enterContext(patch.dict(decorate.star_map, {'voice-fixture':NS(name='voice-fixture')}))
        self.handlers=patch.object(decorate.star_handlers_registry,'get_handlers_by_event_type',return_value=[handler])
        self.handlers.start();self.addCleanup(self.handlers.stop)
        self.after=AsyncMock(return_value=False)
        self.after_patch=patch.object(respond,'call_event_hook',new=self.after)
        self.after_patch.start();self.addCleanup(self.after_patch.stop)
        self.metric_patch=patch('astrbot.core.platform.astr_message_event.Metric.upload',new=AsyncMock())
        self.metric_patch.start();self.addCleanup(self.metric_patch.stop)
        self.reliability = ReplyReliability(AiocqhttpMessageEvent.send)
        self.enterContext(patch.object(respond.RespondStage, 'process',
            self.reliability.pacing.wrap_responder(respond.RespondStage.process)))

    async def deliver(self,mode='text',failure=False,group=False,body='我刚写了两句小诗。\n\n想留一点没说满的余味。',reviewed=None,
                      *,event=None,send_effect=None):
        self.v._intent=lambda event:mode
        self.tts.get_audio.side_effect=RuntimeError('synthetic synthesis failure') if failure else None
        message=f.event('你最近在做什么').message_obj
        if group:
            message.type=MessageType.GROUP_MESSAGE;message.group_id='7000000101';message.session_id=message.group_id
            self.config['platform_settings']['reply_with_quote']=True
            self.config['platform_settings']['reply_with_mention']=True
        bot=NS(send_private_msg=AsyncMock(side_effect=send_effect),send_group_msg=AsyncMock())
        if event is None:
            event=AiocqhttpMessageEvent('你最近在做什么',message,PlatformMetadata('aiocqhttp','test','dafeiyu-qq'),
                message.group_id if group else f.OWNER,bot)
        else:
            event.bot=bot
        if reviewed is not None:event.set_extra('dafeiyu_generation_final_text',reviewed)
        chunks=body if isinstance(body,list) else [body]
        event.set_result(event.chain_result([Plain(part) for part in chunks]).set_result_content_type(ResultContentType.LLM_RESULT))
        async def send(chain):return await self.reliability.send(event,chain)
        event.send=send
        self.decorator=decorate.ResultDecorateStage();await self.decorator.initialize(self.ctx)
        self.responder=respond.RespondStage();await self.responder.initialize(self.ctx)
        with patch.object(Record,'convert_to_base64',new=AsyncMock(return_value='YXVkaW8=')):
            await run_stage(self.decorator,event);await run_stage(self.responder,event)
        return event,bot

    async def test_text_reaches_two_distinct_qq_calls_with_receipts_and_one_after_send_hook(self):
        event,bot=await self.deliver()
        self.tts.get_audio.assert_not_awaited()
        self.assertEqual(self.before_native_type,ResultContentType.LLM_RESULT)
        self.assertEqual(bot.send_private_msg.await_count,2)
        texts=[''.join(p['data']['text'] for p in c.kwargs['message'] if p['type']=='text') for c in bot.send_private_msg.await_args_list]
        self.assertEqual(texts,['我刚写了两句小诗。','想留一点没说满的余味。'])
        receipts=event.get_extra('dafeiyu_confirmed_delivery');self.assertEqual([r['text'] for r in receipts],texts)
        self.after.assert_awaited_once()

    async def test_speech_failure_falls_back_to_two_text_bubbles_without_a_second_synthesis(self):
        event,bot=await self.deliver(mode='voice',failure=True)
        self.tts.get_audio.assert_awaited_once()
        self.assertEqual(self.before_native_type,ResultContentType.LLM_RESULT)
        self.assertTrue(event.get_extra('_dafeiyu_skip_native_tts'))
        self.assertEqual(bot.send_private_msg.await_count,2)

    async def test_successful_voice_stays_one_audio_message(self):
        event,bot=await self.deliver(mode='voice')
        self.tts.get_audio.assert_awaited_once();self.assertEqual(bot.send_private_msg.await_count,1)
        parts=bot.send_private_msg.await_args.kwargs['message']
        self.assertEqual(sum(p['type']=='record' for p in parts),1)
        self.assertEqual(self.before_native_type,ResultContentType.GENERAL_RESULT)
        self.assertEqual(event.get_extra('dafeiyu_confirmed_delivery')[0]['media_types'],['audio'])

    async def test_split_voice_keeps_reviewed_pause_only_for_the_same_words(self):
        final='还有点委屈。\n\n你回来啦。'
        await self.deliver(mode='voice',body=['还有点委屈。','你回来啦。'],reviewed=final)
        self.tts.get_audio.assert_awaited_with(final)
        await self.deliver(mode='voice',body=['我好多了。','你回来啦。'],reviewed=final)
        self.tts.get_audio.assert_awaited_with('我好多了。 你回来啦。')

    async def test_short_code_block_preserves_format_as_one_message(self):
        body='```python\nprint("第一句。")\nprint("第二句。")\n```'
        event,bot=await self.deliver(body=body)
        self.tts.get_audio.assert_not_awaited();self.assertEqual(bot.send_private_msg.await_count,1)
        self.assertEqual(bot.send_private_msg.await_args.kwargs['message'][0]['data']['text'],body)

    async def test_group_quote_and_mention_appear_only_on_first_bubble(self):
        event,bot=await self.deliver(group=True)
        self.assertEqual(bot.send_group_msg.await_count,2)
        first,second=[c.kwargs['message'] for c in bot.send_group_msg.await_args_list]
        self.assertEqual(sum(p['type']=='reply' for p in first),1)
        self.assertEqual(sum(p['type']=='at' for p in first),1)
        self.assertFalse(any(p['type'] in ('reply','at') for p in second))

    async def test_native_tts_override_is_per_event_and_unload_restores_original(self):
        one,two=f.event('one'),f.event('two');one.set_extra('_dafeiyu_skip_native_tts',True)
        self.assertFalse(await voice.SessionServiceManager.should_process_tts_request(one))
        self.assertTrue(await voice.SessionServiceManager.should_process_tts_request(two))
        await self.v.terminate()
        self.assertIs(voice.SessionServiceManager.should_process_tts_request,self.original_check)
        self.assertIs(decorate.ResultDecorateStage.process, self.original_decorator)


class BriefReview(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=f.NativeHooks.asyncSetUp
    asyncTearDown=f.NativeHooks.asyncTearDown
    run_hooks=f.NativeHooks.run_hooks
    ready=base.SingleGeneration.ready

    async def test_multiple_paragraphs_alone_do_not_trigger_rewriting(self):
        event,_=await self.ready('在吗？')
        self.plugin.reviewed=AsyncMock(return_value=NS(segments=('在呀。',)))
        body='在呀。\n\n突然觉得，发呆也可以有点意思。'
        response=NS(completion_text=base.envelope(body),tools_call_name=[])
        await self.plugin.review_response(event,response)
        self.plugin.reviewed.assert_not_awaited();self.assertEqual(response.completion_text,body)


class OwnerBubbleDelivery(unittest.IsolatedAsyncioTestCase):
    deliver = NativeTextDelivery.deliver
    ready = base.SingleGeneration.ready
    run_hooks = f.NativeHooks.run_hooks

    async def asyncSetUp(self):
        await NativeTextDelivery.asyncSetUp(self)
        await f.NativeHooks.asyncSetUp(self)
        self.addAsyncCleanup(f.NativeHooks.asyncTearDown, self)
        self.turn = 0

    async def generate(self, human, body, **fields):
        self.turn += 1
        event, req = await self.ready(human, message_id=str(self.turn))
        draft = dict(json.loads(base.envelope(body)), **fields)
        response = NS(completion_text=json.dumps(draft, ensure_ascii=False), tools_call_name=[])
        await self.plugin.review_response(event, response)
        return event, req, response.completion_text

    @staticmethod
    def texts(bot):
        return [''.join(p['data']['text'] for p in call.kwargs['message'] if p['type']=='text')
                for call in bot.send_private_msg.await_args_list]

    async def test_writer_controls_real_qq_calls_with_one_after_send_per_turn(self):
        for human, expected, fields in [
            ('先听我说。', ['嗯。你说。'], {}),
            ('鱼比桶还大。', ['等下', '鱼比桶还大？真的假的。', '给我看看！'], {'split_bubbles':True}),
            ('还气着呢？', ['嗯。还气着呢。'], {}),
            ('这里怎么写？', ['先看题。再把条件圈出来。'], {'split_bubbles':'true'}),
        ]:
            with self.subTest(human=human):
                body = '\n\n'.join(expected)
                event, req, final = await self.generate(human, body, **fields)
                self.assertIn('"split_bubbles":true', req.system_prompt)
                self.assertEqual(final, body)
                self.after.reset_mock()
                _, bot = await self.deliver(body=final, event=event)
                self.assertEqual(self.texts(bot), expected)
                self.assertEqual([r['text'] for r in event.get_extra('dafeiyu_confirmed_delivery')], expected)
                self.after.assert_awaited_once()
                self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited()
                self.assertEqual(self.decorator.split_mode, 'regex')
        examples = re.findall(r'"reply":\s*("(?:\\.|[^"\\])*")', req.system_prompt)
        self.assertTrue(any(len(json.loads(value).splitlines()) >= 3 for value in examples))

    async def test_ordinary_owner_chat_can_vary_bubble_count_without_metadata(self):
        for body, parts in [
            ("在呀。", ["在呀。"]),
            ("嗯。你说。", ["嗯。你说。"]),
            ("那最后一口归我。\n给你留半块饼干。", ["那最后一口归我。", "给你留半块饼干。"]),
            ("等等\r\n\r\n你管这个叫小鱼？\r\n桶都快装不下了！", ["等等", "你管这个叫小鱼？", "桶都快装不下了！"]),
            ("你赢了\n牌给我看看\n……就差那张三\n再来一局", ["你赢了", "牌给我看看", "……就差那张三", "再来一局"]),
            ("那半块饼干我可记着呢。你选巧克力还是海盐的？", ["那半块饼干我可记着呢。", "你选巧克力还是海盐的？"]),
            ("我投海盐一票。咸甜配着吃有意思。", ["我投海盐一票。咸甜配着吃有意思。"]),
        ]:
            with self.subTest(body=body):
                event, _, final = await self.generate("你怎么想？", body, focus=["social"])
                self.assertEqual(final, body)
                self.after.reset_mock()
                _, bot = await self.deliver(body=final,event=event)
                self.assertEqual(self.texts(bot), parts)
                self.after.assert_awaited_once()
                self.assertEqual(reply_text(event.get_extra("dafeiyu_confirmed_delivery"),event),body)

    async def test_optional_bubble_choice_and_literal_text(self):
        for body, focus, fields, parts in [
            ("等下。原来你说的是鱼桶！", "social", {"split_bubbles":True}, ["等下。","原来你说的是鱼桶！"]),
            ("我懂。\n你想听细节吗？", "social", {"split_bubbles":False}, None),
            ("我懂。\n你想听细节吗？", "social", {"split_bubbles":"false"}, None),
            ("她说：“等下。你准备好了？”", "social", {}, None),
            ("她说：「听海。\n听见了吗？」", "social", {}, None),
            ("“这个给我”\n“成交”", "social", {}, ["“这个给我”", "“成交”"]),
            ("这段风声很轻。\n夜里还在。", "fiction", {}, None),
            ("先选海盐味。\n巧克力留给我呗。", "help", {}, ["先选海盐味。", "巧克力留给我呗。"]),
            ("- 食盐\n- 海苔", "help", {}, None),
            ("1、剪开袋子。\n2、把海苔倒进碗里。", "help", {}, None),
            ("按 `Esc` 退出。\n再点保存。", "help", {}, None),
            ("地址是 https://example.test/?q=fish。你能打开吗？", "help", {}, None),
            ("一共三份。你想知道哪一份的价格？", "action", {}, None),
            ("账单已核对。\n总额见原件。", "action", {"split_bubbles":True}, None),
        ]:
            with self.subTest(body=body, fields=fields):
                if focus == "action":
                    self.plugin.reviewed = AsyncMock(return_value=NS(segments=[body]))
                event, _, final = await self.generate("我听着呢", body, focus=[focus], **fields)
                _, bot = await self.deliver(body=final,event=event)
                self.assertEqual(self.texts(bot),parts or [body])

    async def test_implicit_two_bubble_reply_is_interruptible_and_remembers_only_the_sent_text(self):
        body = "这勺小鱼干归我。你那边还有海苔味的吗？"
        event, _, final = await self.generate("分我一点？",body,focus=["social"])
        incoming = f.event("等等，换个话题。")
        parts, _ = await self.send_with_arrivals(event,final,[incoming])
        self.assertEqual(parts,["这勺小鱼干归我。"])
        self.assertEqual(reply_text(event.get_extra("dafeiyu_confirmed_delivery"),event),parts[0])
        self.assertFalse(incoming.is_stopped())

    async def test_unmarked_breaks_reach_qq_on_voice_fallback(self):
        parts = ["可以分你半块", "最大的那块别碰啊"]
        body = "\n".join(parts)
        for failed in (False, True):
            event, _, final = await self.generate("分我一块呗", body, focus=["social"])
            self.tts.get_audio.reset_mock()
            _, bot = await self.deliver(mode="voice", failure=failed, body=final, event=event)
            self.tts.get_audio.assert_awaited_once_with(body)
            if failed:
                self.assertEqual(self.texts(bot), parts)
            else:
                self.assertEqual(bot.send_private_msg.await_count, 1)
                self.assertEqual(bot.send_private_msg.await_args.kwargs["message"][0]["type"], "record")

    async def test_changed_review_or_late_text_uses_current_words_in_one_message(self):
        draft = '等等。\n\n得再看一下。'
        changed = '先等下。\n\n这句得改。'
        self.plugin.grounded_wording = AsyncMock(return_value=changed)
        event, _, final = await self.generate('这说法对吗？', draft, split_bubbles=True)
        self.assertIs(event.get_extra(OWNER_BUBBLES), False)
        _, bot = await self.deliver(event=event, body=final)
        self.assertEqual(self.texts(bot), [changed])
        self.plugin.grounded_wording = AsyncMock(return_value=draft)
        event, _, _ = await self.generate('那这句呢？', draft, split_bubbles=True)
        _, bot = await self.deliver(event=event, body=changed)
        self.assertEqual(self.texts(bot), [changed])

    async def test_voice_failure_uses_the_chosen_text_breaks_and_voice_success_stays_single(self):
        parts = ['嗯。听着呢。', '你接着说。']
        body = '\n\n'.join(parts)
        for failed in (True, False):
            event, _, _ = await self.generate('给我发语音吧', body, split_bubbles=True)
            self.tts.get_audio.reset_mock()
            _, bot = await self.deliver(mode='voice', failure=failed, body=parts, event=event)
            self.tts.get_audio.assert_awaited_once_with(body)
            if failed:
                self.assertEqual(self.texts(bot), parts)
            else:
                self.assertEqual(bot.send_private_msg.await_count, 1)
                self.assertEqual(bot.send_private_msg.await_args.kwargs['message'][0]['type'], 'record')

    async def test_formatting_and_fiction_keep_blank_lines_even_with_tts_disabled(self):
        self.config['provider_tts_settings']['enable'] = False
        for focus, body in [
            ('help', '```python\nx = 1\n\nprint(x)\n```'),
            ('help', '- 先看第一项。\n\n- 再看第二项。'),
            ('fiction', '小鱼靠岸。\n\n月亮还在水里。'),
        ]:
            event, _, final = await self.generate('给我看看。', body, focus=[focus], split_bubbles=True)
            _, bot = await self.deliver(body=final, event=event)
            self.assertEqual(self.texts(bot), [body])

    async def test_non_owner_still_uses_native_punctuation(self):
        self.natural.actor_owner = lambda: f.FRIEND
        event, req, final = await self.generate('在吗？','在。你说。', split_bubbles=True)
        self.assertNotIn('"split_bubbles":true', req.system_prompt)
        self.assertIsNone(event.get_extra(OWNER_BUBBLES))
        _, bot = await self.deliver(body=final, event=event)
        self.assertEqual(self.texts(bot), ['在。','你说。'])

    async def test_native_prefix_length_threshold_and_segmentation_switch_are_respected(self):
        self.config['platform_settings']['reply_prefix'] = '鱼：'
        parts = ['好。你听我讲。', '还有个细节。']
        body = '\n\n'.join(parts)
        event, _, final = await self.generate('还有呢？', body, split_bubbles=True)
        _, bot = await self.deliver(body=final, event=event)
        self.assertEqual(self.texts(bot), ['鱼：'+parts[0], parts[1]])
        long_body = body * 12
        event, _, final = await self.generate('详细讲讲。', long_body, split_bubbles=True)
        _, bot = await self.deliver(body=final, event=event)
        self.assertEqual(self.texts(bot), ['鱼：'+long_body])
        self.config['platform_settings']['segmented_reply']['enable'] = False
        event, _, final = await self.generate('一次发给我。', body, split_bubbles=True)
        _, bot = await self.deliver(body=final, event=event)
        self.assertEqual(self.texts(bot), ['鱼：'+body])

    async def test_failed_bubble_never_replays_confirmed_text(self):
        parts = ['第一句。', '第二句。', '最后这句。']
        event, _, final = await self.generate('接着说。', '\n\n'.join(parts), split_bubbles=True)
        _, bot = await self.deliver(body=final, event=event, send_effect=[None, RuntimeError('QQ unavailable'), None])
        attempts = self.texts(bot)
        self.assertEqual(attempts[:2], parts[:2])
        self.assertEqual(len(attempts), len(set(attempts)))
        self.assertEqual([r['text'] for r in event.get_extra('dafeiyu_confirmed_delivery')],
                         [text for text in attempts if text != parts[1]])
        self.after.assert_awaited_once()

    async def test_all_receipts_make_one_remembered_turn_and_preserve_her_chosen_wait(self):
        parts = ['听我说。', '听我说。', '我真想听你的看法。']
        body = '\n\n'.join(parts)
        event, _, final = await self.generate('说吧。', body, split_bubbles=True, await_reply=True, reply_after_minutes=17)
        _, bot = await self.deliver(body=final, event=event)
        self.assertEqual(self.texts(bot), parts)
        receipts = event.get_extra('dafeiyu_confirmed_delivery')
        self.assertEqual(reply_text(receipts, event), body)
        self.assertEqual(reply_text(receipts[:2], event), '\n'.join(parts[:2]))
        await self.natural.remember_delivered_reply(event)
        self.assertEqual(self.natural.interaction_store().recent(f.OWNER, event.unified_msg_origin), [body])
        companion = Companion.__new__(Companion)
        companion.social_engine, companion.state, companion.initiative = None, {}, Mock()
        event.set_extra('dafeiyu_reply_wait_epoch', 4)
        await companion.initiative_outgoing(event)
        companion.initiative.arm_reply_wait.assert_called_once_with(
            'chat:' + event.message_obj.message_id, receipts[-1]['at'], 4, after_minutes=17)

    async def send_with_arrivals(self, event, body, arrivals, *, delay=0, send_effect=None, arrival_age=0):
        runtime = NS(allowed=lambda _: True, replies=self.reliability, flow=ChatFlow(quiet=0))
        await DafeiyuRuntime.incoming(runtime, event)
        tasks = []
        intervals = []

        async def interval(stage, part):
            intervals.append(part.text)
            if not tasks:
                for incoming in arrivals:
                    # OneBot timestamps the incoming message when it arrives between bubbles.
                    incoming.message_obj.raw_message['time'] = int(time.time()) - arrival_age
                    tasks.append(asyncio.create_task(DafeiyuRuntime.incoming(runtime, incoming)))
            return delay

        with patch.object(respond.RespondStage, '_calc_comp_interval', interval):
            _, bot = await asyncio.wait_for(self.deliver(event=event, body=body, send_effect=send_effect), 3)
            await asyncio.gather(*tasks)
        self.assertFalse(self.reliability.pacing.active)
        return self.texts(bot), intervals

    async def test_first_reviewed_owner_text_skips_only_its_own_interval(self):
        for parts in (['在。你说。'], ['等等。', '这么大？', '给我看看！']):
            event, _, body = await self.generate('跟你说件事。', '\n\n'.join(parts), split_bubbles=len(parts)>1)
            texts, intervals = await self.send_with_arrivals(event, body, [])
            self.assertEqual(texts, parts)
            self.assertEqual(intervals, parts[1:])
        self.natural.actor_owner = lambda: f.FRIEND
        event, _, body = await self.generate('在吗？', '在。你说。')
        texts, intervals = await self.send_with_arrivals(event, body, [])
        self.assertEqual(intervals, texts)

    async def test_queued_follow_up_shortens_only_confirmed_gaps_without_consuming_the_turn(self):
        from astrbot.core.agent.runners.tool_loop_agent_runner import FollowUpTicket
        from astrbot.core.pipeline.process_stage import follow_up
        from astrbot.core.pipeline.process_stage.method.agent_sub_stages import internal
        from astrbot.core.utils.session_lock import session_lock_manager as locks
        from dafeiyu.runtime import diagnostics

        words = ['窗台上有只小鸟。', '它还在唱歌。', '这会儿飞走了。']
        event, _, body = await self.generate('刚才怎么样？', '\n\n'.join(words), split_bubbles=True)
        self.assertTrue(event.get_extra(INTERRUPTIBLE_TAIL))
        turn = diagnostics.Turn(event)
        event.set_extra(diagnostics.KEY, turn)
        child = f.event('后来呢？')
        child.message_obj.message_id = 'next'
        ticket = FollowUpTicket(0, child.message_str)
        runner = NS(run_context=NS(context=NS(event=event)), follow_up=Mock(return_value=ticket))
        origin = event.unified_msg_origin
        self.enterContext(patch.dict(follow_up._ACTIVE_AGENT_RUNNERS, {origin: runner}))
        self.enterContext(patch.dict(follow_up._FOLLOW_UP_ORDER_STATE, clear=True))
        for key in ('try_capture_follow_up', 'prepare_follow_up_capture',
                    'register_active_runner', 'unregister_active_runner'):
            self.enterContext(patch.object(internal, key, getattr(follow_up, key)))
        original = locks.acquire_lock
        self.enterContext(patch.object(locks, 'acquire_lock', original))
        queued, captured = asyncio.Event(), asyncio.Event()

        @asynccontextmanager
        async def observed(session):
            queued.set()
            async with original(session):
                yield

        rt = object.__new__(DafeiyuRuntime)
        rt.replies, rt.work_hooks, rt.original_session_lock = self.reliability, [], observed
        rt._install_world_queues()
        delivered = []

        async def next_turn():
            capture = internal.try_capture_follow_up(child)
            captured.set()
            consumed, activated = await internal.prepare_follow_up_capture(capture)
            try:
                if not consumed:
                    async with locks.acquire_lock(origin):
                        delivered.append(child.message_obj.message_id)
            finally:
                await internal.finalize_follow_up_capture(capture, activated=activated, consumed_marked=consumed)

        async with original(origin):
            pending = asyncio.create_task(next_turn())
            await asyncio.wait_for(captured.wait(), 1)
            self.assertFalse(queued.is_set())
            ticket.resolved.set()
            await asyncio.wait_for(queued.wait(), 1)
            texts, _ = await self.send_with_arrivals(event, body, [], delay=60)
            self.assertEqual(texts, words)
            self.assertFalse(ticket.consumed)
            self.assertFalse(delivered)
            self.after.assert_awaited_once()
            self.assertEqual(turn.calls.get('bubble_accelerated'), 2)
            from data.plugins.dafeiyu_runtime.text_pacing import QUEUED_GAP
            self.assertGreaterEqual(turn.phases['bubble_gap'], 2*QUEUED_GAP*1000-30)
            self.assertLess(turn.phases['bubble_gap'], 2*QUEUED_GAP*1000+700)
        await asyncio.wait_for(pending, 1)
        self.assertEqual(delivered, ['next'])
        self.assertFalse(self.reliability.pacing._waiting)

        for consume in (True, False):
            queued.clear()
            ticket = FollowUpTicket(1, child.message_str, consumed=consume)
            runner.follow_up.return_value = ticket
            ticket.resolved.set()
            async with original(origin):
                pending = asyncio.create_task(next_turn())
                if not consume:
                    await asyncio.wait_for(queued.wait(), 1)
                    pending.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await pending
                else:
                    await asyncio.wait_for(pending, 1)
                    self.assertFalse(queued.is_set())
                self.assertFalse(self.reliability.pacing._waiting)
        self.assertEqual(delivered, ['next'])

    async def test_paceable_self_reply_does_not_enable_interruption_or_swallow_continuations(self):
        from dafeiyu.dialogue.bubbles import PACEABLE_TAIL
        parts = ['想了想。', '还是更喜欢安静一点。']
        self.plugin.reviewed = AsyncMock(return_value=NS(segments=['\n'.join(parts)]))
        event, _, body = await self.generate('你喜欢哪一种？', '\n'.join(parts), focus=['self'], split_bubbles=True)
        self.assertTrue(event.get_extra(PACEABLE_TAIL))
        self.assertFalse(event.get_extra(INTERRUPTIBLE_TAIL))
        arrival = f.event('你接着讲。')
        texts, _ = await self.send_with_arrivals(event, body, [arrival], delay=.03)
        self.assertEqual(texts, parts)
        self.assertFalse(arrival.is_stopped())

    async def test_owner_answer_wakes_a_long_pause_and_only_visible_words_enter_next_turn(self):
        parts = ['周五还是周六？', '你挑一天呗。', '想好了告诉我。']
        event, req, body = await self.generate('钓鱼哪天去？', '\n\n'.join(parts),
                                               focus=['social'], split_bubbles=True)
        run = NS(messages=[Message(role='user', content=event.message_str), Message(role='assistant', content=body)])
        response = NS(role='assistant', completion_text=body)
        await self.plugin.save_native_context(event, run, response)
        async def after_send(sent_event, _):
            await self.plugin.sync_confirmed_history(sent_event)
            await self.natural.remember_delivered_reply(sent_event)
        self.after.side_effect = after_send
        answer = f.event('周六')
        texts, _ = await self.send_with_arrivals(event, body, [answer], delay=60)
        self.assertEqual(texts, parts[:1])
        self.assertFalse(answer.is_stopped())
        self.after.assert_awaited_once()
        self.assertEqual(self.natural.interaction_store().recent(f.OWNER, f.ORIGIN), parts[:1])
        from astrbot.core.pipeline.process_stage.method.agent_sub_stages.internal import InternalAgentSubStage
        manager = NS(update_conversation=AsyncMock())
        req.conversation = NS(cid='turn-taking')
        await InternalAgentSubStage._save_to_history(NS(conv_manager=manager), event, req, response, run.messages, None)
        history = manager.update_conversation.await_args.kwargs['history']
        next_req = f.ProviderRequest(prompt=answer.message_str, contexts=history)
        await self.run_hooks(answer, next_req)
        self.assertEqual(next_req.prompt, '周六')
        self.assertIn(parts[0], str(next_req.contexts))
        self.assertNotIn(parts[1], str(next_req.contexts))
        self.assertNotIn(parts[2], str(next_req.contexts))
        self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited()

    async def test_continue_finishes_existing_text_without_stopping_a_new_question(self):
        for words, first, keep in [('嗯，你接着讲。', '我还想起一件事。', True),
                                   ('嗯', '我还想起一件事。', True),
                                   ('嗯', '你也想去吗？', False),
                                   ('嗯', '你也想去吗', False),
                                   ('继续，不过先听我说。', '我还想起一件事。', False),
                                   ('你说呢', '我还想起一件事。', False)]:
            with self.subTest(words=words, first=first):
                parts = [first, '跟那只螃蟹有关。']
                event, _, body = await self.generate('你说呀', '\n\n'.join(parts), split_bubbles=True)
                incoming = f.event(words)
                texts, _ = await self.send_with_arrivals(event, body, [incoming])
                self.assertEqual(texts, parts if keep else parts[:1])
                self.assertEqual(incoming.is_stopped(), keep)

    async def test_continue_is_still_answered_if_the_requested_tail_fails(self):
        parts = ['我想起来了。', '还有一件事。']
        event, _, body = await self.generate('讲讲？', '\n\n'.join(parts), split_bubbles=True)
        incoming = f.event('接着讲')
        texts, _ = await self.send_with_arrivals(event, body, [incoming],
                                                 send_effect=[None, RuntimeError('QQ unavailable')])
        self.assertEqual(texts, parts)
        self.assertEqual(reply_text(event.get_extra('dafeiyu_confirmed_delivery'), event), parts[0])
        self.assertFalse(incoming.is_stopped())

    async def test_owner_changes_topic_after_saying_continue(self):
        parts = ['我想起来了。', '是只螃蟹。']
        event, _, body = await self.generate('讲讲？', '\n\n'.join(parts), split_bubbles=True)
        encouragement = f.event('接着讲')
        correction = f.event('等下，我说的是周六。')
        correction.message_obj.message_id = 'correction'
        texts, _ = await self.send_with_arrivals(event, body, [encouragement, correction], delay=60)
        self.assertEqual(texts, parts[:1])
        self.assertTrue(encouragement.is_stopped())
        self.assertFalse(correction.is_stopped())

    async def test_in_flight_qq_receipt_cannot_claim_a_later_request_to_continue(self):
        parts = ['说起那只螃蟹。', '它举着钳子呢。']
        for in_flight in parts:
            with self.subTest(in_flight=in_flight):
                event, _, body = await self.generate('说说看。', '\n\n'.join(parts), split_bubbles=True)
                incoming = f.event('你接着说')
                runtime = NS(allowed=lambda _: True, replies=self.reliability, flow=ChatFlow(quiet=0))
                arrivals = []

                async def transport(**params):
                    if params['message'][-1]['data']['text'] == in_flight:
                        arrivals.append(asyncio.create_task(DafeiyuRuntime.incoming(runtime, incoming)))
                        await asyncio.sleep(0)

                _, bot = await self.deliver(event=event, body=body, send_effect=transport)
                await asyncio.gather(*arrivals)
                self.assertEqual(self.texts(bot), parts)
                self.assertEqual(incoming.is_stopped(), in_flight == parts[0])

    async def test_notices_wakes_duplicates_other_chats_and_old_events_cannot_interrupt(self):
        parts = ['等等。', '我想起来了。']
        for source in ('wake', 'cron', 'notice', 'duplicate', 'friend', 'stale'):
            with self.subTest(source=source):
                event, _, body = await self.generate('你说呢？', '\n\n'.join(parts), split_bubbles=True)
                incoming = f.event('换个话题', uid=f.FRIEND if source == 'friend' else f.OWNER)
                if source == 'wake': incoming.set_extra('fishworld_wake_id', 'internal')
                if source == 'cron': incoming.set_extra('cron_job', True)
                if source == 'notice': incoming.message_obj.raw_message['post_type'] = 'notice'
                if source == 'duplicate': incoming.message_obj.message_id = event.message_obj.message_id
                texts, _ = await self.send_with_arrivals(event, body, [incoming], arrival_age=30 if source == 'stale' else 0)
                self.assertEqual(texts, parts)

    async def test_checked_tool_results_keep_their_last_bubble(self):
        parts = ['有点想去车行', '又有点想赖着', '我还在家。']
        for key, focus, separator in (
            ('dafeiyu_flow_write', 'social', '\n\n'), ('jingjing_any_tool', 'social', '\n\n'),
            ('dafeiyu_action_facts', 'social', '\n\n'), ('world_now', 'action', '\n\n'),
            ('world_now', 'self', '\n'),
        ):
            with self.subTest(key=key, focus=focus):
                body = separator.join(parts)
                self.plugin.reviewed = AsyncMock(return_value=NS(segments=[body]))
                self.turn += 1
                event, _ = await self.ready('结果呢？', message_id=str(self.turn))
                claims = []
                if key == 'world_now':
                    event.set_extra('dafeiyu_dialogue_tool_evidence',
                                    [dict(tool='world_now', result='现在 10:00 · 在家', complete=True)])
                    claims = [dict(kind='external_action', span=parts[-1], evidence_ids=['tool:world_now'])]
                elif key == 'dafeiyu_action_facts':
                    event.set_extra(key, [dict(id='local_action:0', action='text_mode', status='confirmed')])
                else:
                    event.set_extra(key, True)
                obj = dict(json.loads(base.envelope(body, claims=claims)), split_bubbles=True, focus=[focus])
                response = NS(completion_text=json.dumps(obj, ensure_ascii=False), tools_call_name=[])
                await self.plugin.review_response(event, response)
                self.assertTrue(event.get_extra(OWNER_BUBBLES))
                self.assertFalse(event.get_extra(INTERRUPTIBLE_TAIL))
                incoming = f.event('等一下，换个话题')
                texts, _ = await self.send_with_arrivals(event, response.completion_text, [incoming])
                self.assertEqual(texts, parts)
                self.assertFalse(incoming.is_stopped())

    async def test_readonly_tool_and_claim_authored_lines_split_without_flag_but_stay_uninterruptible(self):
        parts = ['屋里有点闷', '我刚去厨房转了一圈']
        body = '\n'.join(parts)
        for mode, focus, extra_fields, expect_split in (
            ('world_now', ['social', 'self'], {}, True),
            ('jingjing_any_tool', ['social'], {}, True),
            ('world_now', ['social', 'self'], {'split_bubbles': False}, False),
            ('dafeiyu_flow_write', ['social'], {}, False),
            ('dafeiyu_action_facts', ['social'], {}, False),
            ('world_now', ['action'], {}, False),
            ('world_now', ['social', 'help'], {}, False),
        ):
            with self.subTest(mode=mode, focus=focus, extra_fields=extra_fields):
                self.plugin.reviewed = AsyncMock(return_value=NS(segments=[body]))
                self.turn += 1
                event, _ = await self.ready('你在干嘛？', message_id=str(self.turn))
                claims = []
                if mode == 'world_now':
                    event.set_extra('dafeiyu_dialogue_tool_evidence',
                                    [dict(tool='world_now', result='现在 22:00 · 厨房', complete=True)])
                    claims = [dict(kind='external_action', span=parts[-1], evidence_ids=['tool:world_now'])]
                elif mode == 'dafeiyu_action_facts':
                    event.set_extra(mode, [dict(id='local_action:0', action='text_mode', status='confirmed')])
                else:
                    event.set_extra(mode, True)
                obj = dict(json.loads(base.envelope(body, claims=claims)), focus=focus, **extra_fields)
                response = NS(completion_text=json.dumps(obj, ensure_ascii=False), tools_call_name=[])
                await self.plugin.review_response(event, response)
                self.assertIs(event.get_extra(OWNER_BUBBLES), expect_split)
                self.assertFalse(event.get_extra(INTERRUPTIBLE_TAIL))
                incoming = f.event('等一下，换个话题')
                texts, _ = await self.send_with_arrivals(event, response.completion_text, [incoming])
                self.assertEqual(texts, parts if expect_split else [body])

    async def test_metadata_or_framing_recovery_still_splits_authored_lines_uninterruptibly(self):
        parts = ['刚醒一会儿', '屋里有点闷', '你那边忙完没']
        body = '\n'.join(parts)
        # 1. Fenced JSON framing recovery (original_object=False, framing_recovered=True)
        self.turn += 1
        event, _ = await self.ready('在干嘛呢', message_id=str(self.turn))
        social_json = json.dumps(dict(json.loads(base.envelope(body)), focus=['social']), ensure_ascii=False)
        fenced = '```json\n' + social_json + '\n```'
        response = NS(completion_text=fenced, tools_call_name=[])
        await self.plugin.review_response(event, response)
        self.assertIs(event.get_extra(OWNER_BUBBLES), True)
        self.assertFalse(event.get_extra(INTERRUPTIBLE_TAIL))
        _, bot = await self.deliver(event=event, body=response.completion_text)
        self.assertEqual(self.texts(bot), parts)

        # 2. Claim recovery when response_review is off (recover=True, body unchanged)
        self.turn += 1
        event2, _ = await self.ready('在干嘛呢', message_id=str(self.turn))
        bad_claim = [dict(kind='self_activity', span=parts[0], evidence_ids=['missing:source'])]
        claim_json = json.dumps(dict(json.loads(base.envelope(body, claims=bad_claim)), focus=['social', 'self']), ensure_ascii=False)
        response2 = NS(completion_text=claim_json, tools_call_name=[])
        with patch.object(self.plugin, 'model_verification_enabled', return_value=False):
            await self.plugin.review_response(event2, response2)
        self.assertIs(event2.get_extra(OWNER_BUBBLES), True)
        self.assertFalse(event2.get_extra(INTERRUPTIBLE_TAIL))
        _, bot2 = await self.deliver(event=event2, body=response2.completion_text)
        self.assertEqual(self.texts(bot2), parts)


if __name__=='__main__':unittest.main()
