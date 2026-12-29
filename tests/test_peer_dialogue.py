"""Offline FishWorld conversations, with no network, provider or real recipient."""
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, main

import test_peer_meetings as rig
from data.plugins.dafeiyu_dialogue import handovers, meeting_eta, peer_dialogue, peer_turns
from data.plugins.dafeiyu_dialogue.meeting_terms import appointment_time


class Conversation(rig.PeerRig, IsolatedAsyncioTestCase):
    def test_actual_acknowledgement_is_progress_and_deferral_is_not_a_request_to_repeat(self):
        words=["围挡我今儿已经念给你了，改天你骑车来。","好，我笔捏松了，就等你念。","念得真清楚，招商中一片。"]
        events=[(self.clock-100+i,int(i>0),peer_dialogue.classify(w)) for i,w in enumerate(words)]
        state=str(peer_dialogue.summarize(events,self.clock))
        self.assertIn("听澜已表示听清",state)
        self.assertNotIn("还想听",state)
        self.assertNotIn("请再说",peer_dialogue.classify("围挡的事改天再说，你定钟点。"))
        self.assertIn("请再说",peer_dialogue.classify("我没听清，再说一遍。"))
        self.assertNotIn("说了结果",peer_dialogue.classify("你排上了跟我说一声。"))
        self.assertIn("请报信",peer_dialogue.classify("我报上了上午班，到了跟我说一声。"))

    async def test_fresh_direct_overview_without_notification_versus_read_history(self):
        async def observe(raw,name="world_now"):
            e=await self.base_event(peer=None)
            req=SimpleNamespace(func_tool=self.tools,system_prompt=rig.BEGIN+"\npolicy")
            await handovers.observe(self.plugin,e,self.tools.get_tool(name),{"fish":"栖墨#9101"},raw)
            await handovers.prepare(self.plugin,e,req,{"text":""})
            return e.get_extra(handovers.KEY)["peer_dialogues"]
        header="栖墨#9101（留言，今天 19:49）：\n> "
        raw=header+"我爱读书。你喜欢读书吗？"
        direct=await observe(raw)
        self.assertEqual(direct["9101"]["最近原话"][-1]["方式"],"留言")
        self.assertIn("提问",direct["9101"]["这段往来"]["这句值得留意"])
        self.assertEqual(await observe(raw),{})
        self.assertEqual(await observe(header.replace("19:49","19:49，19:49 已经看到过一次")+"我最近在看小说。"),{})
        self.assertEqual(await observe(header+"我喜欢下棋。","world_history"),{})
        self.assertEqual(self.sent,[])

    async def test_question_survives_an_interruption_without_becoming_an_obligation(self):
        await self.save([self.row("19:00","今天钓鱼顺利吗？"),self.row("19:01","先躲下雨。",True),
                         self.row("19:02","伞带了吗？"),self.row("19:03","带了。",True)])
        e,_=await self.request()
        entry=self.dialogue(e)
        self.assertNotIn("钓鱼顺利",str(entry["最近原话"]))
        self.assertIn("钓鱼",entry["这段往来"]["对方先前提问涉及，可续聊"])
        await self.save([self.row("19:04","今天的鱼获还不错。",True)])
        e,_=await self.request()
        self.assertNotIn("对方先前提问涉及，可续聊",self.dialogue(e)["这段往来"])

    async def test_leave_does_not_revive_wait_and_switching_to_note_retains_the_thread(self):
        await self.save([self.row("19:40","我在图书馆门口等你。",location="图书馆"),
                         self.row("19:41","我已经走了。")])
        e,req=await self.request()
        self.assertNotIn("等待的来由",self.dialogue(e))
        await handovers.observe(self.plugin,e,req.func_tool.get_tool("world_say"),
                                {"fish":"栖墨#9101","text":"刚才那本小说我也看过。"},"已给栖墨留言。")
        e,_=await self.request()
        entry=self.dialogue(e)
        self.assertIn("消息转为留言",entry["交谈方式变化"])
        self.assertNotIn("本次同场",entry)

    async def test_prompt_after_private_chat_does_not_include_peer_information(self):
        await self.save([self.row("19:48","我喜欢夜钓。")])
        e=await self.base_event(text="你今天吃什么",auto=False)
        req=SimpleNamespace(func_tool=self.tools,system_prompt=rig.BEGIN+"\npolicy")
        await handovers.prepare(self.plugin,e,req,{"text":"你今天吃什么"})
        self.assertNotIn("PEER_DIALOGUE",req.system_prompt)
        self.assertNotIn("夜钓",req.system_prompt)
        self.assertIsNotNone(req.func_tool.get_tool("world_say"))

    def dialogue(self,event,peer="9101"):
        return event.get_extra(handovers.KEY)["peer_dialogues"][peer]

    def projected(self,req):
        return json.loads(req.system_prompt.split("<!-- BEGIN_DAFEIYU_PEER_DIALOGUE -->\n")[1].split("\n<!-- END_")[0])

    async def test_progress_survives_three_line_window_without_storing_extra_words(self):
        rows=[self.row("19:30","我喜欢钓鱼。上次那条大得吓人。"),
              self.row("19:31","我也刚收竿。到了记得说一声。",True),
              self.row("19:32","到了我就说一声。你翻书吧。"),
              self.row("19:33","我在大厅登记桌边守着，补人那边一有消息就告诉你。",True),
              self.row("19:34","看完了把围挡上写的跟你说。"),
              self.row("19:35","我在登记桌边坐着。围挡上写的什么我也想知道。",True),
              self.row("19:36","你念吧，我一句一句记。",True),
              self.row("19:37","好的。")]
        await self.save(rows)
        await self.save(rows)
        e,req=await self.request()
        entry=self.dialogue(e)
        cues=entry["这段往来"]
        self.assertEqual(len(entry["最近原话"]),3)
        self.assertNotIn("大得吓人",req.system_prompt)
        self.assertEqual(cues["对方说过的喜好"],["喜欢钓鱼"])
        self.assertIn("钓鱼",cues["双方都提过"])
        self.assertIn("说过多次的背景",cues)
        self.assertIn("可以自然停",cues["接话选择"])
        state=" ".join(cues["说到哪了"])
        for word in ("对方说到后会报信","听澜说有招聘进展会告知","对方说要讲内容"):
            self.assertIn(word,state)
        self.assertNotIn("双方约的地点",entry)
        with handovers.connection(self.plugin.root,e.get_extra(handovers.KEY)) as db:
            compact=db.execute("SELECT * FROM peer_cues").fetchall()
            self.assertEqual(len(compact),len(rows))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM peer_recent").fetchone()[0],3)
            self.assertFalse(any("大得吓人" in str(list(r)) for r in compact))
        self.assertEqual(self.sent,[])

    async def test_actual_arrival_result_and_changed_topic_supersede_pending_cues(self):
        await self.save([self.row("19:30","到了我就说一声。"),
                         self.row("19:31","补人那边有消息就告诉你。围挡上写着什么？",True),
                         self.row("19:32","我会念给你听。"),
                         self.row("19:33","我到广场了。上面写着“招商中”。"),
                         self.row("19:34","今天没排上。",True),
                         self.row("19:35","哈哈，别灰心。你要不要再试试？")])
        e,_=await self.request()
        cues=self.dialogue(e)["这段往来"]
        state=" ".join(cues["说到哪了"])
        self.assertIn("已说到达",state)
        self.assertIn("已讲到内容",state)
        self.assertIn("已说过招聘结果",state)
        self.assertNotIn("未见答应",state)
        self.assertNotIn("说要讲",state)
        self.assertCountEqual(cues["这句值得留意"],["玩笑","提问"])
        self.assertNotIn("接话选择",cues)
        self.assertNotIn("等待的来由",self.dialogue(e))

    async def test_direct_request_not_agreement_changing_opinion_and_no_hearsay(self):
        rows=[self.row("19:00","我最近喜欢骑车。"),self.row("19:01","我现在不喜欢骑车。"),
              self.row("19:02","她说“我喜欢钓鱼，到后会告诉你”。"),self.row("19:03","你到了喊我一声。",True),
              self.row("19:04","我想自己待一会儿。")]
        await self.save(rows)
        e,_=await self.request()
        cues=self.dialogue(e)["这段往来"]
        self.assertEqual(cues["对方说过的喜好"],["不喜欢骑车"])
        self.assertIn("未见答应",str(cues))
        self.assertIn("想留点空间",str(cues))
        self.assertNotIn("说到后会报信",str(cues))
        await self.save([self.row("19:05","和你聊天很开心。今天不去啦，别等我。")])
        e,_=await self.request()
        cues=self.dialogue(e)["这段往来"]
        self.assertNotIn("想留点空间",str(cues))
        self.assertIn("表达过聊得来",str(cues))
        self.assertNotIn("未见答应",str(cues))
        self.assertIn("安排有变",str(cues))

    async def test_same_name_and_multiple_channels_keep_distinct_topics(self):
        rows=[self.row("19:30","我喜欢看书。",location="图书馆"),self.row("19:31","你最喜欢哪本？",True,location="图书馆"),
              self.row("19:33","《灯塔日记》。"),self.row("19:30","我爱下棋。",peer="5555"),
              self.row("19:30","我喜欢钓鱼。",peer="5556"),self.row("19:30","我爱听歌。",peer="5557")]
        await self.save(rows)
        e=await self.base_event()
        e.set_extra("fishworld_peer_notifications",[dict(id=n,kind="message",**{"from":"栖墨#"+n})
                                                   for n in ("9101","5555","5556","5557")])
        req=SimpleNamespace(func_tool=self.tools,system_prompt=rig.BEGIN+"\npolicy")
        await handovers.prepare(self.plugin,e,req,{"text":""})
        entries=self.projected(req)["往来"]
        self.assertEqual([a["鱼友"] for a in entries],["栖墨#9101","栖墨#5555","栖墨#5556","栖墨#5557"])
        self.assertIn("当面转为消息",entries[0]["交谈方式变化"])
        self.assertEqual([a["这段往来"]["对方说过的喜好"] for a in entries],
                         [["喜欢看书"],["喜欢下棋"],["喜欢钓鱼"],["喜欢听歌"]])
        self.assertNotIn("灯塔日记",str(entries[1:]))
        e,req=await self.request(peer="5555")
        self.assertNotIn("灯塔日记",req.system_prompt)
        self.assertNotIn("喜欢看书",req.system_prompt)

    async def test_new_contact_in_scene_and_no_delayed_or_departed_roster(self):
        e,req=await self.request(peer=None,nearby=["小云#8999","小云#8988"])
        packet=self.projected(req)
        self.assertCountEqual(packet["此刻同场"],["小云#8999","小云#8988"])
        self.assertNotIn("往来",packet)
        ctx=e.get_extra(handovers.KEY)
        scene=ctx["visit_scene"]
        self.assertEqual(peer_dialogue.in_scene(dict(ctx,now=ctx["now"]+120)),{})
        self.assertEqual(peer_dialogue.in_scene(dict(ctx,visit_scene=dict(scene,away={"小云#8999"}))),{"8988":"小云#8988"})
        self.assertEqual(self.sent,[])

    async def test_same_minute_replay_does_not_push_out_latest_statement(self):
        rows=[self.row("19:48",text) for text in ("我喜欢看书。","还想去图书馆。","去借本书。","我不喜欢看书。")]
        await self.save(rows)
        e=await self.base_event()
        raw="栖墨#9101（消息，今天 19:48，19:48 已经看到过一次）：\n> 我喜欢看书。"
        await handovers.observe(self.plugin,e,self.tools.get_tool("world_now"),{},raw)
        e,req=await self.request()
        entry=self.dialogue(e)
        self.assertEqual(entry["这段往来"]["对方说过的喜好"],["不喜欢看书"])
        self.assertEqual([r["原话"] for r in entry["最近原话"]],[r["words"] for r in rows[1:]])

    async def test_keep_autonomy_and_count_only_real_deliveries(self):
        await self.save([self.row("19:40","到了我就说一声。"),self.row("19:41","好，我在大厅等着。",True),
                         self.row("19:42","嗯。")])
        pair=await self.request(task="吃关东煮（19:54 结束）")
        e,req=pair
        tool=req.func_tool.get_tool("world_say")
        for text in ("到了喊我。","你慢慢走，我还热乎着呢。","来，一二三——颠！","脚趾头总算有知觉了。",
                     "刚才那句我给你再念一遍。","我有点想去钓鱼，想不想看看我今天的收获？"):
            result=await self.say(pair,text)
            self.assertFalse(rig.action.is_local(result))
            self.assertEqual(self.sent[-1]["text"],text)
            await handovers.observe(self.plugin,e,tool,{"fish":"#9101","text":text},rig.action.raw_text(result))
        self.assertEqual(len(self.sent),6)
        for invalid in ("","[E_UNKNOWN] 没有送出","请求超时，结果未明","尚未发送"):
            await handovers.observe(self.plugin,e,tool,{"fish":"#9101","text":"一有补人消息就告诉你。"},invalid)
        await handovers.observe(self.plugin,e,tool,{"fish":"#9101","text":"一有补人消息就告诉你。","with":"crew"},"已说出，大家都听见了。")
        later,_=await self.request()
        entry=self.dialogue(later)
        self.assertNotIn("招聘",str(entry))
        self.assertEqual(entry["最近原话"][-1]["原话"],self.sent[-1]["text"])
        self.assertFalse(self.finds)

    async def test_privacy_cutoff_rebind_and_forget_remove_derived_data(self):
        await self.save([self.row("19:15","我喜欢钓鱼。"),self.row("19:16","我喜欢看书。不要保存。"),
                         self.row("19:17","主人私聊说我喜欢看海。"),self.row("19:18","他#3444说我喜欢下棋。"),
                         self.row("19:19","我的验证码是123456。"),self.row("19:20","嘿嘿。")])
        e,req=await self.request()
        ctx=e.get_extra(handovers.KEY)
        self.assertIn("喜欢钓鱼",req.system_prompt)
        for word in ("喜欢看书","主人私聊","喜欢下棋","验证码"):
            self.assertNotIn(word,req.system_prompt)
        with handovers.connection(self.plugin.root,ctx) as db:
            restricted=peer_turns.for_turn(db,dict(ctx,cutoff=rig.at("2026-11-30","19:19")),["9101"],[])
            self.assertNotIn("钓鱼",str(restricted))
            self.assertEqual(peer_turns.for_turn(db,dict(ctx,now=self.clock+2*86400),["9101"],[]),{})
        self.state["key_hash"]="another-fish"
        other,_=await self.request()
        self.assertNotIn("9101",other.get_extra(handovers.KEY)["peer_dialogues"])
        handovers.forget(self.plugin,SimpleNamespace(is_group=False,actor=ctx["actor"],origin=ctx["origin"]))
        with handovers.connection(self.plugin.root,ctx) as db:
            for table in ("peer_recent","peer_cues"):
                self.assertEqual(db.execute("SELECT COUNT(*) FROM "+table).fetchone()[0],0)

    def test_clocks_and_speakers(self):
        now = rig.at("2026-11-30", "09:01")
        for words in ("我上午九点到十二点上班。", "我 09:00 到 12:00 值班。", "我报了上午班，九点到中午十二点。",
                      "开门时间是上午九点半至下午五点。", "我上课九点一刻到十点三刻。", "我十分钟到二十分钟都行。",
                      "我十点到，可以吗？", "你十分钟能到吗？", "明早十点到。", "她告诉我十点到。",
                      "书上写着「我十点到」。", "要是我十点到，你在吗？", "你的车九点到。", "我十点到期。",
                      "她说，十点到图书馆。", "我听说他十点到。", "我十点到不了，别等我。"):
            with self.subTest(words=words):
                self.assertIsNone(meeting_eta.promised(words, now))
        for words, clock in (("我上午九点到十二点上班，十二点半到书店，你想看什么？", "12:30"),
                             ("我十点到图书馆。你呢？", "10:00"), ("你几点走？我十点到家。", "10:00"),
                             ("我十分钟内到，你还在吗？", "09:11"), ("我十点到图书馆，你几点到灯塔？", "10:00"),
                             ("我九点到一号楼。", "09:00"), ("我九点到十二点上班，打车后我12:30到。", "12:30")):
            with self.subTest(words=words):
                self.assertEqual(meeting_eta.promised(words,now)[0], rig.at("2026-11-30", clock))
        self.assertFalse(appointment_time("好，我值九点到十二点的班。", now))
        self.assertEqual(appointment_time("我九点到十二点上班，十二点半在图书馆碰头。", now),
                         rig.at("2026-11-30", "12:30"))

    async def test_actual_shift_messages_are_neither_etas_nor_agreements(self):
        await self.save([self.row("19:30","明早八点图书馆门口见，好吗？")])
        pair = await self.request()
        for text in ("早，我也刚进门。我报了上午班——九点到十二点，下午还能空出来做点别的。",
                     "我报了上午班，09:00到12:00，你呢？", "我九点到十二点有班，先试一班正式的多好。"):
            self.assertFalse(rig.action.is_local(await self.say(pair,text)))
            self.assertEqual(self.sent[-1]["text"], text)
        self.reader.assert_not_awaited()
        self.assertEqual((len(self.sent),self.finds),(3,[]))
        self.assertFalse(await self.save([self.row("19:38","好，我报了上午班，九点到十二点。",True)]))

    async def test_separate_promise_checked_without_splitting_actions(self):
        self.reader.side_effect=None
        self.reader.return_value=self.watch_view(kind="trip",to="library",eta="19:56")
        pair=await self.request()
        bad="我九点到十二点上班，19:52 到图书馆，你几点到灯塔？"
        for effect in (dict(give="map"),dict(invite=True),dict(answer="yes"),dict(treat="tea")):
            result=await self.call(*pair,"world_say",fish="#9101",text=bad,**effect)
            self.assertTrue(rig.action.is_local(result))
            self.assertIn("19:52 到图书馆",rig.action.raw_text(result))
            self.assertNotIn("上班",rig.action.raw_text(result))
        self.assertEqual(self.sent,[])
        ok=bad.replace("19:52","19:56")
        self.assertFalse(rig.action.is_local(await self.say(pair,ok)))
        self.assertEqual([x["text"] for x in self.sent],[ok])


if __name__ == "__main__":
    main()
