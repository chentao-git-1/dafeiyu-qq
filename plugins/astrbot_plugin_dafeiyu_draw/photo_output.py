"""Select an image canvas before generation and retain detail in Qzone uploads."""
import io

from PIL import Image

from dafeiyu.media.drawing.canvas import LANDSCAPE, PORTRAIT, SQUARE, output_size
from dafeiyu.media.drawing.drawing import DrawingError


SPACE_LIMIT = 4 * 1024 * 1024  # Also readable by the existing Qzone image viewer.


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
