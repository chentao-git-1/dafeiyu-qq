"""Synthetic mood, scene and scoped return regressions, no live transport."""
import json
import sqlite3
import time
import unittest
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import patch

import test_mood_continuity as rig
from dafeiyu.life import friends
from data.plugins.dafeiyu_dialogue import handovers, mood_links, mood_timeline, self_mood


class Changes(unittest.IsolatedAsyncioTestCase):
    setUp=rig.MoodContinuity.setUp
    begin=rig.MoodContinuity.begin
    finish=rig.MoodContinuity.finish

    async def spoken(self,text):
        e,_=await self.begin("后来怎么样了")
        await self.finish(e,reply=text)
        e.set_extra("dafeiyu_confirmed_delivery",[{"kind":"reply","text":text}])
        await rig.char.Dialogue.sync_confirmed_history(self.plugin,e)
        return self.fish.store.data.get("self_mood")

    async def test_reported_or_resolved_words_are_not_own_mood(self):
        for line in ("她刚才跟我说，我很生气。","他跟我说，我有点委屈。","朋友的原话是，我很开心。",
                     "她发来一句，我很失落。","前两天，我有点低落。","我有点生气。后来弄明白了，现在已经不气了。"):
            with self.subTest(line=line):
                self.assertIsNone(await self.spoken(line))
                self.fish.store.data["self_mood"]=None

    async def test_explanation_may_replace_a_misunderstanding(self):
        row=await self.spoken("刚才我有点委屈。误会解开了，我现在很安心。")
        self.assertEqual([v["tone"] for v in row["feelings"]],["安心"])

    async def test_explicit_own_reaction_remains_separate_from_another_person(self):
        row=await self.spoken("她今天很失落，我有点紧张。")
        self.assertEqual([v["tone"] for v in row["feelings"]],["紧张"])

    async def test_expired_reference_no_longer_valid_during_generation(self):
        now=time.time()
        e,_=await self.begin("",auto=True,events=[dict(id="a"*64,received=now,text="等到了朋友")])
        await self.finish(e,{"feelings":[dict(source="event1",quote="等到了朋友",tone="期待",delta=2,strength=2,span="短")]},quiet=True)
        other,_=await self.begin("",auto=True)
        self.assertTrue(await self_mood.validated_evidence(self.plugin,other))
        with patch.object(time,"time",return_value=now+86400):
            with self.assertRaises(ValueError):
                await self_mood.validated_evidence(self.plugin,other)
            history=await mood_timeline.report(self.plugin)
            self.assertEqual(history["tone"],"平静")
            self.assertTrue(history["points"])

    async def test_old_scene_or_departure_cannot_create_mood_source(self):
        now=time.time()
        self.fish.store.data["world_plans"]=[dict(id="123456789abc",title="还书",intent="想还书给小溪#322",
                                            created=now-400,opened=now-60,due=now+900,until=now+3600,event=None)]
        for i,extra in enumerate((dict(at=now-180),dict(away={"小溪#322"}),dict(place="去码头的路上"))):
            e,q=await self.begin("",auto=True)
            await handovers.begin(self.plugin,e,{"text":""})
            ctx=e.get_extra(handovers.KEY)
            scene=dict(place="码头",at=now,nearby={"小溪#322":""},away=set())
            ctx.update(mood_scene={**scene,**extra},mood_peer_ids={"322"})
            mood_links.attach(self.plugin,e,q,ctx,{})
            self.assertNotIn("MOOD_CONNECTIONS",q.system_prompt,i)
            self.assertNotIn("encounter1",e.get_extra(self_mood.TURN)["sources"])

    async def test_timeline_rechecks_current_mood_after_async_read(self):
        now=time.time()
        e,_=await self.begin("",auto=True,events=[dict(id="a"*64,received=now,text="收到明信片")])
        await self.finish(e,{"feelings":[dict(source="event1",quote="收到明信片",tone="惊喜",delta=3,strength=3,span="短")]},quiet=True)
        other,_=await self.begin("",auto=True)
        clock=[now+1]
        def cutoff(*args):
            clock[0]+=43200 if clock[0]>now+1 else 1
            return 0
        with patch.object(time,"time",side_effect=lambda:clock[0]),patch.object(mood_timeline,"privacy_cutoff",side_effect=cutoff):
            history=await mood_timeline.report(self.plugin)
            self.assertEqual(history["tone"],"平静")
            self.assertEqual(history["points"][-1]["sources"][0]["tone"],"惊喜")
            self.assertIn("听澜当时的感受",mood_timeline.summary(history))
            self.assertEqual(await self_mood.validated_evidence(self.plugin,other),{})

    async def incoming(self,peer="322",ident="b",seed=False,epoch=4,cutoff=None,conflict=False):
        e=rig.char.QQ("",auto=True)
        e.d.update(dafeiyu_context_epoch=epoch,
                   fishworld_mood_events=[dict(id=ident*64,received=time.time(),kind="talk",text="小溪来打招呼")],
                   fishworld_peer_notifications=[{"id":ident*64,"from":"小溪#"+peer,"kind":"talk"}])
        if conflict:e.d["fishworld_peer_notifications"].append(dict(id=ident*64,kind="talk",**{"from":"小溪#444"}))
        q=NS(func_tool=rig.char.toolset(self.world),system_prompt="TEST_CONTRACT",contexts=[],_dafeiyu_outfit_choice=None)
        await handovers.begin(self.plugin,e,{"text":""})
        ctx=e.get_extra(handovers.KEY)
        if cutoff is not None:ctx["cutoff"]=cutoff
        if seed:self.seed(ctx,seed)
        await rig.char.followthrough.begin(self.plugin,e,q,{"text":""},[],self.plugin.identity(e))
        await handovers.prepare(self.plugin,e,q,{"text":""})
        return e,q

    def seed(self,ctx,mode):
        now=ctx["now"]
        native=[(p,"小溪",now-6*86400+side*60,side,"当面") for p in ("322","444","555") for side in (0,1) if p!="555" or not side]
        moments=[dict(kind=kind,place=friends.peer_key(p),label="小溪",at=now-days*86400,detail=detail)
            for p,days,kind,detail in (("322",6,"peer_crew","正式同行"),("322",5,"peer_feeling","想疏远·私密原因"),
                                      ("444",6,"peer_feeling","更亲近·其他私事"),("555",5,"peer_feeling","更亲近·单向"))]
        if mode in ("later","today"):
            at=now-2*86400 if mode=="later" else int(now//60)*60
            native.extend([("322","小溪",at,side,"消息") for side in (0,1)])
        graph=friends.projection(native,moments,0,now)
        path=self.plugin.root/"plugin_data/dafeiyu_dialogue/living.db"
        path.parent.mkdir(parents=True,exist_ok=True)
        db=sqlite3.connect(path)
        try:
            with db:
                db.execute(friends.VIEW)
                db.execute("INSERT OR REPLACE INTO friend_view VALUES(?,?,?,?,?)",
                           (ctx["origin"],ctx["scope"],ctx["epoch"],now,json.dumps(graph,ensure_ascii=False)))
        finally:db.close()

    async def test_same_name_distance_then_incoming_does_not_decide_reconciliation(self):
        e,q=await self.incoming(seed=True)
        self.assertIn("以往相处",q.system_prompt)
        block=q.system_prompt.split("<!-- BEGIN_DAFEIYU_MOOD_CONNECTIONS -->\n")[1].split("\n<!-- END_")[0]
        self.assertIn("想疏远",block)
        self.assertIn("同行",block)
        self.assertIn("#322",block)
        for word in ("更亲近","私密原因","其他私事","score","好感","已和好","#444"):
            self.assertNotIn(word,block)
        self.assertEqual(list(e.get_extra(self_mood.TURN)["sources"]),["event1"])
        self.assertIsNone(self.fish.store.data.get("self_mood"))
        self.assertFalse(e.sent)
        await self.finish(e,{"feelings":[]},quiet=True)
        self.assertIsNone(self.fish.store.data.get("self_mood"))
        _,other=await self.incoming("444","c")
        self.assertIn("更亲近",other.system_prompt)
        self.assertNotIn("想疏远",other.system_prompt)
        self.assertNotIn("一起同行",other.system_prompt)

    async def test_no_one_way_rebind_or_forgotten_context(self):
        await self.incoming(seed=True)
        for peer,ident,kw in (("555","c",{}),("322","d",dict(epoch=8)),("322","e",dict(cutoff=time.time()-3600))):
            _,q=await self.incoming(peer,ident,**kw)
            self.assertNotIn("以往相处",q.system_prompt)
            self.assertNotIn("想疏远",q.system_prompt)

    async def test_prior_distance_does_not_override_newer_reciprocal_contact(self):
        _,q=await self.incoming(seed="later")
        self.assertIn("一起同行过",q.system_prompt)
        self.assertNotIn("想疏远",q.system_prompt)
        _,q=await self.incoming(ident="c",seed="today")
        self.assertNotIn("以往相处",q.system_prompt)

    async def test_conflicting_sender_ids_have_no_relationship_link(self):
        _,q=await self.incoming(seed=True,conflict=True)
        self.assertNotIn("以往相处",q.system_prompt)
        self.assertNotIn("想疏远",q.system_prompt)


if __name__=="__main__":unittest.main(argv=["mood"])
