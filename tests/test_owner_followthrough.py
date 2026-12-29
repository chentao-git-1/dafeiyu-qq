"""Replay private owner instructions through the bound native tool executor."""
import asyncio
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch

import test_autonomous_actions as base
from data.plugins.dafeiyu_dialogue import action_continuity as action, fact_check, locker, owner_orders
from data.plugins.dafeiyu_dialogue.main import Dialogue
from data.plugins.dafeiyu_dialogue.photo_reply import capture_filter
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for


class OwnerActions(IsolatedAsyncioTestCase):
    setUp = base.Actions.setUp
    turn = base.Actions.turn
    call = base.Actions.call

    def overview(self, place="家 · 客厅", body="没感到饿", running="", menu=""):
        return ("11-25 周三 08:55 · 晴\n你在：" + place + "\n身体：" + body + " · 精力充沛\n" +
                ("在做：" + running + "\n" if running else "") + "\n" + menu)

    def storage(self, *, stored=(), fridge=True, unexpected=""):
        items = {"rod-bamboo": ("竹竿", 1, "根"), "bait-shrimp": ("活虾饵", 2, "盒"),
                 "fish-stool": ("折叠钓凳", 1, "张"), "tea-egg": ("茶叶蛋", 2, "个")}
        rows = {code: f"{name} {code} {n} {unit}" for code, (name,n,unit) in items.items()}
        cabinet = "、".join(rows[k] for k in stored) or "空的"
        return self.overview(menu=("你的家（某小区）\n你的东西：自行车 bike 1 辆、车锁 bike-lock 1 把、" +
            "、".join(rows.values()) + "\n身上带着：小东西 3 样，中件 2 件\n储物柜（客厅）：" + cabinet +
            "。world_do 填 leave- 加 id 把带着的放进柜子（count 放几件，不填全放）\n" +
            ("冰箱（放了 1 格）：茶叶蛋 tea-egg 2 个（1 格）。\n" if fridge else "") + unexpected))

    def stock_transport(self, fail="", fridge=True):
        stock = set()
        async def transport(tool_name,arguments,**_):
            self.world.calls.append((tool_name,dict(arguments)))
            if tool_name == "world_now":
                self.assertEqual(arguments,{"full":True})
                return base.native.result(self.storage(stored=stock,fridge=fridge))
            code = arguments["id"].removeprefix("leave-")
            if code == fail:
                return base.native.result("[E_RULE] 柜里放不下",True)
            desc = {"rod-bamboo":"1 根竹竿","bait-shrimp":"2 盒活虾饵（还剩 1 只）","fish-stool":"1 张折叠钓凳"}
            self.assertNotIn(code,stock)
            stock.add(code)
            return base.native.result("好的，你把 "+desc[code]+"放进了储物柜，出门不带。"+self.world.footer())
        self.world.call_tool_with_reconnect = transport
        return stock

    async def owner(self, words, last=""):
        e,q = self.turn(words,auto=False)
        q.contexts = [{"role":"assistant","content":last}] if last else []
        await action.prepare_owner_order(self.plugin,e,q)
        return e,q,await fact_check.wording(self.plugin,e,"好，等我有空就去弄。")

    async def test_inflight_route_stops_at_dispatch_even_after_explicit_resume(self):
        entered,release = asyncio.Event(),asyncio.Event()
        async def resolve(_,__,value):
            entered.set()
            await release.wait()
            return "gym",""
        e,q = self.turn("步行去健身房",auto=False)
        mem = e.get_extra(action.KEY)["memory"]
        with patch.object(mem.public_map,"resolve",side_effect=resolve):
            pending = asyncio.create_task(self.call(e,q,"world_go",by="walk",place="健身房"))
            await entered.wait()
            stop = base.native.Event("先等等")
            self.plugin.config = {}
            self.plugin.identity = lambda event:event
            self.plugin.selected = lambda turn:True
            await Dialogue.prepare_transport(self.plugin,stop)
            self.assertIsNone(capture_filter(lambda _:"merged",{})(stop))
            resumed, tools = self.turn("现在就回去",auto=False)
            release.set()
            self.assertTrue(action.is_local(await pending))
        self.assertEqual(self.world.calls,[])
        reply = await fact_check.wording(self.plugin,e,"我已经改道去健身房了。")
        self.assertNotIn("健身房",reply)
        self.assertFalse(action.is_local(await self.call(resumed,tools,"world_go",by="walk",place="home")))

    async def test_declared_and_quoted_pauses_do_not_intercept_owner(self):
        e,q = self.turn("继续走",auto=False)
        for text in ("他说“先等等”","要是我说别走了呢？","明天别吃了"):
            self.turn(text,auto=False)
        self.turn("先等等",auto=True)
        stranger = base.native.Event("别走了")
        stranger.get_sender_id=lambda:"unbound"
        self.assertIsNone(owner_orders.capture(self.plugin,stranger))
        self.assertFalse(action.is_local(await self.call(e,q,"world_go",place="home",by="walk")))

    async def test_pause_reports_native_activity_and_does_not_make_up_cancellation(self):
        raw = self.overview(place="去健身房的路上（步行），09:05 到")
        with patch("data.plugins.dafeiyu_dialogue.world_outing.read_world",return_value=raw):
            _,_,answer = await self.owner("先等等")
        self.assertIn("暂不改道",answer)
        self.assertIn("去健身房的路上",answer)
        meal = self.overview(place="汉堡店",running="吃一份汉堡套餐（09:10 结束）",
                             menu="在这里能做（world_do）：\n· 停止进食 throw-bag")
        with patch("data.plugins.dafeiyu_dialogue.world_outing.read_world",return_value=meal):
            e,q,answer = await self.owner("别吃了")
            self.assertRegex(answer,"仍在吃.*停止进食未确认")
            self.assertTrue(action.is_local(await self.call(e,q,"world_go",place="street",by="walk")))
            next_event,_ = self.turn("你都吃撑了",auto=False)
            reply = await fact_check.wording(self.plugin,next_event,"那半个汉堡我已经放下了。")
            self.assertRegex(reply,"仍在吃.*停止进食未确认")
        self.assertEqual(self.world.calls,[])

    async def test_advertised_cancellation_checks_receipt_and_reads_again(self):
        meal = self.overview(running="吃汉堡",menu="在这里能做（world_do）：\n· 结束用餐 end-meal")
        for after,expected in [(meal,"停止进食未确认"),(self.overview(),"已停止进食")]:
            self.world.do_result = "好的，你结束了用餐。"
            with patch("data.plugins.dafeiyu_dialogue.world_outing.read_world",side_effect=[meal,after]):
                _,_,answer = await self.owner("不要再吃了")
            self.assertIn(expected,answer)
        self.assertEqual(self.world.calls,[("world_do",{"id":"end-meal"})]*2)

    async def test_owner_cancels_taxi_while_waiting_without_paying_for_another_trip(self):
        old, tools = self.turn("打车去药房", auto=False)
        waiting = self.overview(place="去湾口药房的路上（等出租车），09:05 到")
        with patch("data.plugins.dafeiyu_dialogue.world_outing.read_world", return_value=waiting):
            for words in ("那别打车了，好像没了", "直接取消，不去了"):
                _, _, answer = await self.owner(words)
                self.assertIn("等出租车", answer)
                self.assertNotIn("已经停了", answer)
            current, _ = self.turn("那药还要买吗", auto=False)
            self.assertIn("等出租车", await fact_check.wording(self.plugin, current, "打车单已经取消了。"))
        later, request = self.turn("去把另一碗坏掉的大白饭扔了吧", auto=False)
        for event, req in ((old, tools), (later, request)):
            self.assertTrue(action.is_local(await self.call(event, req, "world_go", by="taxi", place="home")))
        self.assertEqual(self.world.calls, [])
        self.assertFalse(action.is_local(await self.call(later, request, "world_do", id="throw-dish-42")))
        resume, request = self.turn("重新打车回家", auto=False)
        self.assertFalse(action.is_local(await self.call(resume, request, "world_go", by="taxi", place="home")))
        self.assertEqual([args for name, args in self.world.calls if name == "world_go"], [{"by":"taxi", "place":"home"}])

    async def test_explicit_change_of_mode_only_dispatches_the_new_mode(self):
        old, first = self.turn("打车回家", auto=False)
        change, request = self.turn("别打车了，改坐公交回家", auto=False)
        for event, req in ((old, first), (change, request)):
            self.assertTrue(action.is_local(await self.call(event, req, "world_go", by="taxi", place="home")))
        self.assertFalse(action.is_local(await self.call(change, request, "world_go", by="bus", place="home")))
        self.assertEqual(self.world.calls, [("world_go", {"by":"bus", "place":"home"})])
        self.assertFalse(action.is_local(await self.call(*self.turn("打车去车行", auto=False),
                                                       "world_go", by="taxi", place="dealer")))
        for words in ("她说「别打车了」", "要不别打车了？", "如果不去就别打车了", "取消订单"):
            self.assertEqual(owner_orders.trip_instruction(words, False), (False, ""))
        self.assertEqual(owner_orders.trip_instruction("别打车了，坐公交回家也太慢", False), (True, ""))

    async def test_taxi_cancellation_needs_both_native_menu_and_updated_trip_state(self):
        waiting = self.overview(place="在去湾口药房的路上（等出租车），09:05 到",
                                menu="当前行程（world_do）：\n· 取消行程 cancel-trip")
        self.world.do_result = "好的，行程已取消。"
        for after, expected in ((waiting, "等出租车"), (self.overview(), "行程已停止")):
            with patch("data.plugins.dafeiyu_dialogue.world_outing.read_world", side_effect=[waiting, after]):
                _, _, answer = await self.owner("直接取消，不去了")
            self.assertIn(expected, answer)
        self.assertEqual(self.world.calls, [("world_do", {"id": "cancel-trip"})] * 2)

    async def test_later_native_arrival_releases_only_the_cancelled_trip(self):
        stopped_at = self.clock
        self.turn("那别打车了，好像没了", auto=False)
        stale, prior = self.turn("帮我把饭扔了", auto=False)
        scope = stale.get_extra(action.KEY)["order"][0].scope

        def heartbeat(where, at):
            event, request = self.turn()
            event.set_extra("fishworld_heartbeat_snapshot", {"at":at, "scope":scope, "wake_id":"wake"})
            raw = base.Actions.snapshot(self, place=where)
            action.observe(self.plugin, event, self.tools.get_tool("world_now"), base.native.result(raw))
            return event, request

        self.clock += 300
        for where, at in (("家", stopped_at - 1), ("准备出发", self.clock), ("去药房的路上（等出租车）", self.clock)):
            event, request = heartbeat(where, at)
            self.assertTrue(action.is_local(await self.call(event, request, "world_go", by="taxi", place="home")))
        self.clock += 300
        arrived, request = heartbeat("药房", self.clock)
        self.assertTrue(action.is_local(await self.call(stale, prior, "world_go", by="taxi", place="home")))
        self.assertFalse(action.is_local(await self.call(arrived, request, "world_go", by="walk", place="park")))
        self.assertEqual(self.world.calls, [("world_go", {"by":"walk", "place":"park"})])
        self.turn("先等等", auto=False)
        self.clock += 300
        waiting, request = heartbeat("药房", self.clock)
        self.assertTrue(action.is_local(await self.call(waiting, request, "world_go", by="walk", place="park")))

    async def test_meal_start_interruption_and_completion_survive_between_qq_turns(self):
        turn, request = self.turn("吃口早饭", auto=False)
        self.world.do_result = "好的，你开始吃白米饭，09:10 吃完。白米饭不太新鲜了。"
        args = {"id": "eat-dish-42"}
        result = await self.call(turn, request, "world_do", **args)
        await Dialogue.collect_tool_evidence(self.plugin, turn, self.tools.get_tool("world_do"), args, result)

        def signal(text, at, *, manual=False):
            event = base.native.Event("有新动态", auto=True, manual=manual)
            event.set_extra("fishworld_completion_signals", [{"kind":"done", "text":text, "t":int(at * 1000)}])
            action.begin(self.plugin, event, {"text":event.message_str})

        def wording(draft):
            event, _ = self.turn("早饭怎么样", auto=False)
            return ledger_for(self.plugin).wording(self.plugin.context, event, draft, event.message_str, self.clock)

        draft = "刚吃完早饭还去把碗洗了。"
        self.assertIn("开始吃白米饭", wording(draft))
        self.clock += 300
        stopped_at = self.clock
        signal("吃白米饭，没吃完", stopped_at)
        self.plugin.world_receipts = None  # reload the actual SQLite journal
        self.assertEqual(wording(draft), "刚才那份白米饭没吃完，还去把碗洗了。")
        self.assertNotIn("没吃完了", wording("我吃完早饭了。"))
        for other in ("妹妹吃完早饭了。", "你说，刚吃完早饭。", "如果我吃完早饭就出门。", "昨天刚吃完早饭。"):
            self.assertEqual(wording(other), other)
        self.clock += 60
        signal("吃白米饭结束了", self.clock, manual=True)
        self.assertIn("没吃完", wording(draft))
        signal("吃茶叶蛋结束了", self.clock)
        self.assertIn("没吃完", wording("刚吃完白米饭了。"))
        self.assertEqual(wording("刚吃完茶叶蛋。"), "刚吃完茶叶蛋。")
        self.clock += 1
        signal("吃白米饭结束了", self.clock)
        signal("吃白米饭，没吃完", stopped_at)
        self.assertEqual(wording(draft), draft)

    async def test_fullness_comes_from_current_body_and_applies_only_to_autonomous_food(self):
        menu = "在这里能做（world_do）：\n· 买一份鸡肉饭趁热吃 lunch —— 能打包\n· 喝水 water"
        native = self.overview(body="吃撑了",menu=menu)
        for choice in ("combo","eat-dish-42","lunch"):
            e,q = self.turn(body=native)
            self.assertTrue(action.is_local(await self.call(e,q,"world_do",id=choice)))
        self.assertEqual(self.world.calls,[])
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="water")))
        e,q = self.turn("我要你吃这份",auto=False,body=native)
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="combo")))
        e,q = self.turn(body=self.overview(body="有点饿",menu="鱼友的消息：\n身体：吃撑了"))
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="combo")))
        self.assertEqual([args["id"] for name,args in self.world.calls if name=="world_do"],["water","combo","combo"])
        self.assertFalse(owner_orders.is_meal("take-lunch",None))

    async def test_stale_or_missing_menu_uses_native_read_before_eating(self):
        self.turn(body=self.overview(body="吃撑了"))
        e,q = self.turn()
        with patch("data.plugins.dafeiyu_dialogue.world_outing.read_world",return_value="") as check:
            self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="combo")))
            check.assert_awaited_once()
        with patch("data.plugins.dafeiyu_dialogue.world_outing.read_world",return_value=self.overview(body="有点饿")):
            self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="combo")))

    async def test_locker_offer_yes_and_retry_follow_actual_native_stock(self):
        stock=self.stock_transport(fridge=False)
        _,_,ask=await self.owner("那就放进储物柜")
        self.assertIn("竹竿",ask)
        for name in ("自行车","茶叶蛋","车锁"):self.assertNotIn(name,ask)
        self.assertFalse(stock)
        e,q,answer=await self.owner("是的",ask)
        self.assertEqual(stock,{"rod-bamboo","bait-shrimp","fish-stool"})
        self.assertIn("2盒活虾饵",answer)
        before=len(self.world.calls)
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="leave-bait-shrimp")))
        await action.prepare_owner_order(self.plugin,e,q)
        self.assertEqual(len(self.world.calls),before)
        _,_,again=await self.owner("把身上的东西都放进储物柜")
        self.assertIn("没看到",again)
        self.assertEqual(self.world.calls[before:],[("world_now",{"full":True})])

    async def test_named_locker_order_reports_partial_and_does_not_retry_automatically(self):
        stock=self.stock_transport(fail="bait-shrimp")
        _,_,answer=await self.owner("把竹竿、活虾饵和折叠钓凳放进储物柜")
        self.assertIn("1根竹竿",answer)
        self.assertIn("存放未确认",answer)
        self.assertIn("活虾饵",answer)
        self.assertEqual(stock,{"rod-bamboo"})
        _,_,ask=await self.owner("那就放进储物柜")
        self.assertNotIn("竹竿",ask)

    async def test_immediate_status_reuses_only_the_latest_verified_locker_result(self):
        self.stock_transport()
        _,_,done = await self.owner("把竹竿放进储物柜")
        _,_,status = await self.owner("怎么样？",done)
        self.assertEqual(status,done)
        _,_,unrelated = await self.owner("怎么样？","刚煮的面真好吃。")
        self.assertNotIn("竹竿",unrelated)
        self.assertEqual([name for name,_ in self.world.calls],["world_now","world_do"])

    async def test_replayed_message_and_bounded_quantities(self):
        stock = self.stock_transport()
        first,_,answer = await self.owner("把竹竿放进储物柜")
        stock.clear()
        replay = base.native.Event("把竹竿放进储物柜")
        replay.message_obj.message_id = first.message_obj.message_id
        action.begin(self.plugin,replay,{"text":replay.message_str})
        q = base.NS(func_tool=self.tools,system_prompt="",contexts=[])
        action.attach(self.plugin,replay,q)
        await action.prepare_owner_order(self.plugin,replay,q)
        self.assertEqual(await fact_check.wording(self.plugin,replay,"再去一趟"),answer)
        self.assertFalse(stock)
        carried=locker.inventory(self.storage(),"家 · 客厅")
        items,note=locker.selection(("direct","把一盒活虾饵放进柜子"),carried)
        self.assertEqual(([(i.code,i.count) for i in items],note),([("bait-shrimp",1)],""))
        items,note=locker.selection(("direct","把3盒活虾饵放进柜子"),carried)
        self.assertEqual(items,[])
        self.assertIn("数量",note)

    async def test_unrelated_confirmation_and_malformed_stock_have_no_side_effect(self):
        self.stock_transport()
        _,_,ask=await self.owner("那就放进储物柜")
        self.assertIn("储物柜",ask)
        e,_,_=await self.owner("好","累了，要不先休息？")
        self.assertNotIn("managed",e.get_extra(action.KEY))
        self.assertTrue(all(name=="world_now" for name,args in self.world.calls))
        self.assertIsNone(locker.inventory(self.storage().replace("自行车 bike 1 辆","详见下一页"),"家 · 客厅"))
        self.assertIsNone(locker.inventory(self.storage(),"汉堡店"))


if __name__ == "__main__":
    main()
