"""Replay already-delivered topics at the next model choice, offline."""
import unittest
import test_recall_context as fixture
from dafeiyu.initiative import recall_context, spoken_memory
from dafeiyu.initiative.continuity import Said


class CurrentTopic(unittest.IsolatedAsyncioTestCase):
    choose = fixture.RecallContext.choose

    async def test_second_cast_is_still_free_to_share(self):
        sim = fixture.delivered.SpokenMemory()
        self.addCleanup(sim.doCleanups)
        await sim.asyncSetUp()
        await sim.share("已经甩了第一竿，浮漂在晃。")
        context = sim.view()
        self.assertIn("垂钓",context["对话上句"]["已提到"])
        fish = fixture.conversation("rod","鱼竿带上了吧",0)
        other = fixture.conversation("garden","菜园里可以种迷迭香",0)
        old = fixture.conversation("book","书店的照片很好看",4)
        packet,system = await self.choose([old,fish,other],fish,"第二竿换了只虾，这次我想多等会儿。",
                                          {"我的近况":{"已向爸爸分享":context}})
        self.assertEqual(packet["联想线索"],["garden"])
        self.assertEqual([r["id"] for r in packet["candidates"]],["rod","garden","book"])
        self.assertIn("上句已讲",system)
        await sim.share("第二竿挂了虾饵，这次等久一点。",mid=43,tag="world:next")
        self.assertIn("垂钓",sim.view()["对话上句"]["连续提到"])

    async def test_repeated_transition_is_distinct_from_an_old_memory(self):
        history = [Said(5-i,s,"private_api") for i,s in enumerate(
                   ["想到下次去海边","忽然想到可以去摆摊","想到周末去哪儿"])]
        style = recall_context.recent_style(history)
        self.assertEqual(style["其中用过回想语气"],0)
        self.assertEqual(style["另有几次用联想过渡"],3)
        self.assertEqual(recall_context.recent_style(history[:1]),{})
        self.assertEqual(recall_context.recent_style([Said(6,"昨天忽然想起那本书","voice"),*history])
                         ["其中用过回想语气"],1)
        self.assertTrue({"风吹在身上","手上的感觉"}.issubset(spoken_memory.topics("风一吹，手心都已经开始痒啦")))

    async def test_recent_reply_does_not_become_a_new_angle_under_a_different_id(self):
        scene = {"最近说过":[["12-21 14:45","主动语音","刚在小摊挑了一架红色纸风车。"]]}
        repeat = dict(fixture.conversation("same","那还挺有意思",0),tinglan_reply="选了红色的纸风车。")
        fresh = fixture.conversation("other","一起去看看海边的小螃蟹吧",0)
        packet,_ = await self.choose([repeat,fresh],fresh,"我有点好奇螃蟹会不会认得自己的洞。",
                                     {"我的近况":{"已向爸爸分享":scene}})
        self.assertEqual(packet["联想线索"],["other"])
        self.assertEqual(len(packet["candidates"]),2)
        self.assertEqual(packet["candidates"][0]["tinglan_reply"],repeat["tinglan_reply"])

    async def test_no_reply_required_for_another_topic(self):
        await fixture.delivered.FreeContact.test_independent_topics_still_continue_without_owner_reply(self)


if __name__ == "__main__":
    unittest.main(argv=["current_topic"])
