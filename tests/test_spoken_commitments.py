"""Three focused offline checks with fake users, receipts and a temporary notebook."""
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import test_home_storage as fixtures
from data.plugins.astrbot_plugin_fishworld import commitments as c, promise_progress as progress, core, heartbeat_notes

NOW=datetime(2026,11,25,17,30,tzinfo=core.BEIJING).timestamp()
NOTE="18:00 下班后先去钓鱼，再去潮汐生活超市买明晚请客的菜"


class Spoken(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        store=self.store=core.StateStore(Path(self.temp.name)/"state.json",NOW)
        b=dict(umo="test:FriendMessage:77",group_id="",sender_id="77",message_type="FriendMessage",platform_id="test",
               session_id="77",self_id="55")
        self.state=store.data
        self.state.update(binding=b,key_hash="a"*64,cursor="initial")
        self.e=SimpleNamespace(message_obj=SimpleNamespace(message_id="11"),message_str="你下班后去钓鱼，然后去超市买点明天要的菜吧。",
                               unified_msg_origin=b["umo"])
        self.ex=dict(fishworld_intent_offer=dict(binding=b,key_hash=self.state["key_hash"],epoch=3,observed_at=NOW),
                     fishworld_intent_eligible=True,dafeiyu_generation_valid=True,dafeiyu_context_epoch=3)
        self.e.get_extra=self.ex.get
        self.e.set_extra=self.ex.__setitem__

    def deliver(self,reply):
        self.ex["dafeiyu_confirmed_delivery"]=[dict(kind="reply",text=reply,at=NOW+1)]
        return c.remember(self.state,self.e,NOW+1)

    def test_spoken_source_no_draft_no_assumption(self):
        self.assertFalse(c.remember(self.state,self.e,NOW))
        for s in ("好", "我考虑一下去不去钓鱼。","我不会去钓鱼。","如果有空我就去钓鱼。","我先问你，你去钓鱼吗？","我去美团下单。","好，深蓝要去钓鱼。","好的，我建议你先买菜。"):
            self.assertFalse(self.deliver(s),s)
        raw="行，就这么排——先歇匀这口气，晚点那班工打完，钓两竿，再拐去超市把明晚的菜买了"
        self.assertTrue(self.deliver(raw))
        self.assertFalse(self.deliver(raw))
        todo=c.active(c.scoped(self.state,3))[0]
        self.assertEqual([s["kind"] for s in todo["steps"]],["rest","shift","fishing","groceries"])
        self.assertIsNone(c.scoped(self.state,4))
        self.assertNotIn(self.e.message_str,json.dumps(todo,ensure_ascii=False))
        self.e.message_obj.message_id="12"
        self.assertTrue(self.deliver("那我今天就不去钓鱼了。"))
        self.assertEqual(todo["steps"][2]["status"],"skipped")
        self.assertEqual(todo["steps"][-1]["status"],"open")

    def test_attached_note_real_outcome_and_restart(self):
        notes=heartbeat_notes.HeartbeatNotes(Path(self.temp.name),self.state["binding"],self.state["key_hash"])
        notes.add("P1",NOTE)
        note=notes.pending()[0]
        steps=c.note_steps(note["text"])
        self.assertEqual([s["kind"]for s in steps],["fishing","groceries"])
        self.state["dinner_preparation"]={"a":{"opened":NOW+86400,"list":["鸡蛋×10","青菜"]}}
        c.create(self.state,3,steps,NOW,{"turn":"seed"},note=progress.note_ref(note))
        failure=dict(kind="done",text="钓鱼：提前收竿，鱼没上钩",t=int(NOW+1)*1000)
        result=dict(kind="done",text="钓鱼：浮漂动了，收竿时钩上空空的",t=int(NOW+2)*1000)
        self.assertFalse(progress.receive(self.state,[failure,dict(result,**{"from":9}),dict(result,t=int(NOW-2)*1000)],NOW+3))
        self.store.ingest({"items":[result],"cursor":"new"},{"done"},NOW+3)
        state=core.StateStore(self.store.path,NOW+4).data
        data=c.scoped(state,3)
        self.assertEqual(len(state["pending"]),1)
        self.assertIsNone(progress.receive(state,[result],NOW+4))
        view=progress.present(state,self.e,{},True,NOW+4)
        self.assertIn('"接下来可考虑":2',view)
        self.assertIn("空竿",view)
        def buy(item,qty,kind="world_do"):
            return progress.receipt(state,3,kind,{"id":"buy-food"},f"你买了 {qty} 个{item}，花了 20 贝，还剩 100 贝。",NOW+5,"r")
        self.assertFalse(buy("活虾饵",1))
        self.assertFalse(buy("鸡蛋",10,"world_say"))
        self.assertTrue(buy("鸡蛋",10))
        self.assertFalse(buy("鸡蛋",10))
        self.assertEqual(c.active(data)[0]["steps"][1]["status"],"partial")
        self.assertEqual(len(progress.sync_notebook(state,notes,notes.pending())),1)
        self.assertTrue(buy("青菜",1))
        self.assertEqual(progress.sync_notebook(state,notes,notes.pending()),[])
        self.assertEqual(notes.pending(),[])
        self.assertIn(NOTE,notes.path.read_text(encoding="utf8"))

    def test_choice_is_optional_and_stale_receipts_do_not_finish(self):
        self.assertTrue(self.deliver("好，我下班后先去钓鱼，然后去超市买菜。"))
        data=c.scoped(self.state,3)
        row=c.active(data)[0]
        self.assertFalse(progress.present(self.state,self.e,{"work_notice":"one"},True,NOW+3))
        progress.present(self.state,self.e,{},True,NOW+3)
        offer=self.ex[c.OFFER]
        self.assertFalse(progress.review(data,offer,dict(id=row["id"],op="enough",step=1),NOW+4))
        self.assertTrue(progress.review(data,offer,dict(id=row["id"],op="prefer",step=2),NOW+4))
        self.assertFalse(progress.review(data,offer,dict(id=row["id"],op="drop"),NOW+5))
        self.assertEqual(len(c.pending(row)),2)
        view=progress.present(self.state,self.e,{},True,NOW+6)
        self.assertIn('"接下来可考虑":2',view)
        self.assertTrue(progress.review(data,self.ex[c.OFFER],dict(id=row["id"],op="skip",step=1),NOW+7))
        self.assertEqual([x["kind"]for x in c.pending(row)],["groceries"])


if __name__=="__main__":unittest.main(argv=["spoken"])
