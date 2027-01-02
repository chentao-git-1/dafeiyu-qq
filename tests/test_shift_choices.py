"""Replay native job searches through the tool executor and the transient model projection."""
from contextlib import closing
from datetime import datetime
import sqlite3
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, main

from astrbot.core.agent.mcp_client import MCPTool
from mcp.types import Tool
from test_intention_progress import IntentRig, native, action, Dialogue, SHANGHAI
from data.plugins.astrbot_plugin_fishworld import plans, hosting
from data.plugins.dafeiyu_dialogue import turn_progress


SITE = "老街面馆"
LOCAL = "打零工（world_do 填 work 上一班）：面馆帮工，49 贝一班。每班 45 分钟。同一时间招 8 个，现在 7 个在上班。今天还能上 3 班"
SEARCH = ("· 码头小店 dock-shop（港区 · 打零工 63 贝一班（08:00–23:00））步行 26 分钟；打车 10 分钟 19 贝\n"
          "· 山下书店 books（书店街 · 打零工 61 贝一班）每班 30 分钟；公交 12 分钟")


def receipt(shop="码头小店",span="09:00–10:00",wage=57,tip=3):
    return (f"下班了：在{shop}打零工（{span}），处理了 4 件活、没顾上 0 件，拿到 {wage} 贝工钱"
            f"（活都处理了，多给了 10 贝），另外拿了 {tip} 贝小费，现在有 999 贝")


class Choices(IntentRig,IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.moment("11:30")
        spec=Tool(name="world_find",inputSchema={"type":"object","properties":{"query":{"type":"string"}}})
        self.tools.add_tool(MCPTool(spec,self.world,"fish-world"))
        self.world.call_tool_with_reconnect=self.transport_read
        self.results={"打零工":SEARCH}

    async def transport_read(self,tool_name,arguments,read_timeout_seconds):
        self.assertIn(tool_name,("world_find","world_history"))
        self.reads.append((tool_name,dict(arguments)))
        return native.result(self.results[arguments["query"]]+self.world.footer())

    async def read(self,pair,name="world_find",query="打零工",**options):
        e,q=pair
        tool=q.func_tool.get_tool(name)
        args=dict(query=query,**options)
        action.before_read(e,tool,args)
        result=await self.call(e,q,name,**args)
        self.assertFalse(action.failed(result))
        await Dialogue.collect_tool_evidence(self.plugin,e,tool,args,result)
        raw=action.raw_text(result)
        messages=[{"role":"tool","content":raw}]
        projected=turn_progress.project(messages,q)
        self.assertEqual(messages[0]["content"],raw)
        self.assertNotIn("选工试算",raw)
        self.assertEqual(e.sent,[])
        self.assertFalse(self.writes)
        return projected[-1]["content"][len(raw):]

    def shift_turn(self, *, epoch=4, signals=(), timeline=""):
        e=native.Event("空闲",auto=True)
        e.set_extra("dafeiyu_context_epoch",epoch)
        e.set_extra("fishworld_completion_signals",list(signals))
        self.world.place=SITE
        action.begin(self.plugin,e,{"text":"空闲"})
        q=SimpleNamespace(func_tool=self.tools,system_prompt="")
        action.observe(self.plugin,e,self.tools.get_tool("world_now"),native.result(self.snapshot(place=SITE,extra=timeline)))
        action.attach(self.plugin,e,q)
        return e,q

    async def test_restart_keeps_own_settlement_without_replaying_any_history(self):
        signal=dict(self.done("10:00"),text=receipt())
        first=await self.read(self.shift_turn(signals=[signal]))
        self.assertIn("1班实收合计60贝",first)
        del self.plugin.world_action_memory
        again=await self.read(self.shift_turn())
        self.assertIn("1班实收合计60贝",again)
        self.assertIn("现报63贝/班",again)
        self.assertEqual([name for name,args in self.reads],["world_find","world_find"])

    async def test_persisted_replay_crosses_year_and_one_conflict_stays_excluded(self):
        self.clock=datetime(2027,1,1,1,30,tzinfo=SHANGHAI).timestamp()
        self.world.clock="01:30"
        night=receipt(span="23:20–00:20")
        self.results["班次"]="昨天 00:20  "+night+"\n今天 00:20  "+night
        await self.read(self.shift_turn(),"world_history","班次")
        del self.plugin.world_action_memory
        pair=self.shift_turn(timeline="上次看过之后：\n00:20  "+night)
        self.assertIn("2班实收合计120贝",await self.read(pair))
        self.results["冲突"]="今天 00:20  "+night.replace("57 贝","67 贝")
        await self.read(pair,"world_history","冲突")
        del self.plugin.world_action_memory
        pair=self.shift_turn()
        await self.read(pair,"world_history","班次")
        self.assertIn("1班实收合计60贝",await self.read(pair))

    async def test_settlement_expires_by_original_date_not_replay_time(self):
        self.results["旧班"]="2026-10-31 10:00  "+receipt()
        pair=self.shift_turn()
        await self.read(pair,"world_history","旧班")
        self.assertIn("1班实收合计60贝",await self.read(pair))
        self.clock=datetime(2026,12,1,0,1,tzinfo=SHANGHAI).timestamp()
        self.world.clock="00:01"
        self.assertNotIn("实收合计",await self.read(self.shift_turn()))
        del self.plugin.world_action_memory
        pair=self.shift_turn()
        await self.read(pair,"world_history","旧班")
        self.assertNotIn("实收合计",await self.read(pair))

    async def test_binding_epoch_and_forget_barrier_isolate_even_delayed_replays(self):
        signal=dict(self.done("10:00"),text=receipt())
        self.shift_turn(signals=[signal])
        state=self.fish.store.data
        previous=state["key_hash"]
        state["key_hash"]="different-fixture"
        self.assertNotIn("实收合计",await self.read(self.shift_turn()))
        state["key_hash"]=previous
        self.assertIn("1班实收合计60贝",await self.read(self.shift_turn()))
        path=self.plugin.world_action_memory.db.with_name("learning.db")
        with closing(sqlite3.connect(path)) as db,db:
            db.execute("CREATE TABLE privacy_barriers(platform TEXT PRIMARY KEY,at REAL)")
            db.execute("INSERT INTO privacy_barriers VALUES(?,?)",
                       (native.Event.unified_msg_origin.split(":")[0],self.clock-3600))
        del self.plugin.world_action_memory
        pair=self.shift_turn(epoch=5,signals=[signal])
        self.results["迟到"]="今天 10:00  "+receipt()
        await self.read(pair,"world_history","迟到")
        self.assertNotIn("实收合计",await self.read(pair))
        later=dict(self.done("11:00"),text=receipt(span="10:40–11:00",wage=15))
        self.assertIn("1班实收合计18贝",await self.read(self.shift_turn(epoch=5,signals=[later])))
        del self.plugin.world_action_memory
        self.assertNotIn("实收合计",await self.read(self.shift_turn(epoch=6)))

    async def test_scoped_action_table_contains_no_transcript_or_plain_identifiers(self):
        signal=dict(self.done("10:00"),text=receipt())
        self.shift_turn(signals=[signal,signal])
        path=self.plugin.world_action_memory.db
        self.assertEqual(path.name,"world_invites.db")
        with closing(sqlite3.connect(path)) as db:
            rows=db.execute("SELECT * FROM shift_samples").fetchall()
        self.assertEqual(len(rows),1)
        scope,epoch,site,end,length,pay,tip=rows[0]
        self.assertRegex(scope,r"^[a-f0-9]{64}$")
        self.assertRegex(site,r"^[a-f0-9]{64}$")
        self.assertEqual((epoch,end,length,pay,tip),(4,signal["t"]//1000,60,57,3))
        self.assertNotIn("码头小店",str(rows))
        self.assertNotIn(native.Event.unified_msg_origin,str(rows))
        self.assertNotIn(self.fish.store.data["key_hash"],str(rows))

    async def test_missing_epoch_stays_volatile_and_bad_privacy_read_cannot_erase_samples(self):
        signal=dict(self.done("10:00"),text=receipt())
        self.shift_turn(epoch=None,signals=[signal])
        del self.plugin.world_action_memory
        self.assertNotIn("实收合计",await self.read(self.shift_turn(epoch=None)))
        self.shift_turn(signals=[signal])
        del self.plugin.world_action_memory
        from unittest.mock import patch
        with patch("dafeiyu.dialogue.privacy_cache.privacy_cutoff",return_value=self.clock):
            self.assertNotIn("实收合计",await self.read(self.shift_turn()))
        self.assertIn("1班实收合计60贝",await self.read(self.shift_turn()))

    async def test_local_and_remote_quotes_distinguish_fares_and_take_home(self):
        pair=self.wake(place=SITE,extra=LOCAL)
        self.assertIn("现报49贝/班",pair[1].system_prompt)
        note=await self.read(pair)
        for term in ("老街面馆","每班45分","报价扣去程49贝","码头小店","现报63贝/班","报价扣去程44贝",
                     "共70分","山下书店","每班30分","公交12分，去程费用未知","实收未知"):
            self.assertIn(term,note)
        self.assertNotIn("报价扣去程61贝",note)
        self.assertEqual(self.reads,[("world_find",{"query":"打零工"})])

    async def test_equal_pay_in_two_shifts_and_three_copies_of_one_receipt(self):
        signal=dict(self.done("10:00"),text=receipt())
        pair=self.wake(place=SITE,signals=[signal],timeline="上次看过之后：\n10:00  "+receipt()+"\n")
        self.results["下班了"]="10:00  "+receipt()+"\n11:00  "+receipt(span="10:00–11:00")
        await self.read(pair,"world_history","下班了",date="2026-11-30")
        note=await self.read(pair)
        self.assertIn("同店已见2班实收合计120贝，均60贝/班",note)
        self.assertEqual(note.count("实收合计"),1)
        self.assertNotIn("999",note)
        self.assertNotIn("多给",note)

    async def test_later_history_refreshes_live_search_without_another_lookup(self):
        pair=self.wake(place=SITE)
        self.assertIn("实收未知",await self.read(pair))
        self.results["流水"]="昨天 10:00  "+receipt(wage=41,tip=2)
        note=await self.read(pair,"world_history","流水")
        self.assertIn("1班实收合计43贝",note)
        self.assertIn("现报63贝",note)
        self.assertEqual(len(self.reads),2)

    async def test_untrusted_partial_future_and_conflicting_settlements(self):
        pair=self.wake(place=SITE)
        self.results["他人"]="今天 10:00  "+receipt(wage=81)
        await self.read(pair,"world_history","他人",fish="#333")
        self.results["可疑"]="\n".join(("今天 10:00  朋友说："+receipt(),"今天 10:00  > "+receipt(),
                                      "10:00  "+receipt(),"今天 10:00  "+receipt(span="08:00–09:00"),
                                      "今天 13:00  "+receipt(span="12:00–13:00"),
                                      "今天 10:00  下班了：在码头小店打零工，拿到 50 贝工钱"))
        await self.read(pair,"world_history","可疑")
        self.assertNotIn("实收合计",await self.read(pair))
        self.results["矛盾"]="今天 10:00  "+receipt()+"\n今天 10:00  "+receipt(wage=55)
        self.assertNotIn("实收合计",await self.read(pair,"world_history","矛盾"))

    async def test_commute_can_turn_a_clear_shift_into_a_conflict(self):
        plan=plans.build_plan(dict(title="见朋友",intent="到场",start="2026-11-30 12:45",
                                   until="2026-11-30 16:00"),self.clock,self.clock,[])
        plan["due"]=plans.parse_time("2026-11-30 15:00")
        self.fish.store.data["world_plans"]=[plan]
        pair=self.wake(place=SITE)
        note=await self.read(pair)
        self.assertIn("11-30 12:56下班，与11-30 12:45安排冲突",note)
        self.assertIn("11-30 12:40下班，距11-30 12:45安排约5分",note)
        self.assertIn("赴约路程未知",note)
        self.assertEqual(self.fish.store.data["world_plans"],[plan])
        self.fish.store.data["world_plans"]=[]
        self.assertNotIn("安排冲突",await self.read(pair))

    async def test_no_route_is_not_free_or_a_known_finish(self):
        self.results["打零工"]="· 湖畔超市 supermarket（湖区 · 打零工 68 贝一班）"
        self.fish.store.data["heartbeat"]={"p0":{"demo":self.clock+100*60}}
        note=await self.read(self.wake(place=SITE))
        self.assertIn("路程未知，去程费用未知，到店和下班时间未知",note)
        self.assertIn("能否赶上11-30 13:10安排待核实",note)
        self.assertNotIn("报价扣去程",note)

    async def test_new_year_and_same_clock_on_two_settlement_dates(self):
        self.clock=datetime(2026,12,31,23,40,tzinfo=SHANGHAI).timestamp()
        self.world.clock="23:40"
        pair=self.wake(place=SITE)
        self.results["跨日"]="今天 00:20  "+receipt(span="23:20–00:20")+"\n昨天 00:20  "+receipt(span="23:20–00:20")
        await self.read(pair,"world_history","跨日")
        self.results["打零工"]="· 码头小店 dock-shop（港区 · 打零工 51 贝一班（20:00–03:00））打车 15 分钟 7 贝"
        self.fish.store.data["heartbeat"]={"p0":{"demo":plans.parse_time("2027-01-01 00:42")}}
        note=await self.read(pair)
        self.assertIn("2班实收合计120贝",note)
        self.assertIn("预计01-01 00:55下班，与01-01 00:42安排冲突",note)
        self.assertNotIn("不在招工时段",note)

    async def test_dinner_travel_and_same_place_meeting(self):
        plan=plans.build_plan(dict(title="请朋友来我家吃饭",intent="在家请客",start="2026-11-30 13:00"),
                              self.clock,self.clock,[])
        self.fish.store.data["world_plans"]=[plan]
        hosting.update(self.fish.store.data,plan,{"travel":25})
        e,q=self.wake(place=SITE,extra=LOCAL)
        self.assertIn("再留25分路程可能赶不上",await self.read((e,q)))
        self.fish.store.data["world_plans"]=[]
        binding,epoch=e.get_extra(action.KEY)["memory"].identity
        e.set_extra("dafeiyu_private_handover",dict(binding=binding,epoch=epoch,auto=True,
                    shift_meetings=[(plans.parse_time("2026-11-30 12:18"),SITE)]))
        self.assertIn("同地",await self.read((e,q)))

    async def test_related_searches_keep_distinct_routes_and_branches(self):
        self.results["北"]="· 超市（北店） north（北街 · 打零工 40 贝一班）地铁 15 分钟 3 贝"
        self.results["南"]="· 超市（南店） south（南街 · 打零工 65 贝一班）打车 16 分钟 23 贝"
        signal=dict(self.done("10:00"),text=receipt(shop="超市（北店）"))
        note=await self.read(self.wake(place=SITE,signals=[signal]),query="北",also=["南"])
        self.assertIn("超市（北店）",note)
        self.assertIn("超市（南店）",note)
        self.assertIn("报价扣去程37贝",note)
        self.assertIn("报价扣去程42贝",note)
        self.assertEqual(note.count("实收合计60贝"),1)
        self.assertEqual(len(self.reads),2)

    async def test_advice_is_not_a_gate_or_a_payment(self):
        pair=self.wake(place=SITE,extra=LOCAL)
        self.fish.store.data["heartbeat"]={"p0":{"demo":self.clock+10*60}}
        self.assertIn("安排冲突",await self.read(pair))
        async def choose(name,arguments,read_timeout_seconds):
            self.writes.append(arguments["id"])
            return native.result("好的，你在老街面馆上了一班（11:30–12:15），收碗。")
        self.world.call_tool=choose
        self.world.call_tool_with_reconnect=lambda tool_name,**kw:choose(tool_name,**kw)
        reply=await self.perform(pair,"work")
        self.assertFalse(action.is_local(reply))
        self.assertEqual(self.writes,["work"])
        self.assertNotIn("选工试算",pair[1]._dafeiyu_world_progress())
        self.assertEqual(self.plugin.world_action_memory.shift_work.earnings.shifts,{})

    async def test_projection_expires_on_move_rebind_and_stale_time(self):
        pair=self.wake(place=SITE)
        self.assertIn("选工试算",await self.read(pair))
        e,q=pair
        mem=e.get_extra(action.KEY)["memory"]
        mem.revision+=1
        self.assertNotIn("选工试算",q._dafeiyu_world_progress())
        pair=self.wake(place=SITE)
        await self.read(pair)
        self.clock+=100
        self.assertNotIn("选工试算",pair[1]._dafeiyu_world_progress())
        self.moment("11:40")
        e,q=self.wake(place=SITE)
        await self.read((e,q))
        e.set_extra("dafeiyu_context_epoch",2)
        self.assertEqual(q._dafeiyu_world_progress(),"")

    async def test_non_autonomous_turn_and_no_work_search(self):
        self.assertNotIn("选工试算",await self.read(self.wake(place=SITE,auto=False)))
        self.results["图书馆"]="· 图书馆 library（大学城 · 看书）步行 10 分钟"
        self.assertNotIn("选工试算",await self.read(self.wake(place=SITE),query="图书馆"))

    async def test_lengths_are_never_averaged_together_and_posted_terms_win(self):
        pair=self.wake(place=SITE)
        self.results["半小时"]="今天 10:00  "+receipt(span="09:30–10:00")
        await self.read(pair,"world_history","半小时")
        note=await self.read(pair)
        self.assertIn("按同店历史每班30分估算",note)
        self.assertIn("共40分，预计11-30 12:10下班",note)
        self.assertIn("折合66.0贝/小时",note)
        self.results["一小时"]="今天 11:00  "+receipt(span="10:00–11:00",wage=36,tip=0)
        await self.read(pair,"world_history","一小时")
        self.results["打零工"]=SEARCH.replace("63 贝一班（08:00–23:00）","65 贝一班（08:00–23:00），每班 50 分钟")
        note=await self.read(pair)
        self.assertIn("30分同店已见1班实收合计60贝",note)
        self.assertIn("60分同店已见1班实收合计36贝",note)
        self.assertNotIn("均48贝",note)
        self.assertIn("现报65贝/班，每班50分",note)
        self.assertIn("共60分，预计11-30 12:30下班",note)

    async def test_unavailable_or_outside_hours_does_not_promise_a_finish(self):
        for text,status in ((LOCAL.replace("7 个","8 个"),"满员"),(LOCAL.replace("3 班","0 班"),"次数已用完")):
            pair=self.wake(place=SITE,extra=text)
            self.assertIn(status,pair[1].system_prompt)
            self.assertNotIn("预计11-30 12:15下班",pair[1].system_prompt)
        self.results["打零工"]="· 码头小店 dock-shop（港区 · 打零工 63 贝一班（08:00–11:40））打车 10 分钟 19 贝"
        note=await self.read(self.wake(place=SITE))
        self.assertIn("预计11:40到店不在招工时段",note)
        self.assertNotIn("下班",note)

    async def test_sequential_comparison_does_not_reuse_a_stale_or_foreign_route(self):
        pair=self.wake(place=SITE)
        self.results["甲"],self.results["乙"]=SEARCH.splitlines()
        await self.read(pair,query="甲")
        note=await self.read(pair,query="乙")
        self.assertIn("山下书店",note)
        self.assertIn("码头小店",note)
        self.world.place="远处"
        self.assertNotIn("选工试算",await self.read(pair))
        self.world.place=SITE
        self.world.clock="11:25"
        self.assertNotIn("选工试算",await self.read(pair))
        self.world.clock="11:30"
        self.results["其他"]="· 公园 park（社区 · 散步）步行 3 分钟"
        self.assertNotIn("选工试算",await self.read(pair,query="其他"))

    async def test_only_own_dated_complete_history_with_a_matching_day(self):
        self.results["错误"]="昨天 10:00  "+receipt()+"\n今天 11:00  "+receipt(span="10:00–11:00").replace("多给了","未到账")
        pair=self.wake(place=SITE)
        await self.read(pair,"world_history","错误",date="2026-11-30")
        self.assertNotIn("实收合计",await self.read(pair))
        self.results["正确"]="2026-11-29 10:00  "+receipt()
        await self.read(pair,"world_history","正确")
        self.assertIn("实收合计60贝",await self.read(pair))
        self.fish.store.data["key_hash"]="new-binding"
        fresh=self.wake(place=SITE)
        self.assertFalse(self.plugin.world_action_memory.shift_work.earnings.shifts)
        self.assertNotIn("实收合计",await self.read(fresh))

    async def test_no_fake_wages_from_chat_timeline_or_an_unverified_payment(self):
        pairs=[self.wake(place=SITE,timeline="鱼友聊天：\n10:00  "+receipt()+"\n"),
               self.wake(place=SITE,signals=[dict(self.done("10:00"),kind="talk",text=receipt())]),
               self.wake(place=SITE,signals=[dict(self.done("09:58"),text=receipt())])]
        for pair in pairs:
            self.assertNotIn("实收合计",await self.read(pair))
        pair=self.wake(place=SITE,timeline="上次看过之后：\n10:00  "+receipt()+"\n")
        self.assertIn("实收合计60贝",await self.read(pair))

    async def test_explicit_free_fare_and_loss_are_not_filtered_out(self):
        self.results["打零工"]="· 小店 store（港区 · 打零工 12 贝一班）步行 5 分钟 免费；打车 2 分钟 20 贝"
        note=await self.read(self.wake(place=SITE))
        self.assertIn("步行5分，去程0贝，报价扣去程12贝",note)
        self.assertIn("打车2分，去程20贝，报价扣去程-8贝",note)
        self.assertLess(note.index("步行5分"),note.index("打车2分"))

    async def test_no_year_without_a_date_filter_and_no_inferred_quote(self):
        self.results["打零工"]="· 码头小店 dock-shop（港区 · 打零工）打车 9 分钟 14 贝"
        self.results["上月"]="10-31 10:00  "+receipt()
        pair=self.wake(place=SITE)
        await self.read(pair,"world_history","上月")
        self.assertIn("实收未知",await self.read(pair))
        await self.read(pair,"world_history","上月",date="2026-10-30")
        self.assertIn("实收未知",await self.read(pair))
        note=await self.read(pair,"world_history","上月",date="2026-10-31")
        self.assertIn("报价未知",note)
        self.assertIn("实收合计60贝",note)
        self.assertIn("去程14贝",note)
        self.assertNotIn("报价扣去程",note)
        self.assertNotIn("折合",note)

    async def test_changed_shop_and_stale_local_view_do_not_reuse_quotes(self):
        e,q=self.wake(place=SITE,extra=LOCAL)
        await self.read((e,q))
        self.moment("11:32")
        # A different request refreshed shared memory but not this turn's own offer.
        self.wake(place=SITE,extra=LOCAL.replace("49 贝","78 贝"))
        self.assertNotIn("选工试算",q._dafeiyu_world_progress())
        e,q=self.wake(place=SITE,extra=LOCAL)
        await self.read((e,q))
        self.wake(place="不同地点",extra=LOCAL.replace("49 贝","78 贝"))
        self.assertNotIn("选工试算",q._dafeiyu_world_progress())


if __name__=="__main__":
    main(argv=[__file__])
