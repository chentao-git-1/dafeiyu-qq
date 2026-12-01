"""FishWorld receipts, accepted plans, and the private score timeline, without a network."""
import json
import time
import unittest
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import patch

import test_character_mood as char
from dafeiyu.memory.exchanges import ExchangeStore
from data.plugins.astrbot_plugin_fishworld import mood_history
from data.plugins.dafeiyu_dialogue import handovers, mood_timeline, self_mood
from data.plugins.dafeiyu_dialogue import provider_contract as contract
from data.plugins.dafeiyu_dialogue.prompt_cache import project_turn_data
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner


FISH=[("throw-fish-bass","好的，你把 1 条鲈鱼扔掉了。"),("throw-fish-mixed","好的，你把 1 条小杂鱼扔掉了。"),
      ("throw-fish-goby","好的，你把 2 条虾虎鱼扔掉了。")]


class MoodContinuity(unittest.IsolatedAsyncioTestCase):
    begin=char.CharacterMood.begin
    finish=char.CharacterMood.finish
    score=char.CharacterMood.score

    def setUp(self):
        char.CharacterMood.setUp(self)
        self.plugin.root=self.fish.path.parent

    async def feed(self,e,action,raw):
        tool=NS(name="world_do",mcp_server_name="fish-world")
        await char.followthrough.tool_result(self.plugin,e,tool,{"id":action},char.result(raw))

    async def test_three_original_receipts_distinct_and_idempotent(self):
        event,req=await self.begin("",auto=True)
        now=datetime.now(self_mood.BEIJING)
        footer=f"\n—— 现在 {now:%H:%M} · 在便利店"
        for action,raw in [*FISH,FISH[0]]:await self.feed(event,action,raw+footer)
        await self.feed(event,"no_action","你可以先选择一个选项。")
        ctx=event.get_extra(self_mood.TURN)
        self.assertEqual(list(ctx["receipts"].values()),["world_do:1","world_do:2","world_do:3"])
        base=[dict(role="system",content="TEST_CONTRACT"),dict(role="user",content="这一轮")]
        msgs=self_mood.project_receipts(base,req,"TEST_CONTRACT")
        project_turn_data(msgs,"TEST_CONTRACT")
        self.assertNotIn("鲈鱼",msgs[0]["content"])
        self.assertIn("world_do:3",msgs[1]["content"])
        self.assertNotIn("world_do:1",str(base))
        short={"tone":"满足","strength":3,"delta":2}
        for n,(_,raw) in enumerate(FISH,1):
            precise=self_mood.grounded_change(ctx,dict(short,source=f"world_do:{n}"),False)
            legacy=self_mood.grounded_change(ctx,dict(short,source="world_do",quote=raw),False)
            self.assertEqual(precise["source"],legacy["source"])
        self.assertIsNone(self_mood.grounded_change(ctx,dict(short,source="world_do",quote="你把"),False))
        await self.finish(event,{"feelings":[dict(short,source="world_do:1"),dict(short,source="world_do:3")]},quiet=True)
        self.assertEqual(event.get_extra("dafeiyu_mood_outcome"),"updated")
        again,_=await self.begin("",auto=True)
        await self.feed(again,FISH[0][0],FISH[0][1]+footer)
        await self.finish(again,{"feelings":[dict(short,source="world_do:1")]},quiet=True)
        self.assertEqual(again.get_extra("dafeiyu_mood_outcome"),"duplicate")
        self.fish.store=char.StateStore(self.fish.path,time.time())
        owner,_=await self.begin("查看")
        history=await mood_timeline.report(self.plugin,owner)
        [entry]=history["points"]
        self.assertLess(abs(entry["after"]-entry["before"]-4),.02)
        self.assertEqual([r["text"] for r in entry["sources"]],[FISH[0][1],FISH[2][1]])
        self.assertTrue(history["tail"])

    async def test_outcomes_optional_and_declined(self):
        for text,auto,proposal,expect in [
            ("",True,None,"no_source"),("你好",False,None,"omitted"),("嗯",False,{"feelings":[]},"unchanged"),
            ("好啊",False,{"feelings":[char.feeling("chat","并没说过")]},"unmatched"),
            ("也好",False,{"feelings":"no"},"invalid")]:
            e,_=await self.begin(text,auto=auto)
            await self.finish(e,proposal,quiet=auto)
            self.assertEqual(e.get_extra("dafeiyu_mood_outcome"),expect)
            self.assertEqual(self.score(e),50)
        self.assertFalse(self.fish.store.data.get("mood_journal"))

    async def test_normal_runner_exposes_only_this_turns_receipt_ids(self):
        event,req=await self.begin("",auto=True)
        manager=contract.ProviderContracts()
        self.addCleanup(manager.close)
        manager.bind_request(req,"a"*32)
        messages=[dict(role="system",content=contract.MARKER),dict(role="user",content="本轮活动")]
        runner=NS(req=req,provider=NS(provider_config={}))
        def wire():
            scoped=ToolLoopAgentRunner._sanitize_contexts_for_provider(runner,messages)
            data={"messages":list(scoped)}
            contract.constrain_payload(data,True)
            return data["messages"]
        self.assertNotIn("MOOD_RECEIPTS",str(wire()))
        await self.feed(event,FISH[0][0],FISH[0][1])
        out=wire()
        self.assertNotIn("鲈鱼",out[0]["content"])
        self.assertIn("world_do:1",out[-1]["content"])
        self.assertNotIn("鲈鱼",str(messages)+req.system_prompt)

    async def test_scoped_history_redaction_cutoff_and_transaction(self):
        human="总算把手稿找回来了"
        owner,_=await self.begin(human,ident="message-scope")
        await self.finish(owner,char.feeling("chat","把手稿找回来了",5))
        db=ExchangeStore(self.plugin.root/"plugin_data/dafeiyu_natural_chat/interaction.db")
        self.assertTrue(db.record("11",owner.unified_msg_origin,"message-scope",human,"真好。"))
        history=await mood_timeline.report(self.plugin,owner)
        self.assertEqual(history["points"][0]["sources"][0]["text"],"把手稿找回来了")
        self.assertNotIn(human,self.fish.path.read_text())
        outsider,_=await self.begin("给你一朵花",session="33")
        await self.finish(outsider,char.feeling("chat","一朵花",4))
        self.assertFalse((await mood_timeline.report(self.plugin,outsider))["available"])
        group,_=await self.begin("群里也问候你",session="88",group=True,dafeiyu_group_contract=True)
        self.assertEqual([m async for m in char.Dialogue.mood_history_command(self.plugin,group)],[])
        self.assertFalse((await mood_timeline.report(self.plugin,owner))["tail"])
        with db.connect() as con:
            con.execute("UPDATE exchanges SET human='改正' WHERE message_id='message-scope'")
        after=await mood_timeline.report(self.plugin,owner)
        self.assertNotIn("text",after["points"][0]["sources"][0])
        current=json.dumps(self.fish.store.data["mood_journal"],sort_keys=True)
        new,_=await self.begin("便签也找回来了")
        with patch.object(self.fish.store,"save",side_effect=OSError("fixture")):
            await self.finish(new,char.feeling("chat","便签也找回来了",2))
        self.assertEqual(new.get_extra("dafeiyu_mood_outcome"),"unavailable")
        self.assertEqual(json.dumps(self.fish.store.data["mood_journal"],sort_keys=True),current)
        with patch.object(mood_timeline,"privacy_cutoff",return_value=time.time()+2):
            self.assertFalse((await mood_timeline.report(self.plugin,owner))["points"])
        self.fish.store.use_key("new",time.time())
        self.assertFalse((await mood_timeline.report(self.plugin,owner))["points"])

    async def test_scene_reuses_existing_plan_without_extra_read_or_assumed_outcome(self):
        now=time.time()
        plan=dict(id="123456789abc",title="晚饭",intent="想请小溪#322吃饭",created=now-120,opened=now-60,due=now+900,until=now+3600,event=None)
        self.fish.store.data["world_plans"]=[plan,dict(plan,id="098765432109",title="还书",intent="想还书给小溪#322")]
        clock=datetime.now(self_mood.BEIJING)
        def scene(name):
            return f"{clock:%m-%d} 周一 {clock:%H:%M} · 晴\n你在：码头\n这里有 1 只鱼：\n· {name}\n"
        async def turn(name):
            e,q=await self.begin("",auto=True)
            await handovers.begin(self.plugin,e,{"text":""})
            await handovers.observe(self.plugin,e,NS(name="world_now",mcp_server_name="fish-world"),{},scene(name))
            await handovers.prepare(self.plugin,e,q,{"text":""})
            return e,q
        e,q=await turn("小溪#322")
        self.assertIn("原有约定或打算",q.system_prompt)
        self.assertIn("想请小溪#322吃饭",q.system_prompt)
        self.assertIn("想还书给小溪#322",q.system_prompt)
        self.assertIn("现场名单",q.system_prompt)
        self.assertNotIn("encounter2",q.system_prompt)
        await self.finish(e,{"feelings":[{"source":"encounter1","delta":3,"strength":5,"tone":"期待"}]},quiet=True)
        again,req=await turn("小溪#322")
        self.assertNotIn("MOOD_CONNECTIONS",req.system_prompt)
        self.assertNotIn("encounter1",again.get_extra(self_mood.TURN)["sources"])
        self.fish.store.data["talk_at"]={"小溪#322":0,"小溪#444":0}
        self.fish.store.data["world_plans"]=[dict(plan,intent="想请小溪吃饭",created=now)]
        _,other=await turn("小溪#444")
        self.assertNotIn("MOOD_CONNECTIONS",other.system_prompt)
        self.fish.store.data["world_plans"]=[dict(plan,until=now-1)]
        _,expired=await turn("小溪#322")
        self.assertNotIn("MOOD_CONNECTIONS",expired.system_prompt)

    async def test_true_new_action_on_a_redelivered_notification(self):
        notification={"id":"a"*64,"received":time.time(),"text":"收到了明信片"}
        e,_=await self.begin("",auto=True,events=[notification])
        await self.finish(e,{"feelings":[char.feeling("event1","明信片",3,"惊喜")]},quiet=True)
        second,_=await self.begin("",auto=True,events=[notification])
        await self.feed(second,FISH[0][0],FISH[0][1])
        await self.finish(second,{"feelings":[dict(source="world_do:1",strength=4,delta=2,tone="复杂")]},quiet=True)
        self.assertEqual(self.score(second),55)
        self.assertEqual(len(self.fish.store.data["mood_journal"]["points"]),2)

    async def test_verified_conversation_matches_agreement_and_respects_cancellation(self):
        stamp=time.time()
        seed,_=await self.begin("查询")
        await handovers.begin(self.plugin,seed,{"text":"查询"})
        ctx=seed.get_extra(handovers.KEY)
        def put(db):
            handovers.meetings.put(db,ctx,"322","小溪",stamp-90,False,"明天下午三点图书馆门口见，好吗？","消息")
            handovers.meetings.put(db,ctx,"322","小溪",stamp-60,True,"好，明天下午三点图书馆门口见。","消息")
        handovers.work(self.plugin.root,ctx,put)
        async def notify(digit):
            key=digit*64
            e,q=await self.begin("",auto=True,events=[{"id":key,"received":time.time(),"text":"小溪过来向你打招呼"}])
            e.set_extra("fishworld_peer_notifications",[{"id":key,"from":"小溪#322","kind":"talk"}])
            await handovers.begin(self.plugin,e,{"text":""})
            await handovers.prepare(self.plugin,e,q,{"text":""})
            return e,q
        e,q=await notify("a")
        self.assertIn("双方已约好",q.system_prompt)
        self.assertIn("图书馆",q.system_prompt)
        self.assertIn("event1",q.system_prompt)
        await self.finish(e,{"feelings":[]},quiet=True)
        handovers.work(self.plugin.root,ctx,lambda db:handovers.meetings.put(db,ctx,"322","小溪",stamp-30,False,
                                                                          "我去不了，别等我。","消息"))
        _,later=await notify("b")
        self.assertNotIn("MOOD_CONNECTIONS",later.system_prompt)

    async def test_native_completion_uses_matched_plan_and_current_event(self):
        now=time.time()
        e,q=await self.begin("",auto=True,events=[{"id":"c"*64,"received":now,"text":"到达了图书馆"}])
        plan=dict(id="abcdef123456",created=now-600,opened=now-300,due=now-80,until=now+200,
                  title="去图书馆",intent="到图书馆把书还了",event={"kind":"arrive","label":"图书馆"})
        e.set_extra("fishworld_plan_reminders",([plan],[]))
        e.set_extra("fishworld_mood_plan_links",[(plan["id"],"c"*64)])
        await handovers.begin(self.plugin,e,{"text":""})
        await handovers.prepare(self.plugin,e,q,{"text":""})
        self.assertIn("到图书馆把书还了",q.system_prompt)
        self.assertIn("MOOD_CONNECTIONS",q.system_prompt)
        await self.finish(e,{"feelings":[dict(source="event1",tone="放松",delta=2,strength=3)]},quiet=True)
        self.assertEqual(self.score(e),52)

    def test_corrupt_sidecar_does_not_stop_fishworld(self):
        self.fish.store.data["mood_journal"]={"not":"a journal"}
        self.fish.store.save()
        restored=char.StateStore(self.fish.path,time.time())
        self.assertIsNone(restored.data["mood_journal"])
        self.assertTrue(restored.data["binding"])
        self.assertFalse(mood_history.valid({"binding":"a"*24,"points":[{"at":"yesterday"}],"refs":{}}))


if __name__=="__main__":
    unittest.main(argv=[__file__])
