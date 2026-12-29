"""Exercise the native MCP path with a changing, entirely offline home and activity clock."""
import asyncio
from datetime import datetime
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch

import test_home_deferred as previous
import test_home_storage as home
from data.plugins.dafeiyu_dialogue import action_continuity as action, turn_progress
from data.plugins.astrbot_plugin_fishworld import heartbeat_travel as travel
from dafeiyu.world.observation import SHANGHAI


class HomeGap(previous.DeferredFood):
    # Use the same harness and replay its original deferred checks with a
    # newly available activity in the next room.
    def setUp(self):
        super().setUp()
        self.decisions=[]
        self.trace=[]
        self.on_read=None

    def snapshot(self):
        return super().snapshot()+"\n客厅（world_do）：\n· 听广播 radio\n· 看窗外 window\n"

    def natural(self,kind="done",text="泡脚结束了。",**extra):
        event,req=self.home_turn()
        event.set_extra("fishworld_completion_signals",[dict(kind=kind,text=text,t=int(self.clock*1000))])
        for k,v in extra.items():event.set_extra(k,v)
        return event,req

    async def send(self,tool_name,arguments,read_timeout_seconds):
        code=arguments.get("id","")
        self.trace.append(code or tool_name)
        if tool_name=="world_do" and code in {"yoga","foot-soak","radio","dishes","window","rest"}:
            self.decisions.append(dict(arguments))
            label={"yoga":"做瑜伽","foot-soak":"泡脚","radio":"听广播","dishes":"洗碗","rest":"休息","window":"看窗外"}[code]
            self.activities=label if code in ("radio","window") else label+"（09:31 结束）"
            self.world.running=self.activities
            self.world.place="家"
            return home.base.native.result("好的，你开始"+label+"。"+self.world.footer())
        if tool_name=="world_now" and self.on_read:self.on_read()
        return await super().send(tool_name,arguments,read_timeout_seconds)

    async def test_after_soak_before_yoga_not_after_yoga(self):
        mem=await self.occupied()
        self.advance()
        e,q=self.natural()
        self.assertIn("食品待核对",q.system_prompt)
        r=await asyncio.wait_for(self.call(e,q,"world_do",id="yoga"),2)
        self.assertFalse(action.is_local(r))
        self.assertEqual(self.ids(),["fridge-dish-52","fridge-tofu","fridge-potato","fridge-rice"])
        self.assertEqual(self.trace[-1],"yoga")
        self.assertFalse(mem.pending_food_event)
        self.assertEqual(self.plugin.review_stats["storage_before_activity"],1)
        self.assertEqual(self.plugin.review_stats["storage_resumed"],1)
        e.set_extra("dafeiyu_generation_valid",True)
        await self.review(e)
        self.assertEqual(self.trace.count("world_now"),6)
        self.assertEqual(self.decisions,[{"id":"yoga"}])
        self.assertFalse(self.trips or e.sent)

    async def test_first_arrival_and_fresh_cooking_can_be_checked_in_tool_phase(self):
        for signal in [("arrive","到达：家。"),("done","做好了：白菜饺子。")]:
            self.advance(60)
            self.cold.clear()
            self.room="厨房"
            self.trace.clear()
            e,q=self.natural(*signal)
            self.assertFalse(e.get_extra("dafeiyu_generation_valid"))
            await self.call(e,q,"world_do",id="foot-soak")
            self.assertLess(self.trace.index("fridge-dish-52"),self.trace.index("foot-soak"))
            self.assertFalse(e.sent)

    async def test_explicit_skip_is_local_and_retires_pending(self):
        mem=await self.occupied()
        self.advance()
        e,q=self.natural()
        self.assertIn("skip_tidy",q.func_tool.get_tool("world_do").parameters["properties"])
        self.assertNotIn("skip_tidy",self.tools.get_tool("world_do").parameters["properties"])
        r=await self.call(e,q,"world_do",id="yoga",skip_tidy=True)
        self.assertFalse(action.is_local(r))
        self.assertEqual(self.decisions,[{"id":"yoga"}])
        self.assertFalse(self.reads or self.visits or mem.pending_food_event)
        self.assertNotIn("skip_tidy",action.effective_arguments(e,q.func_tool.get_tool("world_do"),
                                                               {"id":"yoga","skip_tidy":True},r))

    async def test_manual_work_message_and_due_plans_are_not_delayed(self):
        mem=await self.occupied()
        for k,value in [("fishworld_manual_wake",True),("fishworld_due_p0",True),
                         ("fishworld_peer_notifications",[{"id":"mail"}]),
                         ("fishworld_plan_reminders",([{"id":"go"}],[])),("fishworld_board_offered",True)]:
            self.advance(60)
            e,q=self.natural(**{k:value})
            await self.call(e,q,"world_do",id="yoga")
            self.assertTrue(mem.pending_food_event,k)
            self.assertFalse(self.reads or self.visits,k)
        self.assertEqual(len(self.decisions),5)

    async def test_private_chat_and_world_speech_do_not_spend_storage_calls(self):
        mem=await self.occupied()
        self.advance()
        e,q=self.home_turn(auto=False,human="看看窗外吧")
        await self.call(e,q,"world_do",id="window")
        self.activities=""
        for _ in range(2):
            e,q=self.natural()
            r=await self.call(e,q,"world_say",fish="#9103",text="傍晚好呀")
            self.assertFalse(action.is_local(r))
        self.assertEqual(self.trace,["window","world_say","world_say"])
        self.assertTrue(mem.pending_food_event)

    async def test_live_discard_count_does_not_come_from_old_snapshot(self):
        self.food="土豆 potato 2 个（其中 1 个不新鲜了）"
        self.plates=""
        await self.occupied()
        self.advance()
        e,q=self.natural()
        self.food="土豆 potato 1 个"
        await self.call(e,q,"world_do",id="yoga")
        self.assertEqual(self.ids(),["fridge-potato"])
        self.assertEqual(self.mutations[0]["count"],1)
        self.assertEqual(self.trace[-1],"yoga")

    async def test_confirmed_stale_unit_is_only_discard_then_fresh_remainder_chilled(self):
        self.food="土豆 potato 2 个（其中 1 个不新鲜了）"
        self.plates=""
        await self.occupied()
        self.advance()
        e,q=self.natural()
        await self.call(e,q,"world_do",id="yoga")
        self.assertEqual(self.ids(),["throw-potato","fridge-potato"])
        self.assertEqual([a["count"] for a in self.mutations],[1,1])
        self.assertEqual(self.trace[-1],"yoga")

    async def test_unavailable_preserves_goal_not_a_list_of_commands(self):
        mem=await self.occupied()
        self.advance()
        self.effect="bad_read"
        e,q=self.natural()
        await self.call(e,q,"world_do",id="yoga")
        self.assertEqual(self.trace,["world_now","yoga"])
        self.assertTrue(mem.pending_food_event)
        self.effect=""
        self.food="土豆 potato 1 个"
        self.plates=""
        self.advance(1200)
        e,q=self.natural()
        await self.call(e,q,"world_do",id="foot-soak")
        self.assertEqual(self.ids(),["fridge-potato"])
        self.assertFalse(mem.pending_food_event)

    async def test_mid_batch_budget_rechecks_only_remaining_stock_on_next_gap(self):
        mem=await self.occupied()
        self.advance()
        e,q=self.natural()
        with patch.object(action.home_tidy,"PACKING_CALLS",5):
            await self.call(e,q,"world_do",id="yoga")
        self.assertEqual(self.ids(),["fridge-dish-52"])
        self.assertTrue(mem.pending_food_event)
        self.advance(1201)
        e,q=self.natural()
        await self.call(e,q,"world_do",id="foot-soak")
        self.assertFalse(mem.pending_food_event)
        self.assertEqual(self.ids(),["fridge-dish-52","fridge-tofu","fridge-potato","fridge-rice"])
        self.assertEqual([d["id"] for d in self.decisions],["yoga","foot-soak"])

    async def test_rebind_mid_read_stops_both_checks_and_old_choice(self):
        await self.occupied()
        self.advance()
        self.on_read=lambda:self.state.update(key_hash="another")
        r=await self.call(*self.natural(),"world_do",id="yoga")
        self.assertTrue(action.is_local(r))
        self.assertFalse(self.mutations or self.decisions or self.visits)

    async def test_new_session_needs_a_real_kitchen_inventory_to_recover(self):
        self.room="厨房"
        self.world.place="家 · 厨房"
        e,q=self.home_turn()
        await self.call(e,q,"world_do",id="yoga")
        self.assertEqual(self.trace[-1],"yoga")
        self.assertIn("fridge-rice",self.ids())
        self.assertFalse(self.visits)
        self.advance(2300)
        self.cold.clear()
        await self.call(*self.home_turn(),"world_do",id="foot-soak")
        self.assertEqual(self.ids().count("fridge-rice"),1)

    async def test_new_session_does_not_guess_after_skip_or_read_other_rooms(self):
        await self.call(*self.home_turn(),"world_do",id="rest")
        self.assertFalse(self.visits or self.reads)
        self.room="厨房"
        self.activities=""
        await self.call(*self.home_turn(),"world_do",id="dishes",skip_tidy=True)
        self.assertFalse(self.visits or self.reads or self.mutations)

    async def test_full_cold_stock_resolves_duplicate_but_not_a_new_batch(self):
        self.room="厨房"
        self.cold["potato"]="土豆 potato 2 个（1 格）"
        e,q=self.home_turn()
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="fridge-potato",count=2)))
        self.assertFalse(self.mutations)
        self.cold["potato"]="土豆 potato 1 个（1 格）"
        self.assertFalse(action.is_local(await self.call(*self.home_turn(),"world_do",id="fridge-potato",count=1)))
        self.assertEqual(self.ids(),["fridge-potato"])

    async def test_arrival_cancelled_while_model_thinks_cannot_restore_reminder(self):
        e,q=self.natural("arrive","到达：家。")
        self.home_turn(auto=False,human="先别整理冰箱，不要丢东西")
        await self.call(e,q,"world_do",id="yoga")
        e.set_extra("dafeiyu_generation_valid",True)
        await self.review(e)
        self.assertEqual(self.trace,["yoga"])
        self.assertFalse(e.get_extra(action.KEY)["memory"].pending_food_event)

    async def test_radio_can_play_while_food_goes_into_fridge(self):
        self.activities="听广播"
        e,q=self.natural("arrive","到达：家。")
        await self.call(e,q,"world_do",id="yoga")
        self.assertTrue(self.mutations)
        self.assertEqual(self.trace[-1],"yoga")
        self.assertNotIn("radio",self.trace)

    async def test_busy_foreground_still_has_priority_over_background_radio(self):
        mem=await self.occupied()
        self.advance()
        self.activities="吃饭（09:20 结束）\n同时：听广播"
        e,q=self.natural()
        await self.call(e,q,"world_do",id="window")
        self.assertTrue(mem.pending_food_event)
        self.assertEqual(self.trace,["window"])

    async def test_room_heading_footer_and_parallel_radio_share_one_live_identity(self):
        self.activities="听广播"
        e,q=self.natural()
        self.assertIn("正在执行的动作",q.system_prompt)
        for value in ("听广播","radio"):
            self.assertTrue(action.is_local(await self.call(e,q,"world_do",id=value)))
        mem=e.get_extra(action.KEY)["memory"]
        mem.view.footer("好的，你把东西放进了储物柜。\n—— 现在 08:55 · 在家 · 在做：听广播",self.clock)
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="radio")))
        self.activities="在笔记本上写几行（09:10 结束）\n同时：听广播"
        e,q=self.natural()
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="radio",count=1)))
        self.assertFalse(self.trace)
        self.activities=""
        self.assertFalse(action.is_local(await self.call(*self.natural(),"world_do",id="radio")))
        self.assertEqual(self.trace,["radio"])

    async def test_newly_started_radio_without_its_room_menu_is_recognized(self):
        raw=self.snapshot().replace("· 听广播 radio","")
        e,q=self.home_turn(raw=raw)
        results=await asyncio.gather(*(self.call(e,q,"world_do",id="radio") for _ in range(4)))
        self.assertEqual(sum(action.is_local(r) for r in results),3)
        self.assertEqual(self.trace,["radio"])

    async def test_quoted_or_expired_activity_does_not_prevent_a_real_start(self):
        raw=self.snapshot().replace("身体：不饿","身体：不饿\n\n留言：\n在做：听广播")
        e,q=self.home_turn(raw=raw)
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="radio")))
        self.activities="泡脚（08:55 结束）"
        self.assertFalse(action.is_local(await self.call(*self.natural(),"world_do",id="foot-soak")))

    def protected_turn(self):
        e,q=self.natural()
        mem=e.get_extra(action.KEY)["memory"]
        snap=dict(result=home.base.native.result(self.snapshot()),scope=mem.identity[0],at=self.clock,wake_id="wake")
        e.set_extra("fishworld_heartbeat_snapshot",snap)
        actor=NS(_heartbeat_current=lambda *args:True)
        travel.attach_travel_guard(actor,e,q)
        return e,q

    async def test_dishes_then_soak_live_model_hint_until_end_never_changes_receipt(self):
        e,q=self.protected_turn()
        r=await self.call(e,q,"world_do",id="dishes")
        raw=r.content[0].text
        rows=[{"role":"assistant","content":""},{"role":"tool","tool_call_id":"r1","content":raw}]
        v=turn_progress.project(rows,q)
        self.assertIn("interrupt_activity=洗碗",v[-1]["content"])
        self.assertEqual(v[-1]["tool_call_id"],"r1")
        self.assertEqual(rows[-1]["content"],raw)
        self.assertEqual(r.content[0].text,raw)
        for _ in range(2):
            self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="foot-soak")))
        self.assertIn("冲突",turn_progress.project(rows,q)[-1]["content"])
        self.assertEqual(self.trace,["dishes"])
        self.advance(2160)
        self.assertIs(turn_progress.project(rows,q),rows)
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="foot-soak")))
        self.assertEqual(self.trace,["dishes","foot-soak"])

    async def test_explicit_change_of_plan_is_not_blocked_or_sent_as_native_argument(self):
        e,q=self.protected_turn()
        await self.call(e,q,"world_do",id="dishes")
        await self.call(e,q,"world_do",id="foot-soak")
        r=await self.call(e,q,"world_do",id="foot-soak",interrupt_activity="洗碗")
        self.assertFalse(action.is_local(r))
        self.assertEqual(self.decisions,[{"id":"dishes"},{"id":"foot-soak"}])

    async def test_no_hint_leak_to_later_turn_quoted_history_or_changed_scope(self):
        e,q=self.protected_turn()
        await self.call(e,q,"world_do",id="dishes")
        before=[{"role":"tool","content":"old"},{"role":"user","content":"hello"}]
        self.assertIs(turn_progress.project(before,q),before)
        rows=[{"role":"tool","content":[{"type":"text","text":"original"}]}]
        self.assertEqual(len(turn_progress.project(rows,q)[0]["content"]),2)
        self.assertEqual(len(rows[0]["content"]),1)
        self.state["key_hash"]="rebound"
        self.assertIs(turn_progress.project(rows,q),rows)


if __name__=="__main__":
    main(argv=[__file__])
