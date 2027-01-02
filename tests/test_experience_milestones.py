"""Synthetic owner memory and native receipts. No network, model, scheduler or real history."""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_semantic_dialogue as f
from data.plugins.astrbot_plugin_fishworld import growth_actions
from data.plugins.dafeiyu_dialogue import action_continuity, lived_experience, owner_context
from data.plugins.dafeiyu_dialogue.growth_lifecycle import GrowthLifecycle
from dafeiyu.dialogue import growth_archive, memory_weave
from dafeiyu.dialogue.context_builder import BuiltContext
from dafeiyu.dialogue.learning import LearningStore
from dafeiyu.dialogue.prompt_cache import project_turn_data
from dafeiyu.memory.exchanges import ExchangeStore
from dafeiyu.world import experience_context as life


NOW = datetime.fromisoformat("2026-12-20T16:00:00+08:00").timestamp()
DAY = 86400


class Milestones(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("time.time", return_value=NOW))
        self.route = self.enterContext(patch.object(lived_experience,"read_route",AsyncMock(return_value=None)))
        binding = dict(umo=f.ORIGIN,sender_id=f.OWNER,group_id="",self_id=f.BOT,
                       platform_id="dafeiyu-qq",session_id=f.OWNER,message_type="FriendMessage")
        self.state = dict(binding=binding,key_hash="a"*64)
        self.state["growth_actions"] = growth_actions.bound_ledger(self.state,NOW-100*DAY)
        self.fish = NS(store=NS(data=self.state), config={}, watch_key_matches=lambda:True,
                       follow_scope=lambda e:(f.ORIGIN,self.state["key_hash"]),
                       growth_world_actions=Mock(side_effect=lambda:growth_actions.public_view(self.state,NOW)))
        self.plugin = NS(root=self.root, context=NS(get_registered_star=lambda name:NS(
            activated=True,star_cls=self.fish)), growth_enabled=lambda:True, review_stats=Counter(),
            natural=lambda:NS(actor_owner=lambda:f.OWNER),feature=lambda name:True)
        self.plugin.world_growth_rows = GrowthLifecycle.world_growth_rows.__get__(self.plugin)
        self.history = NS(active=True,mcp_server_name="fish-world",call=AsyncMock(return_value=""))
        self.toolset = NS(get_tool=lambda name:self.history if name=="world_history" else None)

    def collect(self, *items):
        self.state["growth_actions"]=growth_actions.collect(self.state,list(items),NOW)

    async def experience(self, query, *, cutoff=0, auto=False, previous="", manual=False):
        e=f.event(query)
        e.set_extra("dafeiyu_context_epoch",1)
        if auto:e.set_extra("fishworld_wake_id","fixture")
        if manual:e.set_extra("fishworld_manual_test",True)
        action_continuity.begin(self.plugin,e,dict(text=query,previous_text=previous))
        req=NS(func_tool=self.toolset,system_prompt="seed")
        await lived_experience.attach(self.plugin,e,req,cutoff)
        e.send.assert_not_awaited()
        if "BEGIN_DAFEIYU_WORLD_EXPERIENCE" not in req.system_prompt:return {}
        body=req.system_prompt.split("<!-- BEGIN_DAFEIYU_WORLD_EXPERIENCE -->\n")[1].split("\n<!-- END_")[0]
        packet=[dict(role="system",content=req.system_prompt),dict(role="user",content=query)]
        project_turn_data(packet,"seed",private_chat=True,cache_window=True)
        self.assertNotIn("经历线索",packet[0]["content"])
        if "经历线索" in body:self.assertEqual(str(packet[1]["content"]).count("经历线索"),1)
        return json.loads(body)

    async def test_archived_first_visible_completion_not_first_in_life(self):
        first=dict(kind="done",text="看书结束了",t=int((NOW-40*DAY)*1000))
        self.collect(dict(first,text="看书失败了",t=int((NOW-60*DAY)*1000)),
                     dict(first,t=int((NOW-71*DAY)*1000),**{"from":"同名#9101"}),
                     dict(first,t=int((NOW-DAY)*1000)),first,first)
        query="你第一次阅读是哪天？"
        packet=await self.experience(query)
        hint=packet["经历线索"]
        self.assertEqual(hint["最早可见完成日"],"2026-11-10")
        self.assertEqual(hint["更早的尝试"]["记录日"],"2026-10-21")
        self.assertIn("没有成功",hint["更早的尝试"]["当时结果"])
        self.assertIn("不代表人生第一次",hint["范围"])
        self.assertNotIn("读完",str(hint))
        self.assertNotIn("同名",str(hint))
        self.assertEqual((await self.experience(query))["经历线索"],hint)
        limited=(await self.experience(query,cutoff=NOW-40*DAY))["经历线索"]
        self.assertEqual(limited["最早可见完成日"],"2026-12-19")
        self.assertNotIn("更早的尝试",limited)
        self.history.call.assert_not_awaited()
        self.route.assert_not_awaited()

    async def test_plans_do_not_take_the_daily_slot_before_a_real_receipt(self):
        cases=(("阅读","看书：计划明天再看","看书结束了"),
               ("自习","自习：如果明天还有空","自习完成了"),
               ("做饭","做好了：清汤面，预计明天","做好了：清汤面，面条滑软"),
               ("打工","下班了：在小店打零工，未完成","下班了：在小店打零工（11:31–12:31），处理了 4 件活"),
               ("运动","跑步：预计明天跑完","跑步：跑完了"),
               ("钓鱼","钓鱼：这次空竿","钓鱼：钓上来一条黑鲷（得到 1 条黑鲷）"),
               ("收获","浇水完成了","收获：你从1号畦收获了1棵白菜。"))
        for subject,uncertain,confirmed in cases:
            with self.subTest(subject=subject):
                query="你第一次"+subject+"是哪天？"
                if subject in ("阅读","自习"):
                    for result in ("失败","中断了","未能完成"):
                        self.collect(dict(kind="done",text=subject+"："+result,t=int((NOW-DAY)*1000)))
                self.collect(dict(kind="done",text=uncertain,t=int((NOW-300)*1000)))
                self.assertNotIn("经历线索",await self.experience(query))
                self.collect(dict(kind="done",text=confirmed,t=int((NOW-60)*1000)))
                self.assertEqual((await self.experience(query))["经历线索"]["最早可见完成日"],"2026-12-20")

    async def test_live_withdrawal_disabled_source_and_no_repeated_request(self):
        query="最早的自习记录呢？"
        self.collect(dict(kind="done",text="自习完成了",t=int((NOW-DAY)*1000)))
        for text,kwargs in (("今天过得怎么样",dict(previous=query)),(query,dict(auto=True)),
                            (query,dict(manual=True)),("我们第一次一起自习是哪天？",{})):
            self.assertNotIn("经历线索",await self.experience(text,**kwargs))
        self.fish.growth_world_actions.assert_not_called()
        self.assertIn("经历线索",await self.experience(query))
        self.state["growth_actions"]["days"].clear()
        self.assertNotIn("经历线索",await self.experience(query))
        self.fish.growth_world_actions.side_effect=RuntimeError("offline")
        self.assertNotIn("经历线索",await self.experience(query))
        self.plugin.growth_enabled=lambda:False
        self.fish.growth_world_actions.reset_mock()
        self.assertNotIn("经历线索",await self.experience(query))
        self.fish.growth_world_actions.assert_not_called()

    async def test_board_result_not_invitation_quote_or_other_person(self):
        query="咱俩第一次下五子棋是什么时候？"
        self.history.call.return_value=(
            "08:00 主人约你下五子棋（自由五子棋）\n08:01 开始和主人下五子棋，你执黑先下\n"
            "08:02 和主人下五子棋，如果你赢了\n08:03 和同名鱼下五子棋，你赢了\n"
            "08:04 和主人下五子棋，主人连成五子，你输了（下了 10 手）\n"
            "08:04 和主人下五子棋，主人连成五子，你输了（下了 10 手）\n"
            "09:01 和主人下五子棋，你赢了\n10:00 和主人下五子棋，你赢了\n"
            "11:00 和主人下五子棋，你赢了\n12:00 和主人下五子棋，你赢了\n13:00 和主人下五子棋，你赢了")
        packet=await self.experience(query)
        self.assertEqual(packet["经历线索"]["最早可见时间"],"2026-12-20 08:04")
        self.assertEqual(packet["经历线索"]["共同经历"],"和主人下五子棋")
        self.assertIn("你输了",packet["经历线索"]["当局结果"])
        self.assertEqual(await self.experience(query),packet)
        self.history.call.assert_awaited_once()
        self.assertNotIn("同名鱼",str(packet))
        self.assertNotIn("08:02",str(packet))

    async def test_read_replaced_on_correction_and_withdrawal(self):
        query="第一次下棋？"
        self.history.call.return_value="08:00 和主人下五子棋，你输了"
        original=await self.experience(query)
        self.assertEqual(str(original).count("你输了"),1)
        self.assertEqual(str(original).count("08:00"),1)
        self.assertEqual(original["经历线索"]["最早可见结果对应时间线第几条"],1)
        self.plugin.world_action_memory.revision+=1
        self.history.call.return_value="08:00 和主人下五子棋，你赢了"
        updated=await self.experience(query)
        self.assertIn("你赢了",str(updated))
        self.assertNotIn("你输了",str(updated))
        self.plugin.world_action_memory.revision+=1
        self.history.call.return_value="鱼友聊天：\n08:00 和主人下五子棋，你赢了"
        packet=await self.experience(query)
        self.assertNotIn("经历线索",packet)
        self.assertNotIn("你赢了",str(packet))

    async def test_unbound_question_and_conflicting_witnesses(self):
        self.history.call.return_value="08:00 和主人下五子棋，你输了"
        for words in ("小舟第一次下五子棋是哪天？","你第一次跟小舟下棋？","你和小舟第一次下棋？",
                      "我第一次自习是哪天？","我们第一次一起钓鱼？"):
            self.assertNotIn("经历线索",await self.experience(words),words)
        self.fish.growth_world_actions.assert_not_called()
        self.collect(dict(kind="done",text="自习完成了",t=int((NOW-DAY)*1000)))
        self.state["key_hash"]="b"*64
        self.assertNotIn("经历线索",await self.experience("你第一次自习是哪天？"))

    def test_history_refresh_preserves_independent_receipts_and_other_dates(self):
        journal=life.Experience()
        yesterday=life.Event(NOW-DAY,"写日记","完成")
        direct=life.Event(NOW-50,"记笔记","完成")
        journal.refresh_history(["2026-12-19"],[yesterday])
        journal.refresh_history(["2026-12-20"],[direct])
        journal.remember(direct)
        journal.refresh_history(["2026-12-20"],[])
        self.assertEqual(journal.visible(NOW,0),[yesterday,direct])
        self.assertEqual(journal.visible(NOW,NOW-DAY),[direct])
        self.assertEqual(journal.events.maxlen,64)

    def test_instruction_failure_uncertain_and_conflicting_receipts(self):
        journal=life.Experience()
        def signal(text,kind="done",**kwargs):
            return dict(kind=kind,t=int((NOW-50)*1000),text=text,**kwargs)
        journal.signals([signal("写日记：计划明天再写"),signal("写日记：失败了"),
                         signal("下班了：在小店打零工，未完成"),signal("做好了：清汤面，预计明天"),
                         signal("和主人下五子棋，你赢了",**{"from":"同名#9102"}),
                         signal("和主人下五子棋，你赢了",kind="arrive")],NOW)
        self.assertFalse(journal.recent(NOW,0,set()))
        journal.signals([signal("和主人下五子棋，你赢了"),signal("和主人下五子棋，你输了")],NOW)
        self.assertFalse(journal.recent(NOW,0,set()))


class SharedMemory(unittest.IsolatedAsyncioTestCase):
    query="咱俩第一次一起做纸风车是哪天？"
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("time.time",return_value=NOW))
        pd=self.root/"plugin_data"
        self.at=NOW
        self.learning=LearningStore(pd/"dafeiyu_dialogue/learning.db",clock=lambda:NOW)
        self.chat=ExchangeStore(pd/"dafeiyu_natural_chat/interaction.db",clock=lambda:self.at)
        self.plugin=NS(root=self.root,natural=lambda:NS(actor_owner=lambda:f.OWNER),
                       feature=lambda name:True,growth_enabled=lambda:True,review_stats=Counter())

    def say(self,mid,words,age,*,uid=f.OWNER,confirmed=True,reply="我当时也很开心。"):
        self.at=NOW-age*DAY
        turn=f.TurnContext(uid,f.identity(uid).origin,"dafeiyu-qq",mid,self.at)
        src=self.learning.begin(turn,words)
        self.chat.record(uid,turn.origin,mid,words,reply,confirmed=confirmed)
        return src

    def rebuild(self):
        _,index=memory_weave.private_index(self.root,NOW,0)
        self.plugin._growth_views={growth_archive.OWNER_SCOPE:dict(index=memory_weave.prepare(index))}
        return index

    async def prompt(self,query=None,*,uid=f.OWNER,epoch=0):
        query=query or self.query
        e=f.event(query,uid)
        e.set_extra("dafeiyu_generation_contract",True)
        e.set_extra("dafeiyu_context_epoch",epoch)
        built=await owner_context.attach(self.plugin,e,f.identity(uid),NS(),query,BuiltContext("seed",{}))
        e.send.assert_not_awaited()
        return e,built

    async def test_early_exchange_in_real_recall_and_forgetting(self):
        words="咱俩一起做了纸风车，叶片是蓝的。"
        self.say("first",words,40)
        for age in (10,7,3):
            self.say("recent"+str(age),f"咱俩一起做了纸风车，第{age}张纸。",age)
        index=self.rebuild()
        self.assertNotIn("叶片是蓝的",repr(index))
        e,built=await self.prompt()
        self.assertEqual(built.prompt.count(words),1)
        self.assertIn("不证明人生第一次",built.prompt)
        ids=[r["id"] for r in built.evidence["memory"]]
        self.assertEqual(len(ids),len(set(ids)))
        current={}
        await owner_context.recheck(self.plugin,e,f.identity(),current)
        first=next(r for r in built.evidence["memory"] if words in r["text"])
        self.assertEqual(current[first["id"]],first)
        self.chat.forget(f.OWNER,f.ORIGIN,"叶片是蓝的")
        await owner_context.recheck(self.plugin,e,f.identity(),current)
        self.assertNotIn(first["id"],current)
        self.assertNotIn(words,(await self.prompt())[1].prompt)

    async def test_same_name_foreign_owner_plans_and_absent_history(self):
        self.assertNotIn("不证明人生第一次",(await self.prompt())[1].prompt)
        for i,text in enumerate(("我和小舟一起做了纸风车。","咱俩准备一起做纸风车。",
                                 "如果咱俩一起做了纸风车。","咱俩差点一起做了纸风车。",
                                 "咱俩一起做了纸风车吗？","咱俩没有一起做过纸风车。")):
            self.say(str(i),text,10+i)
        self.say("other","咱俩一起做了纸风车，小舟也来了。",30,uid=f.FRIEND)
        self.say("pending","咱俩一起做了纸风车，紫色的。",40,confirmed=False)
        self.assertFalse(self.rebuild()["joint"])
        _,built=await self.prompt()
        self.assertNotIn("不证明人生第一次",built.prompt)
        self.assertNotIn("紫色的",built.prompt)
        self.assertNotIn("小舟也来了",built.prompt)

    async def test_stale_index_epoch_revocation_and_correction(self):
        src=self.say("original","咱俩一起做了纸风车。",40)
        self.rebuild()
        self.assertIn("不证明人生第一次",(await self.prompt())[1].prompt)
        self.assertNotIn("不证明人生第一次",(await self.prompt(epoch=1))[1].prompt)
        self.assertEqual((await self.prompt(uid=f.FRIEND))[1].prompt,"seed")
        self.assertNotIn("不证明人生第一次",(await self.prompt("咱俩第一次一起做纸灯笼是哪天？"))[1].prompt)
        self.assertNotIn("不证明人生第一次",(await self.prompt("咱俩第一次一起做纸风筝是哪天？"))[1].prompt)
        self.say("fix","更正，纸风车那次我记错了。",5)
        self.assertNotIn("不证明人生第一次",(await self.prompt())[1].prompt)
        self.rebuild()
        self.assertNotIn("不证明人生第一次",(await self.prompt())[1].prompt)
        self.chat.forget(f.OWNER,f.ORIGIN,"更正")
        self.rebuild()
        e,built=await self.prompt("还记得咱俩一起做纸风车的事吗？")
        self.assertIn("不证明人生第一次",built.prompt)
        key=built.evidence["memory"][0]["id"]
        self.learning.apply_privacy(src,dict(action="deny_turn",ids=[]),[])
        current={key:built.evidence["memory"][0]}
        await owner_context.recheck(self.plugin,e,f.identity(),current)
        self.assertNotIn(key,current)
        self.assertNotIn("不证明人生第一次",(await self.prompt())[1].prompt)

    async def test_changed_reply_and_exact_replay(self):
        words="我俩一起画了海风塔，屋顶是蓝色的。"
        for _ in range(2):
            self.say("one",words,15)
        self.rebuild()
        query="还记得我俩第一次一起画海风塔吗？"
        _,built=await self.prompt(query)
        self.assertEqual(built.prompt.count(words),1)
        self.assertIn("不证明人生第一次",built.prompt)
        self.chat.record(f.OWNER,f.ORIGIN,"one",words,"另有一张草稿。",append=True,confirmed=True)
        self.assertNotIn("不证明人生第一次",(await self.prompt(query))[1].prompt)
        self.rebuild()
        self.assertIn("不证明人生第一次",(await self.prompt(query))[1].prompt)


if __name__=="__main__":
    unittest.main(argv=["experience_milestones"])
