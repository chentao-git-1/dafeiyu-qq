"""Simulated FishWorld callback cues, no transport, account or live requests."""
import json
from unittest import IsolatedAsyncioTestCase, main

import test_peer_meetings as rig
from data.plugins.dafeiyu_dialogue import handovers, peer_followup


class Callback(rig.PeerRig,IsolatedAsyncioTestCase):
    privacy_epoch=0

    def signal(self,text="下班了：在小店打零工",clock="19:48",kind="done"):
        return dict(t=int(rig.at("2026-11-30",clock)*1000),kind=kind,text=text)

    async def turn(self,*facts,peer=None,nearby=()):
        e,req=await self.request(peer=peer,arrivals=facts,nearby=nearby)
        return e.get_extra(handovers.KEY).get("peer_callbacks",[]),req

    async def test_shop_request_is_not_farewell_and_event_has_no_recipient_side_effect(self):
        await self.save([self.row("15:20","我 19:30 下班，回头陪你转一圈。",True),
                         self.row("15:21","那你先忙，等你下班了再喊我一声就好。")])
        before,req=await self.turn(peer="9101")
        self.assertEqual(len(before),1)
        self.assertIn("碰面",str(before))
        self.assertIn("对方希望",str(before))
        self.assertNotIn("活动回执",before[0])
        self.assertNotIn("可以自然停在这里",req.system_prompt)
        ready,req=await self.turn(self.signal())
        self.assertIn("活动回执",ready[0])
        self.assertEqual(ready[0]["鱼友"],"#9101")
        packet=json.loads(req.system_prompt.split("<!-- BEGIN_DAFEIYU_PEER_DIALOGUE -->\n")[1].split("\n<!-- END_")[0])
        self.assertEqual(packet["以后再联系的线索"],ready)
        self.assertNotIn("转一圈",req.system_prompt)
        self.assertFalse(self.sent)
        self.assertFalse(self.finds)

    def test_attribution_questions_and_indirect_speech(self):
        for text,own in (("你下班给我发消息。",True),("我下班去找你。",False),
                         ("等你下班我再去找你。",True),("他下班就通知我。",False),
                         ("她说我到家告诉你。",True),("我下班去找你吗？",True),
                         ("如果我下班就能去找你。",True),("我下班不去找你了。",True),
                         ("听说有人下班喊我。",False),("我下班再联系他。",True),
                         ("他说「等我到家就告诉你」。",True),("上次我到家就告诉你了。",True),
                         ("下班后不用着急。",False),("下班了还没去找你。",True),
                         ("等我下班你再喊我。",False),("我看完菜单再告诉你。",True)):
            self.assertFalse([c for c in peer_followup.cues(text,own,self.clock) if c[1] in ("自己提过","对方希望")],text)
        for text,own in (("下班了再喊我一声就好。",False),("下班别忘了喊我啊。",False),("收工后能告诉我吗？",False),
                         ("我下班了就联系你。",True),("等我回到家，给你发消息。",True),
                         ("我读完《灯塔》跟你聊聊。",True),("等我看下去，再跟你讲。",True)):
            self.assertTrue(list(peer_followup.cues(text,own,self.clock)),text)

    async def test_fresh_farewell_with_future_request_is_not_plain_ack(self):
        await self.save([self.row("19:30","你先忙，下班喊我。")])
        items,req=await self.turn(peer="9101")
        self.assertIn("未见自己答应",str(items))
        self.assertNotIn("可以自然停在这里",req.system_prompt)
        self.assertNotIn("自己提过",str(items))
        self.assertFalse((await self.turn())[0])
        self.assertFalse(self.sent)

    async def test_same_name_independent_events_and_replayed_receipts(self):
        await self.save([self.row("19:20","我下班了就去找你。",True),self.row("19:22","到家给我发消息。",peer="9202")])
        shift=self.signal()
        ready,_=await self.turn(shift,shift)
        self.assertEqual([r["鱼友"] for r in ready],["#9101"])
        self.plugin.world_action_memory=None
        self.assertFalse((await self.turn(shift))[0])
        home=self.signal("到达：家。",kind="arrive")
        self.assertEqual([r["鱼友"] for r in (await self.turn(home))[0]],["#9202"])
        later,_=await self.turn(peer="9101")
        self.assertIn("活动回执",later[0])
        self.assertNotIn("#9202",str(later))
        self.assertFalse(self.sent)

    async def test_no_completion_from_clocks_forged_early_failed_or_manual_events(self):
        await self.save([self.row("19:30","我下班后联系你。",True)])
        for item in (self.signal(clock="19:29"),self.signal(clock="19:50"),self.signal(kind="talk"),
                     self.signal("下班了：在小店打零工，任务中断"),self.signal("我到家了"),dict(kind="done",text="下班了")):
            self.plugin.world_action_memory=None
            self.assertFalse((await self.turn(item))[0],item)
        self.plugin.world_action_memory=None
        e=await self.base_event(None)
        e.set_extra("fishworld_manual_wake",True)
        e.set_extra("fishworld_completion_signals",[self.signal()])
        req=rig.NS(func_tool=self.tools,system_prompt=rig.BEGIN)
        await handovers.prepare(self.plugin,e,req,{"text":""})
        self.assertNotIn("以后再联系的线索",req.system_prompt)
        self.assertFalse(self.sent)

    async def test_reading_a_page_is_not_finishing_a_book(self):
        await self.save([self.row("19:20","读完《小岛》我再跟你聊聊。",True)])
        for text in ("读《小岛》结束了","读完了《群山》","读《小岛》：还没读完"):
            self.assertFalse((await self.turn(self.signal(text)))[0],text)
        notes,req=await self.turn(self.signal("读完了《小岛》"))
        self.assertEqual(notes[0]["条件"],"读书")
        self.assertNotIn("小岛",req.system_prompt)
        self.assertFalse(self.sent)

    async def test_cancel_same_minute_and_reschedule_tomorrow(self):
        await self.save([self.row("19:20","我下班去找你。",True),self.row("19:20","不用来找我了。"),
                         self.row("19:21","我明天下班去找你。",True)])
        self.assertFalse((await self.turn(self.signal()))[0])
        self.clock+=86400
        tomorrow=self.signal()
        tomorrow["t"]+=86400000
        self.assertEqual(len((await self.turn(tomorrow))[0]),1)
        self.assertFalse(self.sent)

    async def test_only_confirmed_reply_resolves_and_other_topic_stays(self):
        await self.save([self.row("19:20","我下班就喊你。",True),self.row("19:21","到家告诉我。")])
        e,req=await self.request(peer=None,arrivals=[self.signal()])
        args={"fish":"栖墨#9101","text":"我下班啦，走吧。"}
        for raw in ("请求超时","尚未发送","已说出，小树#9202现在就能听到。"):
            await handovers.observe(self.plugin,e,req.func_tool.get_tool("world_say"),args,raw)
        self.assertEqual(len((await self.turn(peer="9101"))[0]),2)
        await handovers.observe(self.plugin,e,req.func_tool.get_tool("world_say"),args,"消息已送到。")
        notes,_=await self.turn(peer="9101")
        self.assertEqual([n["条件"] for n in notes],["到家"])
        self.assertFalse(self.sent)

    async def test_callback_outlives_quotes_and_cues_but_no_raw_words_retained(self):
        opening=self.row("14:02","我下班去找你，带紫色纸伞。",True)
        await self.save([opening]+[self.row(f"16:{i:02d}",f"窗边又飘来第{i}片叶子。") for i in range(55)])
        await self.save([opening])
        e,req=await self.request(peer=None,arrivals=[self.signal()])
        ctx=e.get_extra(handovers.KEY)
        self.assertEqual(len(ctx["peer_callbacks"]),1)
        self.assertNotIn("紫色纸伞",req.system_prompt)
        with handovers.connection(self.plugin.root,ctx) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM peer_recent").fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM peer_cues").fetchone()[0],48)
            rows=list(db.execute("SELECT * FROM peer_callbacks"))
            self.assertEqual(len(rows),1)
            self.assertNotIn("紫色纸伞",str(tuple(rows[0])))
        self.assertFalse(self.sent)

    async def test_scope_change_cutoff_and_forget(self):
        await self.save([self.row("19:20","我下班去找你。",True)])
        self.state["key_hash"]="other-key"
        self.assertFalse((await self.turn(self.signal()))[0])
        self.state["key_hash"]="other-key-2"
        await self.save([self.row("19:21","我下班去找你。",True)])
        e=await self.base_event(None)
        ctx=e.get_extra(handovers.KEY)
        with handovers.connection(self.plugin.root,ctx) as db:
            after=rig.at("2026-11-30","19:22")
            self.assertFalse(peer_followup.project(db,dict(ctx,cutoff=after,callback_facts=[(self.clock,"下班",b"")]),after,{}))
        handovers.forget(self.plugin,rig.NS(is_group=False,actor=ctx["actor"],origin=ctx["origin"]))
        with handovers.connection(self.plugin.root,ctx) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM peer_callbacks").fetchone()[0],0)

    async def test_home_arrival_requires_own_destination_and_not_owner_private_request(self):
        await self.save([self.row("19:01","我到家就告诉你。",True)])
        for place in ("到达：别人家。","到达：家门口。","到达：码头。"):
            self.assertFalse((await self.turn(self.signal(place,kind="arrive")))[0])
        e=await self.base_event(None,auto=False,text="到家了吗")
        req=rig.NS(func_tool=self.tools,system_prompt=rig.BEGIN)
        await handovers.prepare(self.plugin,e,req,{"text":"到家了吗"})
        self.assertNotIn("以后再联系的线索",req.system_prompt)
        self.assertNotIn("#9101",req.system_prompt)
        ready,_=await self.turn(self.signal("到达：家。",kind="arrive"))
        self.assertEqual(ready[0]["条件"],"到家")
        self.assertFalse(self.sent)

    async def test_refused_and_sensitive_messages_are_not_commitments(self):
        await self.save([self.row("19:10","我下班去找你，不用记。",True),
                         self.row("19:11","我下班去找你。主人私聊。",True),
                         self.row("19:12","我下班了就给你打电话，https://example.org",True),
                         self.row("19:13","我下班后去找你。",True),
                         self.row("19:14","下班不用来找我了。")])
        self.assertFalse((await self.turn(self.signal(),peer="9101"))[0])
        e=await self.base_event()
        with handovers.connection(self.plugin.root,e.get_extra(handovers.KEY)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM peer_callbacks").fetchone()[0],2)

    async def test_complete_reading_verified_by_matching_shelf_and_event(self):
        await self.save([self.row("19:22","我看完《麦浪》再告诉你。",True)])
        e=await self.base_event(None)
        e.set_extra("fishworld_completion_signals",[self.signal("读《麦浪》结束了")])
        req=rig.NS(func_tool=self.tools,system_prompt=rig.BEGIN)
        shelf="能读的书（world_do，一次读一段，5 分钟）：\n· 《麦浪》 read-wheat —— 河，12 段，读完了，再读从头开始"
        rig.action.observe(self.plugin,e,self.tools.get_tool("world_now"),rig.native.result(self.snapshot(extra=shelf)))
        await handovers.prepare(self.plugin,e,req,{"text":""})
        self.assertIn("活动回执",req.system_prompt)
        self.assertNotIn("麦浪",str(e.get_extra(handovers.KEY)["peer_callbacks"]))
        self.assertFalse(self.sent)

    async def test_fresh_timeline_only_excludes_quoted_peer_speech(self):
        await self.save([self.row("18:20","我下班找你。",True)])
        async def check(extra):
            e=await self.base_event(None)
            e.set_extra("dafeiyu_prefetched_world_now",self.snapshot(extra=extra))
            req=rig.NS(func_tool=self.tools,system_prompt=rig.BEGIN)
            await handovers.prepare(self.plugin,e,req,{"text":""})
            return e.get_extra(handovers.KEY).get("peer_callbacks",[])
        self.assertFalse(await check("上次看过之后：\n> 19:45 下班了：在市场打零工"))
        self.assertFalse(await check("上次看过之后：\n19:45 有鱼友说：下班了：在市场打零工"))
        self.assertTrue(await check("上次看过之后：\n19:45 下班了：在市场打零工"))
        self.assertFalse(self.sent)


    async def test_different_stages_of_reading_and_tomorrow_keep_their_dates(self):
        await self.save([self.row("19:10","等我看下去，再跟你讲。",True),
                         self.row("19:11","等我读完《浪花》告诉你。",True,peer="9202"),
                         self.row("19:12","我明天下班找你。",True,peer="9303"),
                         self.row("19:15","我下班了。",True,peer="9303")])
        notes,_=await self.turn(self.signal("读《浪花》结束了"))
        self.assertEqual([n["鱼友"] for n in notes],["#9101"])
        self.assertIn("是否看懂",notes[0]["程度"])
        future,_=await self.turn(self.signal(),peer="9303")
        self.assertEqual(future[0]["所说日期"],"12-01")
        self.assertNotIn("活动回执",future[0])
        self.assertFalse(self.sent)

    async def test_explicit_new_plan_after_cancel_and_unrelated_reply(self):
        await self.save([self.row("18:00","我下班去找你。",True),
                         self.row("18:01","不去找你了。",True),
                         self.row("18:03","我这次下班一定去找你。",True),
                         self.row("19:42","这本挺有意思。",True)])
        notes,_=await self.turn(self.signal(clock="19:40"),peer="9101")
        self.assertEqual(len(notes),1)
        self.assertIn("此后已发过话",notes[0])
        self.assertEqual(notes[0]["各自说过"][0]["发言时间"],"11-30 18:03")
        self.assertFalse(self.sent)

    async def test_no_rule_changes_what_can_be_sent(self):
        await self.save([self.row("19:20","下班来找我吗？")])
        pair=await self.request(peer=None,arrivals=[self.signal()])
        self.assertFalse(self.sent)
        for text in ("我想先去吹吹风。","明天一起去也行～"):
            await self.say(pair,text)
        self.assertEqual([r["text"] for r in self.sent],["我想先去吹吹风。","明天一起去也行～"])

    async def test_direct_home_success_after_prompt_only_once_even_after_restart(self):
        await self.save([self.row("18:25","我到家告诉你。",True)])
        e,req=await self.request(peer=None)
        tool=req.func_tool.get_tool("world_go")
        line="好的，你上楼回到了家。"
        args={"place":"home"}
        for raw in ("好的，你在大堂门口等人。\n—— 现在 19:49 · 在小区楼下",
                    "去家有 3 种走法，world_go 时 by 填其中一个：\n—— 现在 19:49 · 在小区楼下",
                    "[E_RULE] 现在不能上楼。\n—— 现在 19:49 · 在家",
                    line+"\n—— 现在 19:44 · 在家",line+"\n—— 现在 19:49 · 在小区楼下"):
            await handovers.observe(self.plugin,e,tool,args,raw)
            self.assertFalse((await self.turn())[0],raw)
        ok=line+"\n—— 现在 19:49 · 在家"
        for other in ({"place":"office"},{"place":"home","by":"bike"}):
            await handovers.observe(self.plugin,e,tool,other,ok)
        self.assertFalse((await self.turn())[0])
        for _ in range(2):await handovers.observe(self.plugin,e,tool,args,ok)
        self.plugin.world_action_memory=None
        notes,_=await self.turn()
        self.assertEqual([n["条件"] for n in notes],["到家"])
        self.assertIn("活动回执",notes[0])
        e,req=await self.request(peer=None)
        await handovers.observe(self.plugin,e,req.func_tool.get_tool("world_go"),args,ok)
        self.assertFalse((await self.turn(self.signal("到达：家。",clock="19:49",kind="arrive")))[0])
        self.assertFalse(self.sent)

    async def test_calendar_cancellation_must_match_the_date(self):
        await self.save([self.row("19:01","我今天下班就去找你。",True),
                         self.row("19:02","12月1日下班不用来找我。"),
                         self.row("19:03","2026-12-01 那次取消了。"),
                         self.row("19:04","2月30号下班不用喊我。"),
                         self.row("19:05","我明天下班喊你。",True,peer="9202"),
                         self.row("19:06","12月1日那次取消了。",peer="9202")])
        notes,_=await self.turn(self.signal(),peer="9202")
        self.assertEqual([n["鱼友"] for n in notes],["#9101"])

    async def test_cancel_one_day_leaves_the_other_day(self):
        await self.save([self.row("19:00","我今天下班去找你。",True),
                         self.row("19:01","我明天下班也去找你。",True),
                         self.row("19:02","明天下班不用来找我了。"),
                         self.row("19:03","我下班就联系你。",True,peer="9202"),
                         self.row("19:05","明天不用联系我。",peer="9202")])
        notes,_=await self.turn(self.signal())
        self.assertEqual({n["鱼友"] for n in notes},{"#9101","#9202"})
        self.assertEqual([n["所说日期"] for n in notes if n["鱼友"]=="#9101"],["11-30"])
        self.clock+=86400
        other=self.signal()
        other["t"]+=86400000
        self.assertFalse((await self.turn(other))[0])
        self.assertFalse(self.sent)


if __name__=="__main__":main()
