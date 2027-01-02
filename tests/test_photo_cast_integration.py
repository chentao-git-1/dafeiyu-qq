"""Private photo handoff through the real cast, review and OneBot wrappers, offline."""
import asyncio
import json
import unittest
from types import MethodType, SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import test_peer_single_frame as frame
import test_private_draw_wire_note as wire
from test_fishworld_followthrough import Event, drawing
from dafeiyu.initiative import continuity
from dafeiyu.life import portrait_book, portrait_traits
from dafeiyu.media.drawing.intent import IntentContext
from data.plugins.astrbot_plugin_dafeiyu_draw import background
from data.plugins.dafeiyu_dialogue import portraits


OWN = "红毛衣"
LAN = "柠檬黄雨衣"
WAN = "格子睡衣"


class PhotoCastIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        frame.SingleFrame.setUp(self)
        self.worker.seen_labels = {}
        self.worker.observe_labels = MethodType(portraits.Painter.observe_labels, self.worker)
        profile = self.worker.reader.tools
        self.roster = AsyncMock(return_value="")
        self.worker.reader.tools = lambda name, drawing: (
            profile(name, drawing) if name == "world_profile" else (NS(call=self.roster), "ready"))
        self.live["#101"] = "小湾#101\n> 外貌：茶色短发\n> 穿着：" + WAN
        self.app.photo_before_draw.return_value = (dict(
            look=OWN, photo_place="图书馆", travel=False, in_vehicle=False,
            lighting={"时段":"白天", "天气":"阴", "季节":"冬季", "北京时间":"2027-01-01 10:30", "依据":"合成样本"},
        ), "")
        self.app.learning_store = lambda: NS(context_epoch=lambda:7)
        # Use the real request and continuation methods instead of the fixture's new-shot stub.
        drawer = drawing.DafeiyuDraw.__new__(drawing.DafeiyuDraw)
        drawer.__dict__.update(vars(self.drawer))
        del drawer._intent, drawer._draw
        drawer.intent_context = IntentContext()
        drawer.pending, drawer.closing, drawer.background_tasks = None, False, set()
        self.drawer = drawer
        self.enterContext(patch.object(drawing, "_drawing_access", return_value=("fixture", {})))
        self.enterContext(patch.object(drawing, "_prepare_route", AsyncMock()))
        self.enterContext(patch.object(background, "ORIGIN", Event.unified_msg_origin))
        for module in (background, continuity):
            self.enterContext(patch.object(module, "OWNER", "11"))
        await wire.WireNote.asyncSetUp(self)
        self.app.context.get_platform = lambda *_: NS(bot=self.bot)
        self.app.context.send_message = AsyncMock(side_effect=self.send_image)

    async def send_image(self, origin, chain):
        self.assertEqual(origin, Event.unified_msg_origin)
        self.assertEqual(len(chain.chain), 1)
        self.assertIsInstance(chain.chain[0], drawing.Image)
        return await self.bot.call_action("send_private_msg", user_id="11", self_id=wire.BOT,
                                          message=[wire.IMAGE])

    def register_lan(self, *, alias=False):
        name = "蓝湾" if alias else "澜"
        self.people["451"] = dict(portrait_book.empty(name), aliases=["澜"] if alias else [])
        portrait_book.save(self.personal, self.ctx, {"451":self.people["451"]})
        self.worker.index = portrait_traits.Index(self.people)
        self.live["#451"] = name + "#451\n> 外貌：银色长发\n> 穿着：" + LAN

    async def shoot(self, request, draft, *, verdict="match", face=True):
        event = Event(request)
        event.message_obj.message_id = str(Event.seq)
        event.get_messages = lambda: []
        event.set_extra("dafeiyu_context_epoch", 7)
        event.set_extra("dafeiyu_world_activity", {"intent":"current"})
        event.set_extra("dafeiyu_reply_delivery", {})
        self.vision.return_value = NS(completion_text=verdict)
        self.reads.clear()
        for mock in (self.roster, self.render, self.vision, self.app.context.send_message, self.wire):
            mock.reset_mock()
        await self.drawer.prepare_drawing(event, NS(system_prompt="", func_tool=None))
        await self.drawer.draw_tool(event, draft, "story_photo", shows_face=face)
        await asyncio.gather(*self.drawer.background_tasks)
        self.render.assert_awaited_once()
        self.vision.assert_awaited_once()
        rendered = self.render.await_args.args[1]
        review = json.loads(self.vision.await_args.kwargs["prompt"].split("：", 1)[1])
        return rendered, review, self.render.await_args.kwargs["reference"]

    def assert_sent(self, *, note=False):
        parts = [wire.IMAGE, wire.NOTE] if note else [wire.IMAGE]
        self.app.context.send_message.assert_awaited_once()
        self.wire.assert_awaited_once_with("send_private_msg", user_id="11", self_id=wire.BOT, message=parts)

    async def assert_self_only(self, request="拍张你的单人照", draft="听澜穿红毛衣站在窗边"):
        text, review, ref = await self.shoot(request, draft)
        self.assertEqual(self.reads, [])
        self.roster.assert_not_awaited()
        self.assertNotIn(LAN, text)
        self.assertNotIn(LAN, str(review))
        self.assertNotIn("出镜鱼友", review)
        self.assertIn("听澜辨认参考", review)
        self.assertIn(OWN, text)
        self.assertEqual(ref, self.sheet)
        self.assert_sent()

    async def test_registered_lan_does_not_join_a_self_portrait(self):
        await self.assert_self_only()
        self.register_lan()
        await self.assert_self_only()

    async def test_alias_does_not_join_a_self_portrait(self):
        self.register_lan(alias=True)
        await self.assert_self_only(draft="陈听澜站在窗边翻书")

    async def test_recent_label_alone_does_not_join_a_self_portrait(self):
        city = self.app.context.get_registered_star("astrbot_plugin_fishworld").star_cls
        city.store.data["talk_at"] = {"澜#451":1}
        self.live["#451"] = "澜#451\n> 穿着：" + LAN
        await self.assert_self_only()
        text, review, _ = await self.shoot("拍你和鱼友澜的合照", "陈听澜与鱼友澜在窗边合影", verdict="minor")
        self.assertEqual(self.reads, ["#451"])
        self.assertIn(LAN, text)
        self.assertIn(LAN, str(review))
        self.assert_sent()

    async def test_request_fallback_does_not_extract_lan_from_tinglan(self):
        self.register_lan()
        await self.assert_self_only("拍张听澜的照片", "她站在窗边翻书")

    async def test_explicit_lan_in_group_then_return_to_self_portrait(self):
        self.register_lan()
        text, review, ref = await self.shoot("拍你和鱼友澜#451的合影", "鱼友澜#451与陈听澜在窗边合影",
                                             verdict="mismatch:clothing")
        self.assertEqual(self.reads, ["#451"])
        self.assertEqual(ref, self.sheet)
        self.assertIn(OWN, text)
        self.assertIn(LAN, text)
        peer, = review["出镜鱼友"]
        self.assertEqual(peer["本次衣饰"]["穿着"], LAN)
        self.assertNotIn(OWN, str(peer))
        self.assert_sent(note=True)
        await self.assert_self_only("再拍一张，只拍你自己", "听澜穿红毛衣站在窗边")

    async def test_single_peer_uses_current_clothes_in_both_packets(self):
        for request, draft, face, framing in (
            ("给小湾拍张单人照", "小湾穿着旧棉服和牛仔裤，在窗边翻书", True, ("窗边翻书",)),
            ("再拍一张", "小湾一个人睡在沙发，单人中景，小湾穿着灰毛衣和牛仔裤", False, ("睡在沙发", "单人中景")),
        ):
            with self.subTest(request=request):
                text, review, ref = await self.shoot(request, draft, face=face)
                self.assertEqual(self.reads, ["#101"])
                self.assertIsNone(ref)
                self.assertNotIn("听澜辨认参考", review)
                self.assertNotIn("听澜入镜时的穿着", review)
                self.assertNotIn("蓝紫色长发", text)
                for detail in framing:
                    self.assertIn(detail, text)
                peer, = review["出镜鱼友"]
                self.assertEqual(peer["本次衣饰"]["穿着"], WAN)
                for packet in (text, str(review)):
                    self.assertIn(WAN, packet)
                    self.assertNotRegex(packet, "棉服|毛衣|牛仔裤")
                self.assert_sent()

    async def test_requested_costume_survives_current_outfit_lookup(self):
        text, review, ref = await self.shoot("给小湾换成紫色连衣裙拍一张", "听澜掌镜，小湾换成紫色连衣裙在窗边读书",
                                             face=False)
        self.assertEqual(self.reads, ["#101"])
        self.assertIsNone(ref)
        self.assertIn("小湾", text)
        self.assertIn("紫色连衣裙", text)
        self.assertIn("窗边读书", text)
        self.assertNotIn(OWN, text)
        self.assertNotIn(WAN, str(review))
        self.assert_sent()

    async def test_subject_conflict_still_vetoes_clothing_exception(self):
        self.register_lan()
        await self.shoot("拍你和澜#451的合影", "鱼友澜#451与陈听澜在窗边合影", verdict="mismatch:clothing, subject")
        self.assertEqual(self.reads, ["#451"])
        self.app.context.send_message.assert_not_awaited()
        self.wire.assert_not_awaited()
        self.assertFalse(self.drawer.works.recent("11", Event.unified_msg_origin))
        status = background.recent_status(self.drawer.works, 7)
        self.assertIn("主体", status["状态"])
        self.assertIn("未发送", status["状态"])


if __name__ == "__main__":
    unittest.main(argv=[__file__])
