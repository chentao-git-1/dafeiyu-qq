"""Replay a sale, two purchases and a spoken after-lunch promise through native hooks."""
from types import MethodType
from unittest import IsolatedAsyncioTestCase, main

from test_intention_progress import IntentRig, native, action, FishWorldPlugin, Dialogue
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for
from data.plugins.astrbot_plugin_fishworld.heartbeat_tasks import HeartbeatTasks


PLACE = "老街面馆"
OFFERS = "打零工（world_do 填 work 上一班）：面馆帮工。同一时间招 8 个，现在 7 个在上班。今天还能上 3 班"
SALE = "好的，周师傅把你的自行车收了，给了你 100 贝。现在有 970 贝。"
EBIKE = "你买了 1 辆电动车，花了 800 贝，还剩 170 贝。"
LOCK = "你买了 1 把电瓶锁，花了 35 贝，还剩 135 贝。"


class Followthrough(IntentRig, IsolatedAsyncioTestCase):
    async def one_call(self, name, arguments, read_timeout_seconds):
        code = arguments["id"]
        self.writes.append(code)
        if self.lost:
            self.lost = False
            raise TimeoutError("fixture lost receipt")
        return native.result({"trade-bike":SALE, "ebike":EBIKE, "battery-lock":LOCK,
                              "noodles":"好的，你开始吃一碗面，11:31 结束，花了 15 贝，还剩 120 贝。\n"
                                        "—— 现在 11:16 · 在老街面馆 · 在做：吃一碗面（11:31 结束）",
                              "work":"好的，你在老街面馆上了一班（11:31–12:31），端面、收碗、洗碗。"}[code])

    async def test_trades_survive_restart_and_only_settle_the_right_task(self):
        self.fish._heartbeat_notes = MethodType(HeartbeatTasks._heartbeat_notes, self.fish)
        notes = self.fish._heartbeat_notes(self.fish.store.data["binding"])
        todo = notes.add("P1","攒够钱再去看那辆电动车")
        other = notes.add("P1","给朋友买一辆电动车")
        wake = await self.turn_event()
        e,q = wake
        for code in ("trade-bike","ebike","battery-lock"):
            args = {"id":code}
            t = q.func_tool.get_tool("world_do")
            HeartbeatTasks.capture_trade_tasks(self.fish,e,t,args)
            result = await self.perform(wake,code)
            await Dialogue.collect_tool_evidence(self.plugin,e,t,args,result)
            HeartbeatTasks.settle_trade_tasks(self.fish,e,t,args,result)
        self.assertEqual([r["id"] for r in notes.pending()],[other])
        self.assertNotEqual(other,todo)
        del self.plugin.world_receipts, self.plugin.world_action_memory
        human = await self.turn_event(auto=False,human="旧车呢")
        ledger = ledger_for(self.plugin)
        facts = [f for f in ledger.facts(self.plugin.context,human[0],self.clock) if f["action"]=="车辆交易"]
        self.assertEqual([f["item"] for f in facts],["自行车","电动车","电瓶锁"])
        self.assertIn("当时有135贝",facts[-1]["receipt"])
        for draft in ("你看，车和电瓶锁都到手了。 就是旧的自行车还没卖，我这就问老板收不收。",
                      "还没卖成，旧车应该还停在车行里。 我这就推去问老板，看能给多少贝。"):
            fixed = ledger.wording(self.plugin.context,human[0],draft,"旧车呢",self.clock)
            self.assertRegex(fixed,"自行车.*已卖出.*收入 100 贝")
            self.assertNotIn("问老板",fixed)
            self.assertNotIn("还没卖",fixed)
        other_fish = "她的旧车还没卖。"
        self.assertEqual(ledger.wording(self.plugin.context,human[0],other_fish,"旧车呢",self.clock),other_fish)
        for code in ("trade-bike","ebike","battery-lock"):
            self.assertTrue(action.is_local(await self.perform(await self.turn_event(),code)))
        self.assertEqual(len(self.writes),3)
        human[0].set_extra("dafeiyu_context_epoch",1)
        self.assertFalse([r for r in ledger.facts(self.plugin.context,human[0],self.clock) if r["action"]=="车辆交易"])

    async def test_lost_sale_response_and_unrelated_receipts(self):
        wake = await self.turn_event()
        self.lost = True
        try:
            await self.perform(wake,"trade-bike")
        except TimeoutError:
            pass
        del self.plugin.world_receipts, self.plugin.world_action_memory
        self.assertTrue(action.is_local(await self.perform(await self.turn_event(),"trade-bike")))
        self.assertEqual(self.writes,["trade-bike"])
        e,q = await self.turn_event()
        for args,result in (({"id":"ebike"},native.result(SALE)), ({"id":"trade-bike"},native.result(SALE,err=True)),
                            ({"id":"trade-bike"},action.local_note(SALE))):
            await Dialogue.collect_tool_evidence(self.plugin,e,q.func_tool.get_tool("world_do"),args,result)
        self.assertFalse([r for r in ledger_for(self.plugin).facts(self.plugin.context,e,self.clock) if r["action"]=="车辆交易"])

    async def test_explicit_new_sale_needs_observed_ownership_after_lost_response(self):
        self.moment("11:09")
        self.lost = True
        # A transport reconnect would replay the write. Protected calls use the native session once.
        from unittest.mock import AsyncMock
        self.world.call_tool_with_reconnect = AsyncMock(side_effect=AssertionError("unexpected retry transport"))
        await self.perform(await self.turn_event(),"trade-bike")
        self.moment("11:12")
        owner = self.wake(auto=False,human="再卖自行车")
        self.assertTrue(action.is_local(await self.perform(owner,"trade-bike")))
        body = self.snapshot(place="车行").replace("你在：车行","你在：车行\n自行车：停在车行")
        action.observe(self.plugin,owner[0],self.tools.get_tool("world_now"),native.result(body))
        self.assertFalse(action.is_local(await self.perform(owner,"trade-bike")))
        self.assertEqual(self.writes,["trade-bike","trade-bike"])
        self.world.call_tool_with_reconnect.assert_not_awaited()

    async def promise(self, *, deliver=True):
        self.moment("11:16")
        await self.perform(await self.turn_event(), "noodles")
        self.moment("11:17")
        # Use the native meal venue during the private turn.
        e,q = self.wake(auto=False,place=PLACE,human="吃完了去打打零工吧",task="吃一碗面（11:31 结束）")
        await FishWorldPlugin.offer_plans(self.fish,e,q)
        words = "这碗面还剩一半，11:31 吃完。吃完就在面馆上一班，反正人已经在这儿了。"
        await self.answer(e,words)
        self.assertIsNone(self.fish.current_intention(e))
        if deliver:
            await self.deliver(e,words)
            self.assertEqual(self.fish.current_intention(e)["target"]["id"],"work")
        return e

    async def slot(self, *, finished=True, offers=OFFERS):
        self.moment("11:31")
        signal = dict(self.done("11:31"),text="吃一碗面：面吃完了，桌上溅了几点汤")
        e,q = self.wake(place=PLACE,extra=offers,signals=[signal] if finished else [],mid="fishworld_fixture")
        snap = {"scope":self.fish.follow_scope(e),"wake_id":e.get_extra("fishworld_wake_id"),
                "result":native.result(self.snapshot(place=PLACE,extra=offers))}
        self.fish.store.data["busy"] = {"id":snap["wake_id"],"started":self.clock}
        self.fish._heartbeat_running = MethodType(FishWorldPlugin._heartbeat_running,self.fish)
        self.plugin.collect_tool_evidence = MethodType(Dialogue.collect_tool_evidence,self.plugin)
        e.set_extra("fishworld_heartbeat_snapshot",snap)
        e.set_extra("fishworld_heartbeat_admitted",True)
        await action.resume_shift(self.plugin,e,q)
        return e,q

    async def test_delivered_promise_resumes_after_real_completion_once(self):
        self.fish.config["plan_wakes"] = False  # The default five-minute heartbeat suffices.
        await self.promise()
        del self.plugin.world_action_memory
        await self.slot(finished=False)
        await self.slot(offers=OFFERS.replace("还能上 3","还能上 0"))
        self.assertEqual(self.writes,["noodles"])
        e,_ = await self.slot()
        self.assertEqual(self.writes,["noodles","work"])
        self.assertIsNone(self.fish.current_intention(e))
        await self.slot()
        self.assertEqual(self.writes.count("work"),1)

    async def test_unconfirmed_shift_is_not_started_again_after_restart(self):
        await self.promise()
        self.lost = True
        e,_ = await self.slot()
        self.assertTrue(self.fish.current_intention(e)["attempted"])
        from data.plugins.astrbot_plugin_fishworld.core import StateStore
        self.fish.store = StateStore(self.fish.path,self.clock)
        del self.plugin.world_action_memory
        await self.slot()
        self.assertEqual(self.writes.count("work"),1)

    def test_confirmed_owner_delivery_is_attributed_once_without_text(self):
        from unittest.mock import patch
        from data.plugins.dafeiyu_runtime import delivery
        from dafeiyu.memory.state import OWNER
        from dafeiyu.runtime.outbound import BOT, PREFIX
        event = native.Event("hello")
        event.unified_msg_origin = PREFIX+OWNER
        event.message_obj.raw_message = {"post_type":"message","user_id":OWNER,"self_id":BOT}
        with patch.object(delivery.logger,"info") as logged:
            delivery.append_receipt(event,"private contents",kind="notice")
            logged.assert_not_called()
            delivery.append_receipt(event,"private contents")
            delivery.append_receipt(event,"second bubble")
            logged.assert_called_once()
            self.assertEqual(logged.call_args.args[1],"owner_reply")
            self.assertNotIn("private contents",str(logged.call_args))
        event.set_extra("fishworld_wake_id","verified")
        event.message_obj.message_id = "fishworld_verified"
        event.set_extra("fishworld_confirmed_progress",True)
        self.assertEqual(delivery.owner_delivery_source(event),"world_progress")
        event.set_extra("cron_job",True)
        self.assertIsNone(delivery.owner_delivery_source(event))

    async def test_cancellation_wins_over_late_qq_confirmation(self):
        early = await self.promise(deliver=False)
        self.moment("11:18")
        e,q = self.wake(auto=False,place=PLACE,human="不用上班了",task="吃一碗面（11:31 结束）")
        await FishWorldPlugin.offer_plans(self.fish,e,q)
        await self.deliver(early,"吃完就在面馆上一班。")
        self.assertIsNone(self.fish.current_intention(e))
        await self.slot()
        self.assertEqual(self.writes,["noodles"])

    async def test_cancelled_promise_does_not_start_a_shift(self):
        await self.promise()
        e,q = self.wake(auto=False,place=PLACE,human="今天别去上班了")
        await FishWorldPlugin.offer_plans(self.fish,e,q)
        self.assertIsNone(self.fish.current_intention(e))
        await self.slot()
        self.assertEqual(self.writes,["noodles"])


if __name__=="__main__":
    main(argv=[__file__])
