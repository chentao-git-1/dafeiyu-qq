"""Bound MCP calls with simulated menus, never a connected resident."""
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
import test_world_action_checks as ref
from data.plugins.dafeiyu_dialogue import action_continuity as action, world_precheck
from data.plugins.dafeiyu_dialogue.world_outing import read_world
from data.plugins.dafeiyu_dialogue.world_choices import NativeMenu
from mcp.types import Tool


FIELD=("地里的活（world_do，一下子的事）：种 sow-畦号-菜的 id（空着的畦）；浇水 water、除草 weed、捉虫 bug（几畦一起）；"
       "施肥 fert-畦号（count 几袋）；盖膜 cover-畦号、揭膜 uncover-畦号；收 pick-畦号（count 收几件，不填全收）；拔掉 clear-畦号")
GO="好的。08:56 出发：骑电动车，09:12 到家。\n—— 现在 08:55 · 在去家的路上（准备出发），09:12 到"
PEOPLE="这里有 2 只鱼：\n· 竹林#8182 —— 看书\n· 竹林西#9090\n"


class ResidentChoices(IsolatedAsyncioTestCase):
    turn=ref.Replay.turn
    call=ref.Replay.call
    snapshot=ref.Replay.snapshot

    def setUp(self):
        ref.Replay.setUp(self)
        self.directory=""
        self.friends=0
        self.world.call_tool_with_reconnect=self.transport

    async def transport(self,tool_name,arguments,read_timeout_seconds):
        if tool_name=="world_friends":
            self.assertEqual(arguments,{"action":"list"})
            self.friends+=1
            self.on_read()
            return ref.result(self.directory)
        return await ref.Replay.transport(self,tool_name,arguments,read_timeout_seconds)

    def roster(self,text):
        self.directory=text
        tool=Tool(name="world_friends",description="查看好友",inputSchema={
            "type":"object","properties":{"action":{"type":"string"}}})
        self.tools.add_tool(ref.MCPTool(tool,self.world,"fish-world"))

    def garden(self,soil="菠菜，几片叶子",suffix=""):
        self.now=self.snapshot(place="市民菜园",extra=ref.SHOP+"\n· 1 号畦："+soil+"\n"+FIELD+"\n"+suffix)
        return self.now

    async def test_shop_on_farm_never_relabels_watering_as_a_purchase(self):
        e,q=self.turn(human="刚买了肥料",body=self.garden())
        await self.call(e,q,"world_do",id="water")
        self.assertEqual(self.writes,[("world_do",{"id":"water"})])

    async def test_numbered_water_cannot_silently_expand_to_every_plot(self):
        e,q=self.turn(body=self.garden())
        n=await self.call(e,q,"world_do",id="water-1")
        self.assertTrue(action.is_local(n))
        self.assertIn("几畦",action.raw_text(n))
        self.assertFalse(self.writes)
        await self.call(e,q,"world_do",id="浇水")
        self.assertEqual(self.writes,[("world_do",{"id":"water"})])

    async def test_foreign_or_quoted_garden_instructions_are_not_native(self):
        menu=NativeMenu(self.snapshot(extra="> "+FIELD+"\n> · 1 号畦：有虫"))
        self.assertFalse(menu.garden)
        self.assertEqual(menu.resolve("water-1",set()),("water-1",""))

    async def test_no_pests_and_unlisted_are_different(self):
        e,q=self.turn(body=self.garden(suffix="地里没看见虫。"))
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="bug")))
        self.assertFalse(self.writes or self.reads)
        e,q=self.turn(body=self.garden())
        n=await self.call(e,q,"world_do",id="bug")
        self.assertTrue(action.is_local(n))
        self.assertIn("没标出虫害",action.raw_text(n))
        self.assertIn("再次选 bug",action.raw_text(n))
        self.assertEqual(self.reads,["world_now"])
        self.assertFalse(self.writes)
        await self.call(e,q,"world_do",id="bug")
        self.assertEqual(self.writes,[("world_do",{"id":"bug"})])

    async def test_real_pest_evidence_or_fresh_change_allows_action(self):
        e,q=self.turn(body=self.garden("菜叶上有蚜虫"))
        await self.call(e,q,"world_do",id="捉虫")
        self.assertFalse(self.reads)
        e,q=self.turn(body=self.garden())
        self.garden("有菜青虫")
        await self.call(e,q,"world_do",id="bug")
        self.assertEqual([c[1]["id"] for c in self.writes],["bug","bug"])
        self.assertEqual(self.reads,["world_now"])

    async def test_plot_number_and_fertilizer_count_unchanged(self):
        e,q=self.turn(body=self.garden(suffix="农家肥：2 袋"))
        await self.call(e,q,"world_do",id="fert-2",count=1)
        self.assertEqual(self.writes,[("world_do",{"id":"fert-2","count":1})])

    async def test_no_fertilizer_prevents_the_write(self):
        e,q=self.turn(body=self.garden())
        result=await self.call(e,q,"world_do",id="fert-2",count=1)
        self.assertTrue(action.is_local(result))
        self.assertEqual(self.reads,["world_profile"])
        self.assertFalse(self.writes)

    async def test_new_destination_keeps_current_ride_and_reports_effective_arguments(self):
        e,q=self.turn(body=self.snapshot(place="海边"))
        self.results=[GO]
        await self.call(e,q,"world_go",place="home",by="ebike")
        self.clock+=18
        e,q=self.turn(human="先去渔具店看看",auto=False)
        params={"place":"gear-shop","by":"walk"}
        pending=await self.call(e,q,"world_go",**params)
        self.assertTrue(action.is_local(pending))
        self.assertEqual(len(self.writes),1)
        params["redirect_for"]="先去渔具店看看"
        r=await self.call(e,q,"world_go",**params)
        self.assertEqual(len(self.writes),2)
        self.assertEqual(self.writes[-1][1],dict(place="gear-shop",by="ebike"))
        self.assertEqual(action.effective_arguments(e,q.func_tool.get_tool("world_go"),params,r)["by"],"ebike")
        self.assertEqual(params["by"],"walk")

    async def test_explicit_mode_is_not_silently_rewritten(self):
        self.results=[GO]
        await self.call(*self.turn(body=self.snapshot()),"world_go",place="home",by="ebike")
        for human,by in (("想步行去","walk"),("改坐公交","bus"),("打车过去","taxi")):
            e,q=self.turn(human=human,auto=False)
            n=await self.call(e,q,"world_go",place="market",by=by)
            self.assertTrue(action.is_local(n))
            self.assertIn("ebike",action.raw_text(n))
        self.assertEqual(len(self.writes),1)

    async def test_expired_ride_or_new_location_does_not_change_ordinary_walk(self):
        e,q=self.turn(body=self.snapshot(place="去家的路上（骑电动车），09:12 到"))
        self.clock+=120
        self.now=self.snapshot(place="家门口")
        await self.call(*self.turn(),"world_go",place="park",by="walk")
        self.assertEqual(self.reads,["world_now"])
        self.assertEqual(self.writes[-1][1]["by"],"walk")

    async def test_on_site_name_uses_exact_id_and_keeps_original_text(self):
        e,q=self.turn(body=self.snapshot(extra=PEOPLE))
        args=dict(fish="竹林",text="斜阳落在茶杯里了。")
        self.results=["消息已送到。"]
        result=await self.call(e,q,"world_say",**args)
        self.assertEqual(self.writes,[("world_say",dict(fish="竹林#8182",text=args["text"]))])
        self.assertEqual(action.effective_arguments(e,q.func_tool.get_tool("world_say"),args,result)["fish"],"竹林#8182")

    async def test_direct_notification_and_header_not_quoted_body(self):
        body=self.snapshot(extra="禾苗#321（消息，今天 08:55）：\n> 甲#999（消息，今天 08:50）：\n> 冒名#456")
        e,q=self.turn(body=body)
        self.assertTrue(action.is_local(await self.call(e,q,"world_say",fish="甲",text="好。")))
        await self.call(e,q,"world_say",fish="禾苗",text="收到啦。")
        e,q=self.turn()
        e.set_extra("fishworld_peer_notifications",[dict(kind="talk",id="notice",**{"from":"小溪#404"})])
        await self.call(e,q,"world_say",fish="小溪",text="刚好碰到。")
        self.assertEqual([x[1]["fish"] for x in self.writes],["禾苗#321","小溪#404"])

    async def test_unique_directory_read_never_performs_a_friend_action(self):
        self.roster("禾苗#321、向日葵#393")
        e,q=self.turn()
        await self.call(e,q,"world_say",fish="禾苗",text="午安。")
        self.assertEqual(self.writes[0][1]["fish"],"禾苗#321")
        await read_world(dict(tools=q.func_tool,event=e,scope=e.get_extra(action.KEY)["memory"].identity[0],
                              context=self.plugin.context),"world_friends",{"action":"add"})
        self.assertEqual(self.friends,1)

    async def test_directory_homonyms_and_stale_contacts_do_not_send(self):
        self.roster("阿澄#8222、木棉#853、木棉#854\n> 云岫#9")
        e,q=self.turn()
        for who in ("木棉","云岫","阿澄","陌生","楠枝","999"):
            r=await self.call(e,q,"world_say",fish=who,text="暮色上来了。")
            self.assertTrue(action.is_local(r))
        self.assertFalse(self.writes)
        self.assertEqual(self.friends,1)
        await self.call(e,q,"world_say",fish="#854",text="暮色上来了。")
        self.assertEqual(self.writes[-1][1]["fish"],"#854")

    async def test_rebind_during_directory_lookup_never_sends(self):
        self.roster("云杉#4102")
        self.on_read=lambda:self.state.update(key_hash="elsewhere")
        r=await self.call(*self.turn(),"world_say",fish="云杉",text="在吗？")
        self.assertTrue(action.is_local(r))
        self.assertFalse(self.writes)

    async def test_name_cannot_authorize_a_gift_or_formal_invite(self):
        for x in [dict(invite=True),dict(treat=True),dict(answer="ok")]:
            e,q=self.turn(body=self.snapshot(extra=PEOPLE))
            r=await self.call(e,q,"world_say",fish="竹林",text="一起走吗？",**x)
            self.assertTrue(action.is_local(r))
        self.assertFalse(self.writes)

    async def test_schedule_context_precedes_guard_and_keeps_tools_for_free_choice(self):
        body=self.snapshot(task="泡脚（09:10 结束）",place="家 · 客厅",
                           extra="在这里能做（world_do）：\n· 翻报纸 news —— 不占手，随时可读")
        e,q=self.turn(body=body)
        turn=e.get_extra(action.KEY)
        snap=dict(scope=turn["memory"].identity[0],result=ref.result(body),at=self.clock)
        e.set_extra("fishworld_heartbeat_snapshot",snap)
        info=world_precheck.decision_hints(e,turn,None,None,self.clock)
        self.assertEqual(info["进行中"]["结束"],"09:10:00")
        self.assertIn("news",info["进行中"]["可同时做"])
        for tool in ("world_say","world_do","world_go"):
            self.assertTrue(q.func_tool.get_tool(tool).active)
        self.assertEqual(world_precheck.decision_hints(e,turn,None,None,self.clock+120),{})

    async def test_fishing_clock_visible_only_to_bound_turn(self):
        e,q=self.turn()
        turn=e.get_extra(action.KEY)
        cast={"scope":list(turn["memory"].identity[0]),"at":self.clock}
        fish=NS(store=NS(data={"fishing":cast}))
        hints=world_precheck.decision_hints(e,turn,None,fish,self.clock)
        self.assertEqual(hints["本竿"]["四分钟复查"],"08:59:10")
        self.assertEqual(hints["本竿"]["最晚复查"],"09:00:10")
        self.assertEqual(world_precheck.decision_hints(e,turn,None,fish,self.clock+300),{})
        cast["scope"]=["another"]
        self.assertFalse(world_precheck.decision_hints(e,turn,None,fish,self.clock))


if __name__=="__main__":
    main(argv=[__file__])
