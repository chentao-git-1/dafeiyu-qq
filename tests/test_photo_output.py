"""Exercise native drawing requests and upload bytes with a synthetic image provider."""
import base64
import io
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase, main
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image
from dafeiyu.media.drawing import drawing
import test_story_photography as native
from data.plugins.astrbot_plugin_dafeiyu_draw import photo_output as output


def picture(size=(64, 64), mode="RGB", fmt="PNG"):
    buf = io.BytesIO()
    Image.new(mode, size, "white").save(buf, format=fmt)
    return buf.getvalue()


class ImageProfiles(TestCase):
    def test_detail_comes_from_current_request_and_pair_from_actual_subjects(self):
        for request, scene, face, expected in (
            ("来张自拍", "听澜独自整理餐台，发丝高清细腻。", True, output.SQUARE),
            ("看看你们家", "一张双人沙发，背景墙上贴着合影。", False, output.SQUARE),
            ("拍下蓝色水杯", "桌上有两个杯子。", False, output.SQUARE),
            ("看看你干活的样子", "手和汤碗同框，听澜的脸和窗口同框。", True, output.SQUARE),
            ("和鱼友一起同框", "听澜和朋友并肩", True, output.LANDSCAPE),
            ("画精细刺绣", "针线", False, output.SQUARE),
            ("说清楚一点我才听得懂", "听澜坐在台前", True, output.SQUARE),
            ("把抹布拍清楚一点", "抹布的近景", False, output.LANDSCAPE),
            ("拍一下你们", "听澜和鱼友并肩", True, output.LANDSCAPE),
            ("来一张", "午后街上，两人边走边拍的一张自拍。", True, output.LANDSCAPE),
            ("拍一张合照，要竖版", "两人同框", True, output.PORTRAIT),
            ("不要合影，只拍听澜", "之前的两人合影", True, output.SQUARE),
            ("来张精细的", "听澜半身侧脸", True, output.PORTRAIT),
            ("细节多一点", "海边日落", False, output.LANDSCAPE),
            ("不用高清", "日落", False, output.SQUARE),
            ("画个写着“高清”的招牌", "上面的字", False, output.SQUARE),
            ("12:30 拍", "一张日常照", True, output.SQUARE),
            ("再拍一张", "上次合影\n本轮完整画面描述：听澜靠窗看书", True, output.SQUARE),
        ):
            with self.subTest(request=request):
                self.assertEqual(output.output_size(request, scene, shows_face=face), expected)
        self.assertEqual(output.output_size("", "今天的日记", collage=True), output.LANDSCAPE)
        self.assertEqual(output.output_size("要竖版", "今天的日记", collage=True), output.PORTRAIT)

    def test_qzone_preserves_valid_originals_and_flattens_transparency_at_native_size(self):
        for fmt, suffix in (("PNG", ".png"), ("JPEG", ".jpg")):
            raw = picture((1536, 1024), fmt=fmt)
            self.assertEqual(output.space_image(raw, output.LANDSCAPE), (raw, suffix))
        raw = picture((1024, 1536), mode="RGBA")
        encoded, ext = output.space_image(raw, output.PORTRAIT)
        self.assertEqual(ext, ".jpg")
        with Image.open(io.BytesIO(encoded)) as im:
            self.assertEqual((im.size, im.mode), ((1024, 1536), "RGB"))
        # Valid PNG with a large ancillary/trailing payload still fits the viewer budget after conversion.
        padded = picture((1536, 1024)) + bytes(output.SPACE_LIMIT)
        encoded, ext = output.space_image(padded, output.LANDSCAPE)
        self.assertLessEqual(len(encoded), output.SPACE_LIMIT)
        with Image.open(io.BytesIO(encoded)) as im:
            self.assertEqual(im.size, (1536, 1024))


class ProfileTransport(IsolatedAsyncioTestCase):
    async def test_json_and_reference_edit_request_select_size_without_raising_quality(self):
        raw = picture()
        payload = json.dumps({"data": [{"b64_json": base64.b64encode(raw).decode()}]}).encode()
        async def body(_):
            yield payload
        http = MagicMock()
        response = MagicMock(status=200, content_length=len(payload))
        response.content.iter_chunked.side_effect = body
        http.post.return_value.__aenter__.return_value = response
        factory = MagicMock()
        factory.return_value.__aenter__.return_value = http
        with TemporaryDirectory() as folder, patch.object(drawing.aiohttp, "ClientSession", factory), \
                patch.object(drawing.aiohttp, "TCPConnector"), patch.object(drawing, "PublicResolver"):
            ref = Path(folder) / "ref.jpg"
            ref.write_bytes(picture(fmt="JPEG"))
            for size, reference in ((output.LANDSCAPE, None), (output.PORTRAIT, ref)):
                result = await drawing.generate("fixture", "test", reference=reference, size=size)
                self.assertEqual(result, (raw, ".png", (64, 64)))
                kwargs = http.post.call_args.kwargs
                if reference:
                    values = {options["name"]: value for options, _, value in kwargs["data"]._fields}
                    self.assertEqual((values["size"], values["quality"]), (size, "medium"))
                else:
                    self.assertEqual(kwargs["json"]["size"], size)
                    self.assertNotIn("quality", kwargs["json"])
            self.assertEqual(http.post.call_count, 2)
            with self.assertRaises(drawing.DrawingError):
                await drawing.generate("fixture", "test", size="auto")
            self.assertEqual(http.post.call_count, 2)

    async def test_reference_fingerprint_and_multipart_type_follow_uploaded_bytes(self):
        with TemporaryDirectory() as folder:
            ref = Path(folder) / "tinglan-face.jpg"
            for fmt, mime, suffix in (("PNG","image/png",".png"),("JPEG","image/jpeg",".jpg"),("WEBP","image/webp",".webp")):
                payload = picture(fmt=fmt)
                ref.write_bytes(payload)
                # Stop after request construction. No network request or generated picture is needed.
                with patch.object(drawing.aiohttp, "FormData", wraps=drawing.aiohttp.FormData) as form, \
                        patch.object(drawing.aiohttp, "ClientSession", side_effect=RuntimeError("offline")), \
                        patch.object(drawing.aiohttp, "TCPConnector"), patch.object(drawing, "PublicResolver"), \
                        self.assertLogs(drawing.LOG,"INFO") as logged:
                    data=drawing.aiohttp.formdata.FormData()
                    form.return_value=data
                    with self.assertRaises((RuntimeError,drawing.DrawingError)):
                        await drawing.generate("fixture","测试",reference=ref)
                options,headers,uploaded=next(f for f in data._fields if f[0]["name"]=="image")
                self.assertEqual((uploaded,options["filename"],headers["Content-Type"]),
                                 (payload,"tinglan-face"+suffix,mime))
                self.assertIn(hashlib.sha256(uploaded).hexdigest(),logged.output[-1])

    async def test_native_send_and_qzone_preserve_large_image(self):
        raw = picture((1536, 1024))
        provider = AsyncMock(return_value=(raw, ".png", (1536, 1024)))
        with TemporaryDirectory() as folder, patch.object(native.adapter, "generate", provider):
            draw = native.PhotoTool.drawing(self, Path(folder))
            event = native.f.event("来一张你们的合照")
            result = await draw._draw(event, "午后，两人并肩走着，听澜看向鱼友。", "story_photo", shows_face=True)
            self.assertEqual(result, "图片已发送。")
            self.assertEqual(provider.await_args.kwargs["size"], output.LANDSCAPE)
            event.send.assert_awaited_once()
            cover = await draw.generate_for_qzone("听澜的生活日记", presentation="story_photo", collage=True)
            self.assertEqual(provider.await_args.kwargs["size"], output.LANDSCAPE)
            self.assertEqual(Path(cover).read_bytes(), raw)
            self.assertEqual(provider.await_count, 2)

    async def test_transient_500_retries_once_and_quality_override_works(self):
        raw = picture()
        payload = json.dumps({"data": [{"b64_json": base64.b64encode(raw).decode()}]}).encode()
        async def body(_):
            yield payload
        fail_500 = MagicMock(status=500, content_length=0)
        ok_200 = MagicMock(status=200, content_length=len(payload))
        ok_200.content.iter_chunked.side_effect = body
        fail_401 = MagicMock(status=401, content_length=0)
        http = MagicMock()
        http.post.return_value.__aenter__.side_effect = [fail_500, ok_200, fail_401]
        factory = MagicMock()
        factory.return_value.__aenter__.return_value = http
        with TemporaryDirectory() as folder, patch.object(drawing.aiohttp, "ClientSession", factory), \
                patch.object(drawing.aiohttp, "TCPConnector"), patch.object(drawing, "PublicResolver"), \
                patch.object(drawing.asyncio, "sleep", AsyncMock()) as sleep:
            ref = Path(folder) / "ref.jpg"
            ref.write_bytes(picture(fmt="JPEG"))
            result = await drawing.generate("fixture", "test", reference=ref, quality="high", max_retries=1)
            self.assertEqual(result, (raw, ".png", (64, 64)))
            self.assertEqual(http.post.call_count, 2)
            sleep.assert_awaited_once()
            values = {options["name"]: value for options, _, value in http.post.call_args.kwargs["data"]._fields}
            self.assertEqual(values["quality"], "high")
            # 401 must never retry
            with self.assertRaises(drawing.DrawingError):
                await drawing.generate("fixture", "test", quality="high", max_retries=1)
            self.assertEqual(http.post.call_count, 3)

    def test_candid_scene_strips_compound_selfie_and_palette_and_selects_view_refs(self):
        from data.plugins.astrbot_plugin_dafeiyu_draw import photo_reference as pr

        raw_scene = (
            "陈听澜此刻的生活照。听澜的实际穿着是砖红色粗针毛衣配米色阔腿裤。"
            "动作与场景：浪花汉堡二楼靠窗的高脚凳上，一位蓝色长发、蓝白配色的女孩举着手机自拍，"
            "一手捏着咬过一口的汉堡，一手举手机，托盘里是薯条和热饮。"
        )
        cleaned = pr.candid_scene(raw_scene, "看看你在吃啥", False)
        self.assertNotIn("举着手机自拍", cleaned)
        self.assertNotIn("一手举手机", cleaned)
        self.assertNotIn("蓝白配色", cleaned)
        self.assertIn("咬过一口的汉堡", cleaned)
        self.assertIn("薯条和热饮", cleaned)

        with TemporaryDirectory() as folder:
            refs = Path(folder) / "references"
            views = refs / "views"
            views.mkdir(parents=True)
            face_sheet = refs / pr.FACE_SHEET
            face_sheet.write_bytes(picture(fmt="JPEG"))
            for name in ("front", "profile", "smile", "wink"):
                (views / f"{name}.jpg").write_bytes(picture(fmt="JPEG"))
            _, ref_wink = pr.photo_input(
                "听澜俏皮眨眼，手里端着热茶", "story_photo", face_sheet,
                shows_face=True, chat_request="眨个眼看看",
                use_character_reference=True, use_view_references=True,
            )
            self.assertEqual(ref_wink, views / "wink.jpg")
            _, ref_profile = pr.photo_input(
                "听澜侧脸望向窗外", "story_photo", face_sheet,
                shows_face=True, chat_request="拍张侧颜",
                use_character_reference=True, use_view_references=True,
            )
            self.assertEqual(ref_profile, views / "profile.jpg")
            # Full-body shot keeps full turnaround sheet (tinglan-face.jpg)
            _, ref_full = pr.photo_input(
                "听澜全身照，穿砖红色毛衣和白色短靴站在书店门口微笑", "story_photo", face_sheet,
                shows_face=True, chat_request="拍张全身照",
                use_character_reference=True, use_view_references=True,
            )
            self.assertEqual(ref_full, face_sheet)


if __name__ == "__main__":
    main(argv=[__file__])
