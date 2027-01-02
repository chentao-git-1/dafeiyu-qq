"""Synthetic kitchen reads, single-dispatch receipts and restart guards."""
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import Mock

import test_home_storage as fixtures
from test_stale_food import snapshot
from data.plugins.dafeiyu_dialogue import action_continuity as action, home_tidy, world_attempts
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for


MIXED="豆腐 tofu 2 块（其中 1 块不新鲜了）"
TOFU="好的，你把 1 块豆腐（不新鲜了）扔掉了。"
FIRST="· 白菜饺子 eat-dish-51 —— 自己做的，不新鲜了"
SECOND="· 白菜饺子 eat-dish-52 —— 自己做的，15 分钟"
PLATE="好的，你把「白菜饺子」扔掉了。"


def kitchen(food="",plates="",running=""):
    # Keep the fridge full so this replay exercises only the disposal stage.
    stored="牛奶 milk 25 盒"
    return snapshot("、".join(filter(None,(stored,food))),cold=stored+"（25 格）",
                    held={},slots=25,plates=plates,running=running)


class ThrowReceipts(IsolatedAsyncioTestCase):
    home_turn=fixtures.Trip.home_turn
    no_replay=fixtures.Trip.no_replay

    def setUp(self):
        fixtures.Trip.setUp(self)
        self.before=kitchen(MIXED)
        self.after=kitchen("豆腐 tofu 1 块")
        self.receipt=TOFU
        self.interrupt=False
        self.notified=Mock()
        fish=self.plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
        fish.follow_scope=lambda event:(event.unified_msg_origin,self.state["key_hash"])
        fish.kitchen_receipt=lambda event,tool,args,body:self.notified(args) if tool=="world_do" else None

    def snapshot(self):
        if self.room=="客厅":return fixtures.overview("客厅",held={},plates="")
        return self.before

    async def send(self,tool_name,arguments,read_timeout_seconds):
        if tool_name!="world_do":
            return await fixtures.Trip.send(self,tool_name,arguments,read_timeout_seconds)
        self.mutations.append(dict(arguments))
        if self.interrupt:self.plugin.owner_action_control.stopped["travel"]=self.plugin.owner_action_control.sequence+1
        if self.receipt is None:raise TimeoutError()
        self.before=self.after
        return fixtures.base.native.result(self.receipt+self.world.footer())

    async def sweep(self):
        event,_=self.home_turn()
        turn=event.get_extra(action.KEY)
        context=fixtures.base.ContextWrapper(context=SimpleNamespace(event=event),tool_call_timeout=12)
        with self.assertLogs(home_tidy.LOG,level="INFO") as logs:
            await home_tidy.prepare(self.plugin,event,turn,context,{},food_only=True)
        return logs.output[-1]

    def pending(self,code="throw-tofu"):
        return world_attempts.storage_pending(self.plugin.world_action_memory,code)

    def confirmed(self):
        return [r.command for r in ledger_for(self.plugin).completed if r.action=="discard"]

    def assert_held(self,code="throw-tofu"):
        self.assertTrue(self.pending(code))
        self.assertEqual(self.plugin.review_stats["storage_throw"],0)
        self.assertEqual(self.confirmed(),[])
        self.notified.assert_not_called()

    async def test_pending_after_room_change_can_log_three_calls_without_another_throw(self):
        self.receipt="好的，你把 2 块豆腐扔掉了。"
        self.after=self.before
        await self.sweep()
        self.assert_held()
        del self.plugin.world_action_memory
        self.room="客厅"
        self.world.place="家 · 客厅"
        log=await self.sweep()
        self.assertIn("result=unconfirmed",log)
        self.assertIn("discarded=0 stock=0 stage=throw calls=3",log)
        self.assertEqual(self.visits,["厨房"])
        self.assertEqual(self.reads,3)  # One before the first write, two on the next sweep.
        self.assertEqual(len(self.mutations),1)
        self.assert_held()

    async def test_inventory_occupied_is_deferred_without_a_mutation(self):
        old=self.snapshot
        self.snapshot=lambda:old() if not self.reads else kitchen(MIXED,running="做饭（09:15 结束）")
        log=await self.sweep()
        self.assertIn("stage=inventory calls=1 reason=occupied",log)
        self.assertTrue(self.plugin.world_action_memory.recheck_food)
        self.assertEqual(self.mutations,[])

    async def test_exact_partial_remainder_and_one_receipt(self):
        log=await self.sweep()
        self.assertIn("discarded=1",log)
        self.assertEqual([(a["id"],a["count"]) for a in self.mutations],[("throw-tofu",1)])
        self.assertFalse(self.pending())
        self.assertEqual(self.confirmed(),["throw-tofu"])
        self.notified.assert_called_once()

    async def test_partial_without_exact_decrement_is_not_confirmation(self):
        self.after=kitchen("豆腐 tofu 2 块")
        await self.sweep()
        self.assert_held()
        del self.plugin.world_action_memory
        self.before=kitchen(MIXED)
        await self.sweep()
        self.assertEqual(len(self.mutations),1)

    async def test_disappearing_whole_batch_is_not_one_unit(self):
        self.after=kitchen()
        await self.sweep()
        self.assert_held()

    async def test_full_discard_needs_a_complete_ingredient_reread(self):
        self.before=kitchen("豆腐 tofu 1 块（不新鲜了）")
        self.after=kitchen("详见下一页")
        await self.sweep()
        self.assert_held()

    async def test_unmarked_reread_cannot_unlock_a_lost_ack_for_the_same_batch(self):
        self.receipt=None
        await self.sweep()
        self.before=kitchen("豆腐 tofu 2 块")
        await self.sweep()
        self.before=kitchen(MIXED)
        await self.sweep()
        self.assertEqual(len(self.mutations),1)
        self.assert_held()

    async def test_explicit_fresh_stock_can_retire_a_hold_without_claiming_a_throw(self):
        self.receipt=None
        await self.sweep()
        self.assert_held()
        self.before=kitchen("豆腐 tofu 2 块（新鲜）")
        await self.sweep()
        self.assertFalse(self.pending())
        self.assertEqual(self.confirmed(),[])
        self.assertEqual(len(self.mutations),1)

    async def test_missing_plate_page_does_not_prove_disposal(self):
        self.before=kitchen(plates=FIRST)
        self.after=kitchen(plates="· 其他 3 盘详见下一页")
        self.receipt=PLATE
        await self.sweep()
        self.assert_held("throw-dish-51")

    async def test_partial_stock_of_a_different_code_is_not_the_remainder(self):
        self.before=kitchen(MIXED+"、豆腐 tofu-b 1 块")
        self.after=kitchen("豆腐 tofu-b 1 块")
        await self.sweep()
        self.assert_held()

    async def test_replayed_receipt_with_unchanged_stock_stops_before_sibling(self):
        self.before=kitchen(plates=FIRST+"\n"+SECOND.replace("15 分钟","不新鲜了"))
        self.after=self.before
        self.receipt=PLATE
        await self.sweep()
        self.assertEqual([a["id"] for a in self.mutations],["throw-dish-51"])
        self.assert_held("throw-dish-51")

    async def test_matching_first_line_is_not_published_when_reread_is_busy(self):
        self.after=kitchen("豆腐 tofu 1 块",running="做饭（09:15 结束）")
        log=await self.sweep()
        self.assertIn("reason=occupied",log)
        self.assert_held()

    async def test_same_named_plate_must_remove_the_selected_id(self):
        self.before=kitchen(plates=FIRST+"\n"+SECOND)
        self.after=kitchen(plates=FIRST)
        self.receipt=PLATE
        await self.sweep()
        self.assertEqual([a["id"] for a in self.mutations],["throw-dish-51"])
        self.assert_held("throw-dish-51")

    async def test_disappearing_stale_label_does_not_prove_a_plate_was_removed(self):
        self.before=kitchen(plates=FIRST+"\n"+SECOND)
        self.after=kitchen(plates=FIRST.replace("不新鲜了","15 分钟")+"\n"+SECOND)
        self.receipt=PLATE
        await self.sweep()
        self.assert_held("throw-dish-51")

    async def test_only_the_fresh_sibling_remains(self):
        self.before=kitchen(plates=FIRST+"\n"+SECOND)
        self.after=kitchen(plates=SECOND)
        self.receipt=PLATE
        await self.sweep()
        self.assertEqual(self.confirmed(),["throw-dish-51"])
        self.assertFalse(self.pending("throw-dish-51"))
        self.assertNotIn("count",self.mutations[0])

    async def test_one_pending_plate_does_not_authorize_or_block_its_sibling(self):
        self.before=kitchen(plates=FIRST+"\n"+SECOND)
        self.receipt=None
        await self.sweep()
        self.assert_held("throw-dish-51")
        del self.plugin.world_action_memory
        self.before=kitchen(plates=FIRST+"\n"+SECOND.replace("15 分钟","已过期"))
        self.after=kitchen(plates=FIRST)
        self.receipt=PLATE
        await self.sweep()
        self.assertEqual([a["id"] for a in self.mutations],["throw-dish-51","throw-dish-52"])
        self.assertEqual(self.confirmed(),["throw-dish-52"])
        self.assertTrue(self.pending("throw-dish-51"))
        self.assertFalse(self.pending("throw-dish-52"))

    async def test_two_missing_plates_cannot_confirm_one_selected_portion(self):
        self.before=kitchen(plates=FIRST+"\n"+SECOND)
        self.after=kitchen()
        self.receipt=PLATE
        await self.sweep()
        self.assert_held("throw-dish-51")

    async def test_inventory_alone_cannot_upgrade_a_wrong_receipt(self):
        self.receipt="好的，你把 2 块豆腐扔掉了。"
        await self.sweep()
        self.assert_held()
        self.assertEqual(self.reads,1)

    async def test_lost_reply_holds_across_restart(self):
        self.receipt=None
        await self.sweep()
        self.assert_held()
        del self.plugin.world_action_memory
        await self.sweep()
        self.assertEqual(len(self.mutations),1)

    async def test_owner_interrupt_after_dispatch_does_not_replay_on_restart(self):
        self.interrupt=True
        self.after=self.before
        await self.sweep()
        del self.plugin.world_action_memory
        del self.plugin.owner_action_control
        self.interrupt=False
        await self.sweep()
        self.assertEqual(len(self.mutations),1)
        self.assert_held()

    async def test_explicit_refusal_never_falls_back_to_an_unbounded_write(self):
        self.receipt="[E_RULE] 数量不够"
        self.after=self.before
        await self.sweep()
        self.assertEqual([(a["id"],a.get("count")) for a in self.mutations],[("throw-tofu",1)])
        self.assertEqual(self.confirmed(),[])
        self.notified.assert_not_called()


if __name__=="__main__":main(argv=[__file__])
