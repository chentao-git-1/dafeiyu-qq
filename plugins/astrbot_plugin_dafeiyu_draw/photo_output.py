"""Select an image canvas before generation and retain detail in Qzone uploads."""
import io
import re

from PIL import Image

from dafeiyu.media.drawing.drawing import DrawingError


SQUARE = "1024x1024"
LANDSCAPE = "1536x1024"
PORTRAIT = "1024x1536"
SPACE_LIMIT = 4 * 1024 * 1024  # Also readable by the existing Qzone image viewer.
CLAUSES = re.compile(r"[，,。；;！？!?、\n]+")
NEGATIVE = re.compile(r"不想|不必|不用|不要|不需|无需|无须|避免|取消|别(?:用|画|拍|做|给我)?|只(?:拍|画|要)一人")
DETAIL = re.compile(r"高清(?!屏|电视|显示器|摄像头)|高画质|高分辨率|(?:精细|精致)(?=一?[点些]|版|的|$)|"
                    r"(?:清楚|清晰)(?:一?[点些]|版|的)|细节(?:再)?(?:多|丰富)(?:一?[点些]|的)?")
SPEECH_DETAIL = re.compile(r"听(?:不|得)懂|听得清|解释|说明白|(?:说|讲)得?清楚")
ORDINARY = re.compile(r"普通(?:画质|清晰度|分辨率)|省钱(?:档|模式)|标准(?:画质|分辨率)")
ASPECT = re.compile(r"(?P<wide>横(?:版|屏|图|构图|向构图)|(?:用|做成|画成|要)横幅|1536\s*[x×]\s*1024|(?<!\d)3\s*[:：]\s*2(?!\d))"
                    r"|(?P<tall>竖(?:版|屏|图|构图|向构图)|(?:用|做成|画成|要)竖幅|1024\s*[x×]\s*1536|(?<!\d)2\s*[:：]\s*3(?!\d))"
                    r"|(?P<square>正方形(?:图|构图)?|方形(?:图|画幅)|方图|(?<!\d)1\s*[:：]\s*1(?!\d))", re.I)
PAIR = re.compile(r"合影|合照|双人(?:照|像|画面|自拍|构图|同行)|"
                  r"(?:两[个名位]?人|两位(?:鱼友|朋友|同伴)|二人|她俩|你俩|我俩|我们俩|你们俩|他们俩|她们俩).{0,9}(?:自拍|入镜|同框|同行|并排|并肩|边走边拍|一起走)|"
                  r"(?:和|与|跟)(?:一位|另一位)?(?:鱼友|同伴|朋友|她|他)(?:一起|并排|同时)?(?:同框|入镜)|"
                  r"(?:拍|画)(?:一张|一下|张)?(?:你俩|你们俩|她俩|你们)(?=[吧呀啊啦哦呢嘛了，。！?？\s]|$)")
SOLO = re.compile(r"单人(?:照|像|自拍|入镜)|只(?:要|拍|画|让)(?:听澜|你|她|我)(?:自己|一个人|本人)")
SETTING = re.compile(r"^(?:背景|远处|墙上|照片里|路过的|背后的|窗外有|合影墙)")
PORTRAIT_SUBJECT = re.compile(r"肖像|头像|半身|全身照|单人|自拍|脸部特写")


def output_size(request: str, scene: str, *, collage=False, shows_face=False):
    orientation = None
    detail = None
    requested_pair = None
    request = re.sub(r"“[^”]*”|「[^」]*」|『[^』]*』|\"[^\"]*\"", "", request or "")
    for clause in CLAUSES.split(request):
        aspect = ASPECT.search(clause)
        if aspect and not NEGATIVE.search(clause[:aspect.start()]):
            orientation = {"wide": LANDSCAPE, "tall": PORTRAIT, "square": SQUARE}[aspect.lastgroup]
        if (match := DETAIL.search(clause)) and not SPEECH_DETAIL.search(clause):
            detail = not NEGATIVE.search(clause[:match.start()])
        if ORDINARY.search(clause):
            detail = False
        if (match := PAIR.search(clause)):
            requested_pair = not NEGATIVE.search(clause[:match.start()])
        if SOLO.search(clause):
            requested_pair = False
    if detail is False:
        return SQUARE
    if orientation:
        return orientation
    scene = scene.rpartition("\n本轮完整画面描述：")[-1].partition("以这些听澜自己的作品为灵感：")[0]
    # Captions and archives are things a picture may depict, not its composition.
    scene = scene.partition("\n动态文案：")[0]
    pair = requested_pair
    if pair is None:
        for clause in CLAUSES.split(scene):
            match = PAIR.search(clause)
            if match and not SETTING.match(clause.strip()) and not NEGATIVE.search(clause[:match.start()]):
                pair = True
                break
    if collage or pair:
        return LANDSCAPE
    if detail:
        return PORTRAIT if shows_face or PORTRAIT_SUBJECT.search(scene) else LANDSCAPE
    return SQUARE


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
