"""Synthetic local Dec 31/Jan 1 messages through archive, receipts and prompt preparation."""
import json
from unittest import IsolatedAsyncioTestCase, main

import test_peer_meetings as rig
from data.plugins.dafeiyu_dialogue import handovers


OFFER="明天 00:20 图书馆门口见，一起喝茶吗？"
YES="好，明天 00:20 图书馆门口见。"
WAIT="我在图书馆门口等你。"
CANCEL="今天图书馆门口的约取消了。"


class NewYear(rig.PeerRig,IsolatedAsyncioTestCase):
    privacy_epoch=0

    def freeze(self,day,clock):
        self.world.clock=clock
        self.clock=rig.at(day,clock)+4

    async def archive(self,peer,*lines):
        self.freeze("2027-01-01","00:08")
        rows=[self.row(t,text,own,peer,day="2026-12-31" if t.startswith("23") else "2027-01-01")
              for t,own,text in lines]
        return await self.save(rows)

    async def entry(self,peer="9101",*,idle=False):
        _,req=await self.request(None if idle else peer)
        begin="<!-- BEGIN_DAFEIYU_PEER_DIALOGUE -->\n"
        if begin not in req.system_prompt:return {}
        packet=json.loads(req.system_prompt.split(begin)[1].split("\n<!-- END_")[0])
        return next((row for row in packet.get("往来",[]) if row["鱼友"].endswith("#"+peer)),{})

    async def test_silence_self_reply_and_same_name_are_not_acceptance(self):
        await self.archive("9101",("23:54",True,OFFER))
        await self.archive("9202",("00:01",False,"好，今天 00:20 图书馆门口见。"))
        for peer in ("9101","9202"):
            entry=await self.entry(peer)
            self.assertNotIn("约见进展",entry)
            self.assertNotIn("双方约的时间",entry)
        await self.archive("9101",("23:55",True,YES))
        self.assertNotIn("双方约的地点",await self.entry())
        await self.archive("9303",("23:54",True,"一起喝茶吗？"))
        self.assertEqual((await self.entry("9303"))["这段往来"]["随口邀约"]["进展"],"仅见提议")
        self.assertFalse(self.sent)

    async def test_receipt_then_response_across_midnight(self):
        for i,raw in enumerate(("", "消息未送达。","尚未确认送达。","未确认送达","请求超时，结果未明",
                                "[E_RULE] 发送失败","已说出，栖墨#9202现在就能听到。","消息已送到。")):
            with self.subTest(receipt=raw):
                peer=str(8100+i)
                self.freeze("2026-12-31","23:54")
                e,req=await self.request(peer)
                await handovers.observe(self.plugin,e,req.func_tool.get_tool("world_say"),
                                        {"fish":"栖墨#"+peer,"text":OFFER},raw)
                self.assertNotIn("双方约的时间",await self.entry(peer))
                await self.archive(peer,("00:02",False,"好，今天 00:20 图书馆门口见。"))
                entry=await self.entry(peer)
                if raw=="消息已送到。":
                    self.assertEqual(entry["约见进展"]["依据"],"双方约好")
                    self.assertEqual(entry["双方约的时间"],"01-01 00:20")
                else:
                    self.assertNotIn("约见进展",entry)
                    self.assertNotIn("双方约的地点",entry)
                    self.assertNotIn(OFFER,str(entry))
        self.assertFalse(self.sent)

    async def test_cancelled_wait_is_not_an_idle_reason_after_midnight(self):
        lines=[("23:54",True,OFFER),("23:55",False,YES),("23:59",False,WAIT)]
        await self.archive("9101",*lines)
        self.assertIn("等待的来由",await self.entry(idle=True))
        await self.archive("9101",*lines,("00:02",False,CANCEL))
        entry=await self.entry()
        self.assertEqual(entry["约见进展"]["依据"],"已取消")
        self.assertNotIn("双方约的时间",entry)
        self.assertNotIn("等待的来由",entry)
        self.assertFalse(await self.entry(idle=True))
        self.assertFalse(self.sent)

    async def test_only_the_cancelled_wait_ends(self):
        for i,(wait,cancel,keep) in enumerate(((WAIT,CANCEL,False),("我在灯塔等你。",CANCEL,True),
                                              (WAIT,"明天的约取消了。",True),(WAIT,"取消见面。",False))):
            with self.subTest(wait=wait,cancel=cancel):
                peer=str(7100+i)
                await self.archive(peer,("23:54",True,OFFER),("23:55",False,YES),
                                   ("00:01",False,wait),("00:02",False,cancel))
                entry=await self.entry(peer)
                self.assertEqual("等待的来由" in entry,keep)
        await self.archive("7100",("00:03",False,"我还在图书馆门口等你。"))
        self.assertEqual((await self.entry("7100"))["等待的来由"]["鱼友当时说"]["时间"],"01-01 00:03")

    async def test_another_agreement_at_the_same_venue_is_not_discarded(self):
        await self.archive("9101",("23:54",True,OFFER),("23:55",False,YES),
                           ("23:56",True,"明天 00:40 图书馆门口见吗？"),
                           ("23:57",False,"好，明天 00:40 图书馆门口见。"),
                           ("00:01",False,WAIT),("00:02",False,"今天 00:40 图书馆门口的约取消了。"))
        entry=await self.entry()
        self.assertIn("等待的来由",entry)
        self.assertEqual(entry["双方约的时间"],"01-01 00:20")

    async def test_unconfirmed_cancellation_and_same_minute_replay(self):
        await self.archive("9101",("23:54",True,OFFER),("23:55",False,YES),("00:01",False,WAIT))
        e,req=await self.request()
        await handovers.observe(self.plugin,e,req.func_tool.get_tool("world_say"),
                                {"fish":"栖墨#9101","text":CANCEL},"尚未确认送达。")
        entry=await self.entry()
        self.assertEqual(entry["约见进展"]["依据"],"双方约好")
        self.assertIn("等待的来由",entry)
        later="我还在图书馆门口等你。"
        for i in range(2):
            await self.archive("9101",("00:02",False,CANCEL),("00:02",False,later))
            entry=await self.entry()
            self.assertEqual(entry["约见进展"]["依据"],"已取消")
            self.assertEqual(entry["等待的来由"]["鱼友当时说"]["原话"],later)
        self.assertFalse(self.sent)

    async def test_previous_day_refers_to_when_we_agreed(self):
        for i,(text,closed) in enumerate((("昨天说好的图书馆见面取消了。",True),
                                         ("昨晚约好的图书馆门口见面取消了。",True),
                                         ("昨天说好的灯塔见面取消了。",False),
                                         ("昨天说好的图书馆见面取消了吗？",False),
                                         ("她说「昨天说好的图书馆见面取消了。」",False))):
            with self.subTest(text=text):
                peer=str(5500+i)
                items=await self.archive(peer,("23:54",True,OFFER),("23:55",False,YES),
                                         ("00:01",False,WAIT),("00:02",False,text))
                self.assertEqual([x["status"] for x in items if x["peer"]==peer],
                                 ["已取消" if closed else "已约好"])
                entry=await self.entry(peer)
                self.assertEqual(entry["约见进展"]["依据"],"已取消" if closed else "双方约好")
                self.assertEqual("双方约的地点" in entry,not closed)
                self.assertEqual("等待的来由" in entry,not closed)
        await self.archive("9101",("00:01",True,"今天 00:20 图书馆门口见吗？"),
                           ("00:02",False,"好，今天 00:20 图书馆门口见。"),
                           ("00:03",False,"昨天说好的图书馆见面取消了。"))
        self.assertEqual((await self.entry())["双方约的时间"],"01-01 00:20")

    async def test_previous_day_requires_one_match_and_does_not_reopen_on_arrival(self):
        lines=[("23:54",True,OFFER),("23:55",False,YES)]
        cancel=("00:02",False,"昨天说好的图书馆见面取消了。")
        items=await self.archive("9101",*lines,("23:56",True,"明天 00:40 图书馆门口见吗？"),
                                 ("23:57",False,"好，明天 00:40 图书馆门口见。"),cancel)
        self.assertEqual([x["status"] for x in items],["已约好","已约好"])
        await self.archive("9202",*lines)
        start=rig.at("2027-01-01","00:00")
        plan=dict(title="去图书馆找栖墨#9202",intent="一起看书",opened=start,until=start+1800)
        self.place="图书馆"
        before,_=await self.request(None,plans=[plan],nearby=["栖墨#9202"])
        self.assertIn("9202",before.get_extra(handovers.KEY)["onsite_agreements"])
        self.freeze("2027-01-01","00:10")
        await self.save([self.row("00:09",cancel[2],peer="9202",day="2027-01-01")])
        after,_=await self.request(None,plans=[plan],nearby=["栖墨#9202"])
        ctx=after.get_extra(handovers.KEY)
        self.assertNotIn("9202",ctx["onsite_agreements"])
        self.assertNotIn("双方约的地点",ctx["peer_dialogues"]["9202"])
        self.assertFalse(self.sent)

    def test_projection_requires_direct_unique_evidence_for_todays_meeting(self):
        explicit=("昨天我们说好在图书馆门口见面，今天取消了。","昨天说好的图书馆见面已取消。",
                  "昨天说好的图书馆见面，今天取消。")
        for text in (*explicit,"昨天的图书馆见面取消了。","昨晚的图书馆见面取消了。",
                     "昨天说好的明天图书馆见面取消了。","昨天说好的图书馆见面没有取消。",
                     "昨晚说好的图书馆见面不取消。","昨天说好的图书馆见面取消了吗？",
                     "昨天说好的图书馆见面，取消吧。","昨天说好的图书馆见面，取消？",
                     "昨天说好的那场取消了。","她说昨晚约好的图书馆见面取消了。",
                     "昨天说好的图书馆和灯塔见面取消了。","如果昨天说好的图书馆见面取消了怎么办？"):
            with self.subTest(text=text):
                rows=[self.row("23:54",OFFER,True,day="2026-12-31"),
                      self.row("23:55",YES,day="2026-12-31"),self.row("00:02",text,day="2027-01-01")]
                before=[dict(r) for r in rows]
                items=rig.meetings.project(rows,self.names)
                self.assertEqual([x["status"] for x in items],["已取消" if text in explicit else "已约好"])
                self.assertEqual(rows,before)
        for day in ("后天","明天"):
            rows=[self.row("23:54",OFFER.replace("明天",day),True,day="2026-12-31"),
                  self.row("23:55",YES.replace("明天",day),day="2026-12-31"),
                  self.row("00:02",explicit[0],peer="9202" if day=="明天" else "9101",day="2027-01-01")]
            self.assertEqual([x["status"] for x in rig.meetings.project(rows,self.names)],["已约好"])

    async def test_cancel_does_not_reopen_a_wait_or_erase_a_new_dated_offer(self):
        first=[("23:54",True,OFFER),("23:55",False,YES)]
        cancel=("00:02",False,"昨天说好的图书馆见面取消了。")
        items=await self.archive("9101",*first,("00:01",False,WAIT),cancel,("00:03",True,"好。"))
        self.assertEqual([x["status"] for x in items],["已取消"])
        items=await self.archive("9202",*first,("00:01",False,"明天 00:40 图书馆门口见吗？"),cancel,
                                 ("00:03",True,"好，明天 00:40 图书馆门口见。"))
        self.assertEqual([(x["status"],x["due"]) for x in items if x["peer"]=="9202"],
                         [("已取消",rig.at("2027-01-01","00:20")),("已约好",rig.at("2027-01-02","00:40"))])
        self.assertEqual((await self.entry("9202"))["双方约的时间"],"01-02 00:40")

    async def test_archive_and_shift_context_agree_without_changing_speech(self):
        lines=[("23:54",True,OFFER),("23:55",False,YES)]
        await self.archive("9101",*lines,("00:02",False,"昨天说好的图书馆见面取消了。"))
        await self.archive("9202",*lines)
        event=await self.base_event()
        ctx=event.get_extra(handovers.KEY)
        ctx["places"]=self.names
        with handovers.connection(self.plugin.root,ctx) as db:
            query="SELECT * FROM meeting_lines WHERE scope=? ORDER BY id"
            before=[tuple(r) for r in db.execute(query,(ctx["scope"],))]
            for _ in range(2):
                items=rig.meetings.all_items(db,ctx)
                self.assertEqual({x["peer"]:x["status"] for x in items},{"9101":"已取消","9202":"已约好"})
                self.assertEqual(ctx["shift_meetings"],[(rig.at("2027-01-01","00:20"),"图书馆门口")])
            self.assertEqual([tuple(r) for r in db.execute(query,(ctx["scope"],))],before)

    async def test_withdrawal_names_yesterdays_offer_not_yesterdays_activity(self):
        for i,(text,withdrawn) in enumerate((("昨天约好的喝茶取消了。",True),("昨晚说好的喝茶取消了。",True),
                                            ("昨天的喝茶取消了。",False),("昨天约好的下棋取消了。",False),
                                            ("昨天约好的喝茶取消了吗？",False),("她说「昨天约好的喝茶取消了。」",False))):
            with self.subTest(text=text):
                peer=str(6100+i)
                await self.archive(peer,("23:54",True,"一起喝茶吗？"),("23:55",False,"好呀。"),("00:02",False,text))
                entry=await self.entry(peer)
                self.assertNotIn("双方约的时间",entry)
                note=entry["这段往来"]["随口邀约"]
                self.assertEqual(note["进展"],"对方婉拒或撤回" if withdrawn else "对方表示愿意")
        await self.archive("6100",("00:03",True,"一起喝茶吗？"),("00:04",False,"昨晚说好的喝茶取消了。"))
        note=(await self.entry("6100"))["这段往来"]["随口邀约"]
        self.assertEqual((note["进展"],note["提出时间"]),("仅见提议","01-01 00:03"))
        self.assertFalse(self.sent)


if __name__=="__main__":main(argv=[__file__])
