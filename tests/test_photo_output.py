"""Exercise native drawing requests and upload bytes with a synthetic image provider."""
import base64
import io
import hashlib
import json
import os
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
    async def test_openai_story_photo_avoids_second_lossy_conversion(self):
        jpeg = picture((1024, 1536), fmt="JPEG")
        async def body(_):
            yield json.dumps({"data": [{"b64_json": base64.b64encode(jpeg).decode()}]}).encode()
        http = MagicMock()
        response = MagicMock(status=200, content_length=0)
        response.content.iter_chunked.side_effect = body
        http.post.return_value.__aenter__.return_value = response
        with patch.object(drawing.aiohttp, "ClientSession") as factory:
            factory.return_value.__aenter__.return_value = http
            for ref in (None, picture(fmt="JPEG")):
                raw, suffix, size = await drawing.generate(
                    "fixture", "test", reference=ref, quality="high", size=output.PORTRAIT,
                    openai_model=drawing.OPENAI_MODELS[0], photo_jpeg=True)
                self.assertEqual((raw, suffix, size), (jpeg, ".jpg", (1024, 1536)))
                self.assertIsNone(output.qq_copy(raw, "story_photo", "看看你", "早餐")[0])
                self.assertEqual(output.space_image(raw, output.PORTRAIT), (raw, suffix))
                kw = http.post.call_args.kwargs
                fields = ({k["name"]: v for k, _, v in kw["data"]._fields} if ref else kw["json"])
                self.assertEqual(fields["output_format"], "jpeg")
                self.assertEqual(fields["output_compression"], "98" if ref else 98)
                self.assertEqual((fields["quality"], fields["size"]), ("high", output.PORTRAIT))
                if ref:
                    self.assertEqual(fields["image"], ref)
            self.assertEqual(http.post.call_count, 2)

    async def test_exact_detail_and_original_requests_preserve_png(self):
        raw = picture((1024, 1024))
        provider = AsyncMock(return_value=(raw, ".png", (1024, 1024)))
        with TemporaryDirectory() as folder, patch.dict(os.environ, OPENAI_API_KEY="fixture"), \
                patch.object(native.adapter, "generate", provider):
            draw = native.PhotoTool.drawing(self, Path(folder))
            draw.config.update(provider="openai", quality="high")
            for request, subject, kind, jpeg in (
                ("给我看看你", "窗前的听澜", "story_photo", True),
                ("帮我拍张原图", "窗前的听澜", "story_photo", False),
                ("给我无损 PNG", "咖啡", "story_photo", False),
                ("拍下来", "手写的文字海报", "story_photo", False),
                ("画张透明图", "玻璃", "artwork", False),
                ("画一只蓝鲸", "蓝鲸", "artwork", False),
            ):
                with self.subTest(request=request):
                    await draw._draw(native.f.event(request), subject, kind, shows_face=False)
                    self.assertEqual(provider.await_args.kwargs.get("photo_jpeg",False), jpeg)
                    self.assertEqual(provider.await_args.kwargs["quality"], "high")
            await draw.generate_for_qzone("手写的文字海报", presentation="story_photo")
            self.assertNotIn("photo_jpeg", provider.await_args.kwargs)
            await draw.generate_for_qzone("清晨的海边", presentation="story_photo")
            self.assertTrue(provider.await_args.kwargs["photo_jpeg"])
            draw.config["provider"]="sheapi"
            await draw.generate_for_qzone("清晨的海边", presentation="story_photo")
            self.assertNotIn("photo_jpeg", provider.await_args.kwargs)

    async def test_sheapi_fallback_is_direct_and_never_reuses_an_openai_secret(self):
        raw = picture()
        async def body(_):
            yield json.dumps({"data":[{"b64_json":base64.b64encode(raw).decode()}]}).encode()
        ok = MagicMock(status=200, content_length=0)
        ok.content.iter_chunked.side_effect = body
        http = MagicMock()
        options = dict(openai_model=drawing.OPENAI_MODELS[0], openai_proxy=("172.20.0.1", "b"*64),
                       sheapi_fallback_key="legacy", max_retries=2, photo_jpeg=True)
        with patch.object(drawing.aiohttp, "ClientSession") as factory, \
                patch.object(drawing.aiohttp, "TCPConnector"), patch.object(drawing, "PublicResolver"):
            factory.return_value.__aenter__.return_value = http
            for failure in (MagicMock(status=429), MagicMock(status=503),
                            drawing.aiohttp.ClientConnectorError(None, OSError("offline"))):
                http.reset_mock()
                http.post.return_value.__aenter__.side_effect = [failure, ok]
                result = await drawing.generate("official", "test", reference=raw, quality="high", **options)
                self.assertEqual(result[0], raw)
                first, second = http.post.call_args_list
                self.assertEqual(first.args[0], drawing.OPENAI_EDIT_ENDPOINT)
                self.assertEqual(first.kwargs["headers"]["Authorization"], "Bearer official")
                self.assertIn("proxy_auth", first.kwargs)
                self.assertEqual(second.args[0], drawing.EDIT_ENDPOINT)
                self.assertEqual(second.kwargs["headers"]["Authorization"], "Bearer legacy")
                self.assertNotIn("proxy", second.kwargs)
                self.assertNotIn("proxy_auth", second.kwargs)
                fields = {k["name"]: v for k, _, v in second.kwargs["data"]._fields}
                self.assertNotIn("output_format", fields)
                self.assertNotIn("output_compression", fields)
                self.assertEqual((fields["image"],fields["quality"],fields["model"]),(raw,"high",drawing.MODEL))
            for failure in (MagicMock(status=400), MagicMock(status=403), MagicMock(status=422),
                            MagicMock(status=504), TimeoutError(), drawing.aiohttp.ServerDisconnectedError()):
                http.reset_mock()
                http.post.return_value.__aenter__.side_effect = [failure]
                with self.assertRaises(drawing.DrawingError):
                    await drawing.generate("official", "test", **options)
                http.post.assert_called_once()
            http.reset_mock()
            http.post.return_value.__aenter__.side_effect = [MagicMock(status=429), MagicMock(status=503)]
            with self.assertRaises(drawing.DrawingError):
                await drawing.generate("official", "test", **options)
            self.assertEqual(http.post.call_count, 2)
            self.assertEqual(http.post.call_args.args[0], drawing.ENDPOINT)

    async def test_mihomo_only_for_openai_image_requests(self):
        raw = picture()
        async def body(_):
            yield json.dumps({"data": [{"b64_json": base64.b64encode(raw).decode()}]}).encode()
        http = MagicMock()
        response = MagicMock(status=200, content_length=0)
        response.content.iter_chunked.side_effect = body
        http.post.return_value.__aenter__.return_value = response
        with patch.object(drawing.aiohttp, "ClientSession") as factory, \
                patch.object(drawing.aiohttp, "TCPConnector"), patch.object(drawing, "PublicResolver"):
            factory.return_value.__aenter__.return_value = http
            settings = dict(openai_model=drawing.OPENAI_MODELS[0], openai_proxy=("172.20.0.1", "a"*64))
            for ref in (None, raw):
                await drawing.generate("fixture", "test", reference=ref, **settings)
                request = http.post.call_args.kwargs
                self.assertEqual(request["proxy"], "http://172.20.0.1:7890")
                self.assertEqual(request["proxy_auth"].login, "tinglan-draw")
                self.assertNotIn("Proxy-Authorization", request["headers"])
                self.assertFalse(request["allow_redirects"])
                self.assertFalse(factory.call_args.kwargs["trust_env"])
            for host in ("1.1.1.1", "example.org", "127.0.0.1@invalid"):
                with self.assertRaises(drawing.DrawingError):
                    await drawing.generate("fixture", "test", openai_model=drawing.OPENAI_MODELS[0],
                                           openai_proxy=(host, "a"*64))
            with self.assertRaises(drawing.DrawingError):
                await drawing.generate("fixture", "test", openai_proxy=settings["openai_proxy"])
            self.assertEqual(http.post.call_count, 2)
            await drawing.generate("legacy", "test")
            self.assertNotIn("proxy", http.post.call_args.kwargs)
            self.assertNotIn("proxy_auth", http.post.call_args.kwargs)

    async def test_drawing_proxy_never_uses_environment_when_credentials_are_missing(self):
        with patch.dict(os.environ, OPENAI_API_KEY="unused"), TemporaryDirectory() as folder, \
                patch.object(native.adapter, "_DRAW_CREDENTIALS", Path(folder)/"missing"), \
                patch.object(native.adapter, "generate", AsyncMock()) as provider:
            draw = native.PhotoTool.drawing(self, Path(folder))
            draw.config.update(provider="openai", openai_via_mihomo=True)
            self.assertEqual(await draw._draw(native.f.event("画一只鲸鱼"), "鲸鱼"), "画图状态=接口未启用")
            with self.assertRaises(drawing.DrawingError):
                await draw.generate_for_qzone("海上的鲸鱼")
            provider.assert_not_awaited()

    async def test_openai_chat_and_cover_use_official_endpoints_and_separate_credentials(self):
        raw = picture((1024, 1024))
        payload = json.dumps({"data": [{"b64_json": base64.b64encode(raw).decode()}]}).encode()
        async def body(_):
            yield payload
        http = MagicMock()
        response = MagicMock(status=200, content_length=len(payload))
        response.content.iter_chunked.side_effect = body
        http.post.return_value.__aenter__.return_value = response
        with TemporaryDirectory() as folder, patch.dict(os.environ, OPENAI_API_KEY="official-fixture"), \
                patch.object(drawing.aiohttp, "ClientSession") as factory, \
                patch.object(drawing.aiohttp, "TCPConnector"), patch.object(drawing, "PublicResolver"):
            factory.return_value.__aenter__.return_value = http
            root = Path(folder)
            draw = native.PhotoTool.drawing(self, root)
            draw.config.update(provider="openai", quality="high", retry_on_5xx=2)
            event = native.f.event("画一只鲸鱼")
            self.assertEqual(await draw._draw(event, "海上的鲸鱼"), "图片已发送。")
            event.send.assert_awaited_once()
            first = http.post.call_args
            self.assertEqual(first.args[0], "https://api.openai.com/v1/images/generations")
            fields = first.kwargs["json"]
            self.assertEqual((fields["model"], fields["quality"], fields["n"]),
                             ("gpt-image-2.5-sunburst", "high", 1))
            self.assertNotIn("response_format", fields)
            self.assertNotIn("output_format", fields)
            self.assertNotIn("output_compression", fields)
            sheet = root / "references" / native.adapter.FACE_SHEET
            sheet.parent.mkdir()
            sheet.write_bytes(picture(fmt="JPEG"))
            draw.config["openai_model"] = "gpt-image-2.5-flare"
            cover = await draw.generate_for_qzone("听澜的自拍", presentation="story_photo",
                                                  shows_face=True, use_character_reference=True)
            self.assertTrue(Path(cover).is_file())
            second = http.post.call_args
            self.assertEqual(second.args[0], "https://api.openai.com/v1/images/edits")
            form = {k["name"]: v for k, _, v in second.kwargs["data"]._fields}
            self.assertEqual((form["model"], form["image"], form["n"]),
                             ("gpt-image-2.5-flare", sheet.read_bytes(), "1"))
            self.assertNotIn("response_format", form)
            self.assertEqual((form["output_format"], form["output_compression"]), ("jpeg", "98"))
            self.assertEqual(http.post.call_count, 2)
            for call in http.post.call_args_list:
                self.assertFalse(call.kwargs["allow_redirects"])
                self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer official-fixture")
            draw.config.pop("provider")
            await draw.generate_for_qzone("海上的鲸鱼")
            legacy = http.post.call_args
            self.assertEqual(legacy.args[0], drawing.ENDPOINT)
            self.assertEqual(legacy.kwargs["headers"]["Authorization"], "Bearer synthetic")

    async def test_openai_invalid_settings_never_fall_back(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, OPENAI_API_KEY=""), \
                patch.object(native.adapter, "generate", AsyncMock()) as generate:
            draw = native.PhotoTool.drawing(self, Path(folder))
            for provider, key, model in (("openai", "", drawing.OPENAI_MODELS[0]),
                                         ("openai", "fixture", "unknown"),
                                         ("unknown", "fixture", drawing.OPENAI_MODELS[0])):
                os.environ["OPENAI_API_KEY"] = key
                draw.config.update(provider=provider, openai_model=model)
                event = native.f.event("画一只鲸鱼")
                self.assertEqual(await draw._draw(event, "海上的鲸鱼"), "画图状态=接口未启用")
                event.send.assert_not_awaited()
                with self.assertRaises(drawing.DrawingError):
                    await draw.generate_for_qzone("听澜的生活日记")
            generate.assert_not_awaited()

    async def test_openai_rejections_do_not_retry_or_download_remote_urls(self):
        with patch.object(drawing.aiohttp, "ClientSession") as factory, \
                patch.object(drawing.aiohttp, "TCPConnector"), patch.object(drawing, "PublicResolver"):
            http = MagicMock()
            factory.return_value.__aenter__.return_value = http
            for status in (401, 403, 422, 429, 500, 200):
                http.reset_mock()
                reply = MagicMock(status=status, content_length=0)
                async def body(_):
                    yield b'{"data":[{"url":"https://example.org/untrusted"}]}'
                reply.content.iter_chunked.side_effect = body
                http.post.return_value.__aenter__.return_value = reply
                with self.assertRaises(drawing.DrawingError):
                    await drawing.generate("fixture", "test", openai_model=drawing.OPENAI_MODELS[0],
                                           max_retries=2, reference=picture())
                http.post.assert_called_once()
                http.get.assert_not_called()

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
                # A solid 64x64 WebP can be smaller than the 100-byte input minimum.
                payload = picture((256, 256), fmt=fmt)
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
