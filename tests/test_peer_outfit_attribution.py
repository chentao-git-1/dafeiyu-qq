"""Synthetic two-person frames through the native profile, delivery and archive hooks."""
import asyncio
from collections import Counter
from contextlib import closing
import json
import sqlite3
from types import MethodType, SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_draw_scene_contract as scene
from test_draw_scene_contract import native
from dafeiyu.life import peer_looks as looks, portrait_book as book, portrait_traits as traits
from dafeiyu.media.drawing.works import WorkHistory
from data.plugins.dafeiyu_dialogue import handovers, peer_outfits as outfits, portraits


PAIR = "小湾和蓝团在窗边合影"
EFFECT = "红毛衣贴合胸鳍"
NOTE = "圆润的身形像一颗蓝色水珠"


class Pair(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        scene.DrawScene.setUp(self)
        self.drawer.image_dir = self.root / "frames"
        self.drawer.image_dir.mkdir()
        self.drawer.works = WorkHistory(self.drawer.image_dir)
        self.db = self.root / "private_handover.db"
        self.personal = NS(db=self.root / "living.db")
        self.ctx = ("synthetic-scope", 7, 0)
        origin = native.Event.unified_msg_origin
        for module in (portraits, book.guard):
            self.enterContext(patch.object(module, "OWNER", "11"))
            self.enterContext(patch.object(module, "ORIGIN", origin))
        self.enterContext(patch.object(book.guard, "identity", return_value=self.ctx))
        self.enterContext(patch.object(handovers, "receipt_scope", return_value=(self.ctx[0], 0)))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE scopes(scope TEXT PRIMARY KEY,actor TEXT,origin TEXT)")
            db.execute("INSERT INTO scopes VALUES(?,?,?)", (self.ctx[0], "11", origin))
        self.people = {"101":dict(book.empty("小湾"), card={"外貌":"茶色短发"}),
                       "202":dict(book.empty("蓝团"), card={"外貌":"圆滚滚的蓝鲸鱼，鱼身"})}
        book.save(self.personal, self.ctx, self.people)
        looks.load(self.personal, self.ctx)
        self.live = {"#101":"小湾#101\n> 外貌：茶色短发\n> 穿着：白衬衫",
                     "#202":"蓝团#202\n> 外貌：圆滚滚的蓝鲸鱼，鱼身\n> 穿着：红毛衣\n> 配饰：蓝围巾"}
        self.reads = []
        async def profile(wrapper, fish):
            if fish == "#101":
                await asyncio.sleep(0)
            self.reads.append(fish)
            return self.live[fish]
        reader = NS(scope=self.ctx[0], epoch=7, tools=lambda name, drawing:(NS(call=profile), "ready"))
        self.worker = NS(scope=self.ctx, plugin=self.app, book=self.personal, people=self.people,
                         index=traits.Index(self.people), stats=Counter(), ideas={}, reader=reader,
                         note=lambda *args:None)
        self.app.peer_portraits = self.worker
        self.app.growth_enabled = lambda:False
        self.app.context.get_using_provider_async = AsyncMock(return_value=object())
        self.style = AsyncMock(return_value=NS(completion_text=json.dumps(
            {"1":{"本次画法":EFFECT,"形象理解":NOTE}}, ensure_ascii=False)))
        self.app.metered_provider = lambda *_:NS(text_chat=self.style)
        self.app.prepare_peer_picture = MethodType(native.Dialogue.prepare_peer_picture, self.app)
        self.app.peer_picture_delivered = MethodType(native.Dialogue.peer_picture_delivered, self.app)

    def event(self):
        event = native.Event("按实际穿搭画两位鱼友的合影")
        event.set_extra("dafeiyu_context_epoch", 7)
        return event

    def rows(self, sql):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql).fetchall()

    async def draw(self, status, brief=PAIR):
        event = self.event()
        event.set_extra("dafeiyu_reply_delivery", {})
        event.set_extra("dafeiyu_verified_photo", True)
        event.set_extra("dafeiyu_shutter_scene", scene.SCENE)
        self.app.photo_before_draw = AsyncMock(return_value=(scene.SCENE, ""))
        async def send(chain):
            if status == "rejected":
                return False
            if status == "confirmed":
                event.set_extra("dafeiyu_confirmed_delivery", [
                    {"kind":"reply","media_types":["image"],"mid":str(self.render.await_count)}])
        event.send = send
        return await self.drawer._draw(event, brief, "story_photo")

    async def test_single_conflict_belongs_to_second_subject_not_first_slot(self):
        with self.assertLogs(outfits.LOG, level="INFO") as log:
            result = await self.draw("confirmed")
        self.assertIn("已发送", result)
        self.assertIn("subjects=2 live=2 conflicts=1 choices=1", str(log.output))
        self.assertIn("interpretations_saved=1", str(log.output))
        self.assertEqual(self.reads, ["#202", "#101"])
        slots = json.loads(self.style.await_args.kwargs["prompt"])["出镜资料"]
        self.assertEqual(list(slots), ["1"])
        self.assertEqual(slots["1"]["称呼"], "蓝团")
        cast = self.rows("SELECT peer,checked,decision,composition FROM peer_visual_cast ORDER BY peer")
        self.assertEqual(cast, [("101",1,"regular",""), ("202",1,"chosen",EFFECT)])
        self.assertEqual(self.rows("SELECT peer,interpretation FROM peer_visual_choices"), [("202", NOTE)])
        self.assertEqual(set(self.worker.ideas), {"202"})
        self.assertEqual(len(self.drawer.works.recent("11", native.Event.unified_msg_origin)), 1)
        expected = json.loads(self.vision.await_args.kwargs["prompt"].split("：", 1)[1])["出镜鱼友"]
        self.assertEqual(expected[0]["本次衣饰"], {"穿着":"白衬衫"})
        self.assertNotIn("本次画法", expected[0])
        self.assertEqual(expected[1]["本次衣饰"], {"穿着":"红毛衣", "配饰":"蓝围巾"})
        self.assertEqual(expected[1]["本次画法"], EFFECT)

    async def test_reversed_second_frame_keeps_both_casts_but_deduplicates_the_same_note(self):
        with self.assertLogs(outfits.LOG, level="INFO") as log:
            for brief in (PAIR, "蓝团和小湾在海边合影"):
                self.assertIn("已发送", await self.draw("confirmed", brief))
        entries = "\n".join(log.output)
        self.assertEqual(entries.count("subjects=2 live=2 conflicts=1 choices=1"), 2)
        self.assertEqual(entries.count("interpretations_saved=1"), 1)
        self.assertEqual(self.rows("SELECT peer,decision,COUNT(DISTINCT work) FROM peer_visual_cast "
                                   "GROUP BY peer,decision ORDER BY peer"), [("101","regular",2), ("202","chosen",2)])
        self.assertEqual(self.rows("SELECT peer,interpretation FROM peer_visual_choices"), [("202", NOTE)])
        rows = json.loads(self.vision.await_args.kwargs["prompt"].split("：", 1)[1])["出镜鱼友"]
        self.assertEqual(rows[0]["本次画法"], EFFECT)
        self.assertEqual(rows[1]["本次衣饰"], {"穿着":"白衬衫"})

    async def test_unconfirmed_rejected_and_unarchived_images_do_not_create_artist_memory(self):
        self.vision.return_value = NS(completion_text="mismatch:subject")
        self.assertIn("未发送", await self.draw("confirmed"))
        self.vision.return_value = NS(completion_text="match")
        for status in ("unconfirmed", "rejected"):
            self.assertIn("未确认", await self.draw(status))
        self.assertFalse(self.drawer.works.recent("11", native.Event.unified_msg_origin))
        with patch.object(self.drawer.works, "record", return_value=None):
            self.assertIn("已发送", await self.draw("confirmed"))
        self.assertEqual(self.render.await_count, 4)
        self.assertFalse(self.rows("SELECT * FROM peer_visual_cast"))
        self.assertFalse(self.rows("SELECT * FROM peer_visual_choices"))
        self.assertFalse(self.worker.ideas)

    async def test_missing_portrait_does_not_reassign_or_erase_other_cast_members(self):
        event = self.event()
        _, receipt = await outfits.prepare(self.app, event, "蓝团和小湾合影", False, 30)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DELETE FROM peer_portraits WHERE peer='202'")
        await outfits.delivered(self.app, event, receipt, "drawing:partial")
        self.assertEqual(self.rows("SELECT peer,decision FROM peer_visual_cast"), [("101","regular")])
        self.assertFalse(self.rows("SELECT * FROM peer_visual_choices"))
        self.assertFalse(self.worker.ideas)

    async def test_two_conflicts_one_valid_answer_and_retry_for_the_missing_slot_only(self):
        self.live["#101"] = "小湾#101\n> 外貌：茶色短发，穿黑白女仆装\n> 穿着：白衬衫"
        self.style.side_effect = [NS(completion_text=json.dumps(
            {"2":{"本次画法":EFFECT,"形象理解":NOTE}})), NS(completion_text="{}")]
        self.assertIn("已发送", await self.draw("confirmed"))
        prompts = [json.loads(call.kwargs["prompt"])["出镜资料"] for call in self.style.await_args_list]
        self.assertEqual([set(p) for p in prompts], [{"1","2"}, {"1"}])
        self.assertEqual(prompts[1]["1"]["称呼"], "小湾")
        self.assertEqual(self.rows("SELECT peer,decision,composition FROM peer_visual_cast ORDER BY peer"),
                         [("101","unresolved",""), ("202","chosen",EFFECT)])
        self.assertEqual(self.rows("SELECT peer,interpretation FROM peer_visual_choices"), [("202",NOTE)])

    async def test_wrong_number_and_changed_privacy_epoch_fail_closed(self):
        self.live["#101"] = self.live["#202"]
        event = self.event()
        frame, receipt = await outfits.prepare(self.app, event, PAIR, False, 30)
        rows = json.loads(frame[frame.index("{"):])["出镜鱼友"]
        self.assertNotIn("本次查到的衣饰", rows[0])
        self.assertEqual(rows[1]["本次查到的衣饰"]["穿着"], "红毛衣")
        event.set_extra("dafeiyu_context_epoch", 8)
        await outfits.delivered(self.app, event, receipt, "drawing:changed")
        self.assertFalse(self.rows("SELECT * FROM peer_visual_cast"))
        self.assertFalse(self.rows("SELECT * FROM peer_visual_choices"))

    async def test_profile_stops_at_another_residents_header(self):
        self.live["#101"] = "小湾#101\n> 外貌：茶色短发\n蓝团#202\n> 穿着：红毛衣"
        frame, receipt = await outfits.prepare(self.app, self.event(), PAIR, False, 30)
        rows = json.loads(frame[frame.index("{"):])["出镜鱼友"]
        self.assertNotIn("本次查到的衣饰", rows[0])
        self.assertIn("未能核实", rows[0]["本次穿着状态"])
        self.assertEqual(rows[1]["本次查到的衣饰"]["穿着"], "红毛衣")
        self.assertEqual([r[:2] for r in receipt[2]], [("101",False), ("202",True)])

    def test_foreign_clothes_and_speech_do_not_overwrite_first_profile(self):
        for tail in ("蓝团#202\n穿着：红毛衣", "蓝团#202（当面，今天 09:50）：\n> 配饰：蓝围巾",
                     "姓名：蓝团#202\n衣服：红毛衣", "小湾#101（消息，今天 09:50）：\n> 配饰：蓝围巾"):
            with self.subTest(tail=tail):
                parsed = traits.card("小湾#101\n穿着：白衬衫\n" + tail, "101")
                self.assertEqual(parsed, ("小湾", {"穿着":"白衬衫"}))
        own = traits.card("小湾#101\n简介：常和蓝团#202一起看海\n穿着：白衬衫", "101")
        self.assertEqual(own, ("小湾", {"穿着":"白衬衫"}))


if __name__ == "__main__":
    unittest.main(argv=[__file__])
