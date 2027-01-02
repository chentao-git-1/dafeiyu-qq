"""One small offline replay set for the Dec 25-26 incidents. No live providers."""
from types import SimpleNamespace as NS
import json
import unittest

import test_world_action_checks as scenario
from data.plugins.dafeiyu_dialogue import action_continuity as flow, owner_orders, world_activity
from data.plugins.astrbot_plugin_fishworld import city_overview as city
from dafeiyu.dialogue import free_expression as words, prompt_cache
from dafeiyu.initiative import continuity, stickers
from dafeiyu.world.action_checks import Conditions
from dafeiyu.world.wardrobe import Wardrobe


class Dec26(unittest.IsolatedAsyncioTestCase):
    turn = scenario.Replay.turn
    call = scenario.Replay.call
    snapshot = scenario.Replay.snapshot
    transport = scenario.Replay.transport
    setUp = scenario.Replay.setUp

    async def test_duplicate_toggle_then_voluntary_removal(self):
        private = self.turn("记得多穿点", auto=False)
        world = self.turn()
        self.results=["好的，你戴上了燕麦色粗针织围巾。在外面挡风保暖。","好的，你摘下了燕麦色粗针织围巾，装进包里。"]
        await self.call(*private,"world_update",outfit="acc-scarf-oat",accessory_goal="wear")
        self.clock+=1.365
        again=await self.call(*world,"world_update",outfit="acc-scarf-oat")
        self.assertTrue(flow.is_local(again))
        self.assertEqual(self.writes,[("world_update",{"outfit":"acc-scarf-oat"})])
        await self.call(*self.turn(),"world_update",outfit="acc-scarf-oat",accessory_goal="remove")
        self.assertEqual(len(self.writes),2)
        corrected=flow.verified_outfit(self.plugin,private[0],"棉服和围巾也捂严实了。")
        self.assertIn("摘下",words.plain(corrected))

    async def test_hat_replacement_preserves_other_slots_and_does_not_toggle_back(self):
        first, second = "xmas-hat", "xmas-hat-antler"
        self.results = ["你戴上了圣诞帽。", "你围上了燕麦色粗针织围巾。", "你戴上了鹿角毛线帽。"]
        for code in (first, "acc-scarf-oat", second):
            await self.call(*self.turn(), "world_update", outfit=code, accessory_goal="wear")
            self.clock += 1
        event, request = self.turn()
        wardrobe = event.get_extra(flow.KEY)["memory"].wardrobe
        self.assertIs(wardrobe.state(first, self.clock), False)
        self.assertIs(wardrobe.state(second, self.clock), True)
        self.assertIs(wardrobe.state("acc-scarf-oat", self.clock), True)
        self.assertIsNone(wardrobe.contradiction("我戴着鹿角毛线帽", 0, self.clock))
        self.assertIsNone(wardrobe.contradiction("我摘下了圣诞帽", 0, self.clock))
        for code, goal in ((first, "remove"), (second, "wear")):
            self.assertTrue(flow.is_local(await self.call(event, request, "world_update", outfit=code, accessory_goal=goal)))
        self.assertEqual(len(self.writes), 3)
        self.results = ["你戴上了圣诞帽。"]
        await self.call(*self.turn(), "world_update", outfit=first, accessory_goal="wear")
        self.assertIs(wardrobe.state(second, self.clock), False)
        self.assertIs(wardrobe.state(first, self.clock), True)

    async def test_wardrobe_receipt_direction_and_newer_observation(self):
        w = Wardrobe()
        for text in ("你没穿上厚外套。", "你穿上了厚外套吗？", "你穿上了厚外套失败了。"):
            w.record("wear-coat", text, 1, 100)
            self.assertFalse(w.check({}, "wear-coat", "", 101), text)
        w.record("wear-coat", "好的，你已经穿上了厚外套。", 2, 102)
        self.assertTrue(w.check({}, "wear-coat", "", 103))
        w.record("acc-red", "你围上了红围巾。", 3, 104)
        w.record("acc-blue", "你围上了蓝围巾。", 4, 105)
        w.record("acc-red", "你围上了红围巾。", 3, 104)
        self.assertIs(w.state("acc-red", 106), False)
        self.assertIsNone(w.contradiction("我戴着蓝围巾", 0, 106))
        self.assertIsNone(w.contradiction("我摘下了红围巾", 0, 106))
        w.snapshot("12-31 周四 08:55 · 雪\n你在：家\n配饰：戴着：红围巾", 107)
        self.assertIs(w.state("acc-red", 108), True)
        self.assertIs(w.state("acc-blue", 108), False)
        w.record("acc-green", "你围上了绿围巾。", 5, 109)
        self.assertIs(w.state("acc-red", 110), False)
        self.assertIs(w.state("acc-blue", 110), False)
        self.assertIs(w.state("acc-green", 110), True)

    async def test_quoted_plan_and_eta(self):
        self.assertFalse(owner_orders.trip_instruction("不用去，会发信息通知你的",False)[0])
        self.assertTrue(owner_orders.trip_instruction("现在不用去",False)[0])
        self.assertTrue(owner_orders.trip_instruction("取消行程",False)[0])
        class Local:
            def metered_provider(self,*args):return self
            async def text_chat(self,**kwargs):raise ValueError("unavailable")
        desc="去集西菜园的路上（准备出发），16:51 到"
        body="好，"+words.fact("当前位置",desc,desc)+"。16:51 到\n去看看香菜～"
        out=await words.compose(Local(),None,body,provider=Local())
        self.assertNotIn(" · ",out)
        self.assertEqual(out.count("16:51"),1)
        self.assertIn("去看看香菜",out)
        self.assertIn("准备出发",out)

    async def test_pack_multi_and_stop_at_insufficient_stock(self):
        turn=self.turn("带上钓具",auto=False,body=self.snapshot(place="家"))
        self.profile="听澜#42\n钱包：324 贝\n东西：竹竿 rod-bamboo 1 根（家里放着 1 根）、折叠钓凳 fish-stool 1 张（家里放着 1 张）\n—— 现在 08:55 · 在家"
        self.results=["好的，你带上了 1 根竹竿。","[E_RULE] 暂时没有折叠钓凳"]
        result=await self.call(*turn,"world_do",id="carry-rod-bamboo",also_carry=[{"id":"carry-fish-stool"},{"id":"carry-bait-plain"}])
        self.assertEqual([r[1]["id"] for r in self.writes],["carry-rod-bamboo","carry-fish-stool"])
        self.assertIn("暂时没有",flow.raw_text(result))
        self.assertIn("竹竿",flow.raw_text(result))
        self.assertEqual(self.reads.count("world_profile"),1)
        self.assertTrue(flow.is_local(await self.call(*turn,"world_do",id="carry-a",also_carry=[{"id":"sell-1"}])))
        self.assertEqual(len(self.writes),2)

    async def test_checked_conditions(self):
        wardrobe="衣柜（30 格放了 15 格；world_update 填 outfit 换衣服）：\n· 灰毛衣 wear-knit —— 厚（在洗衣机里）\n"
        turn=self.turn(body=self.snapshot(extra=wardrobe))
        self.assertTrue(flow.is_local(await self.call(*turn,"world_update",outfit="wear-knit+wear-shoes")))
        c=Conditions()
        c.rejected("world_do",{"id":"pick-2"},"[E_RULE] 2 号畦的香菜还没熟",self.clock)
        self.assertTrue(c.check("world_do",{"id":"sell-2"},self.clock+2))
        self.assertFalse(c.check("world_do",{"id":"sell-3"},self.clock+2))
        c.rejected("world_do",{"id":"cook-soup"},"[E_RULE] 做汤要砂锅",self.clock)
        self.assertTrue(c.check("world_do",{"id":"cook-soup"},self.clock+3))
        c.success("world_do",{"id":"clay-pot"},"你买了 1 只砂锅，花了 67 贝。",self.clock+4)
        self.assertFalse(c.check("world_do",{"id":"cook-soup"},self.clock+5))

    async def test_owner_choice_and_receipt_race(self):
        def event(wake=False):
            values={stickers.READY:True,"dafeiyu_context_epoch":4}
            if wake:values.update(fishworld_wake_id="test",dafeiyu_world_activity={"auto":True})
            return NS(get_extra=values.get,set_extra=values.__setitem__,unified_msg_origin=continuity.ORIGIN)
        private=event()
        def parse(ev,**extras):
            return world_activity.parse_scoped(ev,json.dumps(dict(focus=["social"],expression="happy",reply="好呀",claims=[],learning={},**extras),ensure_ascii=False))
        parse(private,meme="抱抱")
        self.assertEqual(private.get_extra(stickers.CHOICE),"抱抱")
        for kw in ({},{"meme":"不发"},{"meme":"../image"}):
            parse(private,**kw)
            self.assertFalse(private.get_extra(stickers.CHOICE))
        messages=[dict(role="system",content="QQ<!-- meme_manager_prompt:start -->"+stickers.HINT+
                  "\n<!-- BEGIN_DAFEIYU_OWNER_CONTACT_BUDGET -->\n{}\n<!-- END_DAFEIYU_OWNER_CONTACT_BUDGET -->"),
                  dict(role="user",content="回来啦")]
        prompt_cache.project_turn_data(messages,"QQ",private_chat=True,private_input=("回来啦",""),cache_window=True)
        self.assertIn('"meme"',messages[0]["content"])
        self.assertIn('meme 与 reply 并列',messages[-1]["content"])
        self.assertTrue(messages[-1]["content"].endswith("回来啦"))
        w=event(True)
        continuity.follow_receipts(w,[])
        continuity.delivered(private,"owner_reply",[dict(kind="reply",text="我先去浪花汉堡上工，10:33 到")])
        old=continuity.share_history(w)
        text="骑车往浪花汉堡去，10:33 到。菜园那边今天的活做完了。"
        self.assertEqual(continuity.keep_new_clauses(text,old,self.clock),"菜园那边今天的活做完了。")
        other=text.replace("10:33","10:38")
        self.assertEqual(continuity.keep_new_clauses(other,old,self.clock),other)
        short=text.split("。")[0]
        self.assertEqual(continuity.keep_new_clauses(short,old,self.clock),short)
        idea="我忽然觉得今天的风真舒服。"
        choice={"share":"chat","alternate":idea}
        for expected in (short,idea):
            draft=world_activity.parse_scoped(w,json.dumps(dict(focus=["social"],expression="happy",reply=short,
                claims=[],learning={},fishworld=choice),ensure_ascii=False))
            self.assertEqual(world_activity.choose_alternate(w,draft,old,self.clock).reply,expected)
            choice["if_covered"]="alternate"

    async def test_city_cursor_and_received_speech(self):
        raw=f"{self.start:%m-%d} 周三 08:55 · 晴\n你在：家\n身体：很好\n钱包：25 贝\n\n在这里能做（world_do）：\n· 看书 read\n—— 现在 08:55 · 在家 · after: a.1"
        b=city.sections(raw)
        delta="08:55 事件：窗外起风了\n小鱼#123（消息，今天 08:55）：\n> 晚上见\n能做：read · rest\n—— 现在 08:55 · 在家 · after: b.2"
        output,state,_=city.merge(b,delta,self.start)
        self.assertEqual(output.count("晚上见"),1)
        self.assertNotIn("晚上见",str(state))
        self.assertIsNone(city.merge(b,delta.replace("窗外起风了","窗外起风了\n无法识别的行"),self.start))
        self.assertIsNone(city.merge(b,delta.replace("· 在家","· 在码头"),self.start))
        self.assertTrue(city.current_page("（after 是 07:09 的，隔了半小时以上，下面是现在的样子）\n"+raw,self.start))


if __name__=="__main__":
    unittest.main()
