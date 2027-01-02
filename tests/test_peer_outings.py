"""Synthetic FishWorld conversations through real archive, tool and prompt hooks."""
import json
import os
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, main

import test_peer_meetings as rig
from dafeiyu.life import personal
from data.plugins.dafeiyu_dialogue import handovers, peer_dialogue, peer_turns


class Outings(rig.PeerRig,IsolatedAsyncioTestCase):
    privacy_epoch=0

    async def packet(self,peer="9101",**kw):
        _,req=await self.request(peer,**kw)
        begin="<!-- BEGIN_DAFEIYU_PEER_DIALOGUE -->\n"
        if begin not in req.system_prompt:return {}
        return json.loads(req.system_prompt.split(begin)[1].split("\n<!-- END_")[0])

    async def entry(self,peer="9101",**kw):
        return next((x for x in (await self.packet(peer,**kw)).get("往来",[])
                     if x["鱼友"].endswith("#"+peer)),{})

    async def test_loose_invitation_is_not_an_appointment_and_survives_rotation(self):
        rows=[self.row("19:20","要不要一起下棋？橘色布包我带着。",True),
              self.row("19:21","好啊，一起下棋吧！"),self.row("19:22","天气不错。",True),
              self.row("19:23","是啊。"),self.row("19:24","海风停了。",True)]
        await self.save(rows)
        await self.save(rows)
        entry=await self.entry()
        self.assertNotIn("橘色布包",str(entry))
        self.assertNotIn("双方约的时间",entry)
        note=entry["这段往来"]["随口邀约"]
        self.assertEqual((note["活动"],note["提出者"],note["进展"]),("下棋","听澜","对方表示愿意"))
        self.assertNotIn("当面交谈记录",entry["这段往来"])
        self.assertFalse(self.sent)
        self.assertFalse(self.finds)

    async def test_separate_proposal_reply_change_and_withdrawal(self):
        await self.save([self.row("19:21","一起去看海吗？")])
        async def progress():
            return (await self.entry())["这段往来"]["随口邀约"]
        self.assertEqual((await progress())["进展"],"仅见提议")
        await self.save([self.row("19:22","可以呀，我也想去。",True)])
        self.assertEqual((await progress())["进展"],"听澜表示愿意")
        await self.save([self.row("19:23","不去看海了，改成一起喝茶怎么样？")])
        note=await progress()
        self.assertEqual((note["活动"],note["进展"]),("喝茶","另有提议，回应待核"))
        await self.save([self.row("19:24","喝茶也去不了了，你先忙。")])
        self.assertIn("撤回",(await progress())["进展"])
        self.assertFalse(self.sent)

    async def test_same_name_not_same_fish_and_no_bare_assent_across_topics(self):
        await self.save([self.row("19:21","要不要一起夜钓？",True),
                         self.row("19:22","你手套找着了吗？",True),self.row("19:23","嗯。"),
                         self.row("19:22","好啊，走吧！",peer="9202"),
                         self.row("19:23","我想下棋。",True,peer="9202")])
        first=(await self.entry())["这段往来"]
        second=(await self.entry("9202"))["这段往来"]
        self.assertNotIn("表示愿意",str(first))
        self.assertNotIn("随口邀约",second)
        self.assertNotIn("夜钓",str(second))
        self.assertNotIn("当面交谈记录",first)

    async def test_two_voices_on_same_topic_not_just_a_category(self):
        await self.save([self.row("19:10","我捡到一副象棋。"),self.row("19:11","我也会下棋。",True),
                         self.row("19:12","今天风小。"),self.row("19:13","没有浪。",True),self.row("19:14","嗯。"),
                         self.row("19:10","我会玩桌游。",peer="9202"),self.row("19:11","我会下棋。",True,peer="9202")])
        match=(await self.entry())["这段往来"]
        self.assertIn("下棋",match["一起聊过的活动"])
        self.assertNotIn("一起聊过的活动",(await self.entry("9202"))["这段往来"])
        self.assertNotIn("当面交谈记录",match)
        local=await self.packet(None,nearby=["栖墨#9101","栖墨#9202"])
        leads=local["只和本人续聊的线索"]
        self.assertEqual([i["鱼友"] for i in leads if "一起聊过的活动" in i],["栖墨#9101"])

    async def test_unsent_other_recipient_and_group_do_not_supply_a_proposal(self):
        e,req=await self.request()
        tool=req.func_tool.get_tool("world_say")
        args=dict(fish="栖墨#9101",text="要不要一起去钓鱼？")
        for raw in ("请求超时","尚未发送","已说出，栖墨#9202现在就能听到。","[E_RULE] 发送失败"):
            await handovers.observe(self.plugin,e,tool,args,raw)
        await handovers.observe(self.plugin,e,tool,dict(args,**{"with":"crew"}),"已说出，大家都听见了。")
        self.assertNotIn("随口邀约",str(await self.entry()))
        await handovers.observe(self.plugin,e,tool,args,"消息已送到。")
        self.assertEqual((await self.entry())["这段往来"]["随口邀约"]["进展"],"仅见提议")
        self.assertFalse(self.sent)

    async def test_presence_alone_does_not_prove_meeting_or_activity(self):
        await self.save([self.row("19:20","一起去钓鱼吗？",True),self.row("19:21","我到啦。")])
        self.assertNotIn("当面交谈记录",str(await self.entry(nearby=["栖墨#9101"])))
        await self.save([self.row("19:28","看见你啦。",location="北堤")])
        self.assertNotIn("当面交谈记录",str(await self.entry()))
        await self.save([self.row("19:29","海风太大了。",True,location="北堤")])
        cue=(await self.entry())["这段往来"]
        self.assertIn("当面交谈记录",cue)
        self.assertNotIn("钓鱼",str(cue["当面交谈记录"]))
        self.assertNotIn("已经一起",str(cue))
        self.assertFalse(self.sent)

    async def test_expiry_quoted_invites_and_silence(self):
        await self.save([self.row("12:00","要不要一起喝茶？",True),
                         self.row("19:40","她说「要不要一起钓鱼？」"),self.row("19:42","我听说有人约你去钓鱼。"),
                         self.row("19:43","要不要一起夜钓？别记。")])
        self.assertNotIn("随口邀约",str(await self.entry()))
        self.assertNotIn("一起聊过的活动",str(await self.entry()))
        self.clock+=peer_dialogue.HORIZON+1
        self.assertNotIn("往来",await self.packet())
        self.assertFalse(self.sent)



    async def test_formal_change_cancel_and_observed_meeting_use_existing_projection(self):
        await self.save([self.row("19:10","今晚八点图书馆门口见，一起下棋吗？",True),
                         self.row("19:11","好，八点图书馆门口见。")])
        entry=await self.entry()
        self.assertIn("双方约的地点",entry)
        self.assertEqual(entry["约见进展"]["依据"],"双方约好")
        self.assertNotIn("当面交谈记录",entry["这段往来"])
        await self.save([self.row("19:15","改到今晚九点图书馆门口碰头可以吗？")])
        changed=await self.entry()
        self.assertNotIn("双方约的地点",changed)
        self.assertIn("改约",changed["约见进展"]["依据"])
        await self.save([self.row("19:16","今天不去了，取消见面。")])
        cancelled=await self.entry()
        self.assertEqual(cancelled["约见进展"]["依据"],"已取消")
        self.assertNotIn("随口邀约",str(cancelled))
        self.assertNotIn("双方约的地点",cancelled)

    async def test_fulfilled_meeting_never_confirms_planned_activity(self):
        await self.save([self.row("19:05","今晚八点图书馆门口见，一起下棋吗？",True),
                         self.row("19:06","好，八点图书馆门口见。"),
                         self.row("19:42","我到了。"),self.row("19:43","我也快到了。",True)])
        self.assertEqual((await self.entry())["约见进展"]["依据"],"双方约好")
        await self.save([self.row("19:45","我到啦。",location="图书馆"),
                         self.row("19:46","终于碰头了。",True,location="图书馆")])
        entry=await self.entry()
        self.assertEqual(entry["约见进展"]["依据"],"有当面交谈记录")
        self.assertNotIn("双方约的地点",entry)
        self.assertNotIn("随口邀约",str(entry))
        self.assertNotIn("下棋",str(entry["约见进展"]))
        self.assertFalse(self.sent)

    async def test_verified_native_crew_is_separate_from_an_accepted_invite(self):
        await self.save([self.row("19:10","要不要一起散步？",True),
                         self.row("19:12","嗯。",peer="9202")])
        e,_=await self.request()
        ctx=e.get_extra(handovers.KEY)
        book=personal.Journal(self.plugin.root)
        book.start()
        def add(source,rows,scope=ctx["scope"]):
            with book.opened() as db:
                for i,row in enumerate(rows):
                    if not row.get("peer_key"):continue
                    personal.record_peer(db,scope,source,row)
                    db.execute(personal.INSERT_MOMENT,(source+str(i),row["kind"],row["label"],row["detail"],
                               row["peer_key"],row["at"],source,ctx["origin"]))
        accepted=personal.facts_from_world("world_say",{"fish":"#9101","invite":True},
             "已说出，栖墨现在就能听到。\n你邀请她跟你结伴出去逛：她答应了，你去哪她跟着去。\n—— 现在 19:41 · 在书店",self.clock-460)
        self.assertTrue(any(r["kind"]=="peer_crew" for r in accepted))
        add("invite",accepted)
        self.assertNotIn("曾有同行记录",await self.entry())
        raw="11-30 周一 19:44 · 晴\n你在：书店\n同行：栖墨#9101\n> 同行：栖墨#9202"
        actual=personal.facts_from_world("world_now",{},raw,self.clock-300)
        add("another",actual,scope="second-binding")
        self.assertNotIn("曾有同行记录",await self.entry())
        add("real",actual)
        self.assertIn("19:44",(await self.entry())["曾有同行记录"])
        self.assertNotIn("曾有同行记录",await self.entry("9202"))
        with handovers.connection(self.plugin.root,ctx) as db:
            other=dict(ctx,cutoff=self.clock-60)
            self.assertFalse(peer_turns.for_turn(db,other,["9101"],[],book_path=book.db))
        self.clock+=peer_dialogue.HORIZON+60
        self.assertNotIn("曾有同行记录",str(await self.packet(None,nearby=["栖墨#9101"])))

    async def test_sensitive_topics_never_cross_scope_or_return_after_forget(self):
        await self.save([self.row("19:10","一起散步吗？不要保存。"),
                         self.row("19:11","主人私聊说一起下棋吗？"),self.row("19:12","你想喝茶吗？")])
        self.assertNotIn("随口邀约",str(await self.entry()))
        await self.save([self.row("19:13","要不要一起喝茶？",True)])
        e,req=await self.request()
        ctx=e.get_extra(handovers.KEY)
        self.assertIn("随口邀约",req.system_prompt)
        with handovers.connection(self.plugin.root,ctx) as db:
            tags=str([r[0] for r in db.execute("SELECT cues FROM peer_cues")])
            self.assertNotIn("一起喝茶",tags)
            self.assertNotIn("散步",tags)
            self.assertNotIn("主人私聊",tags)
        private=await self.base_event(None,"你好",auto=False)
        target=rig.NS(system_prompt=rig.BEGIN,func_tool=self.tools)
        await handovers.prepare(self.plugin,private,target,{"text":"你好"})
        self.assertNotIn("随口邀约",target.system_prompt)
        handovers.forget(self.plugin,rig.NS(is_group=False,actor=ctx["actor"],origin=ctx["origin"]))
        self.assertNotIn("随口邀约",str(await self.entry()))
        self.assertFalse(self.sent)

    def test_hooks_use_the_selected_plugin_tree(self):
        folder=Path(os.environ["REFACTOR_STAGE"])/"dafeiyu_dialogue"
        from data.plugins.dafeiyu_dialogue import peer_outings
        for module in (handovers,peer_dialogue,peer_turns,peer_outings):
            self.assertEqual(Path(module.__file__).resolve().parent,folder.resolve())

    async def test_new_invite_and_different_fish_shift_callback_can_coexist(self):
        await self.save([self.row("19:10","我下班再喊你，纸伞在我这儿。",True,peer="9202"),
                         self.row("19:35","要不要一起去看海？",peer="9101")])
        shift=dict(kind="done",text="下班了：在小店打零工",t=int((self.clock-60)*1000))
        packet=await self.packet("9101",arrivals=[shift])
        self.assertEqual([row["鱼友"] for row in packet["往来"]],["栖墨#9101"])
        invitation=packet["往来"][0]["这段往来"]["随口邀约"]
        self.assertEqual((invitation["活动"],invitation["进展"]),("看海","仅见提议"))
        followups=packet["以后再联系的线索"]
        self.assertEqual([(row["鱼友"],row["条件"]) for row in followups],[("#9202","下班")])
        self.assertNotIn("纸伞",str(packet))
        self.assertNotIn("看海",str(followups))
        self.assertFalse(self.sent)

    async def test_restart_game_only_when_both_spoke_and_the_reference_is_clear(self):
        await self.save([self.row("19:22","最近在学象棋。"),
                         self.row("19:23","我下棋老惦记那匹马。",True),
                         self.row("19:24","再来一局吗？"),self.row("19:25","好啊，明天要上班。",True),
                         self.row("19:24","再来一局吗？",peer="9303")])
        first=(await self.entry())["这段往来"]["随口邀约"]
        self.assertEqual((first["活动"],first["进展"]),("下棋","仅见提议"))
        self.assertNotIn("随口邀约",str(await self.entry("9303")))
        await self.save([self.row("19:10","玩过桌游。",peer="9202"),
                         self.row("19:11","我也玩桌游。",True,peer="9202"),
                         self.row("19:22","也喜欢象棋。",peer="9202"),
                         self.row("19:23","我会下棋。",True,peer="9202"),
                         self.row("19:24","再来一盘吗？",peer="9202")])
        self.assertNotIn("随口邀约",str(await self.entry("9202")))

    async def test_decline_does_not_reopen_on_ack_and_senders_cannot_accept_their_own_offer(self):
        await self.save([self.row("19:21","一起去看海吗？",True),
                         self.row("19:22","好啊。",True)])
        self.assertEqual((await self.entry())["这段往来"]["随口邀约"]["进展"],"仅见提议")
        await self.save([self.row("19:23","看海去不了。"),self.row("19:23","好啊。")])
        self.assertIn("婉拒",(await self.entry())["这段往来"]["随口邀约"]["进展"])
        await self.save([self.row("19:24","下棋去不去？",True,peer="9202"),
                         self.row("19:24","好呀，天气晴了。",peer="9202")])
        self.assertEqual((await self.entry("9202"))["这段往来"]["随口邀约"]["进展"],"仅见提议")

    async def test_elapsed_clock_is_not_an_open_invitation_or_a_completed_trip(self):
        await self.save([self.row("19:10","今晚七点半图书馆门口见，一起喝茶吗？",True),
                         self.row("19:11","好，七点半图书馆门口见。")])
        entry=await self.entry()
        self.assertNotIn("随口邀约",str(entry))
        self.assertEqual(entry["约见进展"]["依据"],"约定时间已过，见面待核")
        self.assertNotIn("曾有同行记录",entry)
        self.assertFalse(self.sent)

    async def test_silent_companionship_is_scoped_and_does_not_reveal_a_quote(self):
        e=await self.base_event(None)
        ctx=e.get_extra(handovers.KEY)
        book=personal.Journal(self.plugin.root)
        book.start()
        with handovers.connection(self.plugin.root,ctx):pass
        raw="11-30 周一 19:44 · 晴\n你在：灯塔\n同行：栖墨#9101"
        row=next(r for r in personal.facts_from_world("world_now",{},raw,self.clock-300) if r.get("peer_key"))
        with book.opened() as db:
            personal.record_peer(db,ctx["scope"],"journey",row)
            db.execute(personal.INSERT_MOMENT,("j",row["kind"],row["label"],row["detail"],row["peer_key"],
                                               row["at"],"journey",ctx["origin"]))
        local=await self.packet(None,nearby=["栖墨#9101","栖墨#9202"])
        self.assertEqual(local["只和本人续聊的线索"],[{"鱼友":"栖墨#9101","曾有同行记录":"11-30 19:44"}])
        self.assertNotIn("灯塔",str(local))
        self.assertNotIn("曾有同行记录",str(await self.packet("9202")))
        self.state["key_hash"]="changed"
        self.assertNotIn("曾有同行记录",str(await self.packet("9101")))


    async def test_unrelated_place_and_second_date_do_not_confirm_or_cancel(self):
        await self.save([self.row("19:21","要不要一起喝茶？",True),
                         self.row("19:22","明天的见面取消了。"),
                         self.row("19:23","我在找路。",location="灯塔"),
                         self.row("19:24","我看到了。",True,location="图书馆")])
        note=(await self.entry())["这段往来"]
        self.assertEqual(note["随口邀约"]["进展"],"仅见提议")
        self.assertNotIn("当面交谈记录",note)
        self.assertFalse(self.sent)

    async def test_solo_and_relayed_plans_do_not_open_an_invitation(self):
        await self.save([self.row("19:22","你要不要一个人去散步？"),
                         self.row("19:23","要不要帮我问问能不能一起下棋？"),
                         self.row("19:24","我们是不是一起去过钓鱼？")])
        self.assertNotIn("随口邀约",str(await self.entry()))

    async def test_private_context_and_trigger_flags_not_required_for_free_speech(self):
        await self.save([self.row("19:29","要不要一起去看海？"),
                         self.row("19:30","再看看吧。",True)])
        pair=await self.request()
        self.assertIn("原提议待核",pair[1].system_prompt)
        self.assertFalse(self.sent)
        for text in ("这本书我还没看完。","改天再想想吧。"):
            await self.say(pair,text)
        self.assertEqual([r["text"] for r in self.sent],["这本书我还没看完。","改天再想想吧。"])


if __name__=="__main__":main()
