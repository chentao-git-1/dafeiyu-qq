"""Replay one Beijing-time year boundary with native-shaped synthetic receipts only."""
import asyncio
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

from astrbot_plugin_fishworld import core, fishing, fishing_history, growth_actions


START = datetime(2026, 12, 31, 23, 56, 20, tzinfo=core.BEIJING).timestamp()
CAST = "好的，你在礁石上甩出了一竿（用掉一只活虾饵，还剩 1 盒），最多等 5 分钟，鱼咬钩就收竿。"
WIN = "钓鱼：你钓上来一条青鳞鱼（得到 1 条青鳞鱼）"
MISS = "钓鱼：浮漂动了，收竿时钩上空空的"
ACTIVE = "坐着钓鱼（00:01 结束）"
OTHER = "洗衣机洗衣（00:05 完成）"


def result(text, *, error=False, local=False):
    return NS(content=[NS(type="text",text=text)], isError=error, meta={"dafeiyu_local_action_notice":local})


def done(seconds, text=WIN, **extra):
    return {"kind":"done","text":text,"t":int((START+seconds)*1000),**extra}


class Ownership(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.store = core.StateStore(Path(scratch.name)/"state.json",START-2)
        self.state = self.store.data
        self.binding = dict(umo="test:FriendMessage:77",sender_id="77",session_id="77",self_id="55",
                            platform_id="test",group_id="",message_type="FriendMessage")
        self.state.update(binding=self.binding,key_hash="a"*64,cursor="initial")
        self.state["growth_actions"] = growth_actions.bound_ledger(self.state,START-1)
        self.scope = (self.binding["umo"],self.state["key_hash"])
        self.extras = {"dafeiyu_context_epoch":3}
        self.event = NS(get_extra=self.extras.get,set_extra=self.extras.__setitem__)
        self.context = NS(context=NS(event=self.event))
        self.tool = NS(name="world_do",mcp_server_name="fish-world",call=AsyncMock())
        plugin = NS(store=self.store,lock=asyncio.Lock(),watch_key_matches=lambda:True,
                    follow_scope=lambda e:self.scope,_save_async=AsyncMock())
        self.guard = fishing.Fishing(plugin)
        self.now = START
        self.enterContext(patch.object(fishing,"time",NS(time=lambda:self.now)))

    async def cast(self, receipt=None, code="cast-bait-shrimp"):
        self.tool.call.return_value = result(CAST) if receipt is None else receipt
        return await self.guard.call(self.tool,self.event,self.scope,self.binding,self.context,id=code)

    def check(self, fields, *, offset=240, error=False):
        self.now = START+offset
        header = datetime.fromtimestamp(self.now,core.BEIJING).strftime("%m-%d 周五 %H:%M")
        view = result(header+" · 晴\n你在：海边·南湾\n"+fields,error=error)
        return fishing.observe(self.state,fishing.current(self.state,self.scope,self.now),view,self.now)

    def receive(self,*items,offset=275):
        self.now = START+offset
        self.store.ingest(dict(cursor="received",items=list(items)),{"done"},self.now)

    def samples(self):
        return self.state["growth_actions"].get(fishing_history.KEY,{}).get("rows",[])

    async def test_across_year_delayed_result_and_replay_count_only_original_cast(self):
        await self.cast()
        self.assertEqual(self.check("在做："+ACTIVE+"、"+OTHER),(True,""))
        self.receive(done(259),done(259,wake=True))
        self.receive(done(259),offset=310)
        self.assertEqual(self.samples(),[[int(START*1000),done(259)["t"],"","活虾饵",True]])
        self.assertNotIn("fishing",self.state)
        self.assertIn("2026-12-31",fishing_history.reference(self.state,3,self.now,""))
        self.assertEqual(self.check("在做：空闲",offset=311),(False,""))

    async def test_second_activity_keeps_cast_for_delayed_confirmation(self):
        await self.cast()
        self.check("在做："+OTHER+"、"+ACTIVE)
        self.receive(done(259),done(259))
        self.assertEqual(self.samples(),[[int(START*1000),done(259)["t"],"","活虾饵",True]])

    async def test_parallel_activity_does_not_offer_early_recast(self):
        await self.cast()
        waiting,note = self.check("在做：空闲\n同时："+OTHER+"、正在站着钓鱼（00:01 结束）")
        self.assertEqual((waiting,note),(True,""))
        self.assertEqual(self.state["fishing"]["check"],START+300)

    async def test_retry_cannot_steal_late_miss_or_change_its_bait(self):
        await self.cast()
        self.check("同时："+OTHER+"、"+ACTIVE)
        self.now = START+244
        await self.cast(result(CAST.replace("活虾饵","鱼饵")),"cast-bait-plain")
        self.receive(done(259,MISS),done(259,MISS))
        self.assertEqual((self.tool.call.await_count,self.samples()),
                         (1,[[int(START*1000),done(259)["t"],"","活虾饵",False]]))

    async def test_failed_observation_then_unconfirmed_cast_never_proves_a_fish(self):
        await self.cast()
        self.assertEqual(self.check("在做：空闲",error=True),(True,""))
        self.receive(done(251,"钓鱼结束了"))
        self.assertEqual(self.samples(),[])
        self.assertNotIn("fishing",self.state)

    async def test_late_result_after_explicit_idle_cannot_be_assigned_to_next_cast(self):
        await self.cast()
        self.assertFalse(self.check("在做：空闲")[0])
        self.now = START+245
        await self.cast(result(CAST.replace("活虾饵","鱼饵")),"cast-bait-plain")
        self.receive(done(220),done(220),offset=251)
        self.assertEqual(self.state["growth_actions"]["days"]["2027-01-01"]["fishing"],done(220)["t"])
        self.assertEqual(self.state["fishing"]["at"],START+245)
        self.assertFalse(any(row[0]==int((START+245)*1000) for row in self.samples()))

    async def test_delayed_previous_notification_cannot_finish_a_later_cast(self):
        await self.cast()
        self.receive(done(100,MISS),offset=120)
        self.now = START+150
        await self.cast()
        self.receive(done(100,MISS,time="显示时间不同"),done(140),done(180,**{"from":"other"}))
        self.assertEqual(self.state["fishing"]["at"],START+150)
        self.receive(done(223,"钓鱼：提前收竿，没钓到鱼"))
        self.assertNotIn("fishing",self.state)
        self.assertEqual(len(self.samples()),1)
        self.assertFalse(self.samples()[0][-1])

    async def test_errors_and_local_or_quoted_messages_cannot_arm_timer(self):
        for receipt in (result(CAST,error=True),result(CAST,local=True),result("[E_RULE] 鱼饵不足"),
                        result("别人说："+CAST),result("好的，你听见朋友说“我刚甩出了一竿，水面很静。”")):
            await self.cast(receipt)
            self.assertNotIn("fishing",self.state)

    async def test_observation_after_lost_ack_stays_unattributed(self):
        note = result("现状显示正在钓鱼，这次没重抛。",local=True)
        self.extras["dafeiyu_observed_cast"] = (note,self.scope)
        await self.cast(note)
        self.assertNotIn("conditions",self.state["fishing"])
        self.receive(done(180))
        self.assertNotIn("fishing",self.state)
        self.assertEqual(self.samples(),[])

    def test_only_own_live_activity_not_titles_quotes_menu_or_finished_labels(self):
        for tail in ("在做：读《潮、钓鱼、海边》","同时：读书（主题：潮汐、钓鱼、收获）",
                     "在做：读《潮、钓鱼》","在做：空闲\n上次看过之后：\n23:59 钓鱼结束了",
                     "在做：空闲\n> 同时：钓鱼","在做：空闲\n· 鱼友\n同时：坐着钓鱼",
                     "在做：空闲\n\n同时：钓鱼","在做：钓鱼结束了"):
            self.assertFalse(fishing.still_fishing("标题\n你在：海边·南湾\n"+tail),tail)

    def test_commas_inside_fishing_details_are_not_task_boundaries(self):
        self.assertTrue(fishing.still_fishing("标题\n你在：南湾\n在做：坐着钓鱼（活虾饵、竹竿）"))


if __name__=="__main__":
    unittest.main(argv=[__file__])
