"""Planning estimates only. A tool's own receipt determines its outcome."""
import re

from dafeiyu.memory.interaction import SENSITIVE

CITY_STEPS = frozenset(("world_find", "world_do", "world_history", "world_now", "world_profile"))
# The wait includes the next model decision, not just the native city read.
EXPECTED_SECONDS = {"dafeiyu_draw": 30, "dafeiyu_sing": 45, "world_go": 10,
                    **dict.fromkeys(CITY_STEPS, 8)}
CITY_HINT = (
    "可省略。要查几处或办几步时，想先接住对方的话，可以按自己的语气写一句感受或打算，会直接发给对方。"
    "不必报进度、让人等或每一步都说。结果和具体事实留到拿到回执再说。"
)
DRAW_INTERIM = 'dafeiyu_when_drawing'
DRAW_FRAMING = 'dafeiyu_render_framing'
DRAW_HINT = (
    '调用时先填这个字段。写一句给对方的自然短回应，说你想怎么取景、怎么画。'
    '对方只说“看看”“我看看”也接住上文，选这次画面里的一个具体细节，别编场景或复述上句。'
    '用可以直接发给对方的口语，约5到20字。别叫人等、报时间、说已完成或追问。发图后不用再讲这句。'
    '只要图片、不想听文字或没有自然的话可接就填空串。'
)
_NO_TEXT = re.compile(
    r'(?:只|光|直接|就)(?:想)?(?:要|发|给我|给我发|给|看|发给我)?(?:一张|张|个)?(?:原图|高清图|图|照|自拍)|'
    r'(?:不(?:用|要|想要|需要)|别)(?:再|给我|先)?(?:回(?:复)?|发(?:消息|文字|字)|说话|说了|废话|配文|文字|解释|等我)|'
    r'(?:不要|别).{0,3}(?:过渡|啰嗦|多说|打字|出声)|(?:只|直接)(?:上图|发照片|发图片)|'
    r'静默|无文字|不配文|不要字|^[/!！]'
)
_UNSUITABLE = re.compile(
    r'[\r\n{}<>\[\]\x60？?]|\d{5,}|https?://|dafeiyu_|world_|interim_text|'
    r'系统提示|工具调用|提示词|生成中|处理中|排队中|正在[拍画]|请稍|稍等|等一下|等一会|等我|[吗嘛]$|等着|拍照中|'
    r'(?:几|[一二两三四五六七八九十百\d]+)\s*(?:秒|分钟)|马上|立刻|保证|'
    r'已经|(?:拍|画|做|弄|修|生成|发)(?:好|完|了|到|出|过|给你[了啦咯])|已发|发你[了啦咯]|收到了|送达|搞定|完成',
    re.I
)


def allow_draw_line(human):
    return bool(isinstance(human, str) and human.strip() and not SENSITIVE.search(human)
                and not _NO_TEXT.search(re.sub(r'\s+', '', human)))


def city_line(value):
    """Optional words from the author only. No operational claims before a receipt."""
    text = interim_wording(value)
    if (not text or SENSITIVE.search(text) or _UNSUITABLE.search(text)
            or re.search(r'【|】|(?:查询|搜索|查|找到|搜|买|卖|送|到达|订|付|出发|弄|存|扔|换|交)(?:到了?|完|好|过|了|啦)|'
                         r'没(?:有)?(?:找到|搜到|查到)|(?:查|搜|买|收|拿|送|找)到|出发了|已(?:经|经在|买|到|付|查|出)|'
                         r'正在|成功|失败|[0-9]+(?:贝|元)|(?:^|[，。 ])(?:query|also)\b', text, re.I)):
        return ''
    return text


def draw_line(value):
    """Never substitute canned words or truncate a draft into a different claim."""
    text = interim_wording(value)
    short = re.fullmatch(r'(?:拍|画|换|留|取|选|拉|调|试)[\u3400-\u9fff]{3}|(?:拉近|拉远|特写|逆光|侧光)[点些拍画]',text)
    if (not (short or 5 <= len(text) <= 48) or SENSITIVE.search(text) or _UNSUITABLE.search(text)
            or re.fullmatch(r'(?:好[呀啊的啦]|收到|没问题|可以|行|来了|我试试|稍后)[啊呀啦呢哈~～。.！!，, ]*', text)):
        return ''
    return text


def eligible(name, threshold):
    return name in EXPECTED_SECONDS and threshold >= 0 and EXPECTED_SECONDS[name] > threshold


def interim_wording(value):
    if not isinstance(value, str):
        return ""
    return value.strip()
