"""Final-only OpenAI SSE and legacy JSON without network or real image generation."""
import base64
import io
import json
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import MagicMock, patch

from PIL import Image
from dafeiyu.media.drawing import drawing


def picture():
    f = io.BytesIO()
    Image.new("RGB", (256, 256), "blue").save(f, "JPEG", quality=98)
    return f.getvalue()


def completed(kind, raw, sep=b"\n"):
    event = json.dumps({"type": kind, "b64_json": base64.b64encode(raw).decode()}).encode()
    return b"event: " + kind.encode() + sep + b"data: " + event + sep + sep


def response_for(chunks, content_type="text/event-stream"):
    async def stream(limit):
        for chunk in chunks:
            if isinstance(chunk, BaseException):
                raise chunk
            yield chunk
    response = MagicMock(status=200, content_type=content_type, content_length=None)
    response.content.iter_chunked.side_effect = stream
    return response


class ImageStream(IsolatedAsyncioTestCase):
    def setUp(self):
        self.http = MagicMock()
        factory = self.enterContext(patch.object(drawing.aiohttp, "ClientSession"))
        factory.return_value.__aenter__.return_value = self.http
        self.enterContext(patch.object(drawing, "PublicResolver"))
        self.enterContext(patch.object(drawing.aiohttp, "TCPConnector"))
        self.raw = picture()

    async def draw(self, chunks, reference=None, content_type="text/event-stream", fast=True):
        self.http.reset_mock()
        self.http.post.return_value.__aenter__.return_value = response_for(chunks, content_type)
        return await drawing.generate("fixture", "test", 300, reference=reference, quality="high",
                                      openai_model=drawing.OPENAI_MODELS[0], photo_jpeg=fast,
                                      sheapi_fallback_key="secondary")

    async def test_generation_and_edit_end_at_one_valid_final_event(self):
        for verb in ("image_generation","image_edit"):
            ref = self.raw if verb=="image_edit" else None
            source = (b": keep-alive\r\n\r\n" + completed(verb+".partial_image", b"not a final image")
                      + completed(verb+".completed",self.raw,b"\r\n"))
            for step in (1, 3, 64, 65536):
                chunks = [source[i:i+step] for i in range(0,len(source),step)]
                chunks.append(AssertionError("read beyond complete event"))
                self.assertEqual(await self.draw(chunks,ref), (self.raw,".jpg",(256,256)))
                self.http.post.assert_called_once()
                kw=self.http.post.call_args.kwargs
                fields={k["name"]:v for k,_,v in kw["data"]._fields} if ref else kw["json"]
                self.assertEqual(fields["stream"],"true" if ref else True)
                self.assertEqual(fields["partial_images"],"0" if ref else 0)
                self.assertEqual(fields["quality"],"high")
                self.assertEqual(fields["output_format"],"jpeg")
                self.assertEqual(fields["output_compression"],"98" if ref else 98)
                if ref:
                    self.assertEqual(fields["image"],self.raw)
                self.http.get.assert_not_called()

    async def test_large_single_line_and_multiline_event(self):
        large=b'event: image_generation.completed\ndata: {"usage":"'+b"x"*410000+b'",\n'
        large+=b'data: "b64_json":"'+base64.b64encode(self.raw)+b'"}\n\n'
        self.assertEqual((await self.draw([large[i:i+65536] for i in range(0,len(large),65536)],fast=False))[0],self.raw)
        self.assertNotIn("output_format",self.http.post.call_args.kwargs["json"])
        self.assertNotIn("output_compression",self.http.post.call_args.kwargs["json"])

    async def test_complete_final_json_without_blank_line_is_still_validated(self):
        final = completed("image_generation.completed", self.raw)
        for end in (1, 2):
            self.assertEqual(await self.draw([final[:-end]]), (self.raw, ".jpg", (256,256)))
            self.http.post.assert_called_once()
            self.http.get.assert_not_called()

    async def test_preview_truncation_error_wrong_kind_invalid_image_no_resubmit(self):
        for stream in (
                completed("image_generation.partial_image",self.raw)+b"data: [DONE]\n\n",
                completed("image_generation.completed",self.raw)[:-3],  # missing JSON close
                completed("image_generation.completed",self.raw)[:-60],
                completed("image_generation.completed",b"corrupt image")[:-2],
                completed("image_edit.completed",self.raw),
                completed("image_generation.completed",b"corrupt image"),
                b'event: error\ndata: {"error":"private fixture text"}\n\n',
                b'data: {"type":"error","message":"private fixture text"}\n\n',
                b'data: INVALID\n\n',b'',
        ):
            with self.assertRaises(drawing.DrawingError) as raised:
                await self.draw([stream])
            self.assertNotIn("private fixture",str(raised.exception))
            self.http.post.assert_called_once()
        with patch.object(drawing,'MAX_JSON_BYTES',256),self.assertRaises(drawing.DrawingError):
            await self.draw([b":\n\n"*60,b"x"*80])
        self.http.post.assert_called_once()

    async def test_ordinary_json_compatible_without_retry(self):
        data=json.dumps({"data":[{"b64_json":base64.b64encode(self.raw).decode()}]}).encode()
        self.assertEqual((await self.draw([data],content_type="application/json"))[0],self.raw)
        self.http.post.assert_called_once()
        self.http.post.return_value.__aenter__.return_value=response_for([data],"application/json")
        for reference in (None,self.raw):
            await drawing.generate("legacy","test",reference=reference)
            kw=self.http.post.call_args.kwargs
            fields={k["name"]:v for k,_,v in kw["data"]._fields} if reference else kw["json"]
            self.assertNotIn("partial_images",fields)
            self.assertFalse(fields.get("stream"))


if __name__ == "__main__":
    main(argv=["test_image_stream"])
