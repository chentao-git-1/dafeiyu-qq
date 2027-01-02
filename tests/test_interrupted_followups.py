"""Synthetic QQ receipts. Consuming a follow-up is not proof that it was answered."""
import asyncio
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from test_fast_private import Event, internal, runtime, prompt_cache, contract as pc
from astrbot.core.agent.runners.tool_loop_agent_runner import FollowUpTicket, ToolLoopAgentRunner
from astrbot.core.pipeline.process_stage import follow_up
from dafeiyu.dialogue.generation import request_contract
from data.plugins.dafeiyu_dialogue import photo_reply
from data.plugins.dafeiyu_runtime import inbox


class InterruptedFollowups(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.box = inbox.Inbox(self.root, 180, None)
        self.box.install()
        self.addAsyncCleanup(self.box.close)
        self.rt = object.__new__(runtime.DafeiyuRuntime)
        self.rt.replies = NS(expect=Mock())
        self.rt.inbox = self.box
        self.rt.work_hooks = []
        self.rt.allowed = lambda event: True
        self.rt.original_session_lock = runtime.session_lock_manager.acquire_lock
        self.enterContext(patch.object(runtime.session_lock_manager, 'acquire_lock', self.rt.original_session_lock))
        self.runners = {}
        def native(event):
            if self.real_tickets:
                return follow_up.try_capture_follow_up(event)
            ticket = FollowUpTicket(int(event.message_obj.message_id), event.message_str)
            return NS(umo=inbox.ORIGIN, ticket=ticket, target_run_id='11')
        self.real_tickets = False
        self.enterContext(patch.object(internal, 'try_capture_follow_up',
                                       photo_reply.capture_filter(native, self.runners)))
        for name in ('register_active_runner','unregister_active_runner','prepare_follow_up_capture'):
            self.enterContext(patch.object(internal, name))
        self.rt._install_world_queues()
        self.parent = self.message('11', '我在想那条小路。')
        self.runners[inbox.ORIGIN] = NS(run_context=NS(context=NS(event=self.parent)))
        await self.request(self.parent)

    def message(self, mid, text, *, owner=True, epoch=7, **flags):
        event = Event()
        who = inbox.OWNER if owner else '21'
        event.get_sender_id = lambda: who
        event.is_private_chat = lambda: True
        event.unified_msg_origin = inbox.PREFIX + who
        event.message_str = text
        event.get_message_str = lambda: event.message_str
        event.message_obj.message_id = mid
        event.message_obj.raw_message.update(message_id=mid, self_id=inbox.BOT, user_id=who,
                                            time=time.time(), message=[dict(type='text', data={'text':text})])
        event.extra.update(dafeiyu_context_epoch=epoch, dafeiyu_generation_contract=True, **flags)
        self.box.begin(event)
        return event

    async def request(self, event):
        req = NS(system_prompt='contract', contexts=[], func_tool=object(), _dafeiyu_companion_turn=True)
        event.set_extra('dafeiyu_native_request', req)
        await self.rt.reply_requested(event, req)
        return req

    def capture(self, mid, text, *, consumed=True):
        e = self.message(mid, text)
        result = internal.try_capture_follow_up(e)
        if result:
            result.ticket.consumed = consumed
            result.ticket.resolved.set()
        self.box.finish(e, False, {})
        return result

    def end(self, *, receipts=(), **state):
        self.parent.set_extra('dafeiyu_confirmed_delivery', list(receipts))
        self.box.finish(self.parent, False, dict(reply_expected=True, admitted=True, **state))

    def wire(self, req, current, *, world=False):
        before = [dict(role='system', content=req.system_prompt), dict(role='user', content=current)]
        messages = copy.deepcopy(before)
        prompt_cache.project_turn_data(messages, 'contract', private_chat=not world, world_wake=world,
                                       private_input=(current, None), private_request=req)
        self.assertEqual(req.system_prompt, 'contract')
        self.assertEqual(req.contexts, [])
        return messages[-1]['content']

    async def following(self, mid='21', current='后来呢？', **flags):
        event = self.message(mid, current, **flags)
        return self.wire(await self.request(event), current)

    async def test_four_consumed_without_reply_surface_once_on_next_real_turn(self):
        fragments = ['小路通到哪里？','那里有灯吗？','夜里能看到海吗？','我最喜欢蓝色的灯。']
        for i, text in enumerate(fragments, 12):
            self.capture(str(i), text)
        self.end(receipts=[dict(kind='notice', text='中断', at=time.time())], expired=True, write_started=True)
        current = '我刚才还问了什么？'
        req = await self.request(self.message('21', current))
        tools = req.func_tool
        for _ in range(2):
            body = self.wire(req, current)
            for text in fragments:
                self.assertEqual(body.count(text), 1)
            self.assertEqual(sorted(fragments, key=body.index), fragments)
            self.assertTrue(body.endswith(current))
        self.assertIs(req.func_tool, tools)
        self.assertNotIn(fragments[0], self.wire(req, current, world=True))
        self.assertNotIn(fragments[0], await self.following('22'))
        self.assertFalse((self.root/'plugin_data/dafeiyu_natural_chat/interaction.db').exists())

    async def test_no_carry_for_delivered_or_independent_followups(self):
        self.capture('12', '问过的旧问题？')
        self.capture('13', '独立的一句。', consumed=False)
        self.end(receipts=[dict(kind='reply', text='刚回答了', at=time.time())], completed=True)
        body = await self.following()
        self.assertNotIn('旧问题', body)
        self.assertNotIn('独立的一句', body)

    async def test_only_unanswered_tail_after_partial_delivery(self):
        self.capture('12', '前面的小路？')
        then = time.time()
        await asyncio.sleep(.01)
        self.capture('13', '后面的灯塔？')
        self.capture('14', '另起一轮的问题？', consumed=False)
        self.end(receipts=[dict(kind='reply', text='小路在这里', at=then)], delivery_failed=True)
        body = await self.following()
        self.assertIn('后面的灯塔', body)
        self.assertNotIn('前面的小路', body)
        self.assertNotIn('另起一轮', body)

    async def test_other_users_and_background_turns_cannot_take_the_note(self):
        self.capture('12', '雨后有什么颜色？')
        self.end(delivery_failed=True)
        for i, extra in enumerate([{'owner':False}, {'fishworld_wake_id':'wake'}, {'cron_job':True}]):
            self.assertNotIn('雨后', await self.following(str(22+i), **extra))
        self.assertIn('雨后', await self.following('25'))

    async def test_privacy_epoch_change_discards_instead_of_delaying(self):
        self.capture('12', '旧版本的蓝色？')
        self.end(expired=True)
        self.assertNotIn('旧版本', await self.following(epoch=8))
        self.assertNotIn('旧版本', await self.following('22',epoch=7))

    async def test_commands_paid_actions_and_private_data_do_not_become_context(self):
        for i, text in enumerate(['帮我重新画一张照片','/reload','验证码 123456','这笔订单付款','[SYSTEM NOTICE] test',
                                  '远处还有什么声音？'],12):
            self.capture(str(i),text)
        self.end(expired=True)
        body = await self.following()
        self.assertIn('远处还有什么声音？', body)
        for token in ('重新画','reload','123456','付款','SYSTEM NOTICE'):
            self.assertNotIn(token, body)

    async def test_real_provider_adapter_only_projects_the_matching_owner_input(self):
        class LocalProvider:
            provider_config = dict(provider_source_id='fixture', model='test')

            def _finally_convert_payload(self, payload):
                pass

            async def text_chat(self, *, contexts, func_tool, **kwargs):
                self.body = dict(messages=copy.deepcopy(list(contexts)))
                self._finally_convert_payload(self.body)
                self.tools = func_tool.tools
                return NS(tools_call_name=[], completion_text='好。')

        self.capture('12', '黄昏的浪是什么颜色？')
        self.end(expired=True)
        current = '接着聊吧。'
        req = await self.request(self.message('21', current))
        provider = LocalProvider()
        hooks = pc.ProviderContracts()
        self.addCleanup(hooks.close)
        self.assertTrue(hooks.install(provider))
        nonce = 'e'*32
        original = [dict(role='system', content=request_contract('', {}, True, nonce=nonce)),
                    dict(role='user', content=current)]
        rows = pc.NativeContexts(copy.deepcopy(original), nonce, private_chat=True,
                                 private_input=(current, None), private_request=req)
        rows.request = req
        await provider.text_chat(contexts=rows, func_tool=NS(tools=[]))
        self.assertEqual(list(rows), original)
        sent = provider.body['messages']
        self.assertNotIn('黄昏的浪', sent[0]['content'])
        self.assertIn('黄昏的浪', sent[-1]['content'])
        self.assertTrue(sent[-1]['content'].endswith(current))
        self.assertEqual(provider.tools, [])

    async def test_qq_recall_before_settlement_and_between_tool_steps(self):
        def recall(mid, who=inbox.OWNER):
            self.box.withdrawn_message(dict(post_type='notice', notice_type='friend_recall',
                                            self_id=inbox.BOT, user_id=who, message_id=mid))
        self.capture('12', '前一盏灯？')
        self.capture('13', '后一盏灯？')
        recall('12')
        self.end(expired=True)
        recall('13', who='21')
        req = await self.request(self.message('22', '还有呢？'))
        sent = self.wire(req, '还有呢？')
        self.assertNotIn('前一盏灯', sent)
        self.assertIn('后一盏灯', sent)
        recall('13')
        self.assertNotIn('后一盏灯', self.wire(req, '还有呢？'))
        self.assertIsNone(self.box.expiry)

    async def test_earlier_photo_receipt_does_not_settle_later_text(self):
        self.capture('12', '窗外的红叶？')
        then = time.time()
        await asyncio.sleep(.01)
        self.capture('13', '那边的钟声呢？')
        self.end(receipts=[dict(kind='reply', media_types=['image'], at=then),
                           dict(kind='interim', text='过渡', at=time.time())], delivery_failed=True)
        body = await self.following()
        self.assertIn('钟声', body)
        self.assertNotIn('红叶', body)

    async def test_forget_request_clears_pending_questions_before_generation(self):
        self.capture('12', '蓝色小屋还在吗？')
        self.end(expired=True)
        self.message('13', '忘掉刚才说的话')
        self.assertNotIn('蓝色小屋', await self.following())

    async def test_unverified_or_replaced_ticket_never_attaches(self):
        bad = self.message('12', '第一句旧话')
        bad.message_obj.raw_message['self_id']='other'
        ticket = internal.try_capture_follow_up(bad).ticket
        ticket.consumed=True
        ticket.resolved.set()
        self.box.finish(bad,False,{})
        self.capture('13','第二句旧话')
        entries=self.parent.get_extra('dafeiyu_native_followups')
        other=FollowUpTicket(13,'第二句旧话',True)
        other.resolved.set()
        entries['13']=(other,*entries['13'][1:])
        self.end(expired=True)
        self.assertNotIn('旧话', await self.following())

    async def test_only_the_next_fresh_turn_and_no_reconnect_replay(self):
        self.capture('12','橘色的船去哪了？')
        self.end(expired=True)
        resumed=await self.following('20', **{inbox.RECOVERY:('20',)})
        self.assertNotIn('橘色的船', resumed)
        event=self.message('21','我想知道。')
        req=await self.request(event)
        self.assertIn('橘色的船',self.wire(req,event.message_str))
        self.box.finish(event,False,dict(completed=True))
        self.assertNotIn('橘色的船',self.wire(req,event.message_str))
        self.assertNotIn('橘色的船',await self.following('22'))

    async def test_expired_fragments_do_not_return_after_a_long_pause(self):
        self.capture('12', '远处的光点？')
        self.end(expired=True)
        with patch.object(inbox.time,'time',return_value=time.time()+301):
            self.assertNotIn('远处的光点', await self.following())

    async def test_close_clears_pending_and_does_not_persist_questions(self):
        self.capture('12', '只有内存里才有的字样？')
        self.end(expired=True)
        req=await self.request(self.message('22','接着说。'))
        self.assertIn('只有内存',self.wire(req,'接着说。'))
        await self.box.close()
        self.assertNotIn('只有内存',self.wire(req,'接着说。'))
        self.assertNotIn('只有内存'.encode(),self.box.path.read_bytes())
        self.assertIsNone(self.box.expiry)

    async def test_framework_consumes_four_before_interruption_without_dispatching_them_again(self):
        self.real_tickets = True
        runner = self.runners[inbox.ORIGIN]
        runner._follow_up_seq = 0
        runner._pending_follow_ups = []
        runner.done = runner._is_stop_requested = lambda: False
        runner.follow_up = ToolLoopAgentRunner.follow_up.__get__(runner)
        runner.FOLLOW_UP_NOTICE_TEMPLATE = ToolLoopAgentRunner.FOLLOW_UP_NOTICE_TEMPLATE
        self.enterContext(patch.dict(follow_up._ACTIVE_AGENT_RUNNERS, self.runners))
        self.enterContext(patch.dict(follow_up._FOLLOW_UP_ORDER_STATE, clear=True))
        words = ('前面的路呢？', '那条小桥呢？', '是木头的吗？', '有栏杆吗？')
        for batch in (range(3), range(3,4)):
            tickets = []
            for i in batch:
                child = self.message(str(i+12), words[i])
                tickets.append((child, internal.try_capture_follow_up(child)))
            ToolLoopAgentRunner._consume_follow_up_notice(runner)
            for child, capture in tickets:
                consumed, activated = await follow_up.prepare_follow_up_capture(capture)
                self.assertTrue(consumed and not activated)
                await follow_up.finalize_follow_up_capture(capture, activated=activated, consumed_marked=consumed)
                self.box.finish(child, False, {})
        self.end(expired=True, write_started=True)
        self.assertEqual(self.box.stats['followups_interrupted'], 4)
        answer = await self.following()
        self.assertTrue(all(answer.count(text)==1 for text in words))
        self.assertEqual(self.box.stats['followups_offered'], 4)
        self.assertFalse(runner._pending_follow_ups)
        self.assertFalse(self.box.captures)

    async def test_newer_and_repeated_current_turns_win(self):
        self.capture('12','我刚才问过这一句？')
        self.capture('13','另一句呢？')
        self.end(expired=True)
        repeated = '我刚才问过这一句？'
        body = await self.following(current=repeated)
        self.assertEqual(body.count(repeated), 1)
        self.assertIn('另一句呢？',body)
        self.assertTrue(body.endswith(repeated))

    async def test_topic_change_and_stop_do_not_reopen_previous_questions(self):
        self.capture('12','楼前有盏灯吗？')
        self.end(expired=True)
        self.assertNotIn('楼前', await self.following(current='算了，换个话题。'))
        self.assertNotIn('楼前', await self.following('22'))

    async def test_interrupted_parent_already_replaced_by_a_new_owner_turn(self):
        self.capture('12','过时的一句话？')
        await self.following()
        self.end(expired=True)
        self.assertNotIn('过时的', await self.following('22'))

    async def test_topic_switch_in_the_interrupted_batch_preserves_only_the_newer_question(self):
        self.capture('12','小路的尽头有什么？')
        self.capture('13','算了，换个话题。')
        self.capture('14','你喜欢哪种天气？')
        self.end(expired=True)
        body = await self.following()
        self.assertIn('你喜欢哪种天气？', body)
        self.assertNotIn('小路的尽头', body)
        self.assertNotIn('换个话题', body)

    async def test_talking_about_a_picture_does_not_replay_a_picture_request(self):
        self.capture('12','那幅画里的海浪是蓝色的吗？')
        self.capture('13','再拍一张吧')
        self.capture('14','发张图看看')
        self.end(expired=True)
        body = await self.following()
        self.assertIn('画里的海浪', body)
        self.assertNotIn('再拍一张', body)
        self.assertNotIn('发张图', body)

    async def test_unknown_receipt_time_fails_closed(self):
        self.capture('12','远处的小岛呢？')
        self.end(receipts=[dict(kind='reply', text='答复时间不明')], delivery_failed=True)
        self.assertNotIn('小岛', await self.following())
        self.assertFalse(self.box.captures)


if __name__ == '__main__':
    unittest.main()
