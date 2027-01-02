"""Compare owner-directed speech across QQ paths, without keeping a second transcript."""
import asyncio
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
import logging
from pathlib import Path
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time
import unicodedata
import weakref

from dafeiyu.dialogue.privacy_cache import privacy_cutoff
from dafeiyu.memory.owner_days import OWNER, ORIGIN
from dafeiyu.memory.interaction import SENSITIVE
from dafeiyu.world import fishing_receipts
from . import activity_progress, repeated_updates

LOG = logging.getLogger(__name__)
DRAFT = 'dafeiyu_owner_whole_share'
# A comparison horizon only. No send interval, quota or requirement for a reply.
HISTORY = 18*3600
_HEADER = re.compile(
    r'(?:【|\[|「)\s*(?:听澜已于[^】\]」\n]{0,60}主动发出|本会话已确认发出的主动消息|本会话已经发出的饭钱消息|'
    r'鱼的世界后台唤醒[^】\]」\n]{0,95}|当前消息|这些是发给同一联系人[^】\]」\n]{0,95})\s*(?:】|\]|」)'
    r'|<!--\s*(?:BEGIN|END)_(?:DAFEIYU|FISHWORLD|JINGJING)_[A-Z0-9_]+\s*-->', re.I)
_INTERNAL = re.compile(r'听澜已于.{0,50}主动发出|本会话已确认发出的主动消息|(?:BEGIN|END)_(?:DAFEIYU|FISHWORLD|JINGJING)_|'
                       r'鱼的世界后台唤醒|<system_reminder>|这些是发给同一联系人、QQ接口已确认发送的消息资料', re.I)
_MEDIA = re.compile(r'\[(?:图片|视频|文件|转发|语音，未保存文字内容)\]')


def public_text(text):
    """Strip history scaffolding even inside a multi-bubble reply, before speech synthesis."""
    if not isinstance(text,str) or not _INTERNAL.search(text) and not _HEADER.search(text):
        return text
    text=re.sub(r'<!--\s*BEGIN_((?:DAFEIYU|FISHWORLD|JINGJING)_[A-Z0-9_]+)\s*-->.*?<!--\s*END_\1\s*-->', '',text,flags=re.I|re.S)
    lines = _HEADER.sub('', text).splitlines()
    return '\n'.join(line.strip() for line in lines if line.strip() and not _INTERNAL.search(line))


def clean_wire(value):
    """Last line of defense for direct OneBot/tool paths. Never edit the original components."""
    if isinstance(value,str):
        return public_text(value)
    if not isinstance(value,list):
        return value
    output=[]
    for part in value:
        if isinstance(part,dict) and part.get('type') in ('plain','text'):
            data=part.get('data')
            nested=isinstance(data,dict) and 'text' in data
            text=data['text'] if nested else part.get('text')
            if isinstance(text,str):
                visible=public_text(text)
                if not visible.strip():
                    continue
                if visible!=text:
                    part=dict(part,data=dict(data,text=visible)) if nested else dict(part,text=visible)
        output.append(part)
    return output


def root_for(store):
    path = getattr(store, 'path', None)
    if not path:
        return None
    path = Path(path)
    if path.parent.parent.name=='plugin_data' and path.parent.name=='dafeiyu_companion':
        return path.parents[2]
    return None


@dataclass(frozen=True)
class Said:
    at: float
    text: str
    source: str


# Only while an autonomous draft is open. QQ may acknowledge an owner's
# reply after the world snapshot but before its last model round.
_WATCHING = weakref.WeakValueDictionary()
WATCH = "dafeiyu_current_share_context"


@dataclass
class ShareContext:
    epoch: object
    history: tuple
    root: str=""
    lane: str="城市"
    since: float=0.
    topics: tuple=()
    phase: str="考虑中"


def open_draft(root,epoch,lane,history,at):
    view=ShareContext(epoch,tuple(history),str(Path(root).resolve()) if root else "",lane,at)
    _WATCHING[id(view)]=view
    return view


def finish_draft(view):
    if view:_WATCHING.pop(id(view),None)


def topics(text):
    return tuple(name for name,pattern in _MOMENT_TOPICS if pattern.search(text))


def drafting(view,text,phase="准备发送"):
    if view and isinstance(text,str):
        view.phase=phase
        view.topics=() if SENSITIVE.search(text) else topics(text)


def alongside(view,now):
    """An unconfirmed draft can suggest a topic, never establish a fact."""
    if not view or not view.root or type(view.epoch) is not int:return []
    return [dict(来源=v.lane,话题=v.topics,阶段=v.phase) for v in list(_WATCHING.values())
            if v is not view and v.root==view.root and v.epoch==view.epoch
            and v.phase!="已结束" and 0<=now-v.since<=HISTORY]


def initiative_confirmed(view,text,at):
    if not view or type(view.epoch) is not int or not view.root or not text or SENSITIVE.search(text):return
    for other in list(_WATCHING.values()):
        if other is not view and view.epoch==other.epoch and view.root==other.root:
            other.history=(Said(at,public_text(text),"private_api"),*other.history)


def covered(view,text):
    """Used only when the resident *chose* to yield to a confirmed parallel report."""
    if not view or not text or not view.since:return False
    def literal(x):
        return re.sub(r'[\s，。？！、,.!?～~]+','',unicodedata.normalize('NFKC',x))
    words=literal(text)
    if len(words)<6:return False
    for row in view.history:
        if row.at<=view.since or row.source not in ("fishworld","reply","private_api"):continue
        if words==literal(row.text):return True
    return False


def follow_receipts(event, history,root=None):
    if event.unified_msg_origin!=ORIGIN or not event.get_extra("fishworld_wake_id"):
        return
    finish_draft(event.get_extra(WATCH))
    view=open_draft(root,event.get_extra("dafeiyu_context_epoch"),"城市",history,time.time())
    event.set_extra(WATCH,view)
    return view


def delivered(event, source, rows):
    if (not _WATCHING or source not in ("owner_reply","world_share","world_progress")
            or event.unified_msg_origin!=ORIGIN or event.get_extra("dafeiyu_semantic_forgetting")):
        return
    text="\n".join(r["text"] for r in rows if r.get("kind")=="reply" and r.get("text"))
    if not text or SENSITIVE.search(text):return
    epoch=event.get_extra("dafeiyu_context_epoch")
    here=event.get_extra(WATCH)
    for view in list(_WATCHING.values()):
        if here and here.root and view.root and view.root!=here.root:continue
        if epoch is not None and view.epoch==epoch and view is not here:
            view.history=(Said(time.time(),public_text(text),"reply" if source=="owner_reply" else "fishworld"),*view.history)


def share_history(event):
    view=event.get_extra(WATCH)
    if (not view or event.unified_msg_origin!=ORIGIN or view.epoch!=event.get_extra("dafeiyu_context_epoch")
            or event.get_extra("dafeiyu_semantic_forgetting")):
        return ()
    return view.history


def _read(path,sql,args):
    if not path.is_file():
        return []
    try:
        with closing(_connect_db(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
            db.execute('PRAGMA query_only=ON')
            return db.execute(sql,args).fetchall()
    except (OSError,sqlite3.Error) as exc:
        LOG.warning('[owner-repeat] history unavailable %s', type(exc).__name__)
        return []


def recent(root, now, *, exclude=''):
    """Only confirmed bot speech. Group bubbles by the receipt tag, never by a time gap."""
    return _confirmed(root, now, exclude=exclude)


def _confirmed(root, now, *, exclude='', voices=None, cutoff=0):
    """Only the author opts in to receipt-bound voice text. Delivery uses the original wire view."""
    if root is None:
        return ()
    data = Path(root)/'plugin_data'
    after = max(now-HISTORY, cutoff, privacy_cutoff(data/'dafeiyu_dialogue/learning.db',ORIGIN))
    if after>=now:
        return ()
    grouped = {}
    for mid,at,text,source,tag in _read(data/'dafeiyu_runtime/outgoing.db','''
            SELECT o.message_id,o.sent_at,o.body,o.source,w.tag FROM outgoing o
            LEFT JOIN wire_share_receipts w ON w.qq=o.qq AND w.message_id=o.message_id
            WHERE o.qq=? AND o.sent_at>? AND o.sent_at<=?
            AND NOT EXISTS(SELECT 1 FROM forgotten_outgoing f WHERE f.qq=o.qq AND f.message_id=o.message_id)
            ORDER BY o.sent_at DESC,o.rowid DESC LIMIT 160''',(OWNER,after,now)):
        if tag and tag==exclude:
            continue
        if voices and (mid, tag) in voices:
            text, source = voices[mid, tag], 'voice'
        if not isinstance(text,str) or SENSITIVE.search(text):
            continue
        text = public_text(_MEDIA.sub('',text)).strip()
        if text:
            group = grouped.setdefault(tag or 'single:'+str(mid),(at,source,[]))
            group[2].append(text)
    history = [Said(at,'\n'.join(reversed(parts))[:1500],source) for at,source,parts in grouped.values()]
    for at,reply in _read(data/'dafeiyu_natural_chat/interaction.db','''
            SELECT at,reply FROM exchanges WHERE qq=? AND origin=? AND confirmed=1
            AND message_id NOT GLOB 'fishworld_*' AND at>? AND at<=? ORDER BY at DESC,id DESC LIMIT 80''',
            (OWNER,ORIGIN,after,now)):
        if isinstance(reply,str) and reply.strip() and not SENSITIVE.search(reply):
            history.append(Said(at,public_text(reply),'reply'))
    return tuple(sorted(history,key=lambda r:r.at,reverse=True))


_DIGITS = '零一二三四五六七八九'
_NUM = r'[零〇一二两三四五六七八九十百\d]{1,3}'
_CLOCK = re.compile(r'(?<![0-9])(凌晨|清晨|下午|晚上|早上|上午|傍晚|中午|今晚|明早)?\s*('+_NUM+r')(?:点钟?|:)(半|一刻|三刻|'+_NUM+r')分?')
_CHARGE = re.compile(r'充(?:上|着|满|完|好|电|得|到|了|不)|插(?:电|座|头|上|着|在)|补(?:上|好)?电|电池|电量|没电')
_CHARGE_DONE = re.compile(r'(?:充(?:满|完|好)|电满)(?:电)?(?:了|啦|咯|喽)|已经充(?:满|好)|电量.{0,3}100%')
_PLAN = re.compile(r'准备|打算|要去|待会|等会|一会儿|再去|想去|就去|回头|一会再|计划|等到|打算去')
_MOVING = re.compile(r'正(?:在)?|往|在路上|路过|走在|出发|刚出门|已经上|上了|坐上|正在坐|上路|去.{1,12}的路上')
_ARRIVE = re.compile(r'(?:终于|刚刚?|已经|总算|可算)?(?:到达了?|到了|到家了|抵达|回到|到[^，。！？；\n]{1,10}(?:啦|了|咯|喽))')
_NEGATIVE = re.compile(r'没(?:有)?(?:到|充|插|吃|上|赶上)|还没|不去|不能|不行|没法|失败|坏了|取消|临时|推迟|改成|改到|改去|改道|提前|延误|停电|断电|停了|拔掉|没赶上|不再')
_RETOLD = re.compile(r'上次|那次|昨天|前天|前几天|当时|那天|那会儿|以前|记得|之前说|回想|想起|假如|如果|要是|比如|[“”「」『』"]')
_ASK = re.compile(r'[?？]|(?:吗|要不要|好不好|怎么样|你呢|你说呢|对不对)[呀啊呢。！~]*$')
_DEST = re.compile(r'车行|修车店|修车铺|宠物店|毛孩子宠物|毛孩子那边|车站|公交站|图书馆|书店|面馆|餐馆|超市|学校|公司|海边|家里|回家|到家')
_STOP = re.compile(r'(?:爸爸|老爸|我这边|我这会儿|这会儿|这边|已经|现在|还是|刚刚|刚才|终于|总算|可算|正好|'
                   r'大概|差不多|左右|预计|大约|慢慢|[呢啦哦呀啊嘛咯哈哇喽嗯])')
_BUSY = re.compile(r'找份班|找个班|找(?:份|个|点)?零工|接(?:个|点)?零工|找(?:点|份)?活|找(?:份)?工作')
_FOOD = re.compile(r'煎蛋|荷包蛋|煎.{0,5}蛋|早饭|早餐|午饭|午餐|晚饭|晚餐|(?:吃|找)(?:点|口|碗|顿)?热的|吃饭|找吃的')
_BIKE = re.compile(r'推.{0,4}车|车.{0,5}推|自行车|电动车|电瓶车|电车|骑车|取车|拿车|车行|修车|把车|车.{0,4}回来|骑回')
_BUS = re.compile(r'(?<!一)(?!一路(?:上|走|顺|都|还|过|去|风|推|挺|，|。))('+_NUM+r')\s*路(?:公交|车)?')
_NEW_DETAIL = re.compile(r'但是|不过|竟然|居然|结果|原来|发现|碰到|遇到|突然|意外|看见|闻到|顺便|还送|送了|递给|讲了|说起|好像|想起|心情|觉得|有点|不一样|这次|第二次|又一次|重新|改主意')


def _number(raw):
    raw = raw.replace('两','二').replace('〇','零')
    if raw in ('半','一刻','三刻'):
        return {'半':30,'一刻':15,'三刻':45}[raw]
    if raw=='一百':
        return 100
    if '十' in raw:
        a,b=raw.split('十',1)
        if a not in _DIGITS or b not in _DIGITS or len(a)>1 or len(b)>1:
            return -1
        return (_DIGITS.index(a) if a else 1)*10+(_DIGITS.index(b) if b else 0)
    s=''.join(str(_DIGITS.index(c)) if c in _DIGITS else c for c in raw)
    return int(s) if s.isdecimal() else -1


def _clock(text):
    for m in _CLOCK.finditer(text):
        h,mi=_number(m[2]),_number(m[3])
        if not (0<=h<24 and 0<=mi<60):
            continue
        if m[1] in ('下午','晚上','傍晚','今晚','中午') and h<12:
            h+=12
        if m[1] in ('凌晨','早上','明早','清晨','上午') and h==12:
            h=0
        return (h,mi,bool(m[1] or h>12),m[1]=='明早')


def _where(text):
    match = _DEST.search(text)
    if not match:
        return ''
    return {'修车店':'车行','修车铺':'车行','毛孩子那边':'宠物店','毛孩子宠物':'宠物店',
            '家里':'家','回家':'家','到家':'家'}.get(match[0],match[0])


def _norm(text):
    return _STOP.sub('',re.sub(r'[\W_]+','',unicodedata.normalize('NFKC',text).lower()))


def _same(a,b):
    if a==b:
        return True
    if not isinstance(a,tuple) or not isinstance(b,tuple):
        return False
    return (a[1]==b[1] and a[3]==b[3] and
            (a[0]==b[0] or (not (a[2] and b[2]) and a[0]%12==b[0]%12)))


def facts(text, context=''):
    """Comparable updates, never evidence for making a new claim."""
    text = re.sub(r'\s+','',unicodedata.normalize('NFKC',text))
    if _ASK.search(text) or _RETOLD.search(text):
        return {}
    text = text.rstrip('，,。！!；;～~…')
    context = context or text
    result = {}
    clock = _clock(text)
    destination = _where(text)
    charge = _CHARGE.search(text) or (('满' in text or '撑到' in text) and _CHARGE.search(context))
    device = '手机' if '手机' in text or ('手机' in context and not _BIKE.search(context)) else '车辆'
    if charge:
        if re.search(r'断电|拔掉|没接通|没充上|充不了|充不上|停止充电', text):
            result[device+'充电']='中断'
        elif _CHARGE_DONE.search(text) and not _NEGATIVE.search(text) and not clock:
            result[device+'充电']='已充满'
        elif not _NEGATIVE.search(text):
            if re.search(r'充着|在充|插上|插着|插在|充上|开始充|正充|接上电|充电中|补电中',text) and not _PLAN.search(text):
                result[device+'充电']='进行中'
            if clock and re.search('充满|充好|充到|能满|会满|点.{0,5}满|满了|满[啦啊呀呢]?$|充完|撑到',text):
                result[device+'充满时间']=clock
            if '插座' in text:
                result[device+'插座']=destination or _where(context) or '有'
    if _CHARGE.search(context):
        if re.search(r'免费|不要钱|不花钱|不收费|不收钱|没收费',text):
            result[device+'充电价格']='免费'
        elif re.search('收费|要收钱|得付钱',text):
            result[device+'充电价格']='收费'
    level=re.search(r'(?:还?剩|电量|电还有|只有|电就剩|电剩)?('+_NUM+r')(?:个点(?:的电)?|%|格电)',text)
    if level and ('电' in context or _BIKE.search(context)):
        val=_number(level[1])
        if 0<=val<=100:
            result[device+'电量']=str(val)
    bus = _BUS.search(text)
    if bus and not _NEGATIVE.search(text) and re.search(r'公交|车|坐|上了|路到|路去|等|换乘|搭|乘|站',text):
        line = _number(bus[1])
        if line>0:
            step = '下车' if re.search('下车|下了?'+re.escape(bus[0]), text) else (
                '乘坐' if re.search(r'坐上|坐着|上了|正坐|在车上|车开了', text) else '候车')
            result['公交']=str(line)+'路'+step
    if destination and not _NEGATIVE.search(text):
        if _ARRIVE.search(text) and not clock and not re.search(r'快到|就到|快要|能到|要到|等到|才到|会到|准备',text):
            result['行程']='已到'+destination
        elif clock and re.search(r'到|抵达',text) and not charge:
            result['预计到'+destination]=clock
        elif re.search(r'去|往|在路上|出发|上路|推回|领回',text) and not _RETOLD.search(text):
            result['行程']=('前往' if _MOVING.search(text) else '计划去')+destination
    if _BIKE.search(text) and not _NEGATIVE.search(text):
        if re.search(r'推着|推车|推到|推回|往.{0,6}推|刚推|车跟着我上路',text):
            if '行程' not in result or not result['行程'].startswith('已到'):
                result['用车']='准备推车' if _PLAN.search(text) else '推行'
        if re.search(r'骑着|骑上|骑回|开始骑|骑走',text) and not re.search('等|再|打算|可以|就能|想',text):
            result['用车']='骑行'
        if re.search('车.{0,10}(?:拿回来|领回来|取回来|取回来了|拿到了)|去取车|去拿车',text):
            result['取车']='已取车' if re.search('回来了|拿到了|拿回来了|已经|总算',text) else '准备取车'
    food = _FOOD.search(text)
    if food and not _NEGATIVE.search(text):
        meal = '早饭' if re.search('煎蛋|荷包蛋|煎.{0,4}蛋|早餐|早饭',text) else (
            '午饭' if re.search('午餐|午饭',text) else '晚饭' if re.search('晚饭|晚餐',text) else '吃饭')
        step = ('吃完' if re.search('吃完|吃好了|吃过了',text) else
                '正在吃' if re.search('正吃|吃着|边吃|在吃',text) else
                '做好' if re.search('煎了|煎好|做完|做好',text) else '打算吃')
        result[meal]=step
    if _BUSY.search(text) and not _NEGATIVE.search(text):
        result['零工']='正在找' if re.search('正在找|在找|找着|正找',text) else '打算找'
    if destination and not _NEGATIVE.search(text) and not _PLAN.search(text) and not clock:
        for pattern,activity in (('看书|翻书|读书|阅读','阅读'),('等车|候车','候车'),
                                 ('坐着等|站着等|等开门','等待'),('上班|打工|干活','工作')):
            if re.search(pattern,text) and not re.search('结束|完了|下班|读完|看完|回去',text):
                result['地点活动']=destination+activity
                break
    return result


def _segments(text):
    # Keep complete clauses including punctuation. Never splice words within one.
    return [s for s in re.split(r'(?<=[，,。！？!；;～~\n])|(?<=[ \t])(?=[\u4e00-\u9fff])', text)
            if s.strip()]


# These are facts about *what was said*, never evidence for what actually
# happened. Keep place names and reply text local to this comparison.
_RENT = re.compile(r'租金|房租|租房|房价|月租|租约|中介|置业|售楼|招商中心|每月|一月[一二三四五六七八九\d]')
_PRICED = re.compile(r'(?:每个?月|一个?月|月租|房租|租金|每晚|一晚)(?:是|要|得|约|才|只要|大概)?'
                     r'[零一二两三四五六七八九十百千万\d]+|[一二两三四五六七八九十百千万\d]+贝?(?:一个月|每月|一晚)'
                     r'|(?:价格|租金|房租|房价|价钱?)(?:已经)?(?:问到了?|问清楚了?|记下了?)|问到(?:了)?(?:价格|租金|房租|房价)')
_PENDING_PRICE = re.compile(r'准备.{0,8}问价|(?:准备|先|去|还没|等会|打算|正要|刚要|想|就要)问.{0,10}(?:租|价|多少钱)'
                            r'|(?:好奇|看看|不知道|想知道).{0,16}(?:报价|报出什么价|多少钱|什么价|怎么收费)'
                            r'|(?:问|看)(?:完|到了?|清楚)(?:了)?再?(?:跟你|告诉你|和你)')
_ARRIVAL_ONLY = re.compile(r'^(?:我|人|刚|已经|终于|这会儿|总算|可算|顺利|又){0,6}'
                           r'(?:到了|到达|抵达|进了|到)([\u4e00-\u9fffA-Za-z0-9·]{1,16}?)(?:了|啦|咯|喽|呀|呢)*$')
_SHIFT_START = re.compile(r'(?:开始|正在|在|接着)(?:打零工|上班|打工|干活)|开工了?|这班(?:已经)?(?:开上|开始)'
                          r'|(?:班|零工)(?:已经)?(?:开上|上起来|开始了)|(?:上|接)了?一班')
_SHIFT_OVER = re.compile(r'^(?:我|总算|可算|现在|已经|终于|刚){0,5}(?:下班|下工|收工|打完工|这班结束)(?:了|啦|咯|喽|了呀)$')
_SHIFT_TIME = re.compile(r'(?:下了?班|下工|收工|这班上到|这班.{0,8}结束|(?:分|[零一二两三四五六七八九十\d])下$)')
_COUNTDOWN = re.compile(
    r'(?:其实|大概|差不多|现在|这会儿|算算|我|这班){0,3}'
    r'(?:还要|还剩|还有|只剩|再过|再干|再熬|再上|再等|剩下?)?'
    r'(?:(?P<minutes>'+_NUM+r')(?P<approx>来|几|多)?分钟|(?P<quarters>[一三13])刻钟?'
    r'|(?P<half>半个?(?:小时|钟头))|(?P<hours>'+_NUM+r')个?(?P<extra>半)?(?:小时|钟头))'
    r'(?:左右)?(?:就|才|能|可以|就能)?(?:下班|下工|收工)(?:了|啦|呢|咯|喽|呀)*')
_JOBS = re.compile(r'('+_NUM+r')(?:件|个|单)(?:活儿?|任务|单子)(?:我|已经|全|都|一口气|刚|给|顺利){0,6}(?:接住|做完|搞定|完成|办完|干完|忙完|处理完)')
_HANDLED = re.compile(r'(?:已(?:经)?处理了?|处理了|完成了?|做完了?|办完了?|干完了?)('+_NUM+r')件(?:活儿?|任务)')
_WORKING_ONLY = re.compile(r'^(?:我|现在|这会儿|目前|还|仍然|依然){0,4}(?:在班上|在上班|在打零工|在工作)(?:呢|呀)?$')
_NEW_STAGE = re.compile(r'改成|改到|改期|提前|延迟|推迟|临时|延长|加班|换班|又一班|再上|下(?:一|个)班|新一班|换了?一[家套间]|另一[家套间]|别家|另外|重新|第二次|又来了|更正|说错|不是|其实是')
_NO_REPORT = re.compile(r'^(?:你|他|她|别人|客人|有人|听说|等我|如果|假如|等到|希望|明天|下次|要是|打算|准备|还没|没到)|[？?]')
_STATUS_HEAD = re.compile(r'^(?:我|这会儿|现在|我这会儿|我现在)(?:还)?在[\w·]{2,18}$')
_STATUS_TAIL = re.compile(r'^(?:我)?(?:正在|还在|现在在|正)(?:吃|喝|看|读|骑|坐|打工|打零工|等车|上班|赶路|洗|做饭)[\w·]{0,16}$')


def _plain(part):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC',part)).strip('，,。！!；;～~…')


def _shift_end(part, at):
    """Compare a reported clock with a countdown at the time it was said."""
    if not _SHIFT_TIME.search(part):
        return None
    remaining = _COUNTDOWN.fullmatch(part)
    if remaining:
        # Compare colloquial estimates to the known end of this shift. Exact
        # clock times remain exact. No grace period is applied to sending.
        if remaining['minutes']:
            minutes = _number(remaining['minutes'])
            tolerance = 9 if remaining['approx'] else 1
        elif remaining['quarters']:
            minutes, tolerance = 15 * _number(remaining['quarters']), 2
        elif remaining['half']:
            minutes, tolerance = 30, 3
        else:
            minutes = 60 * _number(remaining['hours']) + (30 if remaining['extra'] else 0)
            tolerance = 3
        if 0 <= minutes < 1440:
            return int(at//60)+minutes, tolerance
    value = _clock(part)
    if value:
        h, m, exact, tomorrow = value
        offset = (h*60+m - (int(at//60)+480)) % (1440 if exact or tomorrow else 720)
        return int(at//60)+offset, 0
    return None


def conversation_progress(text, world):
    """A conversation candidate is a topic, not a completed-work receipt."""
    def count(part):
        match = _JOBS.search(part) or _HANDLED.search(part)
        return _number(match[1]) if match else None

    if count(text) is None:
        return text
    current = (world or {}).get('current') or {}
    # Only compare a stated count with a count explicitly supplied by
    # the current observation. A shift name or end time says nothing about it.
    confirmed = {count(a.get('name','')) for a in current.get('activities',())
                 if isinstance(a,dict) and isinstance(a.get('name'),str)}
    parts = _segments(text)
    kept = []
    for part in parts:
        p = _plain(part)
        value = count(p)
        if (value is None or value in confirmed or _NO_REPORT.search(p) or _ASK.search(p)
                or _RETOLD.search(p) or _NEGATIVE.search(p) or _PLAN.search(p)
                or re.search(r'^(?:等|要是|假如)|(?:干完|忙完|做完|处理完)(?:的话|再|以后|就|之后)',p)):
            kept.append(part)
    result = ''.join(kept).strip('，,；; \n')
    if len(kept) == len(parts):
        return text
    return '' if re.match(r'^(?:才|所以|就能|然后就|的|了)',result) else result


def _place(part):
    match = _ARRIVAL_ONLY.fullmatch(part)
    if not match:
        return ''
    name = match[1]
    if re.search(r'^[了啦呀]|发现|看见|遇到|听见|才知道|刚好|就|准备|还有|马上|才发现|还没|之后|的时候|以后|再去',name):
        return ''
    return name.removesuffix('招商中心') or name


@dataclass
class _Progress:
    rental: str = ''
    working: bool = False
    workplace: str = ''
    until: tuple | None = None
    jobs: int | None = None
    status: tuple = ()

    def labels(self):
        if self.rental:
            yield '租房=已说过报价'
        if self.working:
            yield '工作=已说过开工'
        if self.until:
            minute = (self.until[0]+480) % 1440
            yield f'本班结束时间已提过={minute//60:02d}:{minute%60:02d}'
        if self.jobs is not None:
            yield f'已提过本班完成件数={self.jobs}'


def _reported(history, now):
    result = _Progress()
    shift_seen = False
    for row in history:  # newest confirmed delivery first
        if row.source == 'interim' or not row.text:
            continue
        parts = [_plain(p) for p in _segments(row.text)]
        parts = [p for p in parts if p and not (_NO_REPORT.search(p) or _RETOLD.search(p))]
        if not result.status and (row.at+28800)//86400 == (now+28800)//86400:
            result.status = next(((a,b) for a,b in zip(parts, parts[1:]) if
                                  _STATUS_HEAD.fullmatch(a) and _STATUS_TAIL.fullmatch(b)), ())
        if (not result.rental and _RENT.search(row.text) and any(_PRICED.search(p) for p in parts)
                and (row.at+28800)//86400 == (now+28800)//86400):
            result.rental = next((place for p in parts if (place:=_place(p)) and _RENT.search(place)), '*')
        if shift_seen:
            continue
        if any(_SHIFT_OVER.fullmatch(p) for p in parts):
            shift_seen = True
            continue
        end = next((v for p in parts if (v:=_shift_end(p,row.at))),None)
        if end and end[0]+end[1] < int(now//60):
            shift_seen = True
            continue
        if not end and (row.at+28800)//86400 != (now+28800)//86400:
            shift_seen = True
            continue
        if end and result.until and abs(result.until[0]-end[0]) > max(result.until[1],end[1]):
            shift_seen = True
            continue
        if end and (not result.until or result.until[1] > end[1]):
            result.until = end
        if result.jobs is None:
            for p in parts:
                if _PLAN.search(p) or p.startswith(('等','等到','要是')):
                    continue
                # The total offered is not the number done. A later explicit
                # partial result supersedes any earlier report of completion.
                partial = re.search(r'件(?:活儿?|任务)(?:办|干|做|处理|完成)了?('+_NUM+r')件',p)
                match = partial or _HANDLED.search(p) or _JOBS.search(p)
                if match and _number(match[1]) >= 0:
                    result.jobs = _number(match[1])
                    break
        if any(_SHIFT_START.search(p) and not (_PLAN.search(p) or _NEGATIVE.search(p)) for p in parts):
            result.working = True
            result.workplace = next((place for p in parts if (place:=_place(p))), '')
            shift_seen = True
    return result


def _old_parts(parts, old, now):
    """Return whole redundant clauses only. Never synthesize a corrected fact."""
    # A refund, quoted aside or other change in one bubble must not exempt
    # the previous shift time in another bubble. Preserve contexts such as
    # "换班啦，开始打零工" within a sentence.
    omit, revised, first = set(), False, 0
    for i, part in enumerate(parts):
        if i+1 < len(parts) and not re.search(r'[。！？!?；;\n]\s*$',part):
            continue
        indexes, change = _old_sentence(parts[first:i+1],old,now)
        omit.update(first+j for j in indexes)
        revised = revised or change
        first = i+1
    return omit, revised


def _old_sentence(parts, old, now):
    plain = [_plain(p) for p in parts]
    text = ''.join(plain)
    if _RETOLD.search(text):
        return set(), False
    changed_stage = bool(_NEW_STAGE.search(text))
    changed_shift = bool(re.search(r'加班|换班|又一班|再上|新一班|下一班|改到|改成|改期|提前|延长|延迟|推迟|更正|说错',text))
    places = {place for p in plain if (place:=_place(p))}
    same_store = not places or not old.workplace or old.workplace in {'店','店里'} or places == {old.workplace}
    price = (old.rental and _RENT.search(text) and not _PRICED.search(text)
             and (not places or places == {old.rental}))
    stale = price and not changed_stage and any(_PENDING_PRICE.search(p) and not _ASK.search(p) for p in plain)
    start = (old.working and same_store and not changed_stage and any(_SHIFT_START.search(p)
             and not (_NO_REPORT.search(p) or _NEGATIVE.search(p) or _PLAN.search(p)) for p in plain))
    omit = set()
    for i,p in enumerate(plain):
        if stale and _PENDING_PRICE.search(p) and not _ASK.search(p) and not p.startswith(('你','他','她','如果','等你')):
            omit.add(i)
            continue
        if _ASK.search(p) or _NO_REPORT.search(p) or _NEGATIVE.search(p) or _NEW_STAGE.search(p):
            continue
        if old.status and i+2 == len(plain) and tuple(plain[i:i+2]) == old.status:
            omit.update((i,i+1))
        if stale and (_place(p) or re.fullmatch(r'(?:我|这会儿|正|刚|才){0,5}(?:推门进去|进门|走进去|进来)了?',p)):
            omit.add(i)
        if start and (_place(p) or re.fullmatch(
                r'(?:我|人|已经|现在|刚|这会儿|就|正){0,6}(?:开始)?(?:打零工|上班|打工|干活|开工|这班已经开上)(?:了|啦|咯|呢)*'
                r'|(?:我)?(?:就是|只)?想跟你说一声到了',p)):
            omit.add(i)
        if changed_shift or _NEW_DETAIL.search(p):
            continue
        end = _shift_end(p,now)
        if end and old.until:
            if abs(end[0]-old.until[0]) > max(end[1],old.until[1]):
                return set(), True
            if _COUNTDOWN.fullmatch(p) or re.fullmatch(
                    r'(?:我|这班|今天|预计|上到|要到|得|干到|打到|到|大概)*'+_NUM+r'(?:点|:)(?:半|一刻|三刻|'+_NUM+r')分?(?:左右|就|才|能)?(?:下班|下工|下|收工|结束)?',p):
                omit.add(i)
                if i and _WORKING_ONLY.fullmatch(plain[i-1]):
                    omit.add(i-1)
        if same_store and (jobs:=_JOBS.fullmatch(p.rstrip('了啦呢'))) and old.jobs is not None:
            if _number(jobs[1]) != old.jobs:
                return set(), True
            omit.add(i)
    return omit, False


def state(history):
    result = {}
    for row in reversed(history):
        for part in _segments(row.text):
            result.update(facts(part,row.text))
    return result


def changed(text,history):
    """A new result or ETA must survive high lexical similarity to its predecessor."""
    now = time.time()
    if activity_progress.trim(text,history,now,{})[1]:
        return True
    if _SHIFT_TIME.search(text) and _old_parts(_segments(text),_reported(history,now),now)[1]:
        return True
    old=state(history)
    return any(k in old and not _same(v,old[k]) for part in _segments(text)
               for k,v in facts(part,text).items())


_SHIFT_RANGE = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)\s*[–—~～至到-]\s*([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)")
_SPOKEN_EVENTS = (
    ("开始一班",r"上了一班|开工了|(?:这|下一|新一|一)班.{0,3}(?:接上|开上|开始)|接上(?:了)?(?:新|下一|第二|第三)?班"),
    ("班次结束",r"下班了|收工了|这班结束|这班干完"),
    ("工钱到账",r"(?:工钱|工资|薪水|小费).{0,6}(?:到账|到手|拿到)|(?:收到|拿到).{0,6}(?:小费|工资|工钱)"),
    ("抛竿",r"甩出.{0,4}竿|抛了.{0,4}竿|刚甩竿|刚抛竿"),
    ("有鱼获",r"钓上来|钓到了|钓到一条"),
    ("空钩",r"空钩|钩上空空|空竿|没钓到"),
    ("换好衣服",r"换好了|换上了"),
    ("吃完一餐",r"吃完了|餐盘空了|吃饱了"),
)


_STOP_REPORT = re.compile(r"改[去到成]|推迟|提前|晚点|又买|再买|第二|另一|刚才说错|说错了|订正|改口|新一|下一|换了|其实是|又来|还有一")
_ARRIVAL_NOTICE = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)\s*(?:左右|前后)?(?:就|能|会)?到")
_DESTINATIONS = re.compile(r"浪花汉堡|老街面馆|集西菜园|海边[·・]?南湾|老城电影院|潮汐生活超市|望潮人才中心|车行|菜市场")
_BUY_PRICE = re.compile(r"(\d{1,5})\s*贝")


def reported_details(text):
    """Specific cues from one receipt. No user-supplied text in prompt labels."""
    if _ASK.search(text) or _RETOLD.search(text) or _STOP_REPORT.search(text) or _NEGATIVE.search(text):
        return set()
    out=set()
    for eta in _ARRIVAL_NOTICE.finditer(text):
        places=_DESTINATIONS.findall(text[max(0,eta.start()-35):eta.start()])
        if places:
            out.add(("行程",places[-1],f"{int(eta[1]):02d}:{eta[2]}"))
    if "砂锅" in text and re.search("买成|买到|买了|购入|拿下",text) and not re.search("没买|没能|没下单|没买成|想买|要买",text):
        amount=_BUY_PRICE.search(text)
        if amount:out.add(("已购","砂锅",amount[1]+"贝"))
    if "小票" in text and "薯条" in text:
        out.add(("工作","薯条","已补" if re.search(r"补[了上发给]|补一包",text) else "核对小票"))
    return out


def shared_detail_overlap(text,history,now):
    facts_now=reported_details(text)
    if not facts_now:return set()
    old=set()
    for row in history:
        if 0<=now-row.at<=300 and row.source!="interim":
            old.update(reported_details(row.text))
    return old & facts_now


def keep_new_clauses(body,history,now):
    """Keep her own new sentence. Never silence or replace a whole message."""
    if not history or not body or _STOP_REPORT.search(body) or _ASK.search(body) or _RETOLD.search(body):
        return body
    matches=shared_detail_overlap(body,history,now)
    if not matches:return body
    parts=re.findall(r"[^。！？!?\n]+[。！？!?\n]*",body)
    kept=[]
    for sentence in parts:
        cues=reported_details(sentence)
        if cues and cues.issubset(matches) and len(sentence)<64 and not re.search(
                r"想|觉得|高兴|喜欢|期待|盼|紧张|有点|心里|你|突然|发现|夹|还有|结果|没想到|因为|好笑|担心|看见|碰到|多了|省了|只剩|还剩|钱包|新鲜",sentence):
            continue
        kept.append(sentence)
    other="".join(kept).strip()
    if not kept or len(kept)==len(parts) or len(_norm(other))<5 or re.match(r"^(?:它|这下|这次|那就|然后|因为|所以|才|也就|这样|等它|到时)",other):
        return body
    return other


def shared_events(history,now):
    """Semantic cues for drafting only. Never a send veto or proof of a world event."""
    events=[]
    for row in history:
        if row.source=='interim' or not 0<=now-row.at<=HISTORY:continue
        minute=int((row.at+8*3600)//60)%1440
        labels=[" ".join(cue) for cue in sorted(reported_details(row.text))] if now-row.at<=300 else []
        for part in _segments(row.text):
            text=_plain(part)
            if (not text or _NO_REPORT.search(text) or _RETOLD.search(text)
                    or _PLAN.search(text) or re.search('还没|没能|没接上|如果|好像|要不要|希望',text)):
                continue
            if re.fullmatch(r"(?:我|刚|刚刚|真|终于|又){0,3}(?:接上|抢到)了[啦呀]?",text):
                # A short "got it" alone cannot prove what was obtained.
                labels.append("已简短说过接上或抢到了")
            for label,pattern in _SPOKEN_EVENTS:
                if label=="有鱼获" and not fishing_receipts.possible(text):continue
                if re.search(pattern,text) and label not in labels:labels.append(label)
        if not labels:continue
        item=dict(说过的时间=f"{minute//60:02d}:{minute%60:02d}",提过=labels)
        if "开始一班" in labels and (period:=_SHIFT_RANGE.search(row.text)):
            item["提过的班次"]=period[0]
        if item not in events:events.append(item)
        if len(events)>=6:break
    return events


_MOMENT_TOPICS = (
    ('工作', re.compile('上班|打工|店里|围裙|汉堡|收银|柜台|店长|客人|餐盘|点单|小费|工钱|托盘|下班|这班|同事|接单|薯条|工牌|早班|晚班')),
    ('行程', re.compile('出门|出发|到站|走到|骑车|等车|上车|下车|路上|到家|回家')),
    ('钓鱼', re.compile('钓鱼|抛竿|甩竿|收竿|鱼饵|上钩|浮漂')),
    ('饮食', re.compile('早饭|午饭|晚饭|点餐|吃完|开饭|饿了|开火|做饭|下厨|开锅|出锅|聚餐|饭桌|盛饭|炒菜|做菜|米饭|洗碗')),
    ('约饭和见面',re.compile('约饭|一起吃|开席|聚餐|来我家|来家里|请客|做客|客人来|等人齐|到齐|碰面|见面|送客')),
    ('照片', re.compile('照片|相册|拍一张|拍照|自拍|翻到|旧照')),
    ('车况', re.compile('补胎|车胎|打气|车行|充满|充电|电量')),
    ('阅读', re.compile('读书|哪本书|哪一本书|书店|图书馆|看书|读到')),
    ('穿搭', re.compile('穿搭|毛衣|外套|换衣|试穿')),
)


def sharing_cues(history, now, view=None, signals=()):
    """Transient labels only. Repetition is a choice, never a delivery key."""
    seen = next((row for row in history if row.source in ('fishworld','reply','private_api','voice')
                 and 0 <= now-row.at <= HISTORY and row.text and not SENSITIVE.search(row.text)), None)
    cues = {}
    if seen:
        cues["上次已送达"] = dict(话题=topics(seen.text), 距今秒=int(now-seen.at),
            提过打算=bool(re.search("准备|想去|要去|打算|过会|还要",seen.text)),
            提过结果=bool(re.search("到家|到了|完成|修好了|下班|做完|出锅|钓到",seen.text)),
            有问句=bool(re.search("[?？]",seen.text)))
    if in_progress := alongside(view,now):
        cues["同时构思，未确认发送"] = in_progress
    if cues:
        if signals:
            cues["本次通知类型"] = list(dict.fromkeys(k for k in signals if k in
                ("done","arrive","talk","message","note","work","wake")))
        cues["说明"] = ("分清已送达、打算和本次实际发生的事。送达不代表已读，草稿和旧计划不能证明有进展。"
                       "可以说新进展、聊感受、再问或重提，也可以换题或不发。")
    return cues


def contact_flow(history, now):
    """Only receipt-derived labels. Describes adjacent shares without throttling them."""
    recent=[]
    for r in history:
        if not 0<=now-r.at<=HISTORY or r.source not in ('reply','fishworld','private_api','voice'):
            continue
        tags=list(topics(r.text))
        phases=[label for label,pattern in (("准备","打算|想去|准备|打算|想做|等人齐"),
            ("进行","正忙|正在|开火|在做饭|在路上|在等|刚开始"),("结果","出锅|到齐|送走|结束|吃完|钓到|下班了|做完|到家了"))
                if re.search(pattern,r.text)]
        recent.append(dict(距今秒=int(now-r.at),来源={'reply':'私信','fishworld':'城市','private_api':'主动联系',
                           'voice':'语音'}[r.source],话题=tags,提到的阶段=phases))
        if len(recent)==8:break
    if not recent:return {}
    same=set(recent[0]['话题']) & set(recent[1]['话题']) if len(recent)>1 else set()
    counts={k:sum(k in r['话题'] for r in recent if r['距今秒']<=600) for k,_ in _MOMENT_TOPICS}
    return dict(最近已发=recent[:4],上两次都提到=sorted(same),最近十分钟内近八次反复提到={k:v for k,v in counts.items() if v>1},
                提示='这些是同一段聊天里已经送达的内容。时间只作参考，没收到新回复也可以主动分享。'
                     '一次打工的选择和结果，一顿饭的邀约、做菜和开席可能是同一件事，可以合在一起聊。若只是刚说过的经过，可以先忙自己的。'
                     '有新的进展、想法、感受或想接着聊时随时说，具体怎么说由你决定。')


def city_reflection(history, now, signal_kinds=()):
    """Describe the last exchange without disclosing a person's words or enforcing a pace."""
    # These are final, receipt-grouped QQ sends already inside the private
    # context and after its forgetting boundary. Do not infer read status.
    said=[]
    for row in history:
        if not 0<=now-row.at<=HISTORY or row.source=='interim':continue
        if row.source=='reply':break
        if row.source=='fishworld':said.append(row)
    if not said:return {}
    def tags(text):
        result=list(topics(text))
        for title,pat in (("鱼友往来",r"鱼友|一起聊|捎话|来找我|留言|约我|喊我|跟.{1,8}聊|刚回了"),
                          ("菜地",r"浇水|播种|施肥|菜地|除草|收菜|收获"),
                          ("心情",r"开心|委屈|想你|忍不住|好奇|舍不得|有点想")):
            if re.search(pat,text):result.append(title)
        return result
    latest=tags(said[0].text)
    ret={"近期私聊回复之后可见的城市分享批次":len(said),"上次距今秒":int(now-said[0].at),
         "选择":"先想此刻最想跟爸爸说什么。鱼友的每条新消息都可以留在城市里，想说时可把一段经历合起来讲。"
                "也可以随时聊一个细节、新感受、旧话题或别的话。次数与间隔不决定发不发。"}
    if latest:ret["上一次提到"]=latest
    if len(said)>1:
        common=sorted(set(latest).intersection(tags(said[1].text)))
        if common:ret["前两次都提到"]=common
    if any(k in ("talk","message","note") for k in signal_kinds):
        ret["鱼友来信"]="回复鱼友和私聊爸爸是两个独立选择，照顾来信者的隐私。"
    return ret


def guidance(history):
    """Use derived labels only: no message text, owner input or account metadata."""
    def display(value):
        if isinstance(value,tuple):
            return ('次日' if value[3] else '')+f'{value[0]}:{value[1]:02d}'
        return value
    mentioned = [k+'='+display(v) for k,v in state(history).items()]
    now=time.time()
    mentioned.extend(_reported(history,now).labels())
    cues=shared_events(history,now)
    extra={'recent_shared_events':cues} if cues else {}
    if flow:=contact_flow(history,now):extra['联系近况']=flow
    return dict(already_mentioned=mentioned[-16:], **activity_progress.guidance(history,now), **extra, instruction=(
        '这些是你在本次私聊里已经告诉过爸爸的事，只作查重参考，不证明当前状态。'
        '刚发过的消息、刚回答他的话、主动分享都算说过。新的后台提醒不一定有新进展。'
        '地点相同且报价已说过，就不要倒回准备问价。开工报过了，换成剩余分钟也不算新进展。'
        '新班次、改期、事情办完或发生意外都是新进展。接到夸奖就说自己的感受，不再复述成绩和倒计时。'
        'recent_shared_events 是按发送回执整理的近期话题。哪怕是简短报喜也算说过，对照同一班、同一竿或同一趟行程，'
        '这一回可以直接说新结果、新感受或别的话，不必再铺垫一次。另一次真实行动仍可聊，拿不准不要借标签猜发生了什么。'
        '私聊刚报过的目的地和预计时间、刚买到的物品和价格，后台再收到结果也算同一件事。'
        '做完小票核对这类事时，直接接着上句话讲后来怎么处理，或聊当时的感受。自己的新发现、好奇、想问他的话都可以说。'
        'reported_activities 只代表已说的进度。以最新活动和完成回执为准，勿沿用旧阶段，预计时间不算完成。'
        'repeated_topics 是刚连续聊的事。有其他真实话题时优先换一个，有新进展仍然可以随时接着聊。'
        '要不要联系、继续旧话题还是换个角度由你决定。新的一竿或另一班可以照常分享。'
        '同一条消息里班次起止时间表达一遍就够。换话题时把人、物或事情说清楚，让对方不看现场也能听懂。'
        '爸爸直接问起就照实回答。不要输出任何内部标记或消息头。'))


def review_context(history, draft, recorded):
    """Only labels and short spans of the *new draft*, never previous private bodies."""
    newer = [r for r in history if r.at > recorded and r.source != 'interim']
    overlaps = []
    for row in newer:
        if len(overlaps) >= 4:
            break
        old = _norm(row.text)
        # Signal related clauses, not a veto. Shared names and vocabulary
        # alone do not tell us whether a story has a genuinely new detail.
        for part in _segments(draft):
            words = _norm(part)
            if len(words) < 4:
                continue
            hits = sum(words[i:i+2] in old for i in range(len(words)-1))
            if hits >= 3 and hits * 3 >= len(words)-1:
                label = '私聊回复' if row.source == 'reply' else '鱼世界' if row.source == 'fishworld' else '主动分享'
                hint = (label,part.strip()[:28])
                if hint not in overlaps:
                    overlaps.append(hint)
                break
    if not newer:
        return {}
    hints = guidance(newer)
    return dict(later_updates=hints['already_mentioned'],later_activities=hints['reported_activities'],
                related_draft_parts=overlaps)


def fresh_text(body,history,*,direct=False,now=None,live=None,new_sale=False):
    """Suppress a repeated update, retaining independent new clauses and actual changes."""
    text = public_text(body)
    if not text or not (history or live):
        return text
    now = time.time() if now is None else now
    original = text
    new_sale = repeated_updates.confirms_sale(text, new_sale)
    if not direct and history:
        text = repeated_updates.trim(text, history, now, new_sale=new_sale)
        if not text:
            return ''
    text, progressed = activity_progress.trim(text,history,now,live or {})
    if not text:
        return original if direct else ''
    from .spontaneous_policy import repeats_share
    old = state(history)
    prior = [r.text for r in history]
    parts = _segments(text)
    redundant, revised = _old_parts(parts,_reported(history,now),now)
    kept = []
    has_change = revised or progressed
    for index,part in enumerate(parts):
        if index in redundant:
            if (kept and index+1 < len(parts) and kept[-1].endswith(('，',','))
                    and part.endswith(('。','！','!','\n'))):
                kept[-1] = kept[-1][:-1] + part[-1]
            continue
        current = facts(part,text)
        if current and all(k in old and _same(v,old[k]) for k,v in current.items()):
            if not (_NEW_DETAIL.search(part) or _NEGATIVE.search(part) or _ASK.search(part)):
                continue
        if current and any(k in old and not _same(v,old[k]) for k,v in current.items()):
            has_change=True
        kept.append(part)
    if len(kept)!=len(parts):
        remaining = ''.join(kept).strip('，,；; \n')
        if not _norm(remaining):
            return original if direct else ''
        if not direct and re.fullmatch(r'(?:爸爸|嗯|好|啦|到啦|我来啦|等着|我慢慢等|我就等着|慢慢等|等会儿|歇会儿|先不动|嘿嘿)[，,。！!~～\s]*',remaining):
            return ''
        if not re.match(r'^(?:所以|才|就能|也就|等它|然后呢|的|了)',remaining):
            text = remaining
        elif redundant and not direct:
            return ''
    if not direct and not has_change and not new_sale and repeats_share(text,prior):
        return ''
    return text


def repeated_interim(text,history):
    line = _norm(text)
    return not line or any(r.source=='interim' and _norm(r.text)==line for r in history)


def explicit_question(text):
    return bool(_ASK.search(text) or re.search(
        r'再说|复述|重复|记得|几|哪|怎么|多少|什么|多久|进度|问你|告诉我|确认|刚才|在干嘛|车|电|到没|到了|吃了|去没|工作|上班|路线|报一下|再讲|再发|啥时候|还有多长|下班没|下工没',text))


async def prepare(root,event,body,*,direct=False,live=None):
    """Inspect one whole draft before bubble splitting, voice conversion and receipt creation."""
    if getattr(event,'unified_msg_origin',None)!=ORIGIN:
        return body
    text=public_text(body)
    if not text:
        return ''
    if not direct:
        # Similarity is drafting context, never permission to cancel a chosen message.
        event.set_extra(DRAFT,text)
        event.set_extra('dafeiyu_owner_activity_view',live)
        return text
    if not re.search(r'[\n。！!，,～~]',text):
        return text
    prior=await asyncio.to_thread(recent,root,time.time())
    result=fresh_text(text,prior,direct=True,live=live,new_sale=event.get_extra('dafeiyu_confirmed_sale'))
    if result!=text:
        LOG.info('[owner-repeat] source=reply outcome=trimmed')
    return result


# Only speech currently in transit, never a cooldown. The winning QQ receipt is
# written to outgoing.db before release. A failed send leaves no stale claim.
_PENDING = {}


@asynccontextmanager
async def drawing_line(root, authored, options):
    """Claim a single line before any send. Only camera-derived alternatives may rotate."""
    choices = tuple(dict.fromkeys(x for x in (authored, *options) if x and _norm(x)))
    if not root or not choices:
        yield next(iter(choices), '')
        return
    slot = (asyncio.get_running_loop(), str(Path(root).resolve()))
    start = tuple(_PENDING.get(slot, {}).values())
    history = await asyncio.to_thread(recent, root, time.time())
    pending = (*start, *_PENDING.get(slot, {}).values())
    used = list(dict.fromkeys(_norm(r.text) for r in history if r.source == 'interim'))
    available = [line for line in choices if not repeated_interim(line, pending)]
    chosen = next((line for line in available if _norm(line) not in used), '')
    if not chosen:
        # After the finite set has been used, select the least recent shot
        # detail. A previously sent model draft is never the fallback.
        pool = [line for line in available if line in options and _norm(line) not in used[:3]
                and _norm(line) != _norm(authored)]
        chosen = max(pool, key=lambda line: used.index(_norm(line)), default='')
    if not chosen:
        yield ''
        return
    current = _PENDING.setdefault(slot, {})
    token = object()
    current[token] = Said(time.time(), chosen, 'interim')
    try:
        yield chosen
    finally:
        current.pop(token, None)
        if not current:
            _PENDING.pop(slot, None)


@asynccontextmanager
async def dispatch(root,body,*,now=None,exclude='',interim=False,as_text=False,live=None,new_sale=False):
    # Real shares are claimed by wake, initiative slot or reply ID in the
    # delivery ledger. Only a transient progress notice uses text dedup.
    if not interim or not root or not body:
        yield body if as_text else True
        return
    slot=(asyncio.get_running_loop(),str(Path(root).resolve()))
    current=_PENDING.setdefault(slot,{})
    stamp=time.time() if now is None else now
    def remaining(prior):
        return '' if repeated_interim(body,prior) else body
    pending = tuple(reversed(list(current.values())))
    if pending and not remaining(pending):
        yield '' if as_text else False
        return
    token=object()
    current[token]=Said(stamp,body,'interim' if interim else 'pending')
    try:
        history=await asyncio.to_thread(recent,root,stamp,exclude=exclude)
        result=remaining((*pending,*history))
        if as_text and result and result!=body:
            current[token]=Said(stamp,result,'pending')
        yield result if as_text else bool(result)
    finally:
        current.pop(token,None)
        if not current:
            _PENDING.pop(slot,None)
