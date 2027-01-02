"""No network: replay the rejected calls through AstrBot's bound MCP executor."""
import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import test_autonomous_actions as base
from test_fishworld_followthrough import result
from data.plugins.astrbot_plugin_fishworld.fishing import Fishing
from data.plugins.astrbot_plugin_fishworld.main import FishWorldPlugin
from astrbot.core.agent.mcp_client import MCPTool, MCPClient
from mcp.types import Tool
from data.plugins.dafeiyu_dialogue import action_continuity as action
from data.plugins.dafeiyu_dialogue.world_choices import NativeMenu
from dafeiyu.world.action_checks import Bag, Route
from dafeiyu.world import experience_context


SHOP = ("在这里能买（world_do 填 id，count 是买几件）：\n"
        "· 面粉 flour —— 18 贝一袋\n· 猪肉 pork —— 18 贝一份\n· 青椒 pepper —— 售罄\n")
FISH = ("钓鱼（在礁石上，world_do 填 cast- 加鱼饵 id 甩一竿，最多等 5 分钟，鱼咬钩就收竿；一天最多 20 竿）：\n"
        "· 用活虾饵甩一竿 cast-bait-shrimp —— 你有 1 盒\n· 用鱼饵甩一竿 cast-bait-plain —— 你有 1 盒\n")
CLOSET = ("衣柜（30 格放了 15 格；world_update 填 outfit 换衣服：整套填一个 id）：\n"
          "· 雾蓝加绒褙子（整套） wear-hanfu-mist —— 厚，汉服\n"
          "· 红毛衣 wear-red —— 晾在阳台上\n")
NOTES = ("手边带着的能做（哪个房间都行）：\n"
         "· 在笔记本上写几行 journal —— 一天一页；今天这页还能写 51 字；主人页上看得到\n")
PURCHASE = "你买了 1 份猪肉，花了 18 贝，还剩 306 贝。"
QUOTA = "[E_QUOTA] 今天打零工的次数用完了（每天 4 次），明天再来"
RULE = "[E_RULE] count 只在 world_now 那一块写了 count 时填（买几件、扔几件……），这件事不用填"
GO = "好的。17:44 出发：步行到海边·南湾（1 分钟，走沿海路），17:45 到海边·南湾。\n—— 现在 17:43 · 在去海边·南湾的路上（准备出发），17:45 到"


class Replay(unittest.IsolatedAsyncioTestCase):
    turn = base.Actions.turn
    call = base.Actions.call
    snapshot = base.Actions.snapshot

    def setUp(self):
        base.Actions.setUp(self)
        for name, fields in (("world_update", ("outfit",)), ("world_profile", ()), ("world_history", ("limit","date"))):
            tool = Tool(name=name, description=name, inputSchema={"type":"object", "properties":{
                k:{"type":"string"} for k in fields}})
            self.tools.add_tool(MCPTool(tool, self.world, "fish-world"))
        self.world.call_tool_with_reconnect = self.transport
        self.reads, self.writes, self.results = [], [], []
        self.now = self.snapshot(place="潮汐生活超市", extra=SHOP)
        self.profile = "听澜#42\n钱包：324 贝\n东西：竹竿 rod-bamboo 1 根（还新，用过几回）、鱼饵 bait-plain 2 盒（家里放着 1 盒）\n—— 现在 08:55 · 在家"
        self.on_read = lambda: None

    async def transport(self, tool_name, arguments, read_timeout_seconds):
        if tool_name in ("world_now","world_profile","world_history"):
            self.reads.append(tool_name)
            self.on_read()
            return result({"world_now":self.now,"world_profile":self.profile,
                           "world_history":"08:55  买了 1 份猪肉，花了 18 贝。"}[tool_name])
        self.writes.append((tool_name, dict(arguments)))
        reply = self.results.pop(0) if self.results else "好的，已经做完了。"
        if isinstance(reply, BaseException):
            raise reply
        return result(reply, reply.startswith(("[E_", "error:")))

    async def test_0835_unique_clothes_use_only_own_id(self):
        e,q = self.turn(body=self.snapshot(extra=CLOSET))
        args = {"outfit":"雾蓝加绒褙子"}
        reply = await self.call(e,q,"world_update",**args)
        expected = {"outfit":"wear-hanfu-mist"}
        self.assertEqual(self.writes,[("world_update",expected)])
        self.assertEqual(action.effective_arguments(e,q.func_tool.get_tool("world_update"),args,reply),expected)
        for target in ("红毛衣","雾蓝加绒褙子","别人的衣服"):
            more = CLOSET+"· 雾蓝加绒褙子 wear-second —— 夏装\n"
            e,q=self.turn(body=self.snapshot(extra=more))
            self.assertTrue(action.is_local(await self.call(e,q,"world_update",outfit=target)))
        self.assertEqual(len(self.writes),1)

    async def test_clothing_receipts_expire_and_a_new_closet_wins(self):
        closet=("衣柜（world_update 填 outfit 换衣服）：\n"
                "· 棉服（外套） wear-coat-test —— 未穿着\n"
                "· 家居服 wear-test —— 厚（正穿着）\n"
                "· 毛衣 wear-knit —— 在洗衣机里，08:56 洗好")
        turn=self.turn(body=self.snapshot(extra=closet))
        for code in ("wear-test","off-wear-coat-test","wear-knit+wear-pants"):
            self.assertTrue(action.is_local(await self.call(*turn,"world_update",outfit=code)),code)
        self.assertFalse(self.writes)
        self.clock+=51
        await self.call(*turn,"world_update",outfit="wear-knit")
        self.results=["[E_RULE] 你没穿着测试棉服。脱外套：outfit 填 off- 加穿着的外套的 id（你身上没穿外套）"]
        turn=self.turn(body=self.snapshot())
        await self.call(*turn,"world_update",outfit="off-wear-coat-test")
        self.assertTrue(action.is_local(await self.call(*turn,"world_update",outfit="off-wear-coat-test")))
        turn=self.turn(body=self.snapshot(extra=closet.replace("未穿着","正穿着")))
        await self.call(*turn,"world_update",outfit="off-wear-coat-test")
        self.assertEqual([a["outfit"] for _,a in self.writes],
                         ["wear-knit","off-wear-coat-test","off-wear-coat-test"])
        self.results=["[E_RULE] 毛衣在洗衣机里，09:15 洗好"]
        fresh = closet.replace("在洗衣机里，08:56 洗好","厚")
        turn=self.turn(body=self.snapshot(extra=fresh))
        await self.call(*turn,"world_update",outfit="wear-knit+wear-pants")
        checks=turn[0].get_extra(action.KEY)["memory"].checks
        self.assertTrue(checks.check("world_update",{"outfit":"wear-knit"},self.clock+120))
        self.assertFalse(checks.check("world_update",{"outfit":"wear-pants"},self.clock+120))
        self.assertFalse(checks.check("world_update",{"outfit":"wear-knit"},self.clock+20*60))

    async def test_scoped_show_deadline_and_refresh(self):
        self.clock=self.start.replace(hour=19,minute=35,second=0).timestamp()
        self.results=["[E_RULE] 20:00 这一场，19:45 才开始进场"]
        venue=lambda extra="": self.turn(body=self.snapshot(place="剧场",extra=extra))
        await self.call(*venue(),"world_do",id="show-7")
        self.clock+=300
        turn=venue()
        note=await self.call(*turn,"world_do",id="show-7")
        self.assertTrue(action.is_local(note))
        self.assertIn("19:45",action.raw_text(note))
        await self.call(*turn,"world_do",id="show-8")
        self.clock+=300
        await self.call(*venue(),"world_do",id="show-7")
        self.assertEqual([a["id"] for _,a in self.writes],["show-7","show-8","show-7"])
        turn=venue("· 21:00《测试》喜剧 · 90 分钟（21:00–22:30）票 30 贝 show-9 —— 简介。；20:45 起能进场")
        self.assertTrue(action.is_local(await self.call(*turn,"world_do",id="show-9")))
        await self.call(*venue("· 21:00 演出 show-9 —— 现在可以进场"),"world_do",id="show-9")
        self.assertEqual(self.writes[-1][1]["id"],"show-9")

    async def test_current_room_rest_garden_and_read_cursor(self):
        turn=self.turn(body=self.snapshot(place="超市 · 生鲜区"))
        self.assertTrue(action.is_local(await self.call(*turn,"world_go",place="生鲜区")))
        turn=self.turn(body=self.snapshot(task="休息（09:00 结束）",place="家 · 卧室"))
        self.assertTrue(action.is_local(await self.call(*turn,"world_go",place="home",by="walk")))
        self.assertTrue(action.is_local(await self.call(*turn,"world_do",id="rest")))
        turn=self.turn(body=self.snapshot(place="菜园",extra="· 1 号畦：菠菜，尚未成熟\n· 3 号畦：蒜苗，几片叶子"))
        self.assertTrue(action.is_local(await self.call(*turn,"world_do",id="pick-1")))
        self.assertFalse(self.writes)
        await self.call(*turn,"world_do",id="pick-3")
        self.assertEqual(self.writes,[("world_do",dict(id="pick-3"))])
        tool=turn[1].func_tool.get_tool("world_now")
        # Model reads return immediately. The notification listener handles
        # the wait while the caller's own valid cursor remains intact.
        for args, expected in [({"wait":12},{}),({"wait":5,"after":"abc"},{"after":"abc"}),
                               ({"full":True,"after":" ","wait":1},{"full":True})]:
            action.before_read(turn[0],tool,args)
            self.assertEqual(args,expected)
            self.assertEqual(turn[0].get_extra(action.KEY)["resume_on"],"其他变化")

    async def test_1450_work_quota_survives_reloading_and_other_actions_reset_next_day(self):
        self.results = [QUOTA]
        await self.call(*self.turn(),"world_do",id="work")
        del self.plugin.world_action_memory
        e,q=self.turn(body=self.snapshot(place="别的餐厅"))
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="work")))
        await self.call(e,q,"world_do",id="stroll")
        await self.call(e,q,"world_say",fish="阿澄#9999",text="一起看看海吧")
        self.clock += 86400
        await self.call(*self.turn(),"world_do",id="work")
        self.assertEqual([args.get("id",tool) for tool,args in self.writes],["work","stroll","world_say","work"])

    async def test_1506_already_carried_keeps_bait_choice_and_no_extra_reads(self):
        e,q=self.turn()
        note=await self.call(e,q,"world_do",id="carry-rod-bamboo")
        self.assertTrue(action.is_local(note))
        self.assertIn("全带",action.raw_text(note))
        await self.call(e,q,"world_do",id="carry-bait-plain",count=1)
        self.assertEqual(self.writes,[("world_do",dict(id="carry-bait-plain",count=1))])
        self.assertEqual(self.reads,["world_profile"])
        self.assertIsNone(Bag.read(self.profile.replace("竹竿","…竹竿"), self.clock))

    async def test_1533_bare_cast_returns_real_choices_without_selecting_or_debiting(self):
        self.now = self.snapshot(place="海边·南湾",extra=FISH)
        e,q=self.turn()
        for code in ("cast","cast-","cast-bait-unknown"):
            note = await self.call(e,q,"world_do",id=code)
            self.assertTrue(action.is_local(note))
            for bait in ("cast-bait-shrimp","cast-bait-plain"):
                self.assertIn(bait,action.raw_text(note))
        self.assertFalse(self.writes)
        self.assertEqual(self.reads,["world_now"])

    async def test_1737_only_remove_redundant_count_preserve_receipt_identity(self):
        e,q=self.turn(body=self.snapshot(extra=FISH))
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="cast-bait-plain",count=2)))
        args = dict(id="用活虾饵甩一竿",count=1)
        reply=await self.call(e,q,"world_do",**args)
        expected=dict(id="cast-bait-shrimp")
        self.assertEqual(self.writes,[("world_do",expected)])
        self.assertEqual(action.effective_arguments(e,q.func_tool.get_tool("world_do"),args,reply),expected)
        self.assertFalse(self.reads)

    async def test_home_lobby_ride_after_wait_and_preview(self):
        menu = "上楼（world_do）：· 上楼回家 upstairs"
        view = self.snapshot(place="听澜楼下", extra=menu).replace(
            "在这里能做", "电动车：停在家楼下（电还有 99%，在充电；车筐坏了）\n在这里能做")
        e,q = self.turn(body=view)
        self.results = [
            "好的，你在大堂门口等人。\n—— 现在 08:55 · 在听澜楼下 · 在做：在大堂门口等人",
            "去浪花汉堡有 4 种走法，world_go 时 by 填其中一个：\n· 骑电动车 ebike —— 19 分钟",
            "好的。08:56 出发：骑电动车到浪花汉堡（19 分钟），09:15 到浪花汉堡。\n"
            "—— 现在 08:55 · 在去浪花汉堡的路上（准备出发），09:15 到",
        ]
        await self.call(e,q,"world_do",id="wait")
        await self.call(e,q,"world_go",place="burger")
        route = e.get_extra(action.KEY)["memory"].checks.route
        self.assertEqual((route.place,route.site), ("听澜楼下","听澜楼下"))
        await self.call(e,q,"world_go",place="burger",by="ebike")
        self.assertEqual(self.writes, [
            ("world_do", {"id":"wait"}),
            ("world_go", {"place":"burger"}),
            ("world_go", {"place":"burger","by":"ebike"})])
        self.assertEqual((route.mode,route.target), ("ebike","burger"))

    async def test_immediate_go_home_refreshes_route_before_ride(self):
        view = self.snapshot(place="海棠苑楼下").replace("在这里能做", "自行车：停在家楼下\n在这里能做")
        e,q = self.turn(body=view)
        route = e.get_extra(action.KEY)["memory"].checks.route
        self.results = ["好的，你上楼回到了家。\n—— 现在 08:55 · 在家"]
        await self.call(e,q,"world_go",place="home")
        self.assertEqual((route.place, route.site, route.room), ("家","家",()))
        self.clock += 7
        self.now = self.snapshot(place="家 · 客厅").replace("在这里能做", "自行车：停在家楼下\n在这里能做")
        await self.call(e,q,"world_go",place="burger",by="bike")
        self.assertEqual(self.writes, [
            ("world_go", {"place":"home"}),
            ("world_go", {"place":"burger","by":"bike"})])

    def test_downstairs_receipt_and_lobby_menu_are_scoped_to_home(self):
        route = Route()
        ride = {"by":"ebike","place":"burger"}
        def status(place, menu="", parked="家楼下"):
            raw = self.snapshot(place=place, extra=menu).replace(
                "在这里能做", f"电动车：停在{parked}（电还有 100%）\n在这里能做")
            route.observe("world_now", raw, {}, self.clock)

        status("家 · 客厅")
        route.observe("world_do", "好的，你下楼到了海棠苑楼下。\n—— 现在 08:55 · 在海棠苑楼下",
                      {"id":"downstairs"}, self.clock)
        self.assertFalse(route.check(ride, self.clock))
        self.assertEqual(route.site, "海棠苑楼下")
        status("银杏里楼下", "> 上楼（world_do）：· 上楼回家 upstairs")
        self.assertIn("车停在家", route.check(ride, self.clock))
        status("家 · 客厅", "下楼（world_do）：· 下楼 downstairs —— 到新城楼下，谁都能来的地方")
        status("海棠苑楼下")
        self.assertIn("车停在家", route.check(ride, self.clock))
        status("新城楼下")
        self.assertFalse(route.check(ride, self.clock))
        status("新城楼下", parked="铁马修车铺")
        self.assertIn("车停在铁马修车铺", route.check(ride, self.clock))
        self.clock += 3601
        status("新城楼下")
        self.assertIn("车停在家", route.check(ride, self.clock))

    def test_home_preview_error_and_old_receipt_do_not_confirm_arrival(self):
        route = Route(place="银杏里楼下", site="银杏里楼下", seen=self.clock)
        home = "好的，你上楼回到了家。"
        for text in ("去家有 3 种走法，world_go 时 by 填其中一个：\n—— 现在 08:55 · 在银杏里楼下",
                     "[E_RULE] 现在不能上楼。\n—— 现在 08:55 · 在银杏里楼下",
                     home+"\n—— 现在 08:50 · 在家", home+"\n—— 现在 08:55 · 在银杏里楼下"):
            route.room_receipt({"place":"home"}, text, self.clock+5)
            self.assertEqual((route.place,route.site,route.seen), ("银杏里楼下","银杏里楼下",self.clock))

    async def test_downstairs_ride_reaches_transport_after_route_preview(self):
        view = self.snapshot(place="银杏里楼下").replace(
            "在这里能做", "电动车：停在银杏里（电还有 28%）\n在这里能做")
        e,q = self.turn(body=view)
        self.results = ["去铁马修车铺有 3 种走法，world_go 时 by 填其中一个：\n· 骑电动车 ebike —— 1 分钟"]
        await self.call(e,q,"world_go",place="tiema-bike")
        await self.call(e,q,"world_go",place="tiema-bike",by="ebike")
        self.assertEqual(self.writes, [
            ("world_go", {"place":"tiema-bike"}),
            ("world_go", {"place":"tiema-bike","by":"ebike"})])

    def test_parking_comparison_preserves_location_and_distinct_sites(self):
        for place, parked, blocked in [
            ("海棠苑", "海棠苑楼下", False),
            ("银杏里楼下", "银杏里东区", True),
            ("银杏里东区楼下", "银杏里", True),
            ("银杏里楼下便利店", "银杏里", True),
        ]:
            with self.subTest(place=place, parked=parked):
                route = Route(place=place, seen=self.clock, parking={"bike":(parked,self.clock)})
                note = route.check({"place":"home","by":"bike"}, self.clock+1)
                self.assertEqual(bool(note), blocked)
                self.assertEqual(route.place, place)

    async def test_1743_same_trip_and_parked_vehicle_do_not_block_detour_or_later_ride(self):
        self.clock=self.start.replace(hour=17,minute=43,second=17).timestamp()
        def view(place):
            return self.snapshot(place=place).replace("在这里能做","电动车：停在海边·南湾（电还有 49%）\n在这里能做")
        self.results=[GO]
        await self.call(*self.turn(body=view("海边·北堤")),"world_go",place="beach-s",by="walk")
        self.clock+=8
        e,q=self.turn()
        note = await self.call(e,q,"world_go",place="beach-s",by="walk")
        self.assertIn("17:45",action.raw_text(note))
        note = await self.call(e,q,"world_go",place="home",by="ebike")
        self.assertIn("车停在海边·南湾",action.raw_text(note))
        self.assertEqual(len(self.writes),1)
        await self.call(e,q,"world_go",place="seafood",by="walk")
        self.clock+=120
        await self.call(*self.turn(body=view("海边·南湾")),"world_go",place="home",by="ebike")
        self.assertEqual([r["place"] for _,r in self.writes],["beach-s","seafood","home"])

    async def test_1825_canonical_shop_ids_preserve_quantities_and_real_second_order(self):
        e,q=self.turn(body=self.now)
        self.results=[PURCHASE, PURCHASE]
        args=dict(id="buy-pork", count=2)
        reply=await self.call(e,q,"world_do",**args)
        self.assertEqual(action.effective_arguments(e,q.func_tool.get_tool("world_do"),args,reply),dict(id="pork",count=2))
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="猪肉 pork",count=2)))
        await self.call(e,q,"world_do",id="pork",count=1,repeat_for="另外再留一份")
        await self.call(e,q,"world_do",id="buy-flour")
        self.assertEqual([a["id"] for _,a in self.writes],["pork","pork","flour"])
        self.assertEqual([a.get("count") for _,a in self.writes],[2,1,None])

    async def test_1826_unlisted_does_not_become_purchase_or_new_item(self):
        e,q=self.turn(body=self.now)
        for value in ("vermicelli","宽粉","猪肉 flour","pepper"):
            self.assertTrue(action.is_local(await self.call(e,q,"world_do",id=value)))
        self.assertFalse(self.writes)
        self.assertFalse(self.reads)
        later=self.snapshot(place="新店",extra=SHOP+"· 粉条 vermicelli —— 5 贝一袋\n")
        await self.call(*self.turn(body=later),"world_do",id="vermicelli")
        self.assertEqual(self.writes,[("world_do",dict(id="vermicelli"))])

    async def test_2037_diary_is_never_silently_changed_to_a_public_note(self):
        self.now=self.snapshot(extra=NOTES)
        e,q=self.turn(body=self.now)
        note = await self.call(e,q,"world_do",id="diary",text="我的隐私")
        self.assertTrue(action.is_local(note))
        self.assertIn("主人页可见",action.raw_text(note))
        self.assertFalse(self.writes)
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="journal",text="字"*52)))
        await self.call(e,q,"world_do",id="journal",text="愿意公开的笔记")
        self.assertEqual(self.writes,[("world_do",dict(id="journal",text="愿意公开的笔记"))])
        self.assertNotEqual(experience_context.name("在笔记本上写几行"),experience_context.name("写日记"))

    async def test_money_and_same_item_after_new_income(self):
        e,q=self.turn(body=self.now)
        self.profile=self.profile.replace("324 贝","20 贝")
        blocked=await self.call(e,q,"world_do",id="buy-pork",count=2)
        self.assertTrue(action.is_local(blocked))
        self.assertIn("36 贝",action.raw_text(blocked))
        self.assertFalse(self.writes)
        self.assertEqual(self.reads,["world_profile"])
        self.results=["好的，你在海鲜排档卖了 1 条黑鲷，得到 46 贝，现在有 66 贝。", PURCHASE]
        await self.call(e,q,"world_do",id="sell-fish-blackbream")
        await self.call(e,q,"world_do",id="buy-pork",count=2)
        self.assertEqual(self.writes[-1], ("world_do",dict(id="pork",count=2)))

    async def test_new_orders_cancel_only_related_pending_payment(self):
        e,q=self.turn(body=self.now)
        self.on_read=lambda:self.turn("今天开心吗",auto=False)
        await self.call(e,q,"world_do",id="pork")
        self.assertEqual(len(self.writes),1)
        self.clock+=95
        e,q=self.turn(body=self.snapshot(place="超市",extra=SHOP))
        self.on_read=lambda:self.turn("先别买了",auto=False)
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="pork")))
        self.assertEqual(len(self.writes),1)
        await self.call(e,q,"world_do",id="stroll")
        self.assertEqual(self.writes[-1][1]["id"],"stroll")

    async def test_closed_stream_is_not_reconnected_to_repeat_a_payment(self):
        from anyio import ClosedResourceError
        client=MCPClient()
        client.session=NS(call_tool=AsyncMock(side_effect=ClosedResourceError()))
        client.call_tool_with_reconnect=AsyncMock(side_effect=AssertionError("would reconnect and replay"))
        tool=self.tools.get_tool("world_do")
        tool.mcp_client=client
        tool.parameters["properties"]["request_id"]={"type":"string"}
        e,q=self.turn(body=self.now)
        first=await self.call(e,q,"world_do",id="buy-pork",count=1)
        self.assertTrue(action.is_local(first))
        self.assertIn("不能确认",action.raw_text(first))
        self.assertEqual(self.reads.count("world_history"),1)
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="pork",request_id="different")))
        self.assertEqual(self.reads.count("world_history"),1)
        del self.plugin.world_action_memory
        self.assertTrue(action.is_local(await self.call(*self.turn(body=self.now),"world_do",id="pork",count=1)))
        client.session.call_tool.assert_awaited_once()
        client.call_tool_with_reconnect.assert_not_awaited()
        args=client.session.call_tool.await_args.kwargs["arguments"]
        self.assertEqual(args["id"],"pork")
        self.assertTrue(args["request_id"].startswith("op-"))

    async def test_unconfirmed_sale_keeps_other_sales_and_new_choices_available(self):
        self.results = [TimeoutError(), "好的，你在海鲜排档卖了 1 条鲈鱼，得到 51 贝，现在有 384 贝。"]
        e,q = self.turn()
        for _ in range(2):
            self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="sell-bream")))
        self.assertEqual(len(self.writes),1)
        await self.call(e,q,"world_do",id="sell-bass")
        self.assertEqual(len(self.writes),2)

    async def test_ambiguous_work_reads_status_and_allows_tasks_without_reapplying(self):
        # Start idle. Only the read after the ambiguous write sees a shift.
        e,q=self.turn(body=self.snapshot(extra="打零工（world_do 填 work 上一班）：招 3 个，现在 1 个在上班。"))
        self.now = self.snapshot(task="打零工（09:55 下班）")
        self.results = ["error: Timed out while waiting for response to ClientRequest."]
        note = await self.call(e,q,"world_do",id="work")
        self.assertTrue(action.is_local(note))
        self.assertIn("上班",action.raw_text(note))
        self.assertEqual([a["id"] for _,a in self.writes],["work"])
        self.assertEqual(self.reads,["world_now"])
        await self.call(e,q,"world_do",id="work",request_id="second")
        await self.call(e,q,"world_do",id="task-1")
        self.assertEqual([a["id"] for _,a in self.writes],["work","task-1"])

    async def test_unconfirmed_wording_is_never_silently_replayed_or_logged(self):
        e,q=self.turn()
        self.results=[TimeoutError()]
        for _ in range(2):
            self.assertTrue(action.is_local(await self.call(e,q,"world_say",fish="甲#111", text="第一次的留言")))
        self.assertEqual(len(self.writes),1)
        await self.call(e,q,"world_say",fish="甲#111", text="又想到一个新话题")
        self.assertEqual(len(self.writes),2)
        db = self.plugin.world_action_memory.db
        self.assertFalse(db.exists())
        self.results=[TimeoutError()]
        await self.call(e,q,"world_do",id="sell-bream")
        self.assertTrue(db.is_file())
        saved = db.read_bytes()
        self.assertNotIn("第一次的留言".encode(),saved)
        self.assertNotIn(b"sell-bream",saved)

    async def test_only_one_corrected_attempt_and_no_price_or_quantity_changes(self):
        e,q=self.turn()
        self.results=[RULE,RULE]
        await self.call(e,q,"world_do",id="taste",count=1)
        self.assertEqual([r for _,r in self.writes],[dict(id="taste",count=1),dict(id="taste")])
        self.results=[RULE]
        await self.call(e,q,"world_do",id="taste",count=2)
        self.assertEqual(len(self.writes),3)
        self.assertEqual(self.writes[-1][1]["count"],2)

    async def test_reread_must_not_change_binding_or_accept_stale_shop(self):
        e,q=self.turn()
        self.on_read=lambda:self.state.update(key_hash="changed")
        note=await self.call(e,q,"world_do",id="buy-flour")
        self.assertTrue(action.is_local(note))
        self.assertFalse(self.writes)
        self.assertEqual(self.reads,["world_now"])

    def fishing(self):
        fish=self.plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
        fish.lock = asyncio.Lock()
        fish.follow_scope=lambda e:(e.unified_msg_origin,self.state["key_hash"])
        fish.watch_key_matches=lambda:True
        fish._save_async=AsyncMock()
        fish._settings=lambda:{"heartbeat_enabled":True,"mode":"agent"}
        fish._save=lambda:None
        fish.remember_board_inbox = FishWorldPlugin.remember_board_inbox.__get__(fish)
        self.state.update(cursor=1,paused=False)
        return Fishing(fish)

    async def test_lost_cast_ack_plus_live_fishing_keeps_four_minutes_across_other_baits(self):
        guard=self.fishing()
        e,q=self.turn(body=self.snapshot(extra=FISH))
        guard.attach(e,q)
        self.now=self.snapshot(task="坐着钓鱼",extra=FISH)
        self.results=[TimeoutError()]
        note = await self.call(e,q,"world_do",id="cast-bait-shrimp",count=1)
        self.assertTrue(action.is_local(note))
        self.assertIn("正在钓鱼",action.raw_text(note))
        self.assertEqual(self.state["fishing"]["check"],self.clock+240)
        self.assertIsNone(e.get_extra("dafeiyu_observed_cast"))
        self.clock+=239
        other,req=self.turn(auto=False)
        guard.attach(other,req)
        self.assertTrue(action.is_local(await self.call(other,req,"world_do",id="cast-bait-plain")))
        self.assertEqual(self.writes,[("world_do",dict(id="cast-bait-shrimp"))])

    async def test_extra_read_preserves_new_inbox_once_without_using_chat_as_fishing_evidence(self):
        guard=self.fishing()
        self.now=self.snapshot(task="空闲",extra=FISH)+"\n小满#123（消息，今天 08:54）：\n> 在做：坐着钓鱼"
        e,q=self.turn()
        guard.attach(e,q)
        self.results=[TimeoutError()]
        await self.call(e,q,"world_do",id="cast-bait-shrimp")
        self.assertNotIn("fishing",self.state)
        inbox=self.state["heartbeat"]["inbox"]
        self.assertEqual(len(inbox),1)
        self.assertIn("小满",inbox[0]["text"])

    async def test_timeout_is_not_justification_for_retry_but_an_independent_purchase_is_allowed(self):
        e,q=self.turn(body=self.now)
        self.results=[TimeoutError(),PURCHASE]
        await self.call(e,q,"world_do",id="pork")
        retry=await self.call(e,q,"world_do",id="pork",repeat_for="刚才超时，再试一次")
        self.assertTrue(action.is_local(retry))
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="pork",count=2)))
        await self.call(e,q,"world_do",id="pork",repeat_for="给明天再单独买一份")
        await self.call(e,q,"world_do",id="pork",repeat_for="给明天再单独买一份")
        self.assertEqual(len(self.writes),2)
        self.assertEqual(self.reads.count("world_history"),1)

    async def test_unknown_cast_without_live_view_cannot_cost_two_baits(self):
        self.now = ""
        e,q=self.turn(body=self.snapshot(extra=FISH))
        self.results=[TimeoutError()]
        await self.call(e,q,"world_do",id="cast-bait-shrimp")
        await self.call(e,q,"world_do",id="cast-bait-plain",repeat_for="换饵")
        self.assertEqual(len(self.writes),1)
        self.clock+=310
        e,q=self.turn(body=self.snapshot(extra=FISH))
        await self.call(e,q,"world_do",id="cast-bait-plain")
        self.assertEqual([a["id"] for _,a in self.writes],["cast-bait-shrimp","cast-bait-plain"])

    async def test_unknown_radio_is_scoped_to_this_decision_and_chat_remains_available(self):
        e,q=self.turn()
        self.results=[TimeoutError()]
        await self.call(e,q,"world_do",id="radio")
        await self.call(e,q,"world_do",id="radio")
        await self.call(e,q,"world_say",fish="小满#123",text="还想聊海边的事吗？")
        await self.call(*self.turn(),"world_do",id="radio")
        self.assertEqual([a.get("id",tool) for tool,a in self.writes],["radio","world_say","radio"])

    async def test_ambiguous_route_checks_live_position_and_does_not_disable_later_travel(self):
        e,q=self.turn()
        self.results=[TimeoutError()]
        self.now=self.snapshot(place="去海边·南湾的路上（步行），09:10 到")
        await self.call(e,q,"world_go",place="beach-s",by="walk")
        await self.call(e,q,"world_go",place="beach-s",by="walk")
        self.assertEqual(len(self.writes),1)
        self.clock+=3600
        await self.call(*self.turn(body=self.snapshot(place="家")),"world_go",place="beach-s",by="walk")
        self.assertEqual(len(self.writes),2)


if __name__ == "__main__":
    unittest.main()
