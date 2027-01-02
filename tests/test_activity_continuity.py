"""Exercise regular FishWorld decisions using the real AstrBot tool executor offline."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch

from astrbot.core.agent.mcp_client import MCPTool
from mcp.types import Tool
import test_autonomous_actions as harness
import test_fishworld_followthrough as native
from data.plugins.dafeiyu_dialogue import action_continuity as action, takeaway
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for
from data.plugins.dafeiyu_dialogue.world_observation import SHANGHAI
from dafeiyu.world.recent_activity import done_text


class ContinuityRig:
    call=harness.Actions.call
    snapshot=harness.Actions.snapshot

    def setUp(self):
        harness.Actions.setUp(self)
        self.tools.get_tool("world_do").parameters["properties"]["request_id"]={"type":"string"}
        for name in ("world_profile","world_history"):
            spec=Tool(name=name,inputSchema={"type":"object","properties":{}})
            self.tools.add_tool(MCPTool(spec,self.world,"fish-world"))
        self.world.call_tool_with_reconnect=self.reconnect
        self.world.call_tool=self.one_call
        self.writes=[]
        self.reads=[]
        self.tape={}
        self.native_debits={}
        self.bag_count=0
        self.lost=False
        self.rejection=""
        self.bad_bag=False
        self.bad_history=False
        self.moment("20:46")

    def moment(self,clock):
        self.clock=datetime.fromisoformat("2026-11-30T"+clock+":05").replace(tzinfo=SHANGHAI).timestamp()
        self.world.clock=clock

    def wake(self,*,auto=True,mid=None,place="家",signals=(),timeline="",extra="",peer=None,human="",task=""):
        event=native.Event(human or ("空闲" if auto else "给朋友再打包一份"),auto=auto)
        if mid:event.message_obj.message_id=mid
        event.set_extra("fishworld_completion_signals",list(signals))
        if peer:event.set_extra("fishworld_peer_notifications",[{"id":peer,"kind":"talk"}])
        self.world.place=place
        action.begin(self.plugin,event,{"text":event.message_str})
        req=SimpleNamespace(func_tool=self.tools,system_prompt="")
        menu=("在这里能做（world_do）：\n· 洗脸刷牙 wash-up —— 2 分钟\n"
              "· 做运动 exercise —— 2 分钟\n· 买一份关东煮趁热吃 oden —— 8 贝，10 分钟，能打包\n\n")
        body=self.snapshot(task=task,place=place,extra=menu+timeline+extra)
        action.observe(self.plugin,event,self.tools.get_tool("world_now"),native.result(body))
        action.attach(self.plugin,event,req)
        return event,req

    def done(self,clock,label="洗脸刷牙"):
        timestamp=datetime.fromisoformat("2026-11-30T"+clock).replace(tzinfo=SHANGHAI).timestamp()
        return {"kind":"done","t":int(timestamp*1000),"text":label+"结束了"}

    def profile(self):
        entries=["关东煮（便利店打包的，今天 18:04，带在身上）"]*self.bag_count
        return "听澜#1234\n钱包：100 贝\n东西："+("、".join(entries) or "无")+self.world.footer()

    async def reconnect(self,tool_name,arguments,read_timeout_seconds):
        if tool_name in ("world_history","world_profile"):
            self.reads.append(tool_name)
            if tool_name=="world_history":
                text="[E_RATE] retry" if self.bad_history else "18:04  在便利店打包了关东煮"+self.world.footer()
            else:text=self.profile().replace("东西：","省略：") if self.bad_bag else self.profile()
            return native.result(text)
        return await self.one_call(tool_name,arguments,read_timeout_seconds)

    async def one_call(self,name,arguments,read_timeout_seconds):
        assert name=="world_do"
        self.writes.append(dict(arguments))
        code=arguments["id"]
        if code.startswith("take-"):
            if self.rejection:return native.result(self.rejection)
            key=arguments.get("request_id") or str(len(self.writes))
            if key not in self.native_debits:
                self.bag_count+=1
                text=self.tape.get((code,self.world.clock)) or (
                    f"好的，你打包了关东煮，8 贝，还剩 {200-8*len(self.writes)} 贝，带在身上（吃：eat-dish-{7000+len(self.writes)}）。"
                    +self.world.footer())
                self.native_debits[key]=text
            if self.lost:
                self.lost=False
                raise TimeoutError("lost after debit")
            return native.result(self.native_debits[key])
        label={"wash-up":"洗脸刷牙","exercise":"做运动","eat-tea-egg":"吃茶叶蛋"}[code]
        end=(datetime.fromtimestamp(self.clock,SHANGHAI)+timedelta(minutes=2)).strftime("%H:%M")
        raw=self.tape.get((code,self.world.clock)) or (f"好的，你又开始{label}，{end} 结束。"
                +self.world.footer()+f" · 在做：{label}（{end} 结束）")
        return native.result(raw)

    async def perform(self,wake,code="take-oden",**args):
        if code=="take-oden" and not wake[0].get_extra("fishworld_wake_id") and "order_quote" not in args:
            args["order_quote"]=wake[0].message_str
        return await self.call(*wake,"world_do",id=code,**args)


class Activity(ContinuityRig,IsolatedAsyncioTestCase):
    async def test_morning_wash_survives_wakeup_breakfast_and_home_rooms(self):
        self.moment("08:26")
        self.tape["wash-up","08:26"] = ("你醒了，起来了。\n好的，你开始洗脸刷牙，08:28 结束。\n"
                                        "—— 现在 08:26 · 在家 · 在做：洗脸刷牙（08:28 结束）")
        await self.perform(self.wake(auto=False,human="醒了吗"),"wash-up")
        self.moment("08:30")
        done = {**self.done("08:28"),"text":"洗脸刷牙：洗漱完了，脸上还带着水珠"}
        self.tape["eat-tea-egg","08:30"] = ("好的，你开始吃茶叶蛋，08:33 吃完。\n"
                                            "—— 现在 08:30 · 在家 · 在做：吃茶叶蛋（08:33 结束）")
        await self.perform(self.wake(place="家 · 客厅",signals=[done]),"eat-tea-egg")
        del self.plugin.world_action_memory
        e,q = self.wake(place="家 · 厨房",task="吃茶叶蛋（08:33 结束）")
        self.assertIn("08:28",q.system_prompt)
        self.moment("08:35")
        e,q = self.wake(place="家 · 客厅")
        raw = self.snapshot(place="家 · 客厅").replace("在这里能做", "同时：做白米饭（09:06 做好）\n在这里能做")
        action.observe(self.plugin,e,self.tools.get_tool("world_now"),native.result(raw))
        self.assertTrue(action.is_local(await self.perform((e,q),"wash-up")))
        self.assertEqual(self.writes,[{"id":"wash-up"},{"id":"eat-tea-egg"}])
        self.moment("09:05")
        self.assertFalse(action.is_local(await self.perform(self.wake(place="家 · 客厅"),"wash-up")))

    async def test_late_native_wash_completion_while_eating_after_restart(self):
        self.moment("08:30")
        e = native.Event("空闲",auto=True)
        done = {**self.done("08:28"),"text":"洗脸刷牙：洗漱完了，脸上还带着水珠"}
        e.set_extra("fishworld_completion_signals",[done])
        action.begin(self.plugin,e,{"text":"空闲"})
        rooms = ("别的房间（world_do 填那里的事就自己走过去；只过去看看，world_go 填房间名）：\n"
                 "· 卫生间：洗手池（洗脸刷牙 wash-up）")
        raw = self.snapshot(task="吃茶叶蛋（08:33 结束）",place="家 · 客厅",extra=rooms)
        action.observe(self.plugin,e,self.tools.get_tool("world_now"),native.result(raw))
        q = SimpleNamespace(func_tool=self.tools,system_prompt="")
        action.attach(self.plugin,e,q)
        self.assertTrue(action.is_local(await self.perform((e,q),"wash-up")))
        self.assertEqual(self.writes,[])

    async def test_evening_and_restart(self):
        await self.perform(self.wake(),"wash-up")
        for i,clock in enumerate(("20:53","21:00","21:07")):
            if i==1:del self.plugin.world_action_memory
            self.moment(clock)
            e,q=self.wake(signals=[self.done("20:48")])
            self.assertIn("上一步已完成",q.system_prompt)
            self.assertTrue(action.is_local(await self.perform((e,q),"wash-up")))
            self.assertEqual(e.sent,[])
        self.assertEqual(self.writes,[{"id":"wash-up"}])

    async def test_only_real_completion_closes_the_step(self):
        await self.perform(self.wake(),"wash-up")
        self.moment("20:53")
        e,q=self.wake(signals=[self.done("20:50")],timeline="鱼友聊天：\n20:48  洗脸刷牙结束了\n")
        self.assertNotIn("上一步已完成",q.system_prompt)
        e,q=self.wake(timeline="上次看过之后：\n20:48  洗脸刷牙结束了\n")
        self.assertTrue(action.is_local(await self.perform((e,q),"wash-up",reread=True)))
        e,q=self.wake(auto=False,human="再洗一下吧")
        self.assertFalse(action.is_local(await self.perform((e,q),"wash-up")))

    def test_negative_receipts_are_not_finished_steps(self):
        for reason in ("未完成","未能完成","失败了","没成功","没能洗完","被打断了","取消","提前结束","","正在进行"):
            for colon in ("：",":"):
                self.assertFalse(done_text("洗脸刷牙","洗脸刷牙"+colon+reason),reason)
        self.assertTrue(done_text("读《失败之后》","读《失败之后》：翻到了第四页"))
        self.assertTrue(done_text("洗脸刷牙","洗脸刷牙完成了"))

    async def test_failed_step_can_retry_until_a_real_completion(self):
        await self.perform(self.wake(),"wash-up")
        self.moment("20:49")
        failed=dict(self.done("20:48"),text="洗脸刷牙：失败了。")
        e,q=self.wake(signals=[failed],timeline="上次看过之后：\n20:48  洗脸刷牙：未完成。\n")
        self.assertNotIn("上一步已完成",q.system_prompt)
        self.assertFalse(action.is_local(await self.perform((e,q),"wash-up")))
        self.moment("20:52")
        e,q=self.wake(signals=[failed,self.done("20:51")])
        self.assertIn("上一步已完成",q.system_prompt)
        self.assertTrue(action.is_local(await self.perform((e,q),"wash-up")))
        self.assertEqual(self.writes,[{"id":"wash-up"}]*2)

    async def test_failed_receipt_without_a_start_cannot_close_a_menu_action(self):
        self.moment("20:49")
        failed=dict(self.done("20:48"),text="洗脸刷牙：未完成。")
        e,q=self.wake(signals=[failed])
        self.assertNotIn("上一步已完成",q.system_prompt)
        self.assertFalse(action.is_local(await self.perform((e,q),"wash-up")))

    async def test_new_situation_and_intent(self):
        await self.perform(self.wake(),"wash-up")
        self.moment("20:53")
        await self.perform(self.wake(signals=[self.done("20:48")]),"wash-up",repeat_for="想把牙套也清洗一下")
        self.moment("21:00")
        again=self.wake(signals=[self.done("20:55")])
        self.assertTrue(action.is_local(await self.perform(again,"wash-up",repeat_for="换个说法再刷")))
        await self.perform(self.wake(peer="unique-1"),"wash-up",repeat_for="鱼友约我出门，想再整理一下")
        self.moment("21:07")
        await self.perform(self.wake(signals=[self.done("21:02")]),"exercise")
        self.moment("21:15")
        self.assertFalse(action.is_local(await self.perform(self.wake(signals=[self.done("21:09","做运动")]),"wash-up")))
        self.assertEqual([r["id"] for r in self.writes],["wash-up","wash-up","wash-up","exercise","wash-up"])
        self.assertTrue(all(set(args)=={"id"} for args in self.writes))

    async def test_retry_wording_cannot_reopen_success_but_a_new_choice_can(self):
        await self.perform(self.wake(),"wash-up")
        self.moment("20:49")
        pair=self.wake(signals=[self.done("20:48")],peer="new-notice")
        for reason in ("没收到回执，再试一次","重试","结果未知"):
            self.assertTrue(action.is_local(await self.perform(pair,"wash-up",repeat_for=reason)),reason)
        self.assertEqual(self.writes,[{"id":"wash-up"}])
        self.assertFalse(action.is_local(await self.perform(pair,"wash-up",repeat_for="要出门了，想再整理一下")))
        self.assertEqual(self.writes,[{"id":"wash-up"}]*2)

    async def test_unchanged_plan_subset_is_not_new_after_restart(self):
        await self.perform(self.wake(),"wash-up")
        self.moment("20:49")
        plan=dict(id="plan-a",opened=self.clock-5,due=self.clock-5)
        pair=self.wake(signals=[self.done("20:48")],peer="notice-b")
        pair[0].set_extra("fishworld_plan_reminders",([plan],[]))
        self.assertFalse(action.is_local(await self.perform(pair,"wash-up",repeat_for="出门前再收拾一下")))
        del self.plugin.world_action_memory
        self.moment("20:52")
        pair=self.wake(signals=[self.done("20:51")])
        unchanged=dict(plan,opened=int(plan["opened"]),due=int(plan["due"]),title="同一计划换个标题")
        pair[0].set_extra("fishworld_plan_reminders",([unchanged],[]))
        self.assertTrue(action.is_local(await self.perform(pair,"wash-up",repeat_for="改个说法再整理")))
        self.assertEqual(len(self.writes),2)
        self.assertFalse(action.is_local(await self.perform(pair,"exercise")))
        self.assertEqual(self.writes[-1],{"id":"exercise"})

    async def test_old_batch_receipt_survives_reload_and_new_evidence_is_independent(self):
        await self.perform(self.wake(),"wash-up")
        self.moment("20:49")
        pair=self.wake(signals=[self.done("20:48")])
        memory=pair[0].get_extra(action.KEY)["memory"].recent_activity
        legacy=sha256(repr(["earlier-notice"]).encode()).hexdigest()[:24]
        memory.save(replace(memory.step,repeated=legacy))
        del self.plugin.world_action_memory
        pair=self.wake(peer="earlier-notice")
        self.assertTrue(action.is_local(await self.perform(pair,"wash-up",repeat_for="同一件事换个说法")))
        pair=self.wake(peer="later-notice")
        self.assertFalse(action.is_local(await self.perform(pair,"wash-up",repeat_for="临时要去接朋友")))
        repeated=pair[0].get_extra(action.KEY)["memory"].recent_activity.step.repeated
        self.assertRegex(repeated,r"^[0-9a-f]{24} [0-9a-f]{24}$")
        self.assertIn(legacy,repeated)
        self.assertEqual(len(self.writes),2)

    async def test_rescheduling_same_plan_and_recovering_a_refused_attempt(self):
        await self.perform(self.wake(),"wash-up")
        self.moment("20:49")
        def planned(end):
            pair=self.wake(signals=[self.done(end)])
            plan=dict(id="same-plan",opened=self.clock-5,due=self.clock-5)
            pair[0].set_extra("fishworld_plan_reminders",([plan],[]))
            return pair
        pair=planned("20:48")
        self.assertFalse(action.is_local(await self.perform(pair,"wash-up",repeat_for="约好了出门，想再整理")))
        self.moment("20:52")
        pair=planned("20:51")
        self.tape["wash-up","20:52"]="[E_UNKNOWN] 这里没有「wash-up」。"
        failed=await self.perform(pair,"wash-up",repeat_for="出门时间改了，现在想再整理")
        self.assertTrue(action.failed(failed))
        self.assertTrue(action.is_local(await self.perform(pair,"wash-up",repeat_for="还是这次出门")))
        del self.tape["wash-up","20:52"]
        self.assertFalse(action.is_local(await self.perform(planned("20:51"),"wash-up",repeat_for="现在菜单上有了，准备出门")))
        self.assertEqual(self.writes,[{"id":"wash-up"}]*4)

    async def test_place_binding_and_overdue_clock(self):
        await self.perform(self.wake(),"wash-up")
        self.moment("20:53")
        e,q=self.wake()
        self.assertNotIn("上一步已完成",q.system_prompt)
        e,q=self.wake(signals=[self.done("20:48")],place="运动馆")
        self.assertFalse(action.is_local(await self.perform((e,q),"wash-up")))
        self.state["key_hash"]="different"
        self.assertTrue(action.is_local(await self.perform((e,q),"wash-up")))

    async def test_auto_only_buys_missing_portions(self):
        shop=lambda **kw:self.wake(place="便利店",**kw)
        self.bag_count=1
        self.assertTrue(action.is_local(await self.perform(shop())))
        result=await self.perform(shop(),count=2)
        self.assertFalse(action.is_local(result))
        self.assertEqual(self.bag_count,2)
        self.assertTrue(action.is_local(await self.perform(shop(),count=2)))
        self.bag_count=0
        await self.perform(shop())
        self.assertEqual(self.bag_count,1)
        self.assertEqual(len(self.native_debits),2)

    async def test_legacy_payment_is_not_stock(self):
        e,q=self.wake(place="便利店")
        raw="好的，你打包了关东煮，8 贝，还剩 99 贝，带在身上（吃：eat-dish-120）。"+self.world.footer()
        ledger_for(self.plugin).takeaway_payment(self.plugin.context,e,"take-oden",raw,self.clock,self.clock)
        self.moment("21:00")
        self.bad_bag=True
        result=await self.perform(self.wake(place="便利店"))
        self.assertTrue(action.is_local(result))
        self.assertIn("还没核实",result.content[0].text)
        self.assertEqual(self.writes,[])
        self.bad_bag=False
        result=await self.perform(self.wake(place="便利店"))
        self.assertFalse(action.is_local(result))
        self.assertEqual(len(self.native_debits),1)

    async def test_two_additional_portions_independent_orders_and_restart(self):
        shop=lambda mid:self.wake(auto=False,mid=mid,place="便利店",human="再带两份给朋友")
        e,q=shop("qq-owner-1")
        self.bag_count=2
        results=await asyncio.gather(*(self.perform((e,q),count=2) for _ in range(2)))
        self.assertEqual(sum(action.is_local(r) for r in results),1)
        self.assertEqual(self.bag_count,4)
        self.assertTrue(all(set(r)=={"id","request_id"} for r in self.writes))
        self.assertEqual(len({r["request_id"] for r in self.writes}),2)
        del self.plugin.world_action_memory,self.plugin.world_receipts
        e,q=shop("qq-owner-1")
        self.assertTrue(action.is_local(await self.perform((e,q),count=2)))
        expenses=ledger_for(self.plugin).expense_day(self.plugin.context,e,None,self.clock)
        self.assertEqual([x["amount"] for x in expenses],[8,8])
        await self.perform(shop("qq-owner-2"))
        self.assertEqual((len(self.native_debits),self.bag_count),(3,5))

    async def test_unknown_retries_original_unit_only_after_reads(self):
        shop=lambda mid:self.wake(auto=False,mid=mid,place="便利店")
        self.lost=True
        r=await self.perform(shop("qq-a"),count=2)
        self.assertTrue(action.is_local(r))
        key=self.writes[0]["request_id"]
        del self.plugin.world_action_memory
        self.bad_history=True
        self.assertTrue(action.is_local(await self.perform(shop("qq-a"),count=2)))
        self.assertEqual(len(self.writes),1)
        self.bad_history=False
        await self.perform(shop("qq-a"),count=2)
        self.assertEqual(self.reads,["world_history","world_profile"]*2)
        self.assertEqual([r["request_id"]==key for r in self.writes],[True,True,False])
        self.assertEqual((self.bag_count,len(self.native_debits)),(2,2))

    async def test_reconciling_old_purchase_does_not_fulfil_new_owner_request(self):
        self.lost=True
        await self.perform(self.wake(place="便利店"))
        self.assertEqual(self.bag_count,1)
        r=await self.perform(self.wake(place="便利店"))
        self.assertTrue(action.is_local(r))
        self.assertEqual(len(self.writes),1)
        r=await self.perform(self.wake(auto=False,place="便利店",human="另外买两份"),count=2)
        self.assertFalse(action.is_local(r))
        self.assertEqual(self.bag_count,3)
        self.assertEqual(self.writes[0]["request_id"],self.writes[1]["request_id"])

    async def test_refusal_and_read_failure_can_resume(self):
        pair=self.wake(auto=False,mid="qq-r",place="便利店")
        self.rejection="[E_RULE] 钱不够"
        result=await self.perform(pair)
        self.assertIn("钱不够",result.content[0].text)
        self.rejection=""
        self.assertFalse(action.is_local(await self.perform(pair)))
        self.assertEqual(len(self.native_debits),1)
        self.assertTrue(action.is_local(await self.perform(pair,count=-2)))

    async def test_local_receipt_repairs_interrupted_expense_import(self):
        e,q=self.wake(place="便利店",auto=False)
        with patch.object(takeaway,"payment",return_value=None):
            await self.perform((e,q))
        self.assertEqual(ledger_for(self.plugin).expense_day(self.plugin.context,e,None,self.clock),[])
        del self.plugin.world_action_memory,self.plugin.world_receipts
        e,q=self.wake(place="便利店")
        self.assertTrue(action.is_local(await self.perform((e,q))))
        self.assertEqual(len(ledger_for(self.plugin).expense_day(self.plugin.context,e,None,self.clock)),1)
        self.assertEqual(len(self.native_debits),1)

    async def test_menu_confirmed_stock_and_ambiguous_bag(self):
        self.bad_bag=True
        menu="能吃的（world_do）：\n· 关东煮 eat-dish-701 —— 便利店打包的，带在身上，15 分钟\n"
        self.assertTrue(action.is_local(await self.perform(self.wake(place="便利店",extra=menu))))
        self.assertEqual((self.writes,self.reads),([],[]))
        raw=self.profile().replace("东西：无","东西：关东煮（在家里冰箱）、关东煮（便利店打包的，今天 18:04，带在身上）")
        self.assertEqual(takeaway.bag(raw,self.clock),{"关东煮":1})
        self.assertIsNone(takeaway.bag(raw.replace("冰箱","冰箱…"),self.clock))

    async def test_chat_question_does_not_authorize_extra_portions(self):
        e,q=self.wake(auto=False,human="你身上还有几份关东煮？",place="便利店")
        self.bag_count=2
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="take-oden",count=2)))
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="take-oden",order_quote="再买两份")))
        self.assertEqual(self.writes,[])

    async def test_a_second_process_cannot_spend_against_the_same_inventory_read(self):
        e,q=self.wake(place="便利店")
        orders=e.get_extra(action.KEY)["memory"].orders
        args=("take-oden","first",1,0,"key-1",self.clock,"关东煮","便利店",self.clock+10,True,"")
        row,own=orders.reserve(*args)
        self.assertTrue(own)
        other=takeaway.Orders(orders.path,orders.scope)
        new_goal=("take-oden","other",1,0,"key-2",*args[5:])
        self.assertFalse(other.reserve(*new_goal)[1])
        orders.finish(row,"关东煮","confirmed")
        self.assertFalse(other.reserve(*new_goal)[1])
        self.assertTrue(other.reserve(*new_goal[:-1],"key-1")[1])

    async def test_schema_upgrade_cannot_resend_an_originally_unkeyed_request(self):
        tool=self.tools.get_tool("world_do")
        key_schema=tool.parameters["properties"].pop("request_id")
        self.lost=True
        await self.perform(self.wake(auto=False,mid="qq-unkeyed",place="便利店"))
        tool.parameters["properties"]["request_id"]=key_schema
        r=await self.perform(self.wake(auto=False,mid="qq-unkeyed",place="便利店"))
        self.assertTrue(action.is_local(r))
        self.assertEqual((len(self.writes),len(self.native_debits)),(1,1))


if __name__=="__main__":
    main(argv=[__file__])
