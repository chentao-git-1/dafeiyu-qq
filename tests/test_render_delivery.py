"""QQ render-only progress, transport copies and scene checks. No live providers."""
import asyncio
import base64
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image as PILImage
import test_story_photography as native
from data.plugins.astrbot_plugin_dafeiyu_draw import main as draw, photo_output, photo_reference, scene_check
from data.plugins.dafeiyu_dialogue import turn_progress
from dafeiyu.dialogue.long_tools import DRAW_FRAMING, DRAW_INTERIM, draw_line


def png(mode="RGB", alpha=False):
    stream = io.BytesIO()
    with PILImage.new(mode, (960, 720), "teal") as im:
        if alpha:
            im.putpixel((0, 0), (0, 128, 128, 0))
        im.save(stream, format="PNG", compress_level=0)
    return stream.getvalue()


class RenderDelivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.bot = native.PhotoTool().drawing(self.root)
        self.event = native.f.event("想看看你在做什么")
        self.event.message_obj.raw_message.update(post_type="message", message_type="private")
        self.speech = AsyncMock(return_value=True)
        runtime = NS(replies=NS(send_interim=self.speech))
        self.plugin = NS(config={}, context=NS(get_registered_star=lambda _: NS(star_cls=runtime)))
        self.tool = NS(name="dafeiyu_draw", parameters={"properties":{"prompt":{"type":"string"}}, "required":["prompt"]})
        self.req = NS(func_tool=NS(tools=[self.tool]))
        self.event.set_extra("dafeiyu_native_request", self.req)
        turn_progress.prepare(self.event, self.req, 5)

    async def arm(self, **kwargs):
        await turn_progress.before(self.plugin, self.event, self.tool, kwargs)
        return self.event.get_extra(DRAW_INTERIM)

    async def test_request_only_schema(self):
        schema = self.req.func_tool.tools[0].parameters
        self.assertEqual(list(schema["properties"]), ["interim_text", "prompt"])
        self.assertEqual(schema["required"], ["interim_text", "prompt"])
        self.assertNotIn("interim_text", self.tool.parameters["properties"])
        self.assertEqual(self.tool.parameters["required"], ["prompt"])

    async def test_fallback_uses_current_view_not_raw_prompt_once(self):
        callback = await self.arm(prompt="do not disclose this")
        self.assertTrue(callable(callback))
        self.speech.assert_not_awaited()
        for view in photo_reference.VIEWS:
            text = photo_reference.framing_line("story_photo","1536x1024",True,view,{})
            self.assertEqual(draw_line(text), text)
        self.event.set_extra(DRAW_FRAMING, text)
        await callback(self.event)
        await callback(self.event)
        self.speech.assert_awaited_once_with(self.event, text)
        self.assertNotIn("disclose", text)
        self.assertEqual(self.event.get_extra(turn_progress.KEY), [text])
        self.assertEqual(turn_progress.without_draw_echo(self.event, text+"。接着聊"), "接着聊")

    async def test_missing_draft_keeps_the_tool_result_and_image_together(self):
        callback = await self.arm()
        self.event.set_extra(DRAW_FRAMING, "我把镜头举高一点")
        await callback(self.event)
        call = NS(role="assistant", tool_calls=[{"function":{"name":"dafeiyu_draw","arguments":"{}"}}])
        result = NS(role="tool", content="ok")
        image = NS(role="assistant", content="[图片]", tool_calls=[])
        ctx = NS(messages=[call, result, image])
        turn_progress.save(self.event,ctx)
        turn_progress.save(self.event,ctx)
        self.assertEqual(ctx.messages[0].content,"我把镜头举高一点")
        self.assertEqual(ctx.messages[1:],[call,result,image])

    async def test_explicit_silence_unsuitable_drafts_and_resends(self):
        for text in ("", None, "先等我一下", "已经画完了", "https://example.invalid"):
            self.assertIsNone(await self.arm(interim_text=text))
        self.assertIsNone(await self.arm(action="resend"))
        for phrase in ("只发图片", "只要图", "只发原图", "直接上图", "不用发文字", "不要打字", "/draw abc"):
            self.event.message_str = phrase
            self.assertIsNone(await self.arm(), phrase)
        self.speech.assert_not_awaited()

    async def test_task_group_cancelled_and_stale_turns(self):
        for name in ("fishworld_wake_id", "cron_job", "dafeiyu_semantic_forgetting"):
            self.event.set_extra(name, True)
            self.assertIsNone(await self.arm())
            self.event.set_extra(name, False)
        self.event.message_obj.raw_message["message_type"] = "group"
        self.assertIsNone(await self.arm())
        self.event.message_obj.raw_message["message_type"] = "private"
        for key, value in (("dafeiyu_world_activity", {"cancelled":True}),
                           ("dafeiyu_confirmed_delivery", [{"kind":"reply"}]),
                           ("dafeiyu_reply_delivery", {"expired":True})):
            callback = await self.arm(interim_text="我想拍一下窗边")
            self.event.set_extra(key, value)
            await callback(self.event)
            self.event.set_extra(key, None)
        callback = await self.arm(interim_text="我想拍一下窗边")
        self.event.set_extra("dafeiyu_native_request", NS())
        await callback(self.event)
        self.speech.assert_not_awaited()

    async def test_no_interim_on_fast_result(self):
        await self.arm(interim_text="我想拍一下窗边")
        self.assertEqual(await draw._render(self.event, asyncio.sleep(0, result=123)),123)
        self.speech.assert_not_awaited()

    async def test_model_text_wins_over_lens(self):
        await self.arm(interim_text="我想拍一下窗边")
        self.event.set_extra(DRAW_FRAMING, "我把镜头抬高点")
        with patch.object(draw, "_INTERIM_AFTER", .001):
            result = await draw._render(self.event, asyncio.sleep(.04, result="done"))
        self.assertEqual(result, "done")
        self.speech.assert_awaited_once_with(self.event,"我想拍一下窗边")
        self.assertIsNone(self.event.get_extra(DRAW_INTERIM))

    async def test_native_tool_sends_copy_once_and_keeps_the_original(self):
        original = png()
        calls = []
        async def receive(chain):
            obj = chain.chain[-1]
            received = base64.b64decode(await obj.convert_to_base64())
            calls.append((obj.path,received))
            self.assertTrue(Path(obj.path).is_file())
            return True
        self.event.send = AsyncMock(side_effect=receive)
        await self.arm()
        async def generate(*args, **kwargs):
            await asyncio.sleep(.03)
            return original, ".png", (960,720)
        with patch.object(draw,"_INTERIM_AFTER",.001), patch.object(draw,"generate",side_effect=generate):
            result = await self.bot.draw_tool(self.event, "听澜站在窗台边", "story_photo", shows_face=True)
        self.assertEqual(json.loads(result)["status"], "sent")
        self.speech.assert_awaited_once()
        self.assertEqual(len(calls),1)
        self.assertFalse(Path(calls[0][0]).exists())
        self.assertLess(len(calls[0][1]),len(original)*.8)
        with PILImage.open(io.BytesIO(calls[0][1])) as im:
            self.assertEqual((im.format, im.size),("JPEG",(960,720)))
        self.assertEqual(next(self.bot.image_dir.glob("drawing-*.png")).read_bytes(), original)
        self.assertEqual(len(self.bot.works.recent(str(self.event.get_sender_id()),self.event.unified_msg_origin)),1)

    async def test_unconfirmed_send_is_not_replayed(self):
        self.event.send = AsyncMock(return_value=False)
        with patch.object(draw, "generate", AsyncMock(return_value=(png(),".png",(960,720)))):
            result=await self.bot._draw(self.event,"窗前的听澜","story_photo")
        self.assertIn("发送未确认", result)
        self.event.send.assert_awaited_once()
        self.assertFalse(self.event.get_extra("dafeiyu_image_result"))
        self.assertEqual(self.bot.works.recent(str(self.event.get_sender_id()),self.event.unified_msg_origin),[])

    async def test_copy_failure_falls_back_before_send_only(self):
        path = self.root / "original.png"
        raw = png()
        path.write_bytes(raw)
        with patch.object(photo_output, "qq_copy", side_effect=OSError):
            async with photo_output.qq_upload(path,raw,"story_photo","","") as upload:
                self.assertEqual(path,upload)
        with self.assertRaisesRegex(OSError,"synthetic"):
            async with photo_output.qq_upload(path,raw,"story_photo","","") as upload:
                self.assertNotEqual(upload,path)
                raise OSError("synthetic")
        self.assertFalse(upload.exists())
        self.assertEqual(path.read_bytes(),raw)

    def test_preserve_special_formats(self):
        raw=png()
        for request in ("要无损", "原图", "不要压缩", "PNG", "透明背景", "海报上有文字", "二维码"):
            self.assertIsNone(photo_output.qq_copy(raw,"story_photo",request,"")[0])
        self.assertIsNone(photo_output.qq_copy(raw,"artwork","","")[0])
        self.assertIsNone(photo_output.qq_copy(raw,"story_photo","","带文字的海报")[0])
        self.assertIsNone(photo_output.qq_copy(png("RGBA",True),"story_photo","","")[0])
        self.assertTrue(photo_output.qq_copy(png("RGBA"),"story_photo","","")[0])
        self.assertIsNone(photo_output.qq_copy(b"small","story_photo","","")[0])

    def test_frame_details_and_no_outfit_for_scenery(self):
        scene=dict(travel=True,waiting_for="公交车",in_vehicle=False,photo_place="书店站",
                   look="黄色毛衣",accessories=["红色连指手套"],accessory_focus="手套")
        guide=scene_check.shot_guidance(scene)
        for fragment in ("候车处","书店站","黄色毛衣","连指手套","接触处","指袋"):
            self.assertIn(fragment,guide)
        outside=scene_check.shot_guidance(dict(scene,scene_only=True))
        self.assertNotIn("毛衣",outside)
        self.assertNotIn("手套",outside)
        self.assertIn("画外",outside)
        self.assertIn("车内",scene_check.shot_guidance(dict(scene,waiting_for="",in_vehicle=True)))
        self.assertIn("车外",scene_check.shot_guidance(dict(scene,waiting_for="")))

    def test_frame_verdict_never_downgrades_mismatch(self):
        for text in ("mismatch", "mismatch:travel", "MISMATCH：clothing", "mismatch:other", "mismatch 说明"):
            self.assertEqual(scene_check.checked_verdict(text), "mismatch")
        self.assertEqual(scene_check.checked_verdict("unknown:unclear"), "unknown")
        self.assertEqual(scene_check.checked_verdict("match"), "match")
        self.assertEqual(scene_check.checked_verdict("not a match"), "unknown")


if __name__=="__main__":
    unittest.main(argv=[__file__])
