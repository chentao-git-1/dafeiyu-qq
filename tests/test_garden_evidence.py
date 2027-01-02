"""Synthetic native field results and scoped watering promises, no city calls."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from astrbot_plugin_fishworld import commitments as c, core, growth_actions as fish, promise_progress as progress


NOW=1800000000


class GardenEvidence(unittest.TestCase):
    def setUp(self):
        self.state=dict(binding=dict(group_id="",umo="test:FriendMessage:1",sender_id="1",session_id="1",
            self_id="2",platform_id="test",message_type="FriendMessage"),key_hash="a"*64)

    def promise(self,text="我去浇水。"):
        steps=c.extract(text)
        self.assertTrue(c.create(self.state,3,steps,NOW,{"turn":text}))
        return steps[0]

    def test_receipt_needs_current_matching_result(self):
        for code,body in (
            ("pick-1","你从1号畦上次收获了白菜，这次还没成熟。"),
            ("pick-1","你从1号畦收获了白菜，这次还没成熟。"),
            ("pick-1","你从1号畦收获了白菜，实际没有收获。"),
            ("pick-1","你在1号畦预览了成熟后的效果：收获了白菜。"),
            ("pick-1","你从1号畦没能收获了白菜。"),
            ("pick-1","你从1号畦收获了 0 棵白菜。"),
            ("pick-1","你从1号畦收获了白菜×0。"),
            ("pick-1","你从1号畦收获了白菜（共 0 件）。"),
            ("pick-1","你从1号畦收获了白菜，操作失败，已回滚。"),
            ("pick-1","你从11号畦收获了1棵白菜。"),
            ("pick-1","你在1号畦种下了白菜，尚未成熟。"),
            ("pick-1","[E_RULE] 1号畦未成熟。\n你从1号畦摘了白菜。"),
            ("clear-1","你把1号畦的白菜拔掉了。"),
            ("weed","你把1号畦的白菜拔掉了。"),
            ("sow-1-spinach","你在2号畦种下了菠菜。"),
            ("water","你给1号畦上次浇了水，今天不用再浇。"),
            ("water","你给1号畦浇了水，实际没能浇水。"),
            ("water","你给1号畦施了肥。"),
            ("work","你给1号畦浇了水。"),
        ):
            with self.subTest(code=code,body=body):
                self.assertIsNone(fish.receipt_action("world_do",{"id":code},body))

    def test_partial_pick_only_records_activity(self):
        args={"id":"pick-1","count":5}
        raw="好的，你从 1 号畦摘了 2 棵白菜，剩余 3 棵还没成熟。"
        ledger=self.state["growth_actions"]=fish.bound_ledger(self.state,NOW)
        tag=fish.receipt_action("world_do",args,raw)
        self.assertEqual(tag,"harvest")
        self.assertTrue(fish.add_result(self.state,tag,NOW*1000))
        self.assertEqual(self.state["growth_actions"],dict(ledger,days={fish.day_at(NOW):{"harvest":NOW*1000}}))
        self.assertEqual(set(self.state),{"binding","key_hash","growth_actions"})
        self.assertEqual(fish.classify("done","收获：从1号畦收获了2棵白菜，剩下的尚未成熟。"),"harvest")
        self.assertEqual(fish.classify("done","收获：得到了 2 棵白菜。"),"harvest")

    def test_historical_and_notification_boundaries(self):
        self.assertIsNone(fish.historical_action("从1号畦上次收获了白菜，这次还没成熟。"))
        self.assertIsNone(fish.historical_action("在1号畦拔掉了白菜。"))
        self.assertEqual(fish.historical_action("给 2 号畦浇了水。"),"garden")
        self.assertEqual(fish.historical_action("从2号畦收了两棵白菜。"),"harvest")
        for text in ("收获：上次收获了菠菜，这次未成熟。","收获：得到了经验。","收获结束了",
                     "播种：准备种下了菠菜。","浇水：拔掉了白菜。","浇水：上次浇了水。"):
            self.assertIsNone(fish.classify("done",text),text)

    def test_valid_native_field_receipts(self):
        for code,body,tag in (
            ("seed-spinach","你在 2 号畦种下了菠菜。","planting"),
            ("sow-2-spinach","你在2号畦种下了菠菜。","planting"),
            ("sow-2-spinach","你在2号畦种下了菠菜，尚未成熟。","planting"),
            ("pick-2","你从2号畦收获了菠菜。","harvest"),
            ("pick-2","你从2号畦收获了菠菜×10，地里还剩0棵。","harvest"),
            ("pick-2","你从2号畦收获了菠菜，1号畦还未成熟。","harvest"),
            ("water","你给 2 畦地浇了水。","garden"),
            ("water","你给 2 号畦浇了水，还没成熟。","garden"),
            ("weed","你在2号畦拔掉了杂草。","garden"),
            ("bug","你给2号畦捉了3只虫。","garden"),
            ("fert-2","你给2号畦施了1袋农家肥。","garden"),
        ):
            self.assertEqual(fish.receipt_action("world_do",{"id":code},"好的，"+body),tag,code)

    def test_only_watering_completes_watering(self):
        self.promise()
        item=dict(kind="done",text="浇水完成了",t=(NOW+1)*1000)
        for text in ("施肥完成了","捉虫结束了","除草：拔掉了杂草。","播种：种下了菠菜。",
                     "浇水：拔掉了白菜。","浇水：上次浇了水。","浇水失败了","浇水结束了"):
            self.assertIsNone(progress.receive(self.state,[dict(item,text=text)],NOW+2),text)
        self.assertIsNone(progress.receive(self.state,[dict(item,**{"from":"peer"}),dict(item,t=(NOW-1)*1000)],NOW+2))
        changed=progress.receive(self.state,[item],NOW+2)
        self.assertTrue(changed)
        self.assertFalse(c.active(changed))

    def test_numbered_promise_needs_explicit_plot(self):
        self.promise("我去给1号畦浇水。")
        self.promise("我去给第11畦浇水。")
        item=dict(kind="done",text="浇水：你给11号畦浇了水。",t=(NOW+1)*1000)
        for text in ("浇水完成了","浇水：你给 2 畦地浇了水。","浇水：你给2号畦浇了水，1号畦尚未浇水。"):
            self.assertIsNone(progress.receive(self.state,[dict(item,text=text)],NOW+2),text)
        changed=progress.receive(self.state,[item],NOW+2)
        self.assertEqual([r["steps"][0]["text"] for r in c.active(changed)],["我去给1号畦浇水"])

    def test_count_and_identity_are_distinct(self):
        step=self.promise("我去给两畦地浇水。")
        self.assertFalse(c.matches_note({"steps":[step]},"给2号畦浇水"))
        for text in ("你给2号畦浇了水。","你给1畦地浇了水。"):
            self.assertFalse(progress.receipt(self.state,3,"world_do",{"id":"water"},text,NOW+1,"w"))
        self.assertTrue(progress.receipt(self.state,3,"world_do",{"id":"water"},"你给2畦地浇了水。",NOW+1,"w"))

    def test_cancel_only_the_requested_plot(self):
        first=self.promise("我去给1号畦浇水。")
        second=self.promise("我去给11号畦浇水。")
        data=c.scoped(self.state,3)
        self.assertTrue(c.retract(data,"我不去给第一畦浇水了。",NOW+1,{"turn":"cancel"}))
        self.assertEqual((first["status"],second["status"]),("skipped","open"))

    def test_restart_and_replay_do_not_pay_a_second_promise(self):
        self.promise("我去给一号畦浇水。")
        self.promise()
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"state.json"
            store=core.StateStore(path,NOW)
            store.data.update(self.state,cursor="start",growth_actions=fish.bound_ledger(self.state,NOW))
            weed=dict(kind="done",text="除草：拔掉了杂草。",t=(NOW+1)*1000)
            water=dict(kind="done",text="浇水：给 1 号畦浇了水。",t=(NOW+2)*1000)
            store.ingest(dict(cursor="a",items=[weed]),set(),NOW+1)
            self.assertEqual(len(c.active(store.data[c.KEY])),2)
            store.ingest(dict(cursor="b",items=[water]),set(),NOW+2)
            store=core.StateStore(path,NOW+3)
            store.ingest(dict(cursor="c",items=[water]),set(),NOW+3)
            pending=c.active(store.data[c.KEY])
            self.assertEqual([r["steps"][0]["text"] for r in pending],["我去浇水"])
            self.assertEqual(store.data["pending"],[])
            self.assertEqual(store.data["growth_actions"]["days"],{fish.day_at(NOW):{"garden":(NOW+1)*1000}})

    def test_instant_water_needs_its_own_scoped_proof(self):
        step=self.promise()
        raw="好的，你给 2 畦地浇了水。"
        def receive(code="water",text=raw,epoch=3):
            return progress.receipt(self.state,epoch,"world_do",{"id":code},text,NOW+1,"turn")
        self.assertFalse(receive("clear-1","你把1号畦的白菜拔掉了。"))
        self.assertFalse(receive("weed","你在1号畦拔掉了杂草。"))
        self.assertFalse(receive(text="[E_RULE] 不能浇水。\n"+raw))
        self.assertFalse(receive(epoch=4))
        self.assertEqual(step["status"],"open")
        self.assertTrue(receive())
        self.assertEqual(step["status"],"done")
        self.assertFalse(receive())


if __name__=="__main__":unittest.main(argv=["garden"])
