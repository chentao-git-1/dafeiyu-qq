"""Exercise the bound QQ hooks and the native FishWorld executor without external writes."""
from datetime import timedelta
import json
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock

import test_autonomous_actions as harness
import test_fishworld_followthrough as native
from astrbot.core.agent.mcp_client import MCPTool
from mcp.types import Tool
from data.plugins.dafeiyu_dialogue import action_continuity as action, world_expenses
from data.plugins.dafeiyu_dialogue.main import Dialogue
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for, unsupported_world_spans


GYM="好的，你开始在器械区撸铁，12:19 结束，进场付了 18 贝，还剩 371 贝，今天在拾力健身哪家店都不再付。"
FOOT="\n—— 现在 11:34 · 在拾力健身（住宅区店） · 在做：在器械区撸铁（12:19 结束）"
PURCHASE="你买了 1 盒活虾饵（一盒 10 只），花了 39 贝，还剩 408 贝。"
TRIP="好的。08:48 出发：打车到暖爪宠物收容所（13 分钟），09:01 到暖爪宠物收容所。路上经过钟楼。车费 22 贝，还剩 393 贝。"
PROFILE="听澜#9105\n钱包：371 贝\n东西：盐 salt 1 袋（还剩 2 份）、头灯 headlamp 1 个"
PROFILE_END="\n—— 现在 10:42 · 在家"


class Receipts(IsolatedAsyncioTestCase):
    setUp=harness.Actions.setUp
    turn=harness.Actions.turn
    call=harness.Actions.call

    def feed(self, event, name, args, raw, failed=False):
        ledger=ledger_for(self.plugin)
        tool=NS(name=name,mcp_server_name="fish-world")
        ledger.pending(self.plugin.context,event,tool,args,self.clock)
        ledger.observe(self.plugin.context,event,tool,args,raw,failed,self.clock)

    def test_new_trip_keeps_its_own_destination_phase_and_arrival(self):
        event,_ = self.turn("去北山买东西", auto=False)
        self.clock = self.start.replace(hour=11, minute=9, second=33).timestamp()
        args = {"place": "north-shop", "by": "ebike"}
        report = ("好的。11:10 出发：骑电动车到北山商店（7 分钟，走湾口街），11:17 到北山商店。"
                  "\n—— 现在 11:09 · 在去北山商店的路上（准备出发），11:17 到")
        ledger = ledger_for(self.plugin)
        def say(draft):
            return ledger.wording(self.plugin.context, event, draft, event.message_str, self.clock)
        self.feed(event, "world_go", {"place":"bay-shop","by":"ebike"}, report.replace("北山","湾口"))
        self.feed(event, "world_go", args, report)
        wrong = "好，已经出发了，11:17到湾口商店。路上想买点吃的。"
        corrected = say(wrong)
        self.assertIn("北山商店", corrected)
        self.assertIn("准备出发", corrected)
        self.assertNotIn("已经出发", corrected)
        self.assertIn("路上想买点吃的", corrected)
        for free in ("收到了，11:17 到北山商店。", "你说“11:17到湾口商店”。", "如果11:17到湾口商店就来得及。",
                     "店员11:17到湾口商店。", "爸爸已经出发了。"):
            self.assertEqual(say(free), free)
        self.clock += 60
        self.feed(event, "world_now", {}, "11-25 周三 11:10 · 晴\n你在：去北山商店的路上（骑电动车），11:17 到")
        self.assertEqual(say("已经出发了，11:17到北山商店。"), "已经出发了，11:17到北山商店。")
        self.assertEqual(say("我正在去湾口商店的路上。"), "我正在去北山商店的路上。")
        self.assertNotIn("11:27", say("我11:27到北山商店。"))
        self.clock += 420
        self.feed(event, "world_now", {}, "11-25 周三 11:17 · 晴\n你在：北山商店")
        self.assertEqual(say("我到北山商店了。"), "我到北山商店了。")
        self.assertNotIn("湾口商店", say("我到湾口商店了。"))
        self.assertNotIn("路上", say("我还在去湾口商店的路上。"))
        self.state["key_hash"] = "different"
        self.assertEqual(say(wrong), wrong)

    def test_preview_failed_move_and_stale_footer_cannot_confirm_a_destination(self):
        event,_ = self.turn("看看路程", auto=False)
        self.clock = self.start.replace(hour=11, minute=9).timestamp()
        report = "好的。11:10 出发：步行到松园，11:17 到松园。\n—— 现在 11:09 · 在去松园的路上（准备出发），11:17 到"
        for args, raw, failed in (({"place":"park"}, report, False),
                ({"place":"park","by":"walk"}, report, True),
                ({"place":"park","by":"walk"}, report.replace("现在 11:09","现在 08:00"), False)):
            with self.subTest(args=args, failed=failed):
                self.feed(event, "world_go", args, raw, failed)
                self.assertIsNone(event.get_extra("dafeiyu_journey"))

    def test_native_charges_keep_time_purpose_and_terms(self):
        e,_=self.turn(auto=False)
        self.clock=self.start.replace(hour=11,minute=44).timestamp()
        self.feed(e,"world_do",{"id":"lift"},GYM+FOOT)
        self.feed(e,"world_do",{"id":"buy-bait"},PURCHASE+"\n—— 现在 10:11 · 在渔具店")
        self.feed(e,"world_go",{"place":"shelter","by":"taxi"},TRIP+"\n—— 现在 08:48 · 在去收容所的路上")
        charges=ledger_for(self.plugin).expense_day(self.plugin.context,e,"",self.clock)
        self.assertEqual([r["amount"] for r in charges],[18,39,22])
        gym=charges[0]
        self.assertEqual((gym["at"][-5:],gym["place"]),("11:34","拾力健身（住宅区店）"))
        self.assertIn("今天在拾力健身哪家店都不再付",gym["receipt"])
        self.assertNotIn("371",gym["receipt"])
        self.assertIn("暖爪宠物收容所",charges[2]["receipt"])
        self.assertNotIn("钟楼",charges[2]["receipt"])
        src={gym["id"]:dict(data=gym)}
        claim=dict(kind="external_action",span="进门付了18贝",evidence_ids=[gym["id"]])
        self.assertEqual(unsupported_world_spans(NS(claims=[claim]),src),[])
        claim["span"]="进门付了371贝"
        self.assertEqual(unsupported_world_spans(NS(claims=[claim]),src),[claim["span"]])

    def test_dedup_in_both_orders_and_across_restarts(self):
        e,_=self.turn(auto=False)
        ctx=self.plugin.context
        args={"date":self.start.date().isoformat()}
        short="11:34  进了拾力健身（住宅区店），付了 18 贝"+FOOT
        for name,arg,raw in (("world_history",args,short),("world_do",{"id":"lift"},GYM+FOOT),
                             ("world_do",{"id":"lift"},GYM+FOOT),("world_history",args,short)):
            self.feed(e,name,arg,raw)
        current=ledger_for(self.plugin).expense_day(ctx,e,"",self.clock)
        self.assertEqual(len(current),1)
        self.assertIn("不再付",current[0]["receipt"])
        del self.plugin.world_receipts
        self.assertEqual(ledger_for(self.plugin).expense_day(ctx,e,"",self.clock),current)
        self.feed(e,"world_do",{"id":"buy-bait"},PURCHASE+FOOT)
        self.feed(e,"world_do",{"id":"buy-bait"},PURCHASE.replace("408","369")+FOOT)
        self.assertEqual([r["amount"] for r in ledger_for(self.plugin).expense_day(ctx,e,"",self.clock)].count(39),2)

    async def test_older_date_private_tool_and_binding(self):
        e,_=self.turn(auto=False)
        self.feed(e,"world_do",{"id":"lift"},GYM+FOOT)
        self.clock+=timedelta(days=1).total_seconds()
        self.plugin.identity=lambda event:None
        answer=json.loads(await Dialogue.self_details(self.plugin,e,"expenses",self.start.date().isoformat()))
        old=answer["data"]["receipts"][0]
        self.assertEqual(old["amount"],18)
        self.assertIn(old,ledger_for(self.plugin).facts(self.plugin.context,e,self.clock))
        self.assertFalse(answer["data"]["complete_history"])
        wake,_=self.turn()
        self.assertFalse(json.loads(await Dialogue.self_details(self.plugin,wake,"expenses"))["available"])
        e.is_private_chat=lambda:False
        self.assertFalse(json.loads(await Dialogue.self_details(self.plugin,e,"expenses"))["available"])
        e.is_private_chat=lambda:True
        self.state["key_hash"]="other"
        self.assertFalse(ledger_for(self.plugin).facts(self.plugin.context,e,self.clock))

    def test_quotes_wallet_price_and_failed_calls_are_not_debits(self):
        e,_=self.turn(auto=False)
        for name,args,raw in (("world_do",{"id":"lift"},"· 入场 lift —— 18 贝"+FOOT),
                ("world_do",{"id":"lift"},"好的，你读了《车费 22 贝》，还剩 371 贝。"+FOOT),
                ("world_history",{},"11:34  甲#1 对你说：“付了 18 贝。”"),
                ("world_history",{"fish":"#321"},"11:34  进了码头，付了 18 贝"),
                ("world_go",{"place":"gym"},TRIP+FOOT),("world_now",{},GYM+FOOT)):
            self.feed(e,name,args,raw)
        self.feed(e,"world_do",{"id":"lift"},GYM+FOOT,failed=True)
        self.assertFalse(ledger_for(self.plugin).expense_day(self.plugin.context,e,"",self.clock))
        midnight=self.start.replace(hour=0,minute=0).timestamp()
        [row]=world_expenses.read("world_do",{"id":"lift"},GYM+FOOT.replace("11:34","23:59"),midnight)
        self.assertEqual(row.when[:10],(self.start-timedelta(days=1)).date().isoformat())

    def test_takeaway_debits_survive_retry_and_restart(self):
        e,_=self.turn(auto=False)
        self.clock=self.start.replace(hour=18,minute=4).timestamp()
        samples=(("13:51","湾里人家","番茄炒蛋盖浇饭",16,339,"meal-a"),
                 ("18:04","便利店","关东煮",8,378,"meal-b"))
        for clock,place,meal,amount,balance,code in samples:
            args={"id":code}
            line=f"好的，你打包了{meal}，{amount} 贝，还剩 {balance} 贝，带在身上（吃：eat-dish-12）。"
            raw=line+f"\n—— 现在 {clock} · 在{place}"
            for _ in range(2):
                self.feed(e,"world_do",args,raw)
            for bad in (line.replace("打包了","可以打包"),line.replace(f"{amount} 贝，",""),
                        "好的，你看见告示：“"+line+"”",line.replace("带在身上","是否打包？")):
                self.feed(e,"world_do",args,bad+FOOT)
            self.feed(e,"world_now",{},raw)
            self.feed(e,"world_go",{"place":place,"by":"walk"},raw)
            self.feed(e,"world_do",{"id":"failed"},raw,failed=True)
            self.feed(e,"world_history",{},f"{clock}  在{place}打包了{meal}")
        del self.plugin.world_receipts
        rows=ledger_for(self.plugin).expense_day(self.plugin.context,e,"",self.clock)
        self.assertEqual([(r["at"][-5:],r["place"],r["amount"]) for r in rows],
                         [("18:04","便利店",8),("13:51","湾里人家",16)])
        self.assertFalse(any("还剩" in row["receipt"] for row in rows))

    def test_history_returning_after_rebind_cannot_create_a_charge(self):
        e,_=self.turn(auto=False)
        ctx=self.plugin.context
        ledger=ledger_for(self.plugin)
        history=NS(name="world_history",mcp_server_name="fish-world")
        ledger.pending(ctx,e,history,{},self.clock)
        self.state["key_hash"]="new-binding"
        ledger.observe(ctx,e,history,{},"11:34  进了旧店，付了 18 贝",False,self.clock)
        new,_=self.turn(auto=False)
        self.assertEqual(ledger.expense_day(ctx,new,"",self.clock),[])

    def install_profile(self, response):
        spec=Tool(name="world_profile",description="自己或鱼友的资料",
                  inputSchema={"type":"object","properties":{"fish":{"type":"string"}}})
        client=NS(call_tool_with_reconnect=AsyncMock(return_value=native.result(response)))
        self.tools.add_tool(MCPTool(spec,client,"fish-world"))
        return client.call_tool_with_reconnect

    def discard(self,e,item="2 条虾虎鱼",code="fish-goby"):
        self.feed(e,"world_do",{"id":"throw-"+code,"count":2},"好的，你把"+item+"扔掉了。")

    async def test_wake_reuses_completed_task_and_one_fresh_inventory_for_distinct_items(self):
        profile=self.install_profile(PROFILE+PROFILE_END)
        e,_=self.turn()
        self.discard(e)
        self.discard(e,"1 条鲈鱼","fish-bass")
        del self.plugin.world_receipts
        self.clock+=300
        e,q=self.turn()
        self.assertIn("今天已办妥的操作",q.system_prompt)
        self.assertIn("扔掉2 条虾虎鱼",q.system_prompt)
        for action_id in ("throw-fish-bass","throw-fish-goby"):
            tool=q.func_tool.get_tool("world_do")
            args={"id":action_id,"count":2}
            await Dialogue.review_tool_message(self.plugin,e,tool,args)
            answer=await self.call(e,q,"world_do",**args)
            self.assertTrue(action.is_local(answer))
            await Dialogue.collect_tool_evidence(self.plugin,e,tool,args,answer)
            self.assertFalse(any(r.status=="unknown" for r in ledger_for(self.plugin).rows))
        self.assertEqual(profile.await_count,1)
        self.assertFalse(self.world.calls)
        profile.return_value=native.result(PROFILE+"、虾虎鱼 fish-goby 3 条"+PROFILE_END)
        e,q=self.turn()
        new=await self.call(e,q,"world_do",id="throw-fish-goby",count=1)
        self.assertTrue(action.is_local(new))
        self.assertIn("3 条",new.content[0].text)
        self.assertFalse(self.world.calls)
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="throw-fish-goby",count=1)))
        self.assertEqual(self.world.calls,[("world_do",{"id":"throw-fish-goby","count":1})])

    async def test_no_read_for_new_task_or_owner_or_when_profile_already_read(self):
        profile=self.install_profile(PROFILE+PROFILE_END)
        e,q=self.turn()
        await self.call(e,q,"world_do",id="throw-unrelated")
        self.discard(e)
        e,q=self.turn(auto=False)
        await self.call(e,q,"world_do",id="throw-fish-goby")
        profile.assert_not_awaited()
        e,q=self.turn()
        tool=q.func_tool.get_tool("world_profile")
        args={}
        action.before_read(e,tool,args)
        action.observe(self.plugin,e,tool,native.result(PROFILE+PROFILE_END),args)
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="throw-fish-goby")))
        profile.assert_not_awaited()

    async def test_unknown_incomplete_and_label_only_stock_preserve_choice(self):
        profile=self.install_profile(PROFILE)
        e,_=self.turn()
        self.discard(e)
        for raw in ("[E_UNKNOWN] 暂时读不到",PROFILE,PROFILE+"、……"+PROFILE_END,
                    PROFILE+"、虾虎鱼（家里放着）"+PROFILE_END,"身上带着：头灯"):
            profile.return_value=native.result(raw)
            e,q=self.turn()
            tool=q.func_tool.get_tool("world_profile")
            other={"fish":"#123"}
            action.before_read(e,tool,other)
            action.observe(self.plugin,e,tool,native.result(PROFILE+PROFILE_END),other)
            self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="throw-fish-goby")))
        self.assertEqual(profile.await_count,5)


if __name__=="__main__":
    main()
