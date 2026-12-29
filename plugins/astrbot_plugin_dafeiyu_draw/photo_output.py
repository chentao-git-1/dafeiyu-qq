"""Select an image canvas before generation and retain detail in Qzone uploads."""
import asyncio
from contextlib import asynccontextmanager
import io
from pathlib import Path
import re
import tempfile
import time

from PIL import Image
from astrbot.api import logger

from dafeiyu.media.drawing.canvas import LANDSCAPE, PORTRAIT, SQUARE, output_size
from dafeiyu.media.drawing.drawing import DrawingError


SPACE_LIMIT = 4 * 1024 * 1024  # Also readable by the existing Qzone image viewer.
QQ_MIN_BYTES = 1024 * 1024
_KEEP_ORIGINAL = re.compile(
    r"原图|原件|原始文件|原尺寸|原画质|原始画质|无损|不.{0,3}压缩|别压|透明|PNG|无背景|"
    r"二维码|条形码|截图|海报|文字|字样|题字|写上|手写|排版|表格|图表|流程图|设计稿|线稿|像素画|"
    r"lossless|uncompressed|\boriginal\b|\bqr\b", re.I)


def use_photo_jpeg(presentation: str, request: str, subject: str) -> bool:
    """Keep exact-detail requests lossless both at generation and at delivery."""
    return presentation == "story_photo" and not _KEEP_ORIGINAL.search(request + "\n" + subject)


def qq_copy(raw: bytes, presentation: str, request: str, subject: str) -> tuple[bytes | None, str]:
    """Encode one transport copy only. The verified original remains the work artifact."""
    if not use_photo_jpeg(presentation, request, subject):
        return None, "preserve"
    if len(raw) <= QQ_MIN_BYTES or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return None, "original"
    with Image.open(io.BytesIO(raw)) as image:
        if (image.format != "PNG" or image.width * image.height > 4_194_304
                or image.mode not in ("RGB", "RGBA") or "transparency" in image.info
                or getattr(image, "is_animated", False) or image.getexif().get(274, 1) != 1):
            return None, "preserve"
        if image.mode == "RGBA" and image.getchannel("A").getextrema() != (255, 255):
            return None, "alpha"
        with image.convert("RGB") as rgb, io.BytesIO() as output:
            rgb.save(output, "JPEG", quality=92, subsampling=0, optimize=True,
                     icc_profile=image.info.get("icc_profile"))
            if output.tell() * 5 > len(raw) * 4:
                return None, "little_gain"
            encoded = output.getvalue()
        with Image.open(io.BytesIO(encoded)) as probe:
            if probe.size != image.size or probe.format != "JPEG":
                return None, "original"
            probe.verify()
        return encoded, "jpeg"


@asynccontextmanager
async def qq_upload(original: Path, raw: bytes, presentation: str, request: str, subject: str):
    """Do not catch a send error here or retry an ambiguous delivery."""
    started = time.monotonic()
    folder = None
    target, amount = original, len(raw)
    try:
        try:
            encoded, mode = await asyncio.to_thread(qq_copy, raw, presentation, request, subject)
            if encoded:
                folder = tempfile.TemporaryDirectory(prefix="dafeiyu-qq-")
                copy = Path(folder.name) / "photo.jpg"
                copy.write_bytes(encoded)
                target, amount = copy, len(encoded)
        except Exception as exc:
            mode = "fallback"
            logger.warning("QQ image copy unavailable (%s)", type(exc).__name__)
        logger.info("[qq-image] mode=%s original_bytes=%d upload_bytes=%d encode_ms=%d",
                    mode, len(raw), amount, round((time.monotonic() - started) * 1000))
        yield target
    finally:
        if folder is not None:
            try:
                folder.cleanup()
            except OSError as exc:
                logger.warning("QQ image cleanup unavailable (%s)", type(exc).__name__)


def space_image(raw: bytes, size: str):
    """Keep opaque originals that fit, and encode a single bounded upload otherwise."""
    long_edge = 1024 if size == SQUARE else 1536
    with Image.open(io.BytesIO(raw)) as image:
        transparent = image.mode in ("RGBA", "LA") or "transparency" in image.info
        if (image.format in ("PNG", "JPEG") and not transparent and max(image.size) <= long_edge
                and len(raw) <= SPACE_LIMIT):
            return raw, ".png" if image.format == "PNG" else ".jpg"
        image.thumbnail((long_edge, long_edge), Image.Resampling.LANCZOS)
        if transparent:
            rgba = image.convert("RGBA")
            canvas = Image.new("RGB", rgba.size, "white")
            canvas.paste(rgba, mask=rgba.getchannel("A"))
        else:
            canvas = image.convert("RGB")
    for quality in (93, 86):
        encoded = io.BytesIO()
        canvas.save(encoded, format="JPEG", quality=quality, optimize=True)
        if encoded.tell() <= SPACE_LIMIT:
            return encoded.getvalue(), ".jpg"
    raise DrawingError('已生成的图片超过空间文件大小上限。', stage='image_ready')
