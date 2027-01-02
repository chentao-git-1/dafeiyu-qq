"""Dated, scoped social evidence without any real FishWorld or QQ traffic."""
import unittest
from test_peer_meetings import PeerRig,at
from data.plugins.dafeiyu_dialogue import dinner_guests,meeting_eta,meeting_memory as meetings,peer_plans,handovers
from data.plugins.dafeiyu_dialogue.meeting_terms import Places,appointment_time


class MealReplay(PeerRig,unittest.IsolatedAsyncioTestCase):
    def scene(self):
        yesterday="2026-11-29"
        return [
            self.row("16:01","明天晚上八点半来我家吃饭吧？",day=yesterday),
            self.row("16:02","明晚20:30在我家开饭，帮我给小舟带个话好吗？",day=yesterday),
            self.row("00:02","小舟那边问过了，明晚八点半去你家的事说了。",True),
            self.row("10:26","来。八点半我到，带点什么？",peer="9102",name="小舟"),
            self.row("10:27","好，八点半见！",True,peer="9102",name="小舟"),
            self.row("10:28","听澜，今晚八点半见！"),
            self.row("10:29","成，就今晚八点半，我空着肚子来。",True),
        ]

    async def test_midnight_and_private_wake(self):
        items=await self.save(self.scene())
        due=at("2026-11-30","20:30")
        active=[x for x in items if x["status"]==meetings.ACTIVE and x["peer"]=="9101"]
        self.assertEqual([(x["due"],x["place"])for x in active],[(due,"对方家")])
        e,q=await self.request(peer=None)
        packet=e.get_extra(handovers.KEY)["peer_meals"][0]
        self.assertEqual(packet["饭约"],"2026-11-30 20:30")
        self.assertEqual(packet["转告日期有出入"],["小舟#9102"])
        self.assertIn("赴宴与转告",q.system_prompt)
        self.assertNotIn("带点什么",q.system_prompt)
        self.assertEqual(self.sent,[])
        await self.save([self.row("19:35","补一句，是今天晚上八点半吃饭。",True,peer="9102",name="小舟")])
        e,_=await self.request(peer=None)
        self.assertNotIn("转告日期有出入",e.get_extra(handovers.KEY)["peer_meals"][0])
        e,q=await self.request(peer=None)
        self.assertNotIn("转告日期有出入",q.system_prompt)
        self.assertEqual(self.sent,[])

    async def test_no_leak_on_new_binding_and_no_homonym(self):
        await self.save(self.scene()+[self.row("12:03","明晚八点见。",peer="9103",name="小舟")])
        _,q=await self.request(peer=None)
        self.assertNotIn("转告日期有出入",q.system_prompt)
        self.state["key_hash"]="different-binding"
        _,q=await self.request(peer=None)
        self.assertNotIn("赴宴与转告",q.system_prompt)

    def test_forwarded_words_only_and_expiry(self):
        host,request=self.scene()[:2]
        groups={"9101":[host,request],"9102":[self.row("00:03","栖墨托我带话，明晚八点半去她家吃饭。",True,peer="9102",name="小舟")]}
        self.assertEqual(peer_plans.notices(groups,[],self.clock)[0]["转告日期有出入"],["小舟#9102"])
        self.assertFalse(peer_plans.notices(groups,[],at("2026-11-30","20:31")))
        groups["9102"].append(self.row("12:00","今晚八点半见吗？",peer="9102",name="小舟"))
        self.assertIn("转告日期有出入",peer_plans.notices(groups,[],self.clock)[0])
        groups["9101"].append(self.row("16:00","今晚的饭局取消。"))
        self.assertFalse(peer_plans.notices(groups,[],self.clock))

    def test_cross_midnight_correction_and_unrelated_ack(self):
        self.assertEqual(peer_plans.stated_day("刚才说错了，今晚八点半，不是明晚。",self.clock).isoformat(),"2026-11-30")
        due=at("2026-11-30","20:30")
        self.assertFalse(peer_plans.resolved([self.row("15:26","已经知道了，别再说房租了。")],0,due))
        self.assertFalse(peer_plans.resolved([self.row("15:26","今晚八点半见吗？")],0,due))
        self.assertTrue(peer_plans.resolved([self.row("15:26","说错了，是今晚，不是明晚。",True)],0,due))
        self.assertFalse(peer_plans.resolved([self.row("15:26","明晚八点半见！")],0,due))

    def test_relay_closure_must_fit_the_original_meal(self):
        due=at("2026-12-01","20:30")
        for words in ("今天午饭不去了。","今晚八点半的饭局取消。","明天午饭不去了。",
                      "明晚七点的晚餐取消。","11月30日的晚饭已经说清了。","2026-11-30 晚饭取消。",
                      "2月30日的晚饭取消。","明晚八点半的晚饭取消吗？","明晚七点我去吃饭。"):
            self.assertFalse(peer_plans.resolved([self.row("10:00",words)],0,due),words)
        for words in ("明晚八点半的饭局取消。","明天晚餐不去了。","12月1日晚饭已经说清了。",
                      "我说错了，是明晚八点半，不是今晚。"):
            self.assertTrue(peer_plans.resolved([self.row("10:00",words)],0,due),words)
        early=at("2026-12-01","16:30")
        self.assertTrue(peer_plans.resolved([self.row("10:00","明天16:30的晚饭取消。")],0,early))

    async def test_other_guest_and_another_meal_cannot_retire_a_relay(self):
        await self.save(self.scene()+[
            self.row("11:00","今晚八点半的饭局取消。",peer="9103",name="小溪"),
            self.row("11:01","明晚八点半的饭局取消。",peer="9102",name="小舟"),
            self.row("11:02","今天午饭不去了。",peer="9102",name="小舟")])
        e,_=await self.request(peer=None)
        self.assertEqual(e.get_extra(handovers.KEY)["peer_meals"][0]["转告日期有出入"],["小舟#9102"])
        await self.save([self.row("11:03","今晚八点半的晚饭不去了。",peer="9102",name="小舟")])
        e,_=await self.request(peer=None)
        self.assertNotIn("转告日期有出入",e.get_extra(handovers.KEY)["peer_meals"][0])
        self.assertFalse(self.sent)

    async def test_host_cancels_a_different_date_then_moves_the_actual_dinner(self):
        items=await self.save(self.scene()+[self.row("10:57","明晚八点半的饭局取消。"),
                                           self.row("10:58","明晚八点半不去了。"),
                                           self.row("10:59","今天午饭改到下午一点。")])
        self.assertTrue(any(i["peer"]=="9101" and i["status"]==meetings.ACTIVE
                            and i["due"]==at("2026-11-30","20:30") for i in items))
        e,_=await self.request(peer=None)
        self.assertEqual(e.get_extra(handovers.KEY)["peer_meals"][0]["转告日期有出入"],["小舟#9102"])
        moved=await self.save([self.row("11:01","今晚的饭局改到明晚七点。"),
                               self.row("11:02","好，明晚七点见。",True)])
        self.assertEqual([(i["status"],i["due"]) for i in moved if i["peer"]=="9101"],
                         [("已改约",at("2026-11-30","20:30")),(meetings.ACTIVE,at("2026-12-01","19:00"))])
        e,_=await self.request(peer=None)
        self.assertFalse(e.get_extra(handovers.KEY)["peer_meals"])
        self.assertFalse(self.sent)

    def test_current_agreement_has_priority_but_history_is_still_available(self):
        rows=[self.row("17:00","今晚八点图书馆门口见？",day="2026-11-29"),
              self.row("17:01","好，八点图书馆门口见。",True,day="2026-11-29"),
              self.row("16:30","今晚八点半茶馆门口见？"),self.row("16:31","好，今晚八点半茶馆门口见。",True)]
        items=meetings.project(rows)
        self.assertEqual(meetings.select(items,"和栖墨有约吗",self.clock)["约定时间"],"11-30 20:30")
        self.assertEqual(meetings.select(items,"昨天和栖墨有约吗",self.clock)["约定时间"],"11-29 20:00")


    async def test_actual_hosting_retires_only_verified_meeting_and_relay(self):
        self.privacy_epoch=0
        await self.save(self.scene())
        self.moment("20:05")
        await self.save([self.row("19:54","听澜，进来坐，蛋糕先放桌上。",location="小屋"),
                         self.row("19:55","我带了蛋糕，先坐一会儿。",True,location="小屋")])
        e,_=await self.request(peer=None)
        c=e.get_extra(handovers.KEY)
        self.assertFalse(e.get_extra(handovers.DUE))
        self.assertEqual(c["peer_meals"][0]["转告日期有出入"],["小舟#9102"])
        self.assertIn("当面",c["peer_meals"][0]["状态"])
        await self.save([self.row("19:53","我到门口了。",peer="9102",name="小舟",location="小屋"),
                         self.row("19:53","我们一起上去吧。",True,peer="9102",name="小舟",location="小屋")])
        self.moment("20:22")
        e,_=await self.request(peer=None)
        c=e.get_extra(handovers.KEY)
        self.assertFalse(e.get_extra(handovers.DUE))
        self.assertFalse(c["peer_meals"])
        with handovers.connection(self.plugin.root,c)as db:
            items=meetings.all_items(db,c)
            self.assertEqual(meetings.select(items,"今晚有约吗",self.clock)["状态"],"已有当面见面的记录")
        self.assertFalse(self.sent)

    async def test_early_unrelated_contact_or_only_a_message_cannot_prove_arrival(self):
        self.privacy_epoch=0
        await self.save(self.scene()+[
            self.row("11:05","来坐，蛋糕给你留着。",location="小屋"),self.row("11:06","我坐下了。",True,location="小屋"),
            self.row("19:30","我在门口等。",location="书店"),self.row("19:31","我也在门口。",True,location="书店"),
            self.row("19:36","进来坐，蛋糕还在桌上。")])
        self.moment("20:24")
        e,_=await self.request(peer=None)
        self.assertEqual(e.get_extra(handovers.DUE)[0]["约定时间"],"11-30 20:30")
        self.assertIn("转告日期有出入",e.get_extra(handovers.KEY)["peer_meals"][0])

    def test_bell_is_a_receipt_not_a_limit(self):
        from types import SimpleNamespace
        mem=SimpleNamespace()
        menu="能做：bench · ring-123 · ring-456"
        args={"id":"ring-123"}
        peer_plans.door_result(mem,"world_do",args,"好的，你按了栖墨家的门铃。开不开门要等一会儿。",self.clock)
        self.assertIn("是否开门",peer_plans.doorstep(mem,menu,self.clock)["上次结果"])
        self.assertNotIn("上次结果",peer_plans.doorstep(mem,"能做：ring-456",self.clock))
        self.assertFalse(peer_plans.doorstep(mem,"> 能做：ring-123",self.clock))
        peer_plans.door_result(mem,"world_do",args,"[E_RULE] 刚按过栖墨家的门铃，等一会儿",self.clock+10)
        self.assertIn("没有再按成功",peer_plans.doorstep(mem,menu,self.clock+15)["上次结果"])
        peer_plans.door_result(mem,"world_go",{},"好的。出发",self.clock+15)
        self.assertNotIn("上次结果",peer_plans.doorstep(mem,menu,self.clock+16))
        self.assertEqual(args,{"id":"ring-123"})

    def test_names_aliases_and_real_places(self):
        m=Places([("a","听澜·码头"),("b","小舟·自习室"),("c","茶馆")])
        self.assertFalse(m.spoken("听澜，今晚八点见"))
        self.assertFalse(m.spoken("小舟，今晚八点见",names=("小舟",)))
        self.assertEqual(m.spoken("听澜，来茶馆见面"),"茶馆")
        self.assertEqual(m.spoken("听澜，去听澜·码头见面"),"听澜·码头")
        self.assertFalse(m.spoken("我正往茶馆去，十二点见！"))

    def test_only_explicit_service_change_moves_one_dinner(self):
        def make(rows):
            return [dict(row,id=i) for i,row in enumerate(rows)]
        rows=make([self.row("08:00","今晚六点来我家吃饭吧？",True),self.row("08:01","好呀！"),
                   self.row("09:00","好，那就下午 5 点那场，我记下了。",True),
                   self.row("09:10","好，下午五点见！")])
        meals=dinner_guests.attendance(rows)
        self.assertEqual([d["status"] for d in meals],["已改约","已约好"])
        self.assertEqual(list(dinner_guests.roster(meals)),[at("2026-11-30","17:00")])
        self.assertEqual([x["due"]for x in meetings.project(rows)if x["status"]==meetings.ACTIVE],[at("2026-11-30","17:00")])
        self.assertFalse([x for x in meetings.project(rows[:3]) if x["status"]==meetings.ACTIVE])
        for unrelated in ("下午五点去钓鱼。","另外下午五点那场也来吧。","开饭改到五点可以吗？"):
            data=make(rows[:2]+[self.row("09:00",unrelated,True)])
            self.assertEqual(dinner_guests.attendance(data)[0]["status"],"已约好")

    def test_midday_change_and_multiple_independent_events(self):
        rows=[self.row("08:00","中午十二点来我家吃饭吧？",True),self.row("08:01","行！"),
              self.row("09:05","开饭改到十二点半啦。",True),self.row("09:06","收到，十二点半开饭。")]
        meals=dinner_guests.attendance(rows)
        self.assertEqual([d["status"] for d in meals],["已改约","已约好"])
        self.assertEqual(meals[-1]["due"],at("2026-11-30","12:30"))
        more=rows[:2]+[self.row("09:30","明晚七点来我家吃饭吧？",True)]
        self.assertEqual(len(dinner_guests.roster(dinner_guests.attendance(more))),2)

    def test_clock_strike_report_and_genuine_eta(self):
        for words in ("十二点半到啦——开饭！","五点一到就开席啦","五点到了","她说来，六点半到，还问要带什么。",
                      "我明早也去，七点半前就到柜台。","你五点到正好开饭～"):
            self.assertIsNone(meeting_eta.promised(words,self.clock),words)
        for words in ("我五点到门口。","我十分钟内到。","她说来，我六点半到。","六点半到门口"):
            self.assertIsNotNone(meeting_eta.promised(words,self.clock),words)
        self.assertEqual(appointment_time("下午 5 点见",self.clock),at("2026-11-30","17:00"))


if __name__=="__main__":unittest.main()
