"""Small offline owner replays. All QQ IDs, accounts, clocks and model calls are simulated."""
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

import test_initiative_progress as simulated
import test_independent_topics as independent
import test_semantic_dialogue as f
from data.plugins.dafeiyu_dialogue import action_continuity, lived_experience
from dafeiyu.dialogue.prompt_cache import project_turn_data
from dafeiyu.initiative import continuity, spoken_memory as spoken
from dafeiyu.initiative.spontaneous_policy import choose_initiative
from dafeiyu.memory.exchanges import ExchangeStore
from dafeiyu.runtime.outbound import OutboundStore
from dafeiyu.runtime.share_receipts import capture
from dafeiyu.world.experience_context import name


class SpokenMemory(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        sim = self.sim = simulated.InitiativeProgress()
        self.addCleanup(sim.doCleanups)
        await sim.asyncSetUp()
        # Advance the initiative clock with the mocked QQ clock, not the
        # fixture's original frozen time from before the first receipt.
        sim.engine.clock = lambda:sim.now
        self.root, self.scope = sim.controller.root, sim.mem.scope_id
        sim.fish.follow_scope = lambda event:sim.mem.identity[0]
        sim.fish.store = NS(data={"binding":{"umo":f.ORIGIN,"sender_id":f.OWNER},"key_hash":"scope"})
        sim.controller.context = NS(get_registered_star=lambda name:NS(star_cls=sim.fish,activated=True))
        self.out = OutboundStore(self.root/"plugin_data/dafeiyu_runtime/outgoing.db",lambda:sim.now)
        self.exchanges = ExchangeStore(self.root/"plugin_data/dafeiyu_natural_chat/interaction.db",lambda:sim.now)
        self.start = sim.now
        self.e = self.wake("act")

    def wake(self, key):
        event = f.event("今天聊什么")
        event.message_obj.message_id = "fishworld_"+key
        event.set_extra("fishworld_wake_id",key)
        event.set_extra("dafeiyu_context_epoch",1)
        event.set_extra(action_continuity.KEY,dict(memory=self.sim.mem,auto=True,human="",previous="",revision=0))
        return event

    def work(self, detail):
        tool = NS(name="world_do",mcp_server_name="fish-world")
        action_continuity.observe(self.sim.controller,self.e,tool,"好的，你"+detail.replace("：","。")+"。",{"id":"task-2"})
        return dict(kind="done",text=detail,t=int(self.sim.now*1000)-40)

    def delivered(self, text, *, audio=False, mid=42, tag="world:act"):
        self.sim.now += 4
        with capture(f.OWNER,tag):
            self.assertTrue(self.out.record(f.OWNER,spoken._VOICE if audio else text,{"message_id":mid},
                                            source="fishworld",at=self.sim.now))
        return dict(kind="reply",message_id=str(mid),text=text,media_types=["audio"] if audio else [])

    async def share(self, text, **kwargs):
        self.e.set_extra("dafeiyu_confirmed_delivery",[self.delivered(text,**kwargs)])
        await lived_experience.remember(self.sim.controller,self.e)
        self.sim.now += 24

    def view(self,*signals):
        return spoken.context(self.root,self.scope,self.sim.now,0,signals)

    async def test_action_and_delayed_completion_are_one_story(self):
        done = self.work("收托盘擦桌子：托盘倒干净摞上了架子，桌面擦得发亮")
        await self.share("托盘摞好了，刚把桌子擦得亮亮的。")
        wake = self.wake("done")
        wake.set_extra("fishworld_completion_signals",[done])
        req = NS(func_tool=NS(get_tool=lambda name:None),system_prompt="stable")
        await lived_experience.attach(self.sim.controller,wake,req,0)
        self.assertIn("已分享过的动作回执",req.system_prompt)
        msgs = [dict(role="system",content=req.system_prompt),dict(role="user",content="你好")]
        project_turn_data(msgs,"stable",world_wake=True,private_chat=False,cache_window=True)
        self.assertNotIn("托盘",msgs[0]["content"])
        self.assertIn("收托盘擦桌子",str(msgs[1]["content"]))
        self.assertNotIn("已分享过的动作回执",self.view(dict(done,t=done["t"]+25000)))
        self.assertNotIn("已分享过的动作回执",self.view(dict(done,text=done["text"]+"，又来了一桌")))

    async def test_voice_visible_to_author_only_and_forgotten_with_qq(self):
        done = self.work("请他先到窗边坐：他捧着杯子在窗边坐下，热气在脸前散开")
        await self.share("那位客人捧着热饮，坐在窗边，热气散开一小团。",audio=True)
        await lived_experience.remember(self.sim.controller,self.e)
        packet = self.view(done)
        self.assertIn("已分享过的动作回执",packet)
        self.assertIn("热气散开",str(packet))
        self.assertEqual(len(packet["最近说过"]),1)
        self.assertEqual(continuity.recent(self.root,self.sim.now),())
        self.assertFalse(spoken.context(self.root,"other",self.sim.now,0))
        self.assertFalse(spoken.context(self.root,self.scope,self.sim.now,self.start+5))
        self.out.forget(f.OWNER,latest=True)
        self.assertFalse(self.view(done))
        with self.out.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM owner_share_notes").fetchone()[0],0)

    async def test_unshared_result_and_unverified_audio_are_not_marked(self):
        done = self.work("先把杯子摆齐：客人一个个接了热饮")
        await self.share("店里的营业时间我再看看。")
        self.assertNotIn("已分享过的动作回执",self.view(done))
        await self.share("杯子摆齐了，热饮也递过去了",audio=True,mid=43,tag="world:other")
        self.e.set_extra("dafeiyu_confirmed_delivery",[dict(kind="reply",text="杯子摆齐",media_types=["audio"])])
        await lived_experience.remember(self.sim.controller,self.e)
        self.assertNotIn("杯子",str(self.view(done)))

    async def test_cups_and_direct_reply_share_history_without_user_words(self):
        self.exchanges.record(f.OWNER,f.ORIGIN,"a","只在提问中","围裙系好，这一班到十三点四十三",confirmed=True)
        self.exchanges.record(f.OWNER,f.ORIGIN,"b","问","未送达的回复",confirmed=False)
        done = self.work("先把剩下的杯子摆齐：几个杯子叠得整整齐齐，队伍里的人一个个接了热饮")
        await self.share("围裙又系上了，热饮机旁剩下的杯子摆齐啦")
        packet = self.view(done)
        self.assertEqual(packet["聊过的话题"]["班次和围裙"],2)
        self.assertIn("已分享过的动作回执",packet)
        self.assertNotIn("只在提问中",str(packet))
        self.assertNotIn("未送达",str(packet))
        self.e = self.wake("direct")
        self.e.set_extra("fishworld_wake_id",None)
        self.e.get_extra(action_continuity.KEY)["auto"] = False
        self.e.message_obj.message_id = "private"
        other = self.work("替客人打包：把两份薯条装进纸袋")
        reply = "刚替客人打包好了两份薯条。"
        self.e.set_extra("dafeiyu_confirmed_delivery",[dict(kind="reply",text=reply)])
        await lived_experience.remember(self.sim.controller,self.e)
        refs = self.sim.mem.reply_actions
        self.assertNotIn("已分享过的动作回执",spoken.context(self.root,self.scope,self.sim.now,0,[other],refs))
        self.exchanges.record(f.OWNER,f.ORIGIN,"private","现在在忙啥",reply,confirmed=True)
        self.assertIn("已分享过的动作回执",spoken.context(self.root,self.scope,self.sim.now,0,[other],refs))
        self.exchanges.forget(f.OWNER,f.ORIGIN,"薯条")
        self.assertNotIn("已分享过的动作回执",spoken.context(self.root,self.scope,self.sim.now,0,[other],refs))

    async def test_other_topic_hints_keep_every_choice_and_let_meal_finish(self):
        unknown = [continuity.Said(self.start, body, "reply") for body in ("我看见蓝色风铃", "那个蓝色风铃响了")]
        self.assertIn("蓝色风铃",spoken.recurring_details(unknown))
        self.assertEqual(name("吃一份汉堡套餐"),"吃一份汉堡套餐")
        self.exchanges.record(f.OWNER,f.ORIGIN,"a","吃什么","刚下班，点了汉堡套餐",confirmed=True)
        await self.share("正吃着套餐，薯条还是烫的")
        candidates = [dict(id=k,kind="life",note=t,day="2026-12-18") for k,t in
                      [("meal","套餐吃完了，打算看看新书。"),("book","读到一段写星星的小诗。")]]
        answer = dict(candidate_id="meal",source_quote="套餐吃完了",text=candidates[0]["note"],
                      activity_day="2026-12-18",reason="有新进展",related_message_ids=[],await_reply=False)
        model = AsyncMock(return_value=NS(completion_text=json.dumps(answer)))
        timing = {"我的近况":{"已向爸爸分享":self.view()}}
        picked, body = await choose_initiative(NS(text_chat=model),candidates,[],[],"2026-12-18",timing=timing)
        prompt = json.loads(model.await_args.kwargs["prompt"])
        self.assertEqual(prompt["联想线索"],["book"])
        self.assertEqual(prompt["candidates"],candidates)
        self.assertEqual((picked["id"],body),("meal",answer["text"]))
        model.assert_awaited_once()

    async def test_only_the_initial_decision_gets_the_new_context(self):
        await self.share("窗外一阵风把树叶吹得打转。",audio=True)
        self.assertIn("树叶",str(self.view()))
        self.sim.view["time"] = self.sim.iso(0)
        self.sim.draft = "忽然好想给自行车取个小名呀。"
        await self.sim.engine.tick_semantic()
        self.assertEqual(len(self.sim.packets),2)
        self.assertIn("树叶",str(self.sim.packets[0]["timing"]["我的近况"]))
        self.assertNotIn("树叶",str(self.sim.packets[1]))
        self.sim.send.assert_awaited_once()
        self.assertEqual(self.sim.send.await_args.args[1].chain[0].text,self.sim.draft)

    async def test_manual_wake_or_stale_binding_cannot_save_voice(self):
        row = self.delivered("窗前有一只小麻雀",audio=True)
        self.e.set_extra("dafeiyu_confirmed_delivery",[row])
        self.e.set_extra("fishworld_manual_test",True)
        await lived_experience.remember(self.sim.controller,self.e)
        self.e.set_extra("fishworld_manual_test",False)
        self.e.set_extra("dafeiyu_context_epoch",2)
        await lived_experience.remember(self.sim.controller,self.e)
        self.assertFalse(self.view())


class FreeContact(unittest.IsolatedAsyncioTestCase):
    async def test_independent_topics_still_continue_without_owner_reply(self):
        await independent.IndependentTopics.asyncSetUp(self)
        await independent.IndependentTopics.test_upgrade_with_pending_conversation_and_no_timed_share(self)


if __name__ == "__main__":
    unittest.main(argv=["spoken_memory"])
