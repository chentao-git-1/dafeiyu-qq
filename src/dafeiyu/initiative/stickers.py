"""Model-owned QQ reactions, scoped to the selected speech and its recipient."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import re

from .qq_faces import FACES, SUGGESTED

READY = 'dafeiyu_chibi_available'
CHOICE = 'dafeiyu_chibi_choice'
DECISION = 'dafeiyu_chibi_decision'
QUEUED = 'dafeiyu_chibi_queued'
PREVIOUS = 'dafeiyu_chibi_previous'
PACK = 'tinglan-fishworld-chibi'
TRANSPORT = ContextVar('dafeiyu_chibi_transport', default=None)
SPEECH = ContextVar('dafeiyu_qq_speech', default=None)
RENDERER = 'dafeiyu_qq_speech_renderer'
GROUP = 'dafeiyu-qq:GroupMessage:'
MARK = re.compile(r'〔(QQ|Q版)[·:：]([^〔〕\r\n]{1,22})〕')
MENU = (
    '挥手、笑哭、得意、害羞、震惊、歪头、思考、无语、生气、大哭、尴尬、期待、'
    '比心、抱抱、抱小鲸、探头、点头、点赞、敬礼、递可可、加油、送礼物、拜托、鞠躬、'
    '早安、犯困、睡觉、趴桌、饭团、吃面、馋蛋糕、奶茶、敲键盘、看书、偷乐、画画、'
    '等鱼、晒鱼、空钩、扑水、唱歌、吐舌、拍照、数贝壳、钱包空、打伞、发抖、出门、'
    '招手、张手抱、捧腹、比耶、星星眼、捧心、查地图、缩进领口、跑步、喝水、累趴、夺冠、'
    '购物、裹围巾、端汉堡、下班、圣诞树、圣诞礼、圣诞鬼脸、雪人、手指心、大鱼、放大镜、打游戏、'
    '闹钟、刷牙、吃饺子、暖手茶、有主意、吓一跳、抱鲸入怀、躲被窝、趴枕头、哈欠、睡着、晚安、'
    '作揖、掩袖笑、小骄傲、鼓腮、红包、提灯笼、品茶、眼泪汪汪、慌张、摇扇、转圈、送花'
)
TITLES = frozenset(MENU.split('、'))
HINT = (
    '\n【QQ表情与自己的Q版收藏】是否发、何时发、发什么由你，照自己的性格、心情、穿搭和相处经历表达。'
    '纯文字、单发表情、随文字或二者搭配都可以。只在决定发出的正文里用，安静时不发。'
    'QQ原生表情在正文想出现的位置写〔QQ·名称〕，可单独成句，常见名称有' + SUGGESTED + '。'
    '配自己的Q版收藏时在同一份最终JSON顶层填 "meme":"准确图名"；只发Q版时正文直接写〔Q版·图名〕，省略meme。'
    '想动就给图名加“动态_”前缀。不配就省略。不要写CQ码、编号或用动作旁白代替。选了还没发，回执只代表QQ已确认发送。'
    '托腮和偷笑是 QQ 原生，Q版目录里有偷乐。想选表情但不确定图名时，可另写顶层 meme_backup，'
    '填自己愿意改选的一个完整标记，如〔QQ·托腮〕，没有合适的备选就省略。'
    'Q版图名为' + MENU + '。'
)
PRIVATE_HINT = (
    '平常私聊也可以自己想起送一张，不需要先等他开口。想让图替你传达一点正文没说尽的神情就选，不配也自然。'
    '对方接着要别的表情时可以另选一张。对方没看见或请你重发时，先核对回执和他指的图。'
    '你决定重发上一张原图就填 "meme":"重发"，若指更早的表情则填那张图名。仍在发送时不重复提交，缺少回执别猜原因。'
)
_BJ = timezone(timedelta(hours=8))


_EXPRESSIONS = (
    ('玩笑',r'哈哈|笑死|逗你|开玩笑|好笑|坏蛋|调皮','偷笑、捂脸、坏笑','偷乐、掩袖笑、捧腹'),
    ('亲近',r'抱抱|摸摸|想你|贴贴|亲亲|爱你|喜欢你','贴贴、抱抱、爱心','抱小鲸、捧心、手指心'),
    ('鼓励',r'厉害|好棒|真棒|辛苦|加油|真乖|夸你','鼓掌、赞、害羞','小骄傲、捧心、比耶'),
    ('陪伴',r'累了|不开心|难过|烦了|抱一下|想静静|安慰','抱抱、委屈、可怜','抱抱、递可可、眼泪汪汪'),
    ('休息',r'困了|睡觉|睡了|晚安|早安|起床|午休','哈欠、晚安、月亮','趴枕头、犯困、早安'),
    ('日常',r'吃饭|饿了|喝水|奶茶|打工|上班|下班','咖啡、干杯、摸鱼','端汉堡、喝水、下班'),
    ('好奇',r'真的吗|猜猜|好奇|猜一猜|看看|居然','惊讶、疑问、托腮','探头、歪头、星星眼'),
)


def private_options(human):
    """Suggest names from the installed menus, never choose a reaction or edit speech."""
    if not isinstance(human,str):return ''
    native=[]; chibi=[]
    for _,pattern,faces,titles in _EXPRESSIONS:
        if re.search(pattern,human):
            native.extend(n for n in faces.split('、') if n in FACES)
            chibi.extend(n for n in titles.split('、') if n in TITLES)
    if not native and not chibi:return ''
    return (' 这句话可能用得上的图名，供你联想。QQ 原生有'+'、'.join(dict.fromkeys(native))+
            '，Q版有'+'、'.join(dict.fromkeys(chibi))+'。全部表情仍可选，也可以只发文字。')
_STATES = {'pending':'正在发送', 'delivered':'QQ已确认发送', 'unconfirmed':'是否发出未知', 'not_sent':'未发出'}


@dataclass(frozen=True)
class Receipt:
    peer: str
    title: str
    sha: str
    state: str
    at: float

    def note(self):
        clock = datetime.fromtimestamp(self.at, _BJ).strftime('%m-%d %H:%M:%S')
        return f'{clock} 北京时间，{self.title or "图名未确定"}，{_STATES[self.state]}'


def peer_key(origin):
    return hashlib.sha256(origin.encode()).hexdigest()


def wardrobe_options(context, wearing):
    """Suggestions only. Never change the selected mood or choose an asset for her."""
    gallery=service(context)
    if not gallery or not isinstance(wearing,str) or not wearing:return []
    def canonical(s):
        return re.sub(r"色|款|加绒|粗针|棉布|短袖|短款|一件|哑光|摇粒绒", "", s)
    fact=canonical(wearing)
    return [row["title"] for row in getattr(gallery,"catalog",{}).values()
            if row.get("outfit") and all(canonical(part) in fact for part in row["outfit"].split("和"))]


def last_note(context, origin):
    picker = service(context)
    last = picker.latest(origin) if picker and hasattr(picker, 'latest') else None
    return last.note() if last else ''


_END = re.compile(r'(?:^|[\n\r \t，。！？!?,~～…])?&&([^\s&]{1,42})&&\s*$')
_OPT_OUT = re.compile(r'(?:别|不要|不想要|不用|不许|不需要)(?:再|给我|给|配|发|用|带|加|任何|这个|图片|的|啦){0,6}表情|只(?:要|用|发|回)文字|纯文字(?:就好|回复|回答)')


def choice(value):
    if isinstance(value, dict) and len(value)==1:
        value = value.get('name', value.get('title'))
    if not isinstance(value, str):
        return ''
    word = value.strip().strip('《》「」“”')
    if word in ('重发上一张','重发原图','再发一次','原图重发','resend'):
        return '重发'
    if word.lower() in ('', 'no', 'none', 'false', 'null', 'off', '无', '不发', '不用', '不需要'):
        return ''
    return word if re.fullmatch(r'[a-zA-Z_\u3400-\u9fff]{1,20}', word) else ''


_OTHER = re.compile(r'照片|自拍|生图|相片|拍照|截图|画作|视频|语音|链接|文件|动态|转发|贴子|帖子|转账|礼物|红包|钓鱼|鱼饵|天气')
_RESEND = re.compile(r'没(?:有)?(?:看[到见]|[收接]到|显示|出现|发出来)|看不[到见]|再发|补发|重发|发不[出来]|没图|没来|加载不出')
_REACTION = re.compile(r'表情(?:包|图)?|贴纸|小表情|Q版', re.I)


def replay_request(query):
    """An explicit repeat choice can refer only to a request about this image."""
    if _OTHER.search(query) and not _REACTION.search(query):
        return False
    return bool(_RESEND.search(query) or re.search(r'还是没|刚才那[张个]|上一[张个]|再来一[次遍]|再给我发',query))


def decision(obj, field):
    """No guessing from mood, keywords, the other speaker or past choices."""
    supplied = "meme" in obj
    value = obj.get("meme")
    stamp = extract(obj, field)
    if stamp:
        return stamp, "selected"
    if isinstance(obj.get(field), str) and MARK.search(obj[field]):
        return "", "inline"
    if not supplied:
        return "", "omitted"
    declined = (value is None or value is False or
                isinstance(value,str) and value.strip().lower() in ("", "no", "none", "false", "null", "off", "无", "不发", "不用", "不需要"))
    return "", "declined" if declined else "invalid"


def canonical_mark(kind, word):
    """A name match may fix a catalog label, never substitute a similar emotion."""
    name=word.strip()
    if name.startswith('动态_'):
        return '〔Q版·'+name+'〕' if name[3:] in TITLES else ''
    if kind=='QQ' and name in FACES:return '〔QQ·'+name+'〕'
    if name in TITLES:return '〔Q版·'+name+'〕'
    if name in FACES:return '〔QQ·'+name+'〕'
    return ''


def extract(obj, field):
    """Only inspect the decoded visible field. Never scan evidence, history or tool arguments."""
    explicit = 'meme' in obj
    selected = choice(obj.pop('meme', None))
    backup=obj.pop('meme_backup',None)
    match=MARK.fullmatch(backup.strip()) if isinstance(backup,str) else None
    alternate=canonical_mark(match[1],match[2]) if match else ''
    text = obj.get(field)
    if not isinstance(text, str):
        return ''
    # In the JSON envelope the newline was a backslash+n, protected like a
    # file path by the legacy parser. Work on decoded speech, not raw JSON.
    while match := _END.search(text):
        marker = match.start(1)-2
        if marker and text[marker-1] in ('\\','/','\x60'):
            break
        if not explicit and not selected:
            selected = choice(match[1])
        text = text[:marker].rstrip()
        obj[field] = text
    # Validate before splitting the reply. A missing sticker must not become
    # a second, invisible QQ message or a made-up component in history.
    invalid=False
    def resolve(m):
        nonlocal invalid
        fixed=canonical_mark(m[1],m[2])
        if not fixed:invalid=True
        return fixed
    if MARK.search(text):
        text=MARK.sub(resolve,text).strip()
        obj[field]=text
    if selected and selected!='重发':
        known=canonical_mark('QQ',selected[3:]) if selected.startswith('QQ_') else canonical_mark('Q版',selected)
        if not known:
            invalid=True
            selected=''
        elif known.startswith('〔QQ·'):
            selected='QQ_'+known[4:-1]
        else:
            selected=known[4:-1]
    if invalid and not selected and not MARK.search(text):
        if alternate:
            obj[field]=text.rstrip()+alternate
            return ''
        if not text.strip():
            raise ValueError('Unavailable reaction')
    # A visible token is also the semantic record kept in chat history. Only
    # the final OneBot request turns it into a face or a favourite sticker.
    if selected.startswith('QQ_') and selected[3:] in FACES:
        obj[field] = text.rstrip() + '〔QQ·' + selected[3:] + '〕'
        return ''
    if selected.removeprefix('动态_') in TITLES:
        if not text.strip():
            obj[field] = '〔Q版·' + selected + '〕'
            return ''
        if any(m[1]=='Q版' and m[2]==selected for m in MARK.finditer(text)):
            return ''
    return selected if text.strip() else ''


def allowed_request(text):
    text = str(text or '')
    return not (_OPT_OUT.search(text) or re.search(
        r'(?:别|不要|不用|无需|不需要|先不)(?:再|给我|重新|重复|重|补){0,3}发(?:图|表情|了|啦|哈|[，。！？,.！!\s]|$)', text))


def service(context):
    try:
        plugin = context.get_registered_star('meme_manager')
        if plugin and getattr(plugin, 'activated', False):
            return getattr(plugin.star_cls, 'tinglan_stickers', None)
    except Exception:
        return None


def enqueue(context, origin, word, text, channel, *, query='', previous=None):
    """No suspension on the reply path and no retry of an uncertain image send."""
    if not word or not text:
        return False
    try:
        sender = service(context)
        if sender:
            return sender.offer(origin, word, text, channel, query=query, previous=previous)
    except Exception as error:
        logging.getLogger(__name__).warning('[chibi] enqueue=%s', type(error).__name__)
    return False


@contextmanager
def speech(sender, origin, actor, body, lane, query=''):
    """Only allow the bounded outgoing model body to request QQ components."""
    if not sender or not body or '〔' not in body or not MARK.search(body):
        yield
        return
    token = SPEECH.set((sender, origin, str(actor), body, lane, query))
    try:
        yield
    finally:
        SPEECH.reset(token)


async def send_body(context, origin, body, lane):
    from astrbot.api.event import MessageChain
    from astrbot.core.message.components import Plain
    from dafeiyu.runtime.outbound import PREFIX
    sender = service(context) if '〔' in body else None
    with speech(sender, origin, origin.removeprefix(PREFIX), body, lane):
        return await context.send_message(origin, MessageChain(chain=[Plain(body)]))
