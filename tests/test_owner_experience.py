"""Offline replays of the author's inputs, with fake watch, model and QQ transports."""
from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

import test_initiative_progress as simulated
import test_semantic_dialogue as f
from data.plugins.dafeiyu_dialogue import action_continuity, lived_experience
from data.plugins.dafeiyu_companion.reply_nudge import ReplyNudgeEngine, decide_reply_wait
from dafeiyu.dialogue.prompt_cache import project_turn_data
from dafeiyu.world import experience_context as life


def stamp(t):
    return datetime.fromisoformat("2026-12-20T" + t + "+08:00").timestamp()


def history_tool(text):
    return NS(active=True, mcp_server_name="fish-world", call=AsyncMock(return_value=text))


class OwnerExperience(unittest.IsolatedAsyncioTestCase):
    async def engine(self):
        fixture = simulated.InitiativeProgress()
        self.addCleanup(fixture.doCleanups)
        await fixture.asyncSetUp()
        return fixture

    async def test_real_labels_and_actual_completions_only(self):
        now = stamp("21:45:19")
        journal = life.Experience()
        timeline = """20:20 开始：洗个热水澡
20:35 洗个热水澡：洗了个热水澡，手指肚泡得有点皱
20:35 开始：洗个热水澡
20:50 洗个热水澡结束了
20:50 开始做饭：清汤挂面，用了挂面 1 份
20:58 做好了：清汤挂面，面条滑软
20:58 开始：吃清汤挂面
21:13 吃清汤挂面结束了
21:42 开始：在笔记本上写几行
21:45 鱼友留言：在笔记本上写几行结束了
21:47 在笔记本上写几行：写完几行，把本子放回了原处"""
        for r in life.history_events(timeline, "2026-12-20", now):
            journal.remember(r)
        self.assertEqual([(e.subject,e.change) for e in journal.events if e.subject=="洗澡"],
                         [("洗澡","开始"),("洗澡","完成")]*2)
        self.assertEqual(life.name("坐下来喝一杯热饮"), "喝热饮")
        self.assertIn(("做清汤挂面","做好了"), [(e.subject,e.change) for e in journal.events])
        self.assertNotIn("记笔记 · 完成", str(journal.recent(now,0,set())))
        journal.signals([dict(kind="done",text="在笔记本上写几行：写完几行，把本子放回了原处",
                              t=int(stamp("21:47:00")*1000))], stamp("21:47:10"))
        entries = str(journal.recent(stamp("21:47:10"),0,set()))
        self.assertIn("记笔记 · 完成", entries)
        self.assertNotIn("写日记", entries)
        self.assertEqual(life.name("在日记本上写日记"), "写日记")
        self.assertFalse(journal.recent(stamp("21:48:00"),stamp("21:47:30"),set()))
        # The next day's follow-up can still see the previous game's result.
        tool = history_tool("")
        async def read(ctx, date, limit):
            return ("22:21 和主人下五子棋，主人连成五子，你输了（下了 10 手）"
                    if date == "2026-12-20" else "00:01 开始：睡觉")
        tool.call.side_effect = read
        packet = await lived_experience.for_draft(None,None,None,lambda:True,lambda:stamp("23:59:00")+600,
            0,"那盘棋",tools=NS(get_tool=lambda key:tool),native=True,question_at=stamp("22:03:37"))
        self.assertEqual(packet["经历时间线"],["12-20 22:21 五子棋 · 这局结束，你输了","12-21 00:01 睡觉 · 开始"])

    async def test_chat_and_wake_project_only_current_data(self):
        sim = await self.engine()
        e = f.event("日记写得怎么样了")
        sim.fish.follow_scope = lambda event:sim.mem.identity[0]
        sim.fish.store = NS(data={"binding":{"umo":f.ORIGIN,"sender_id":f.OWNER},"key_hash":"scope"})
        sim.controller.context = NS(get_registered_star=lambda name:NS(star_cls=sim.fish, activated=True))
        e.set_extra("dafeiyu_context_epoch",1)
        turn = dict(memory=sim.mem,auto=False,human="日记写得怎么样了",previous="",revision=sim.mem.revision)
        e.set_extra(action_continuity.KEY, turn)
        snapshot = ("10-30 周五 11:00 · 晴\n你在：家 · 厨房\n在做：在笔记本上写几行（11:02 结束）\n"
                    "钱包：480 贝\n\n· 叫随到修车上门换电瓶 fix-battery（world_do）—— 220 贝")
        tool = NS(name="world_now",mcp_server_name="fish-world")
        action_continuity.observe(sim.controller,e,tool,snapshot,{})
        for auto in (False,True):
            turn["auto"] = auto
            req = NS(func_tool=NS(get_tool=lambda name:None),system_prompt="stable")
            await lived_experience.attach(sim.controller,e,req,0)
            self.assertIn("记笔记",req.system_prompt)
            self.assertNotIn("写日记",req.system_prompt)
            self.assertIn("预计结束",req.system_prompt)
            self.assertIn("480",req.system_prompt)
            self.assertNotIn("220",req.system_prompt)
            msgs = [dict(role="system",content=req.system_prompt),dict(role="user",content="你好")]
            project_turn_data(msgs,"stable",world_wake=auto,private_chat=not auto,cache_window=True)
            self.assertNotIn("记笔记",msgs[0]["content"])
            self.assertIn("记笔记",str(msgs[1]["content"]))
            self.assertNotIn("写日记",str(msgs[1]["content"]))
        e.set_extra("dafeiyu_semantic_forgetting",True)
        req.system_prompt = "stable"
        await lived_experience.attach(sim.controller,e,req,0)
        self.assertEqual(req.system_prompt,"stable")

    async def test_failed_action_and_wallet_only_reach_first_draft(self):
        sim = await self.engine()
        sim.mem.experience.action("fix-battery","[E_RULE] 车行关着门，你在门口",True,sim.now-50)
        sim.view["money"] = 480
        sim.draft = "我忽然想给那辆小车取个外号，叫它小海风～"
        await sim.engine.tick_semantic()
        self.assertEqual(len(sim.packets),2)
        packet = sim.packets[0]["timing"]["我的近况"]
        self.assertEqual(packet["此刻"]["钱包贝数"],480)
        self.assertIn("没办成",str(packet["经历时间线"]))
        self.assertNotIn("我的近况",str(sim.packets[1]))
        self.assertNotIn("不应外传",str(sim.packets))
        sim.send.assert_awaited_once()
        self.assertEqual(sim.send.await_args.args[1].chain[0].text,sim.draft)

    async def test_question_can_be_followed_by_a_new_thought_after_game_over(self):
        sim = await self.engine()
        sim.engine.store = NS(path=Path(sim.controller.root)/"plugin_data/dafeiyu_companion/proactive.db")
        tool = history_tool("10:00 和主人下五子棋，主人连成五子，你输了（下了 10 手）\n"
                            "10:25 主人约你下五子棋（自由五子棋）\n10:26 开始和主人下五子棋，你执黑先下\n"
                            "10:52 和主人下五子棋，主人连成五子，你输了（下了 10 手）")
        sim.engine.context.get_llm_tool_manager = lambda:NS(get_func=lambda name:tool if name=="world_history" else None)
        q = "这盘黑子先按下去啦，你来落白子吗？"
        asked = sim.now-1800
        detail = await ReplyNudgeEngine(sim.engine.plugin).experience(sim.engine,q,asked)
        self.assertEqual(str(detail["经历时间线"]).count("这局结束"),2)
        self.assertEqual(tool.call.await_args.kwargs,{"date":"2026-10-30","limit":30})
        idea = "刚才那盘让我想起一件好笑的事～"
        decision = dict(action="send",text=idea,tone="期待",strength=4)
        model = AsyncMock(return_value=NS(completion_text=json.dumps(decision)))
        result = await decide_reply_wait(NS(text_chat=model),dict(sent_at=asked,planned=True,experience=detail),
                                         sim.now,q,None)
        self.assertIn("这局结束",model.await_args.kwargs["prompt"])
        self.assertEqual(result["text"],idea)
        model.assert_awaited_once()

    async def test_stale_binding_and_private_material_are_not_reused(self):
        sim = await self.engine()
        tool = history_tool("10:10 和主人下五子棋，主人连成五子，你输了（下了 10 手）")
        async def changed(*args,**kwargs):
            sim.mem.revision += 1
            return "10:10 和主人下五子棋，主人连成五子，你输了（下了 10 手）"
        tool.call.side_effect = changed
        sim.engine.context.get_llm_tool_manager = lambda:NS(get_func=lambda name:tool)
        source = simulated.ConversationProgress(sim.engine,sim.controller,f.ORIGIN,0)
        self.assertEqual(await source.experience("这盘棋"),{})
        self.assertFalse(sim.mem.experience.events)
        self.assertFalse(list(life.history_events("2026-10-29\n10:10 洗碗结束了","2026-10-30",sim.now)))
        self.assertFalse(list(life.history_events("10:10 收到私信：我已洗碗结束了","2026-10-30",sim.now)))

    async def test_unavailable_sources_leave_ordinary_speech_unchanged(self):
        sim = await self.engine()
        await sim.test_watch_unavailable_does_not_silence_normal_chat()
        self.assertEqual(sim.send.await_args.args[1].chain[0].text,sim.draft)


if __name__ == "__main__":
    unittest.main(argv=["owner_experience"])
