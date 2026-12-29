"""Exercise the real autonomous world_now reader with complete and delta receipts."""
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_heartbeat_world as native
from data.plugins.astrbot_plugin_fishworld import city_overview as city, heartbeat_world as view
from dafeiyu.world import prefetch


def page(at,cursor='a.123',place='家',extra='',task='休息'):
    return city.output(f"{at:%m-%d} 周二 {at:%H:%M} · 晴\n你在：{place}\n在做：{task}\n身体：精神不错\n钱包：96 贝\n"
                       f"{extra}\n\n在这里能做（world_do）：\n· 看书 read-book\n· 做饭 cook\n· 洗衣服 wash-clothes\n"
                       f"· 开窗透气 open-window\n· 休息 rest\n· 查看电视节目 tv\n—— 现在 {at:%H:%M} · 在{place} · 晴 · after: {cursor}")


def change(at,body='',cursor='b.456',place='家'):
    return city.output(f"{body}\n—— 现在 {at:%H:%M} · 在{place} · 晴 · after: {cursor}".strip())


class Delta(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        native.NativeHeartbeat.setUp(self)
        self.now=datetime(2026,12,22,12,0,tzinfo=view.BEIJING)
        self.link=self.fish.resident_link=city.OverviewSession(self.fish)
        self.fish.tool_mail=None
        self.clock=self.enterContext(patch.object(view,'datetime',wraps=datetime))
        self.clock.now.side_effect=lambda tz:self.now
        self.tool.call=AsyncMock()

    async def read(self,*results,full=False):
        self.tool.call.reset_mock()
        self.tool.call.side_effect=list(results)
        return await view.read_overview(self.fish,self.binding,full=full)

    def calls(self):
        return [r.kwargs for r in self.tool.call.await_args_list]

    async def prime(self,**kw):
        raw=page(self.now,**kw)
        self.assertIs(await self.read(raw),raw)
        self.assertEqual(self.calls(),[{}])
        self.now+=timedelta(minutes=5)

    async def test_one_line_carry_forward_and_next_cursor(self):
        await self.prime(extra='未读：1 条\n\n小鱼#123（消息，今天 11:59）：\n> 昨天的消息。')
        result=await self.read(change(self.now))
        self.assertEqual(self.calls(),[{"after":"a.123"}])
        text=view.overview_text(result)
        self.assertTrue(text.startswith("12-22 周二 12:05 · 晴"))
        for value in ('你在：家','在做：休息','身体：精神不错','看书 read-book'):
            self.assertIn(value,text)
        self.assertNotIn('昨天的消息',text)
        self.assertNotIn('未读：1',text)
        self.assertNotIn('a.123',text)
        self.assertNotIn('b.456',str(self.fish.store.data))
        self.now+=timedelta(minutes=5)
        fresh=await self.read(change(self.now,"钱包：77 贝\n身体：有点饿",cursor="c.9"))
        self.assertEqual(self.calls(),[{"after":"b.456"}])
        self.assertEqual(view.body_needs(fresh),['有点饿'])
        self.assertNotIn("96 贝",view.overview_text(fresh))
        self.assertGreater(self.link.saved,0)

    async def test_new_messages_without_old_messages_and_menu_replacement(self):
        await self.prime()
        speech="小鱼#123（当面，今天 12:04）：\n> 还要去看书吗？"
        result=await self.read(change(self.now,f"{speech}\n\n在这里能做（world_do）：\n· 钓鱼 fish"))
        self.assertEqual(view.unread_rows(result),[speech])
        self.assertIn("钓鱼 fish",view.overview_text(result))
        self.assertNotIn("洗衣服",view.overview_text(result))
        self.assertEqual(self.tool.call.await_count,1)
        self.now+=timedelta(minutes=5)
        next_view=await self.read(change(self.now,cursor="new"))
        self.assertFalse(view.unread_rows(next_view))
        self.assertIn("钓鱼 fish",view.overview_text(next_view))

    async def test_compact_model_copy_does_not_replace_local_native_menu(self):
        await self.prime()
        speech="小鱼#123（消息，今天 12:04）：\n> 今晚吃什么？"
        result=await self.read(change(self.now,speech))
        body=view.overview_text(result)
        brief=self.link.projection(result)
        self.assertTrue(brief)
        self.assertIn(speech,brief)
        self.assertNotIn("read-book",brief)
        self.assertIn('read-book',body)
        extras={prefetch.HEARTBEAT:dict(wake_id="w",city_delta=brief),
                prefetch.TEXT_KEY:body,"fishworld_wake_id":"w"}
        event=NS(get_extra=extras.get,set_extra=lambda k,v:extras.update({k:v}))
        request=NS(system_prompt="")
        prefetch.attach(event,request,body,'full',False)
        self.assertIn("今晚吃什么",request.system_prompt)
        self.assertIn("excerpt",request.system_prompt)
        self.assertNotIn("read-book",request.system_prompt)
        self.assertEqual(extras[prefetch.TEXT_KEY],body)
        self.assertLess(len(brief),len(body))

    async def test_full_request_and_legacy_no_cursor_keep_their_api_contract(self):
        await self.prime()
        await self.read(page(self.now),full=True)
        self.assertEqual(self.calls(),[{'full':True}])
        old=city.output(f'{self.now:%m-%d} 周二 {self.now:%H:%M}\n你在：公园\n在做：赏花')
        self.assertIs(await self.read(old),old)
        self.assertEqual(self.calls(),[{}])
        await self.read(old)
        self.assertEqual(self.calls(),[{}])

    async def test_unknown_delta_resyncs_once_preserving_consumed_speech(self):
        await self.prime()
        self.fish.tool_mail=Mock()
        speech="小鱼#123（消息，今天 12:04）：\n> 临时改时间。"
        delta=change(self.now,'街景变了\n'+speech)
        result=await self.read(delta,page(self.now,place="书店"))
        self.assertEqual(self.calls(),[{'after':'a.123'},{}])
        self.assertIn("你在：书店",view.overview_text(result))
        self.fish.tool_mail.capture.assert_called_once_with([speech],self.now.timestamp(),autonomous=True)
        self.fish.tool_mail.flush.assert_called_once()

    async def test_different_place_or_changed_activity_resyncs_before_use(self):
        for line in ('你在：码头','在做：打零工','同时：聊天','陌生菜单（world_do）：\n· 错误条目 broken'):
            self.link.reset()
            await self.prime()
            fresh=page(self.now,place="码头")
            self.assertIs(await self.read(change(self.now,line),fresh),fresh)
            self.assertEqual(self.calls(),[{'after':'a.123'},{}])

    async def test_elapsed_task_and_stale_clock_never_invent_current_activity(self):
        await self.prime(task="洗碗（12:03 结束）")
        # A known transition skips the delta entirely, even when the full read fails.
        self.assertIsNone(await self.read(TimeoutError()))
        self.assertEqual(self.calls(),[{}])
        self.assertFalse(self.link.after)
        await self.prime()
        self.assertIsNone(await self.read(change(self.now-timedelta(minutes=4)),city.output("读不到")))
        self.assertFalse(self.link.after)

    async def test_scope_expiry_midnight_and_new_client_start_from_baseline(self):
        await self.prime()
        self.now+=timedelta(minutes=26)
        await self.read(page(self.now))
        self.assertEqual(self.calls(),[{}])
        self.fish.store.data['key_hash']='changed'
        await self.read(page(self.now))
        self.assertEqual(self.calls(),[{}])
        self.tool.mcp_client=Mock()
        await self.read(page(self.now))
        self.assertEqual(self.calls(),[{}])
        self.now=self.now.replace(hour=23,minute=59)
        await self.read(page(self.now))
        self.now+=timedelta(minutes=2)
        await self.read(page(self.now))
        self.assertEqual(self.calls(),[{}])

    async def test_timeouts_auth_and_throttling_never_retry_or_forge_facts(self):
        for problem in (TimeoutError(),native.native.result("[E_RATE] 等一下",True),
                        native.native.result("[E_AUTH] 无效",True)):
            self.link.reset()
            await self.prime()
            self.assertIsNone(await self.read(problem))
            self.assertEqual(self.calls(),[{'after':'a.123'}])
            self.assertFalse(self.link.after)

    async def test_footer_weather_change_and_incomplete_location_need_a_fresh_read(self):
        for body in ("—— 现在 12:05 · 在家 · 小雨 · after: b.456",
                     "12-22 周二 12:05 · 晴\n你在：码头\n—— 现在 12:05 · 在码头 · after: b.456"):
            self.now=self.now.replace(hour=12,minute=0)
            self.link.reset()
            await self.prime()
            current=page(self.now,place="码头")
            self.assertIs(await self.read(city.output(body),current),current)
            self.assertEqual(self.calls(),[{'after':'a.123'},{}])

    async def test_server_returning_a_whole_new_scene_is_not_read_twice(self):
        await self.prime()
        full=page(self.now,place="公园",cursor="fresh.01")
        self.assertIs(await self.read(full),full)
        self.assertEqual(self.calls(),[{'after':'a.123'}])
        self.assertEqual(self.link.after,"fresh.01")

    async def test_rebinding_to_the_same_identity_still_needs_a_new_baseline(self):
        await self.prime()
        self.binding=dict(self.binding)
        self.fish.store.data['binding']=self.binding
        await self.read(page(self.now))
        self.assertEqual(self.calls(),[{}])

    async def test_quoted_or_mock_cursor_cannot_be_used(self):
        for fake in ("> after: fake","· after: fake","after: bad other","> —— 现在 12:00 · after: fake"):
            self.assertEqual(city.token(fake),"")
        self.assertEqual(city.token("—— 现在 12:00 · 在家 · after: opaque.123_z-A"),"opaque.123_z-A")

    async def test_rebinding_during_network_read_discards_observation(self):
        await self.prime()
        async def change_binding(*args,**kw):
            self.fish.store.data['binding']=dict(self.binding)
            return change(self.now)
        self.tool.call=AsyncMock(side_effect=change_binding)
        self.assertIsNone(await view.read_overview(self.fish,self.binding))
        self.assertFalse(self.link.after)
        self.tool.call.assert_awaited_once()


if __name__=='__main__':
    unittest.main(argv=[__file__])
