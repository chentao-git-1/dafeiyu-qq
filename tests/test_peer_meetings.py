"""Real tool execution with a local FishWorld transport, plus dated social records."""
from datetime import datetime,timedelta
import json
import sqlite3
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase,main
from unittest.mock import AsyncMock

from astrbot.core.agent.mcp_client import MCPTool
from mcp.types import Tool
from test_activity_continuity import ContinuityRig,native,action,SHANGHAI
from data.plugins.dafeiyu_dialogue import handovers,meeting_eta,meeting_memory as meetings
from data.plugins.dafeiyu_dialogue.meeting_terms import Places,appointment_time
from data.plugins.dafeiyu_dialogue.prompt_cache import project_turn_data
from dafeiyu.dialogue.generation import BEGIN


MAP=[("library","图书馆"),("north","海边·北堤"),("lighthouse","灯塔"),("port-east","港区·月汀"),
     ("market","菜市场"),("club-a","活动中心（海滨店）"),("club-b","活动中心（山脚店）")]
def at(day,clock):
    return datetime.fromisoformat(day+"T"+clock).replace(tzinfo=SHANGHAI).timestamp()


class PeerRig(ContinuityRig):
    def setUp(self):
        super().setUp()
        self.sent=[];self.finds=[]
        self.names=Places(MAP)
        self.world.call_tool_with_reconnect=self.transport
        spec=Tool(name="world_find",inputSchema={"type":"object","properties":{"query":{"type":"string"}}})
        self.tools.add_tool(MCPTool(spec,self.world,"fish-world"))
        self.place="家";self.find_result=""
        self.moment("19:49")

    async def transport(self,tool_name,arguments,read_timeout_seconds):
        if tool_name=="world_say":
            self.sent.append(dict(arguments))
            return native.result("消息已送到。"+self.world.footer())
        if tool_name=="world_find":
            self.finds.append(arguments)
            return native.result(self.find_result+self.world.footer())
        return await super().reconnect(tool_name,arguments,read_timeout_seconds)

    def row(self,clock,text,own=False,peer="9101",name="栖墨",location="",day="2026-11-30"):
        return dict(peer=peer,name=name,at=at(day,clock),own=own,words=text,channel="当面" if location else "消息",place=location)

    async def base_event(self,peer="9101",text="有新消息",auto=True):
        e=native.Event(text,auto=auto)
        if hasattr(self,"privacy_epoch"):e.set_extra("dafeiyu_context_epoch",self.privacy_epoch)
        if auto:e.set_extra("fishworld_peer_notifications",[dict(id="source",kind="message",**{"from":"栖墨#"+peer})] if peer else [])
        action.begin(self.plugin,e,{"text":text})
        mem=e.get_extra(action.KEY)["memory"]
        mem.public_map.rows={"places":MAP};mem.public_map.valid_until=float("inf")
        await handovers.begin(self.plugin,e,{"text":text})
        return e

    async def save(self,rows):
        e=await self.base_event()
        ctx=e.get_extra(handovers.KEY);ctx["places"]=self.names
        with handovers.connection(self.plugin.root,ctx) as db:
            return handovers.reconcile_archive(db,ctx,rows)

    async def request(self,peer="9101",task="",plans=(),arrivals=(),nearby=()):
        e=await self.base_event(peer)
        if plans:e.set_extra("fishworld_plan_reminders",(plans,[]))
        if arrivals:e.set_extra("fishworld_completion_signals",list(arrivals))
        self.world.place=self.place
        req=NS(func_tool=self.tools,system_prompt=BEGIN+"\npolicy")
        roster=(f"这里有 {len(nearby)} 只鱼：\n"+"\n".join("· "+p for p in nearby)) if nearby else ""
        action.observe(self.plugin,e,self.tools.get_tool("world_now"),native.result(self.snapshot(place=self.place,task=task,extra=roster)))
        await handovers.prepare(self.plugin,e,req,{"text":""})
        action.attach(self.plugin,e,req)
        return e,req

    def watch_view(self,kind="home",to="",eta="",activity="",end=""):
        local=datetime.fromtimestamp(self.clock,SHANGHAI)
        return dict(time=local.isoformat(),kind=kind,text=self.place,to=to,to_name=to,at="home" if kind=="home" else self.place,
                    arrive=local.replace(hour=int(eta[:2]),minute=int(eta[3:]),second=0).isoformat() if eta else "",
                    activities=[dict(name=activity,until=local.replace(hour=int(end[:2]),minute=int(end[3:]),second=0).isoformat() if end else "")] if activity else [])

    async def say(self,pair,text,peer="9101"):
        return await self.call(*pair,"world_say",fish="#"+peer,text=text)

    def waiting_lines(self):
        return [self.row("18:49","我先去图书馆门口等你。"),self.row("18:50","好，我收完东西就过去。",True),
                self.row("19:42","我到了，在长桌这头，等你过来。")]


class PeerMeetings(PeerRig,IsolatedAsyncioTestCase):
    def test_spoken_time_and_incidental_clocks(self):
        origin=at("2026-11-29","09:33")
        for spoken in ("明天八点二十门口见","明早八点二十分碰头","明天 08:20 集合"):
            self.assertEqual(appointment_time(spoken,origin),at("2026-11-30","08:20"))
        self.assertEqual(appointment_time("18:37 下班，19:10 门口碰头",origin),at("2026-11-29","19:10"))
        self.assertEqual(appointment_time("18:37 下，忙完就过去。",origin),0)
        self.assertEqual(appointment_time("我步行，18:47 到灯塔门口。你忙完再来。",origin),0)
        self.assertEqual(appointment_time("下午三点一刻门口见",origin),at("2026-11-29","15:15"))
        self.assertEqual(appointment_time("八点九十分门口见",origin),0)

    async def test_spoken_destination_beats_conversation_location(self):
        for sub,full in (("北堤","海边·北堤"),("月汀","港区·月汀")):
            rows=[self.row("14:55","晚上七点"+sub+"有场比赛，我等你消息。",True,location="灯塔"),
                  self.row("15:01","成，七点我带张地图到"+sub+"找你。",location="灯塔")]
            item=meetings.project([dict(r,id=i) for i,r in enumerate(rows)],self.names)[0]
            self.assertEqual(item["place"],sub)
            self.assertEqual(self.names.resolve(item["place"])[1],full)
            self.assertEqual(item["second"]["place"],"灯塔")
        self.assertIsNone(self.names.resolve("活动中心"))

    async def test_time_window_reschedule_and_idempotent_source_replay(self):
        self.moment("20:10")
        rows=self.waiting_lines()+[self.row("20:06","我这趟去不成了，改到明天下午碰头，一起看地图可以吗？",True),
                                  self.row("20:06","好，明天下午我再来，我把地图留着。")]
        items=await self.save(rows)
        later=next(x for x in items if x["day"]=="2026-12-01" and x["status"]==meetings.ACTIVE)
        self.assertEqual(later["due"],0)
        self.assertIn("图书馆",later["place"])
        self.assertEqual(meetings.packet(later,self.clock)["约定时间"],"12-01 下午")
        n=await self.save(rows);self.assertEqual(len(n),len(items))
        e,q=await self.request(peer=None,plans=[{"title":"去书库找栖墨","intent":"下午看书","due":at("2026-12-01","15:30")}])
        self.assertIn("12-01 下午",q.system_prompt)
        self.assertNotIn("15:30",q.system_prompt)
        self.assertNotIn("等待的来由",q.system_prompt)

    async def test_three_attributed_turns_for_right_peer_and_wait_on_idle(self):
        rows=self.waiting_lines()+[self.row("19:43","刚读完《河岸手札》。"),self.row("19:44","最后一段我也喜欢。",True),
                                  self.row("19:45","我把折页地图那本拿过来。"),
                                  self.row("19:45","旁人的另一段私聊",peer="4777",name="另鱼")]
        await self.save(rows)
        e,q=await self.request(task="吃关东煮（19:54 结束）")
        packet=json.loads(q.system_prompt.split("<!-- BEGIN_DAFEIYU_PEER_DIALOGUE -->\n")[1].split("\n<!-- END_")[0])
        recent=packet["往来"][0]["最近原话"]
        self.assertEqual([(r["谁"],r["原话"]) for r in recent],[(a,b) for a,b in
                (("栖墨","刚读完《河岸手札》。"),("听澜","最后一段我也喜欢。"),("栖墨","我把折页地图那本拿过来。"))])
        self.assertNotIn("旁人",q.system_prompt)
        messages=[{"role":"system","content":q.system_prompt},{"role":"user","content":"本轮"}]
        project_turn_data(messages,BEGIN)
        self.assertNotIn("折页地图",messages[0]["content"]);self.assertIn("折页地图",messages[-1]["content"])
        e,q=await self.request(peer=None)
        self.assertIn("等待的来由",q.system_prompt)
        self.assertEqual(self.sent,[])

    async def test_reunion_recalls_last_days_words_only_for_fish_present_by_id(self):
        await self.save([self.row("20:30","昨天看的那页画着只狐狸。",day="2026-11-29"),
                         self.row("21:30","我喜欢那只狐狸的耳朵。",own=True,day="2026-11-29"),
                         self.row("20:45","同名鱼说的其他事。",peer="4888",day="2026-11-29")])
        _, req = await self.request(peer=None,nearby=["栖墨#9101"])
        self.assertIn("2026-11-29",req.system_prompt)
        self.assertIn("我喜欢那只狐狸的耳朵。",req.system_prompt)
        self.assertNotIn("同名鱼说的其他事",req.system_prompt)
        self.assertNotIn("双方约的地点",req.system_prompt)
        _, absent = await self.request(peer=None,nearby=["路人#9111"])
        self.assertNotIn("狐狸",absent.system_prompt)
        self.assertEqual(self.sent,[])

    async def test_ten_minute_claim_is_not_sent_while_eating_without_route(self):
        await self.save(self.waiting_lines())
        self.reader.side_effect=None;self.reader.return_value=self.watch_view(activity="吃关东煮",end="19:54")
        pair=await self.request(task="吃关东煮（19:54 结束）")
        result=await self.say(pair,"请留一张桌游卡，我十分钟内到。")
        self.assertTrue(action.is_local(result));self.assertIn("吃关东煮",result.content[0].text)
        self.assertEqual((self.sent,self.finds),([],[]))
        natural="我还在家吃着呢，你先翻。"
        self.assertFalse(action.is_local(await self.say(pair,natural)))
        self.assertEqual([o["text"] for o in self.sent],[natural])

    async def test_unsent_say_with_other_effects_is_atomic(self):
        self.reader.side_effect=None;self.reader.return_value=None
        e,q=await self.request()
        result=await self.call(e,q,"world_say",fish="#9101",text="我十分钟内到。",invite=True)
        self.assertTrue(action.is_local(result));self.assertEqual(self.sent,[])

    async def test_matching_active_trip_and_wrong_destination(self):
        await self.save(self.waiting_lines())
        self.reader.side_effect=None;self.reader.return_value=self.watch_view(kind="trip",to="library",eta="19:56")
        pair=await self.request();text="我十分钟内到。"
        self.assertFalse(action.is_local(await self.say(pair,text)))
        self.reader.return_value=self.watch_view(kind="trip",to="lighthouse",eta="19:56")
        self.assertTrue(action.is_local(await self.say(await self.request(),text)))
        self.assertEqual((len(self.sent),self.finds),(1,[]))

    async def test_stationary_named_method_checks_route_and_activity_end(self):
        await self.save(self.waiting_lines())
        self.reader.side_effect=None;self.reader.return_value=self.watch_view(activity="吃饭",end="19:54")
        self.find_result="· 旧书店 wrong（大学城）步行 2 分钟\n· 图书馆 library（大学城 · 看书）步行 20 分钟；打车 12 分钟"
        pair=await self.request()
        self.assertTrue(action.is_local(await self.say(pair,"我打车，十分钟内到。")))
        self.assertEqual(len(self.finds),1)
        self.assertFalse(action.is_local(await self.say(pair,"我吃完打车，二十分钟内到。")))
        self.assertEqual((len(self.sent),len(self.finds)),(1,1))

    async def test_no_route_reads_on_questions_quotes_or_tomorrows_plans(self):
        pair=await self.request()
        for line in ("你十分钟能到吗？","书里那人说“我十分钟内到”。","明天下午我到图书馆找你。",
                     "我还没出门，十分钟内到不了。","小满十分钟内到。"):
            self.assertFalse(action.is_local(await self.say(pair,line)))
        self.reader.assert_not_awaited();self.assertEqual(self.finds,[])

    async def test_private_scope_and_withdrawn_source(self):
        await self.save(self.waiting_lines());pair=await self.request()
        self.state["key_hash"]="other-fish"
        self.assertTrue(action.is_local(await self.say(pair,"我十分钟内到。")))
        e,q=await self.request()
        self.assertNotIn("长桌",q.system_prompt)
        self.assertEqual(self.sent,[])

    async def test_first_confirmed_meeting_speech_with_native_state(self):
        await self.save(self.waiting_lines())
        self.reader.side_effect=None;self.reader.return_value=self.watch_view(activity="吃关东煮",end="19:54")
        e,q=await self.request(task="吃关东煮（19:54 结束）")
        word="我还在家吃着，你先翻吧。"
        self.assertTrue(action.is_local(await self.say((e,q),"我已经在路上了。")))
        self.world.running="吃关东煮（19:54 结束）"
        self.assertFalse(action.is_local(result:=await self.say((e,q),word)))
        await handovers.observe(self.plugin,e,q.func_tool.get_tool("world_say"),{"fish":"#9101","text":word},action.raw_text(result))
        ctx=e.get_extra(handovers.KEY)
        with handovers.connection(self.plugin.root,ctx) as db:
            row=db.execute("SELECT words,sender_state,basis,route FROM meeting_sample WHERE scope=?",(ctx["scope"],)).fetchone()
            self.assertEqual((row["words"],row["basis"]),(word,"conversation"))
            self.assertIn("在家 · 在做：吃关东煮",row["sender_state"])
            self.assertIn("没有报具体到达时间",json.loads(row["route"])["核对"])
        await self.save(self.waiting_lines())
        with handovers.connection(self.plugin.root,ctx) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM meeting_sample").fetchone()[0],1)

    async def test_legacy_rows_rollback_and_privacy_cutoff(self):
        e=await self.base_event();ctx=e.get_extra(handovers.KEY)
        archive=[self.row("18:30","我到图书馆等你。"),self.row("18:31","好，我一会儿就过去。",True)]
        with self.assertRaises(ValueError):
            with handovers.connection(self.plugin.root,ctx) as db:
                handovers.reconcile_archive(db,ctx,list(reversed(archive)))
        with handovers.connection(self.plugin.root,ctx) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM peer_recent").fetchone()[0],0)
            handovers.reconcile_archive(db,dict(ctx,cutoff=archive[-1]["at"]),archive)
            self.assertEqual([r[0] for r in db.execute("SELECT words FROM peer_recent")],[archive[-1]["words"]])

    async def test_home_destination_and_receipt_recheck_after_midnight(self):
        await self.save(self.waiting_lines())
        self.moment("23:55")
        self.reader.side_effect=None
        v=self.watch_view(kind="trip",to="home",eta="23:59")
        v["arrive"]=datetime.fromtimestamp(at("2026-12-01","00:05"),SHANGHAI).isoformat()
        self.reader.return_value=v
        e,q=await self.request()
        result=await self.say((e,q),"我 00:05 到家。")
        self.assertFalse(action.is_local(result))
        data=e.get_extra(action.KEY)["peer_eta_evidence"]
        judged=meeting_eta.assessment("我 00:05 到家。","—— 现在 23:55 · 在回家的路上","trip",data,self.clock)
        self.assertIn("相符",judged["核对"])
        stale=meeting_eta.assessment("我 00:05 到家。","—— 现在 22:55 · 在家","trip",data,self.clock)
        self.assertIn("缺少",stale["核对"])

    async def test_first_words_on_a_scheduled_meeting_even_without_new_inbox(self):
        self.moment("15:01")
        await self.save([self.row("14:46","下午三点图书馆门口见？"),
                         self.row("14:47","好，三点图书馆门口见。",True)])
        e,q=await self.request(peer=None,plans=[{"title":"去找栖墨","intent":"图书馆翻书"}])
        self.assertIn("本轮有自己的赴约提醒",q.system_prompt)
        self.reader.side_effect=None;self.reader.return_value=self.watch_view()
        self.assertTrue(action.is_local(await self.say((e,q),"我到了。你在哪一排？")))
        spoken="那本折页地图的书你带了吗？"
        result=await self.say((e,q),spoken)
        self.assertFalse(action.is_local(result))
        await handovers.observe(self.plugin,e,q.func_tool.get_tool("world_say"),{"fish":"#9101","text":spoken},action.raw_text(result))
        ctx=e.get_extra(handovers.KEY)
        with handovers.connection(self.plugin.root,ctx) as db:
            self.assertEqual(db.execute("SELECT words FROM meeting_sample WHERE scope=?",(ctx["scope"],)).fetchone()[0],spoken)

    async def test_arrival_carries_only_its_original_agreement_after_restart(self):
        self.moment("15:05")
        await self.save([self.row("12:10","下午三点半在图书馆门口见？"),
                         self.row("12:11","好，三点半图书馆门口见。",True),
                         self.row("12:12","那本折页地图的书我会带上。")])
        plan=dict(title="去图书馆找栖墨",intent="翻书",opened=at("2026-11-30","15:00"),until=at("2026-11-30","17:00"))
        await self.request(peer=None,plans=[plan])
        self.assertEqual(self.sent,[])
        del self.plugin.world_action_memory
        self.moment("15:32")
        self.place="图书馆"
        arrived=dict(kind="arrive",text="到达：图书馆",t=int(self.clock*1000))
        for where,signals,roster in (("在去图书馆的路上",[arrived],()),("灯塔",[arrived],()),
                                     ("图书馆",[dict(arrived,t=int((plan["opened"]-60)*1000))],()),
                                     ("图书馆",[],["汀舟#8000"])):
            self.place=where
            e,_=await self.request(peer=None,arrivals=signals,nearby=roster)
            self.assertNotIn("9101",e.get_extra(handovers.KEY)["peer_dialogues"])
        e,q=await self.request(peer=None,arrivals=[arrived])
        entry=e.get_extra(handovers.KEY)["peer_dialogues"]["9101"]
        self.assertEqual(entry["听澜当前所在场馆"],"图书馆")
        self.assertEqual(entry["最近原话"][-1]["原话"],"那本折页地图的书我会带上。")
        self.assertNotIn("本轮有自己的赴约提醒",entry)
        seen,_=await self.request(peer=None,nearby=["栖墨#9101"])
        self.assertIn("9101",seen.get_extra(handovers.KEY)["onsite_agreements"])
        self.assertEqual(self.sent,[])
        text="书带来了吗？"
        result=await self.say((e,q),text)
        await handovers.observe(self.plugin,e,q.func_tool.get_tool("world_say"),{"fish":"#9101","text":text},action.raw_text(result))
        later,_=await self.request(peer=None,nearby=["栖墨#9101"])
        self.assertNotIn("9101",later.get_extra(handovers.KEY)["peer_dialogues"])
        self.assertEqual(len(self.sent),1)

    async def test_expired_cancelled_and_unrelated_reminders_do_not_reopen_on_arrival(self):
        self.moment("15:02")
        await self.save([self.row("12:00","下午三点图书馆门口见？"),self.row("12:01","好，三点图书馆门口见。",True)])
        start=at("2026-11-30","15:00")
        plan=dict(title="去图书馆找栖墨",intent="一起看书",opened=start,until=start+30*60)
        self.place="图书馆"
        other,_=await self.request(peer=None,plans=[dict(plan,title="去灯塔找栖墨")],nearby=["栖墨#9101"])
        self.assertNotIn("9101",other.get_extra(handovers.KEY)["onsite_agreements"])
        await self.request(peer=None,plans=[plan])
        self.moment("15:31")
        expired,_=await self.request(peer=None,nearby=["栖墨#9101"])
        self.assertNotIn("9101",expired.get_extra(handovers.KEY)["onsite_agreements"])
        await self.request(peer=None,plans=[dict(plan,until=start+3600)])
        self.moment("15:34")
        await self.save([self.row("15:32","今天图书馆的约取消了，别等我。")])
        cancelled,_=await self.request(peer=None,nearby=["栖墨#9101"])
        self.assertNotIn("9101",cancelled.get_extra(handovers.KEY)["onsite_agreements"])


if __name__=="__main__":
    main(argv=[__file__])
