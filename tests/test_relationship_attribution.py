"""Private, synthetic relationship evidence through the normal delivery hooks."""
import unittest
import test_relationship_memory as rig
from dafeiyu.dialogue import qq_bonds,relationships


class DirectEvidence(unittest.TestCase):
    def test_direct_disclosure_not_inferred_from_relay(self):
        quote="我愿意听你讲完"
        for human in ("朋友说，我愿意听你讲完。","她告诉我，我愿意听你讲完。","他当时说我愿意听你讲完。",
                      "聊天记录：我愿意听你讲完。","“我愿意听你讲完”是她的话。","假如我愿意听你讲完，会怎样？",
                      "他转述了这句话。\n> 我愿意听你讲完"):
            with self.subTest(text=human):
                self.assertEqual(relationships.proposals(rig.note(quote),human),[])
                self.assertIsNone(qq_bonds.proposed(dict(信任="升",依据=quote,原因="我觉得好受一些"),human,rig.OWNER))
        for human in ("刚才是我误会了，我愿意听你讲完。","她说她很委屈。我愿意听你讲完。"):
            self.assertTrue(relationships.proposals(rig.note(quote),human))

    def test_someone_elses_mood_is_not_the_speakers_relationship_evidence(self):
        for human in ("我朋友最近很低落。","她今天有点难过。","小林说自己很委屈。"):
            self.assertEqual(relationships.proposals(rig.note(human),human),[])


class Delivery(unittest.IsolatedAsyncioTestCase):
    run_hooks=rig.NativeRelationships.run_hooks
    asyncSetUp=rig.NativeRelationships.asyncSetUp
    asyncTearDown=rig.NativeRelationships.asyncTearDown
    prepare=rig.NativeRelationships.prepare
    deliver=rig.NativeRelationships.deliver

    async def test_report_cannot_replace_a_real_clarification(self):
        e,_,reply=await self.prepare()
        await self.deliver(e,reply)
        store=self.plugin.relationship_store()
        original=store.current(rig.OWNER,rig.ORIGIN)[0]
        key=original["id"]
        change=dict(supersedes=key,expected_version=1,view="之前那次是我误会了")
        e,_,reply=await self.prepare("朋友说，我没有故意打断你。",changes={**change,"evidence":"我没有故意打断你"})
        await self.deliver(e,reply)
        self.assertEqual(store.current(rig.OWNER,rig.ORIGIN),[original])
        e,_,reply=await self.prepare("刚刚是网络断了，我没有故意打断你。",changes=change)
        await self.deliver(e,reply)
        rows=store.current(rig.OWNER,rig.ORIGIN)
        self.assertEqual([(r["version"],r["view"]) for r in rows],[(2,change["view"])])
        self.assertFalse(store.current(rig.FRIEND,"dafeiyu-qq:FriendMessage:"+rig.FRIEND))
        self.model.assert_not_awaited()
        e.send.assert_not_awaited()


if __name__=="__main__":unittest.main(argv=["relations"])
