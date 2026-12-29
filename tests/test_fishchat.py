"""FishWorld delivery, anonymous city facts and optional conversation choices."""
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from test_peer_meetings import PeerRig, action, at
from data.plugins.dafeiyu_dialogue import (handovers, peer_dialogue, peer_knowledge,
                                           peer_language, peer_turns, speech_receipt)
from dafeiyu.initiative import stickers

RENT="问到了，低层不看海一个月一千二，高层看海一千七，先交两个月，来城满四周才给办。"


class FishChat(PeerRig,IsolatedAsyncioTestCase):
    privacy_epoch=0

    async def test_missing_privacy_epoch_is_not_permission(self):
        self.privacy_epoch=None
        await self.save([self.row("18:00",RENT,peer="9201",name="丽贝"),
                         self.row("19:18","房租打听到了吗？")])
        _,q=await self.request()
        self.assertNotIn("城内信息",q.system_prompt)
        self.assertNotIn("1700",q.system_prompt)

    async def test_real_executor_text_matches_receipt_and_qq_unchanged(self):
        pair=await self.request()
        text="嘿，接招！〔Q版·偷乐〕🌊〔QQ·挥手〕"
        actual="嘿，接招！（偷乐）🌊（挥手）"
        reply=await self.say(pair,text)
        self.assertEqual(self.sent[-1]["text"],actual)
        event,req=pair
        tool=req.func_tool.get_tool("world_say")
        args={"fish":"#9101","text":text}
        real=action.effective_arguments(event,tool,args,reply)
        self.assertEqual(real["text"],actual)
        await handovers.observe(self.plugin,event,tool,real,action.raw_text(reply))
        nxt,_=await self.request()
        self.assertEqual(nxt.get_extra(handovers.KEY)["peer_dialogues"]["9101"]["最近原话"][-1]["原话"],actual)
        peer_language.prepare(NS(name="send_message_to_user"),args)
        peer_language.prepare(NS(name="world_say",mcp_server_name="unrelated"),args)
        self.assertEqual(args["text"],text)
        self.assertEqual(len(stickers.MARK.findall(text)),2)
        peer_language.prepare(tool,args)
        self.assertEqual(args["text"],actual)
        self.assertEqual(peer_language.render(actual),actual)
        self.assertEqual(peer_language.render("〔Q版·托腮〕"),"（托腮）")
        self.assertEqual(peer_language.render("〔话题〕(￣▽￣) 我去工具店。"),"〔话题〕(￣▽￣) 我去工具店。")

    def test_refusal_and_unknown_stay_distinct(self):
        turn={}
        for raw in ("[E_QUOTA] 明天再试","网络超时","消息已送到。"):
            args={"fish":"#12","text":"〔QQ·挥手〕"}
            speech_receipt.begin(turn,args)
            speech_receipt.finish(turn,dict(args,text="（挥手）"),raw)
        self.assertEqual([r.outcome for r in turn["speech_receipts"]],["skipped","unknown","sent"])

    async def test_different_words_same_detail_is_not_a_veto(self):
        await self.save([self.row("19:30","你到楼下喊保安，慢慢走。",True),
                         self.row("19:34","好，门铃记下了。"),
                         self.row("19:36","进来敲三下门就行。",True),
                         self.row("19:39","知道啦，我会敲三下。")])
        e,q=await self.request()
        cues=e.get_extra(handovers.KEY)["peer_dialogues"]["9101"]["这段往来"]
        self.assertIn("进门方式",cues["反复说过的细节"])
        self.assertIn("可以",cues["接话选择"])
        self.assertFalse(self.sent)
        text="再敲三下门，我给你开！"
        await self.say((e,q),text)
        self.assertEqual([v["text"]for v in self.sent],[text])
        await self.save([self.row("19:46","我到啦，门打不开，能再说一遍吗？")])
        e,_=await self.request()
        progress=e.get_extra(handovers.KEY)["peer_dialogues"]["9101"]["这段往来"]
        self.assertNotIn("反复说过的细节",progress)
        self.assertIn("提问",progress["这句值得留意"])

    def test_care_and_changes_are_not_an_ending(self):
        events=[(self.clock-30,1,["谈过留菜"]),(self.clock-20,1,["谈过留菜"])]
        for msg in ("我没听清，再说一遍。","你给我留的菜还在吗？","我到了，晚饭有变！","别担心我，给我留一份。","哈哈，菜还热着。"):
            self.assertNotIn("反复说过的细节",peer_language.continuity(events+[(self.clock,0,peer_dialogue.classify(msg))],self.clock))
        self.assertIn("招待时的依据",peer_language.continuity(events+[(self.clock,0,peer_dialogue.classify("蛋糕还有吗？"))],self.clock))

    async def test_only_common_fields_survive_excerpt_rotation(self):
        await self.save([self.row("18:00",RENT,peer="9201",name="丽贝"),
                         *[self.row("18:0"+str(i),"其他话题"+str(i),peer="9201",name="丽贝")for i in range(1,5)],
                         self.row("19:18","房租打听到了吗？")])
        e,q=await self.request()
        ctx=e.get_extra(handovers.KEY)
        info=ctx["peer_dialogues"]["9101"]["这段往来"]["之前听到的城内信息"][0]
        self.assertEqual(info["信息"],{"低层月租":"1200","高层月租":"1700","预交":"2个月","来城满":"4周"})
        self.assertIn("未亲自核实",info["依据"])
        for raw in ("丽贝","9201","问到了，低层","其他话题"):
            self.assertNotIn(raw,q.system_prompt)
        with handovers.connection(self.plugin.root,ctx) as db:
            forgotten=peer_turns.for_turn(db,dict(ctx,cutoff=at("2026-11-30","18:10")),["9101"],[])
            self.assertNotIn("1700",str(forgotten))
            self.assertNotIn("问到了",str([tuple(r) for r in db.execute("SELECT * FROM peer_cues")]))
        self.state["key_hash"]="different"
        _,other=await self.request()
        self.assertNotIn("1700",other.system_prompt)

    async def test_conflict_is_not_a_fact_and_not_for_unrelated_topics(self):
        await self.save([self.row("18:00","图书馆开放时间为08:00到19:00。",peer="9201",name="丽贝"),
                         self.row("18:05","图书馆开放时间为10:00到21:00。",peer="9202",name="远山"),
                         self.row("19:18","图书馆几点开门？"),
                         self.row("19:23","今天为什么总是下雨？",peer="9103",name="心语")])
        _,q=await self.request()
        self.assertIn("说法有出入",q.system_prompt)
        self.assertNotIn("08:00",q.system_prompt)
        _,q=await self.request("9103")
        self.assertNotIn("说法有出入",q.system_prompt)
        self.assertNotIn("之前听到的城内信息",q.system_prompt)

    def test_no_private_or_unverified_numbers(self):
        for text in ("我家"+RENT,"私下告诉你："+RENT,"可能"+RENT,"密码"+RENT,RENT+"别说出去",
                     "如果"+RENT,"听说"+RENT,"今天图书馆营业时间为08:00到09:00","菜市场营业时间为08:70到23:50",
                     "房租一千五","我住二楼，月租三千。","我爱读书。"):
            self.assertEqual(peer_knowledge.facts(text),[],text)
        self.assertEqual(peer_knowledge.facts("图书馆开放时间：8:30至22:30。"),["城内线索/图书馆/营业时间=08:30–22:30"])

    async def test_native_mail_dedup_and_bound_scope(self):
        event=await self.base_event(peer=None)
        c=event.get_extra(handovers.KEY)
        msg={"at":self.clock,"text":"栖墨#9101（当面，2026-11-30 19:49）：\n> 你喜欢看书吗？"}
        event.set_extra("fishworld_heartbeat_snapshot",dict(scope=c["binding"],wake_id=event.get_extra("fishworld_wake_id")))
        event.set_extra("fishworld_heartbeat_input",([msg],[],[]))
        await handovers.observe_mail(self.plugin,event,c,wake=True)
        await handovers.observe_mail(self.plugin,event,c,wake=True)
        self.assertEqual(c["mail_peers"],["9101"])
        self.state["heartbeat"]=dict(scope=list(c["binding"]),inbox=[
            dict(msg,text=msg["text"].replace("喜欢看书","喜欢钓鱼"),tool_mail="second"),
            dict(msg,text=msg["text"].replace("9101","9888"),tool_mail="other")])
        visible=(self.state["binding"],self.state["key_hash"],{"second"})
        event.set_extra("fishworld_visible_tool_mail",visible)
        await handovers.observe_mail(self.plugin,event,c)
        event.set_extra("fishworld_visible_tool_mail",(dict(visible[0]),visible[1],{"other"}))
        await handovers.observe_mail(self.plugin,event,c)
        with handovers.connection(self.plugin.root,c) as db:
            rows=db.execute("select peer,words from peer_recent order by id").fetchall()
            self.assertEqual([r["peer"]for r in rows],["9101","9101"])
            self.assertIn("钓鱼",rows[-1]["words"])
        self.assertEqual(len(self.state["heartbeat"]["inbox"]),2)
        self.assertFalse(self.sent)


if __name__=="__main__":main()
