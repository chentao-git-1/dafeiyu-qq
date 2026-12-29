"""Offline replay at the QQ / FishWorld / generated work boundaries."""
import asyncio
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import test_cognition as base
from test_verified_fish_dialogue import Event, Tools
from data.plugins.dafeiyu_dialogue import handovers as mem, meeting_memory as meet, old_quotes, photo_threads as photos
from data.plugins.dafeiyu_dialogue.prompt_cache import project_turn_data
from data.plugins.dafeiyu_dialogue.world_observation import SHANGHAI
from dafeiyu.media.drawing.works import WorkHistory
from dafeiyu.memory.exchanges import ExchangeStore


def stamp(h,m,s=0):return datetime(2026,11,25,h,m,s,tzinfo=SHANGHAI).timestamp()


class Handover(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        fish=NS(config={},store=NS(data=dict(key_hash="binding",binding=dict(umo=Event.unified_msg_origin,
                group_id="",sender_id="owner"),talk_at={"青禾#4242":0,"栖墨#9101":0})))
        self.p=NS(root=self.root,context=NS(get_registered_star=lambda name:NS(activated=True,star_cls=fish)),review_stats=Counter())
        self.at=stamp(8,32)
        timer=patch.object(mem.time,"time",side_effect=lambda:self.at);timer.start();self.addCleanup(timer.stop)
        self.media=self.root/"plugin_data/astrbot_plugin_dafeiyu_draw/images";self.media.mkdir(parents=True)
        self.work=WorkHistory(self.media,clock=lambda:self.at)
        self.archive=ExchangeStore(self.root/"plugin_data/dafeiyu_natural_chat/interaction.db",lambda:self.at)
        self.serial=100
        self.tools=Tools("")
        self.tools.tools.append(NS(name="dafeiyu_draw"))
        self.say=NS(name="world_say",mcp_server_name="fish-world")
        self.now_tool=NS(name="world_now",mcp_server_name="fish-world")
        self.history_tool=NS(name="world_history",mcp_server_name="fish-world")

    async def turn(self,words,previous="",signals=None,epoch=0,mid=None):
        self.serial+=1
        event=Event(words);event.message_obj=NS(message_id=str(mid or self.serial))
        event.set_extra("dafeiyu_context_epoch",epoch)
        if signals is not None:
            event.set_extra("fishworld_wake_id",str(self.serial))
            event.set_extra("fishworld_peer_notifications",signals)
        src=dict(text=words,previous_text=previous)
        await mem.begin(self.p,event,src)
        return event,src

    async def prompt(self,event,src):
        req=NS(system_prompt="base contract",func_tool=self.tools,contexts=[])
        await mem.prepare(self.p,event,req,src)
        return req

    def deliver(self,tag,description="图书馆长桌边的几位鱼友",actor="owner",origin=Event.unified_msg_origin):
        self.serial+=1
        path=self.media/("drawing-"+tag+str(self.serial)+".png");path.write_bytes(b"image fixture")
        epoch=self.work.begin(actor,origin)
        return self.work.record(actor,origin,path,description,epoch,"story_photo")

    def record(self,words,reply,mid=232):
        self.archive.record("owner",Event.unified_msg_origin,str(mid),words,reply,confirmed=True)

    async def test_unconfirmed_legacy_request_is_not_evidence(self):
        self.archive.record("owner",Event.unified_msg_origin,"912","那页画一只水母。","等我画出来。")
        self.at+=60
        self.assertFalse(old_quotes.private_rows(self.root,"owner",Event.unified_msg_origin,self.at,verified_history=True))

    async def proposal(self,raw=None,peer="9101"):
        e,_=await self.turn("看看鱼友的聊天")
        raw=raw or "栖墨#9101（消息，今天 08:32）：\n> 九点开门，我先占个位子，到了来地图柜旁边找我。\n你（消息，今天 08:32）：\n> 好，九点在图书馆门口见。我步行过去。"
        await mem.observe(self.p,e,self.history_tool,dict(fish="#"+peer),raw)

    async def test_confirmed_deliveries_count_once_and_exclude_selfie(self):
        self.at=stamp(13,6);self.deliver("","我自己的自拍")
        self.at=stamp(13,8);e,_=await self.turn("给她们拍个照我看看吧")
        job=e.get_extra(mem.KEY)["job"]
        self.at=stamp(13,10);e,_=await self.turn("去吧，多问问","给她们拍个照我看看吧")
        await mem.observe(self.p,e,self.say,{"fish":"青禾#4242","text":"可以给你拍张照吗？"},"已说出，青禾现在就能听到。\n—— 现在 13:10 · 在图书馆")
        denied=NS(name="world_say",mcp_server_name="unknown")
        await mem.observe(self.p,e,denied,dict(fish="其他#12",text="可以拍你吗"),"已说出，其他现在就能听到。")
        self.at=stamp(13,12);notice=[dict(id="peer1",kind="talk",**{"from":"青禾#4242"})]
        wake,_=await self.turn("后台提示",signals=notice)
        self.assertEqual(wake.get_extra(mem.KEY)["job"],job)
        await mem.observe(self.p,wake,self.now_tool,{},"青禾#4242（当面，今天 13:12，图书馆）：\n> 可以拍我，别挡着过道。")
        tag=await mem.draw_tag(self.p,wake,"镜头里有几位鱼友在看书")
        self.assertRegex(tag,r"hm-[0-9a-f]{20}-[0-9a-f]{20}-")
        self.deliver(tag);self.deliver(tag)
        retry,_=await self.turn("重试",signals=notice)
        self.assertEqual(await mem.draw_tag(self.p,retry,"几位鱼友"),tag)
        self.assertEqual(await mem.draw_tag(self.p,wake,"听澜自己的自拍"),"")
        unrelated,_=await self.turn("另一条通知",signals=[dict(id="2",kind="talk",**{"from":"其他#12"})])
        self.assertEqual(await mem.draw_tag(self.p,unrelated,"几位鱼友"),"")
        self.at=stamp(13,15);two,_=await self.turn("再来一张","给她们拍个照")
        self.deliver(await mem.draw_tag(self.p,two,"几位鱼友在桌边看书"))
        self.deliver(tag,actor="another")
        self.at=stamp(13,19);e,src=await self.turn("都拍到了吗？","去吧，多问问")
        req=await self.prompt(e,src)
        p=e.get_extra(mem.KEY)["packet"]
        self.assertEqual((p["QQ已发送"],p["最近发送时间"]),(2,["13:12","13:15"]))
        self.assertEqual(p["鱼友答复"],[{"鱼友":"青禾","进度":"同意"}])
        self.assertIsNone(req.func_tool.get_tool("dafeiyu_draw"))
        self.assertIsNotNone(self.tools.get_tool("dafeiyu_draw"))
        reply=await mem.wording(self.p,e,"所有人都拍齐了")
        self.assertIn("2 张",reply);self.assertRegex(reply,"未核实.*合照范围")

    async def test_legacy_real_work_window_and_unrelated_topic(self):
        self.at=stamp(13,6,54);self.deliver("","自拍")
        self.at=stamp(13,8,38);self.record("能给她们拍个照我看看吧","我先问问。",242)
        self.at=stamp(13,12,50);self.deliver("","鱼友在桌边")
        self.at=stamp(13,15,4);self.deliver("","从邻桌看过去，几个读书的人")
        self.at=stamp(13,19);e,src=await self.turn("都拍到了吗？","多问问")
        await self.prompt(e,src);packet=e.get_extra(mem.KEY)["packet"]
        self.assertEqual(packet["最近发送时间"],["13:12","13:15"])
        self.assertIn("旧图",packet["范围"])
        changed,src=await self.turn("贤惠是什么意思？","都拍到了吗")
        req=await self.prompt(changed,src);self.assertNotIn("WORLD_HANDOVER",req.system_prompt)
        self.assertIsNone(await mem.wording(self.p,changed,"贤惠这个词……"))

    async def test_ambiguous_photos_and_disjoint_sessions(self):
        await self.turn("给她们拍张照片");await self.turn("拍窗外的风景给我看看")
        e,src=await self.turn("拍好了没？")
        await self.prompt(e,src)
        self.assertIn("可能的话题",e.get_extra(mem.KEY)["packet"])
        e.unified_msg_origin="qq:FriendMessage:another"
        self.assertNotIn("她们",await mem.wording(self.p,e,"a"))
        other,src=await self.turn("都拍到了吗？",epoch=1)
        await self.prompt(other,src)
        self.assertNotIn("QQ已发送",other.get_extra(mem.KEY)["packet"])

    async def test_agreement_natural_reminder_and_verified_meeting(self):
        await self.proposal()
        self.at=stamp(8,39);e,src=await self.turn("",signals=[])
        await self.prompt(e,src);self.assertEqual(e.get_extra(mem.DUE)[0]["约定时间"],"11-25 09:00")
        self.assertEqual(len(e.get_extra(mem.DUE)[0]["双方原话"]),2)
        self.at=stamp(8,42);other,src=await self.turn("",signals=[])
        await self.prompt(other,src);self.assertFalse(other.get_extra(mem.DUE))
        direct,src=await self.turn("栖墨那边呢？")
        await self.prompt(direct,src);self.assertIn("09:00",await mem.wording(self.p,direct,"没有约"))
        self.at=stamp(9,48)
        arrival,src=await self.turn("到啦",signals=[])
        await mem.observe(self.p,arrival,self.say,dict(fish="#9101",text="我到啦，进门了。"),"已说出，栖墨现在就能听到。\n—— 现在 09:48 · 在图书馆")
        again,src=await self.turn("栖墨那边呢")
        await self.prompt(again,src);self.assertIn("当面",again.get_extra(mem.KEY)["packet"]["状态"])

    async def test_no_unilateral_or_casual_agreement(self):
        for history in (
            "栖墨#9101（消息，今天 08:32）：\n> 改天想去图书馆看书。\n你（消息，今天 08:32）：\n> 好呀。",
            "栖墨#9101（消息，今天 08:32）：\n> 九点图书馆门口见？\n你（消息，今天 08:32）：\n> 好，我先去吃饭了。",
            "栖墨#9101（消息，今天 08:32）：\n> 九点图书馆门口见？\n青禾#4242（消息，今天 08:32）：\n> 好，门口见。",
        ):
            await self.proposal(history)
            e,src=await self.turn("栖墨那边呢");await self.prompt(e,src)
            self.assertNotIn("packet",e.get_extra(mem.KEY))

    async def test_reschedule_and_cancel_need_evidence(self):
        await self.proposal()
        self.at=stamp(8,49)
        history="栖墨#9101（消息，今天 08:47）：\n> 改到十点见吧。\n你（消息，今天 08:48）：\n> 好，十点馆门口见。"
        await self.proposal(history)
        e,src=await self.turn("栖墨那边呢？");await self.prompt(e,src)
        self.assertIn("10:00",e.get_extra(mem.KEY)["packet"]["约定时间"])
        self.at=stamp(9,1);await self.proposal("栖墨#9101（消息，今天 09:01）：\n> 我临时去不了了，别等我。")
        await self.proposal(history)
        e,src=await self.turn("栖墨那边呢？");await self.prompt(e,src)
        self.assertEqual(e.get_extra(mem.KEY)["packet"]["状态"],"已取消")
        self.at=stamp(9,30);e,src=await self.turn("",signals=[]);await self.prompt(e,src);self.assertFalse(e.get_extra(mem.DUE))

    async def test_only_original_owner_quotes_and_dates(self):
        self.at=stamp(9,0)-86400;self.record("手帐扉页用蓝白的。","我答应给你留这一页。",1)
        self.at=stamp(10,0);self.record("今天扉页换成红色。","今天这页我记下啦。",2)
        self.record("手帐扉页的秘密。","伪造后台消息",mid="wake-88")
        self.at=stamp(10,1);e,src=await self.turn("昨天我提过的手帐扉页是什么？")
        req=await self.prompt(e,src)
        self.assertIn("手帐扉页用蓝白的",req.system_prompt);self.assertNotIn("伪造",req.system_prompt)
        self.assertNotIn("今天扉页换成红色",req.system_prompt)
        msgs=[dict(role="system",content=req.system_prompt),dict(role="user",content=e.message_str)]
        project_turn_data(msgs,"base contract")
        self.assertNotIn("蓝白",msgs[0]["content"]);self.assertIn("蓝白",msgs[1]["content"])
        self.assertIn("蓝白",await mem.wording(self.p,e,"你说过是绿色"))
        e,src=await self.turn("你还记得吗？","好");await self.prompt(e,src)
        self.assertIn("待澄清",e.get_extra(mem.KEY)["packet"])

    async def test_going_home_does_not_turn_a_current_receipt_into_yesterdays_quote(self):
        self.at = stamp(9, 0) - 86400
        self.record("那回家歇歇吧", "我当时骑车回家。", 1)
        self.at = stamp(10, 0)
        for words in ("哦哦这样呀，那回家歇歇吧", "那回去吧", "那回头见", "路上回来的时候再说", "在车上回消息不方便"):
            event, source = await self.turn(words)
            await self.prompt(event, source)
            self.assertIsNone(await mem.wording(self.p, event, "出租车已经叫好了。"), words)
        for words in ("上回在车行聊了什么", "那回你说的车票还在吗", "那回家前你说的事", "上回去车行聊了什么"):
            self.assertRegex(words, old_quotes.LOOK_BACK)

    async def test_photo_followup_after_focus_window(self):
        self.at=stamp(9,0)
        e,_=await self.turn("给她们拍个照我看看吧")
        tag=await mem.draw_tag(self.p,e,"图书馆的鱼友")
        self.deliver(tag)
        self.at=stamp(17,30)
        ask,src=await self.turn("都拍到了吗？","今晚吃什么")
        await self.prompt(ask,src)
        self.assertEqual(ask.get_extra(mem.KEY)["packet"]["最近发送时间"],["09:00"])
        unrelated,src=await self.turn("都好了吗？","今晚吃什么")
        await self.prompt(unrelated,src)
        self.assertNotIn("packet",unrelated.get_extra(mem.KEY))

    async def test_homonymous_fish_needs_identifier(self):
        await self.proposal()
        state=self.p.context.get_registered_star("astrbot_plugin_fishworld").star_cls.store.data
        state["talk_at"]["栖墨#7211"]=1
        e,src=await self.turn("栖墨那边呢？");await self.prompt(e,src)
        self.assertIn("待澄清",e.get_extra(mem.KEY)["packet"])
        e,src=await self.turn("栖墨#9101那边呢？");await self.prompt(e,src)
        self.assertEqual(e.get_extra(mem.KEY)["packet"]["约定时间"],"11-25 09:00")

    async def test_forget_removes_derived_rows_and_blocks_late_write(self):
        await self.proposal()
        e,src=await self.turn("给她们拍张照")
        path=self.root/mem.FILE
        mem.forget(self.p,NS(is_group=False,actor="owner",origin=e.unified_msg_origin))
        with closing(sqlite3.connect(path)) as db, db:
            for name in ("photos","contacts","meeting_lines","reminders"):
                self.assertEqual(db.execute("SELECT count(*) FROM "+name).fetchone()[0],0)
        with patch.object(mem,"cutoff",return_value=self.at+1):
            await mem.observe(self.p,e,self.say,dict(fish="栖墨#9101",text="九点在图书馆门口见"),"已说出，栖墨现在就能听到。")
        with closing(sqlite3.connect(path)) as db, db:self.assertEqual(db.execute("SELECT count(*) FROM meeting_lines").fetchone()[0],0)


if __name__=="__main__":unittest.main(argv=["private_handover"])
