"""Synthetic FishWorld exchanges only."""
from unittest import IsolatedAsyncioTestCase, main

import test_peer_meetings as rig
from dafeiyu.life import personal
from data.plugins.dafeiyu_dialogue import handovers, peer_social, peer_dialogue, peer_turns


class Social(rig.PeerRig,IsolatedAsyncioTestCase):
    privacy_epoch=0

    def fold(self,*lines):
        return peer_social.threads([(i,int(own),peer_dialogue.classify(text))
                                    for i,(own,text) in enumerate(lines)])

    def test_first_person_and_evidence(self):
        for text in ("如果我下楼接你，就来得及。","她说「我给你留了一份」。","我下楼接你吗？",
                     "我没给你留菜。","到家说一声。","你让我来接你。","到家就说一声。",
                     "我没收到消息。","我给你留了个座位。","我去接你朋友。","别记我下楼接你。"):
            self.assertFalse(self.fold((True,text)),text)
        self.assertFalse(self.fold((False,"我这就下楼接你。")))
        offer=(True,"我这就下楼接你。")
        self.assertIn("接人",self.fold(offer))
        self.assertFalse(self.fold(offer,(False,"不用接我，我自己上去。")))
        self.assertFalse(self.fold(offer,(True,"我不去接你了。")))
        home=(True,"好，到家就说一声。")
        self.assertIn("报信",self.fold(home,(True,"我到码头了。")))
        self.assertFalse(self.fold(home,(True,"我到家啦！")))
        self.assertFalse(self.fold(home,(False,"不用报平安。")))

    def test_home_check_in_agrees_with_same_peer_summary(self):
        events=[(self.clock-60,0,peer_dialogue.classify("你到家记得说一声。")),
                (self.clock-50,1,peer_dialogue.classify("好，到家就说一声。")),
                (self.clock-40,1,peer_dialogue.classify("我到码头了。"))]
        state=peer_dialogue.summarize(events,self.clock)["说到哪了"]
        self.assertIn("尚不代表已到家",str(state))
        self.assertNotIn("未见答应",str(state))
        events.append((self.clock-30,0,peer_dialogue.classify("不用报平安。")))
        self.assertNotIn("报信",str(peer_dialogue.summarize(events,self.clock)))

    def test_gift_and_change_do_not_infer_delivery(self):
        food=(True,"我给你留了一碗。")
        self.assertIn("库存",str(self.fold(food)))
        self.assertFalse(self.fold(food,(True,"已经分完了。")))
        both=self.fold(food,(False,"花我收到了，面包还没收到。别专门跑一趟。"),
                       (True,"下次见面再给你，不专程跑一趟。"))
        self.assertIn("交接回执",str(both))
        self.assertIn("自己说过",str(both))
        self.assertFalse(self.fold(food,(False,"我收到了。")))
        self.assertIn("分别核对",str(self.fold(food,(False,"面包没收到。"),(False,"花我收到了。"))))

    async def test_parallel_threads_survive_rotation_and_respect_cutoff(self):
        rows=[self.row("19:30","我这就下楼接你，带着蓝雨伞。",True),
              self.row("19:31","好呀。"),self.row("19:32","风小了。",True),
              self.row("19:33","嗯。"),self.row("19:34","好，到家就说一声。",True,peer="9202"),
              self.row("19:35","去看海吗？",peer="9303")]
        await self.save(rows)
        e,req=await self.request("9303")
        ctx=e.get_extra(handovers.KEY)
        self.assertIn("同时惦记",req.system_prompt)
        notes={row["鱼友"]:str(row) for row in ctx["social_threads"]}
        self.assertEqual(set(notes),{"#9101","#9202"})
        self.assertIn("去接",notes["#9101"])
        self.assertNotIn("去接",notes["#9202"])
        self.assertNotIn("蓝雨伞",str(notes))
        self.assertNotIn("到家就说一声",req.system_prompt)
        with handovers.connection(self.plugin.root,ctx) as db:
            for changes in (dict(cutoff=rig.at("2026-11-30","19:35")),dict(scope="other"),dict(now=self.clock+14400)):
                other=dict(ctx,**changes)
                peer_turns.social_context(db,other,{})
                self.assertFalse(other["social_threads"])
        await self.save([self.row("19:40","我自己上去。"),self.row("19:42","到家啦！",True,peer="9202")])
        e,_=await self.request("9303")
        self.assertFalse(e.get_extra(handovers.KEY)["social_threads"])
        self.assertFalse(self.sent)

    async def test_pickup_clock_is_not_message_time_or_actual_arrival(self):
        await self.save([self.row("19:30","我还在忙，19:58 就下来接你。",True),
                         self.row("19:32","我先等你。"),self.row("19:34","好的。",peer="9202")])
        e,_=await self.request("9202")
        notes=e.get_extra(handovers.KEY)["social_threads"][0]
        self.assertEqual(notes["自己说的接人钟点，非到达证明"],"19:58")
        self.assertIn("19:30",notes["提过"][0]["发言时间"])
        self.assertNotIn("我还在忙",str(notes))
        await self.save([self.row("19:35","还得等等。"),self.row("19:36","嗯。",True)])
        e,_=await self.request("9202")
        self.assertNotIn("19:58",str(e.get_extra(handovers.KEY)["social_threads"]))

    async def test_same_minute_change_and_reunion_close_pickup(self):
        await self.save([self.row("19:30","我马上过去接你。",True),
                         self.row("19:30","我不去接你了。",True),
                         self.row("19:31","我这就去接你。",True,peer="9202")])
        e,_=await self.request("9101",nearby=["栖墨#9202"])
        self.assertFalse(e.get_extra(handovers.KEY)["social_threads"])
        await self.save([self.row("19:32","好久不见！",peer="9202",location="海边")])
        e,_=await self.request()
        self.assertFalse(e.get_extra(handovers.KEY)["social_threads"])

    async def test_no_private_data_or_failed_delivery_as_promises(self):
        await self.save([self.row("19:33","我马上过去接你。不要保存。",True),
                         self.row("19:36","我给你留一块。主人私聊说过。",True)])
        e,req=await self.request()
        await handovers.observe(self.plugin,e,req.func_tool.get_tool("world_say"),
                                {"fish":"栖墨#9101","text":"我这就去接你。"},"尚未发送")
        e,req=await self.request()
        self.assertNotIn("同时惦记",req.system_prompt)
        self.assertFalse(e.get_extra(handovers.KEY)["social_threads"])

    async def test_shared_days_ignore_one_sided_speech_and_other_ids(self):
        await self.save([self.row("17:00","风吹到这里了。",day="2026-11-27"),
                         self.row("17:01","我也感觉到了。",True,location="灯塔",day="2026-11-27"),
                         self.row("18:00","晚安。",True,day="2026-11-28"),
                         self.row("18:01","晚安。",peer="9202",day="2026-11-28"),
                         self.row("19:30","晚上好。"),self.row("19:31","在吗？",peer="9202")])
        e,req=await self.request()
        ctx=e.get_extra(handovers.KEY)
        self.assertEqual(ctx["peer_dialogues"]["9101"]["以往接触"],
                         {"以前双方都开口的天数":1,"其中有当面交谈":1})
        self.assertNotIn("风吹到这里",req.system_prompt)
        with handovers.connection(self.plugin.root,ctx) as db:
            self.assertIsNone(peer_turns.prior_contact(db,ctx,"9202"))
            self.assertIsNone(peer_turns.prior_contact(db,dict(ctx,cutoff=rig.at("2026-11-28","00:00")),"9101"))

    async def test_native_gift_is_scoped_and_never_implies_which_promise(self):
        await self.save([self.row("19:30","我给你留了一块。",True),
                         self.row("19:31","我给你留了一份。",True,peer="9202")])
        e,_=await self.request()
        ctx=e.get_extra(handovers.KEY)
        book=personal.Journal(self.plugin.root)
        book.start()
        with book.opened() as db:
            for peer,scope in (("9101",ctx["scope"]),("9202","other")):
                tag="栖墨#"+peer
                gift=personal.facts_from_world("world_say",{"fish":tag,"give":"花"},
                                               "你把花送给了"+tag+"。",self.clock-90)[0]
                personal.record_peer(db,scope,peer,gift)
                db.execute(personal.INSERT_MOMENT,(peer,"peer_gift","栖墨","送出礼物",gift["peer_key"],
                                                   gift["at"],peer,ctx["origin"]))
        e,req=await self.request()
        notes={r["鱼友"]:r for r in e.get_extra(handovers.KEY)["social_threads"]}
        self.assertIn("另核对",notes["#9101"]["赠礼回执"])
        self.assertNotIn("赠礼回执",notes["#9202"])
        self.assertNotIn("你把花送给了",req.system_prompt)

    async def test_tone_is_per_peer_and_rhythm_never_rewrites(self):
        await self.save([self.row("19:30","哈哈，接招！"),self.row("19:31","哈哈——认输啦～",True),
                         self.row("19:32","我有点难过。"),self.row("19:33","你好——晚上好～",True,peer="9202")])
        e,req=await self.request()
        ctx=e.get_extra(handovers.KEY)
        self.assertIn("当前分寸",str(ctx["peer_dialogues"]["9101"]))
        self.assertIn("破折号",req.system_prompt)
        self.assertIn("波浪尾音",req.system_prompt)
        other,_=await self.request("9202")
        self.assertNotIn("两人相邻发言",str(other.get_extra(handovers.KEY)["peer_dialogues"]["9202"]))
        self.assertFalse(self.sent)
        text="好——我陪你～"
        await self.say((e,req),text)
        self.assertEqual([r["text"] for r in self.sent],[text])


if __name__=="__main__":main()
