"""Time and destination as spoken, independent of the place where two fish talked."""
from datetime import datetime,timedelta
import re

from . import peer_history
from .world_observation import SHANGHAI


NUM=r"[零〇一二两三四五六七八九十\d]"
TIME=re.compile(r"(?<!\d)(凌晨|上午|中午|午后|下午|傍晚|晚上|早上|明早|明晚|今晚|今早)?\s*("+NUM+r"{1,3})"
                r"[ \t]*(?:[点时](半|一刻|三刻|(?!一到)"+NUM+r"{1,3}分?)?|[:：](\d{2})(?!\d))")
PART=re.compile(r"(今天|明天|后天|今日|明日)?(凌晨|清早|早上|上午|中午|午后|下午|傍晚|晚上)|明早|明晚|今早|今晚")
SEPARATE=re.compile(r"[，,；;。！？?!\n]")
VISIT=re.compile(r"(?:到|去|来)(?:你那(?:儿|里|边)|我这(?:儿|里|边)|[你我]家)(?!的|附近|取|送|拿)")
RENDEZVOUS=re.compile(VISIT.pattern+r"|找[你我]|等[你我]|见面|门口见|碰头|会合|集合|一起|汇合|比赛|蹲点")
DIRECTION=re.compile(r"(?:约在|改到|换到|到|去|在)([^，。！？；,\s]{1,25}?)(?=找[你我]|等[你我]|碰头|会合|集合|见面|门口见|一起)")
VENUE=re.compile(r"(?:馆|店|市场|公园|码头|堤|湾|站(?!着|太久|起来|多久|在)|广场|收容所|食堂|学校|灯塔|桥头|书库)(?:的?(?:门口|入口|长桌|前台))?")
HERE=re.compile(r"(?:这儿|这里|原地|门口|馆门口)(?:等[我你]|见|碰头|集合)|(?:我|你)不走")
EVENT_CLOCK=re.compile(r"^\s*(?:(?:我|你|才|就|要|会|左右|还|前|后)\s*)*(?:下(?:[班钟]|$)|收工|开门|关门|闭馆|开店|收摊|读完|吃完|做完|收尾|完$|结束|出发)")
DATED=re.compile(r"(?:今|明)(?:天|日|早|晚)|昨[天晚]|前天|后天|\d{1,2}月\d{1,2}|(?:周|星期|礼拜)[一二三四五六日天]")
_RANGE_LINK = re.compile(r"\s*(?:钟|左右)?\s*(?:到|至|[-—~～]+)\s*")


def without_clock_ranges(text):
    """Mask both endpoints of a time span without touching the words sent to a peer."""
    clocks = list(TIME.finditer(text))
    spans = [(a.start(), b.end()) for a, b in zip(clocks, clocks[1:])
             if _RANGE_LINK.fullmatch(text[a.end():b.start()])]
    if not spans:
        return text
    pieces = list(text)
    for start, end in spans:
        pieces[start:end] = " " * (end - start)
    return "".join(pieces)


def number(s):
    if not s:return 0
    if s.isdigit():return int(s)
    digits="零一二三四五六七八九"
    s=s.replace("两","二").replace("〇","零")
    if "十" in s:
        left,_,right=s.partition("十")
        if (left and left not in digits) or (right and right not in digits):return 99
        return (digits.index(left) if left else 1)*10+(digits.index(right) if right else 0)
    return int("".join(str(digits.index(c)) for c in s)) if all(c in digits for c in s) else 99


def date_for(text,at,prior=0):
    day=datetime.fromtimestamp(at,SHANGHAI).date()
    calendar=re.search(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]?",text)
    weekday=re.search(r"(下下|下|本|这)?(?:周|星期|礼拜)([一二三四五六日天])",text)
    if calendar:
        try:return day.replace(year=int(calendar[1] or day.year),month=int(calendar[2]),day=int(calendar[3]))
        except ValueError:return None
    if weekday:
        n="一二三四五六日".index(weekday[2].replace("天","日"))-day.weekday()+{"下下":14,"下":7}.get(weekday[1],0)
        return day+timedelta(days=n+7 if not weekday[1] and n<0 else n)
    if re.search(r"月底|下个月|过几天|下周|下星期",text):return None
    if prior and not DATED.search(text):
        return datetime.fromtimestamp(prior,SHANGHAI).date()
    return peer_history.relative_day(text.replace("明日","明天"),day)


def clock_value(match,text,at,prior=0,carry=""):
    period,hour,part,minute=match.groups()
    if not period and carry in ("中午","午后","下午") and 6<number(hour)<12:
        return 0
    period=period or carry
    h=number(hour)
    m={"半":30,"一刻":15,"三刻":45}.get(part,number((minute or part or "").rstrip("分")))
    if period in ("午后","下午","傍晚","晚上","明晚","今晚") and 0<h<12:h+=12
    if period=="中午" and 0<h<6:h+=12
    if period=="凌晨" and h==12:h=0
    day=date_for(text,at,prior)
    if day is None or h>=24 or m>=60:return 0
    if prior and not period and not DATED.search(text):
        old=datetime.fromtimestamp(prior,SHANGHAI)
        if old.hour>=12 and h==old.hour%12:h=old.hour
    return datetime(day.year,day.month,day.day,h,m,tzinfo=SHANGHAI).timestamp()


def appointment_time(text,at,prior=0,*,carry=""):
    text=without_clock_ranges(text)
    picks=[]
    invalid_meeting=False
    for clause in SEPARATE.split(text):
        if DATED.search(clause):carry=""
        explicit=PART.search(clause)
        if explicit:carry=explicit[2] or ("早上" if explicit[0].endswith("早") else "晚上")
        for m in TIME.finditer(clause):
            before,after=clause[:m.start()],clause[m.end():]
            if EVENT_CLOCK.match(after) or re.search(r"(?:下班|开门|关门|闭馆|下钟|收工)(?:时间|是|在)?$",before):continue
            if re.match(r"\s*(?:个|本|条|只|块|贝|小时)",after):continue
            if re.match(r"\s*(?:我|你)?(?:就|才|能|会|预计)?到",after) and not RENDEZVOUS.search(clause):continue
            # A bare spoken hour can share the preceding period in a meeting
            # clause. Never reinterpret a numeric ETA, an opening time or a date.
            inherited=carry if RENDEZVOUS.search(text) and not m[4] else ""
            value=clock_value(m,text,at,prior,inherited)
            direct=bool(RENDEZVOUS.search(clause))
            if value:picks.append((direct,value))
            elif direct:invalid_meeting=True
    if invalid_meeting or not picks:return 0
    priority=max(k for k,v in picks)
    values={v for k,v in picks if k==priority}
    return values.pop() if len(values)==1 else 0


def day_period(text,at):
    for clause in SEPARATE.split(without_clock_ranges(text)):
        m=PART.search(clause)
        if not m or not RENDEZVOUS.search(clause) and re.search(r"睡|泡完|[上下]班|[午晚早]班|营业|回家|不成|不去|开到|关门|开门|闭馆",clause):continue
        day=date_for(clause,at)
        if day:
            part=m[2] or ("早上" if m[0].endswith("早") else "晚上")
            return day.isoformat(),"下午" if part=="午后" else part
    return "",""


class Places:
    def __init__(self,rows=()):
        self.rows=tuple(tuple(row) for row in rows)
        self.aliases={}
        for code,name in self.rows:
            if not isinstance(name,str) or not isinstance(code,str):continue
            for alias in {name,*name.split("·"),name.partition("（")[0]}:
                if len(alias)>=2:self.aliases.setdefault(alias,set()).add((code,name))
        self.pattern=re.compile("|".join(re.escape(k) for k in sorted(self.aliases,key=len,reverse=True))) if self.aliases else None

    def entries(self,text):
        return list(self.pattern.finditer(text)) if self.pattern else []

    def resolve(self,text):
        hits=self.entries(text)
        refs={entry for hit in hits for entry in self.aliases[hit[0]]}
        return next(iter(refs)) if len(refs)==1 else None

    def spoken(self,words,*,names=()):
        # A vocative can be an alias of a venue. Keep real destinations such
        # as "到听澜广场", including when the address and place are in one line.
        for name in ("陈听澜","听澜",*names):
            if name and words.lstrip().startswith(name):
                words=re.sub(r"^\s*"+re.escape(name)+r"(?:呀|啊|哎)?[，,：:！!\s]+","",words,count=1)
        choices=[]
        visit=VISIT.search(words)
        for clause in SEPARATE.split(words):
            if visit and not RENDEZVOUS.search(clause):continue
            if re.search(r"正(?:在)?往|我(?:现在|这会儿)在",clause) and not RENDEZVOUS.search(clause):continue
            # In "从 A 到 B" only the destination can name this meeting.
            clause=re.sub(r"从.{1,24}?(?=到|去)","",clause)
            if re.search(r"从.+出发|刚离开|刚路过",clause) and not re.search(r"去|到",clause):continue
            hits=self.entries(clause)
            matches=list(DIRECTION.finditer(clause))
            names=[]
            for m in matches:
                s=m[1].strip("的")
                if (self.entries(s) or VENUE.search(s)) and not re.search(r"分钟|[你我他她]|几点",s):
                    names.append(s+("门口" if clause[m.end():].startswith("门口见") and not s.endswith("门口") else ""))
            if not names:
                for hit in hits:
                    tail=clause[hit.end():]
                    if hit[0] in ("听澜","陈听澜",*names) and not (
                            re.search(r"(?:去|到|约在|在|往)$",clause[:hit.start()]) or tail.startswith("门口")):continue
                    names.append(hit[0]+("门口" if tail.startswith("门口") else ""))
            if not names:
                # Preserve explicitly spoken venue words even before the map is available.
                for m in VENUE.finditer(clause):
                    start=m.start()
                    lead=re.search(r"(?:到|去|在|约在|改到|换到|点|半|刻|分)([\u3400-\u9fff·]{0,10})$",clause[:start])
                    prefix=lead[1] if lead and not re.search(r"[我你他她会要就]|[零一二两三四五六七八九十]",lead[1]) else ""
                    names.append((prefix+m[0]) if prefix or len(m[0])>1 else "")
            if names:
                destination=bool(re.search(r"约在|改到|去|到",clause)) and not re.search(r"不去|不到|到点|开到",clause)
                score=3 if matches else 2 if RENDEZVOUS.search(clause) else 1 if destination else 0
                choices.extend((score,n) for n in names if n)
        if not choices:return ""
        score=max(s for s,n in choices)
        best={n for s,n in choices if s==score}
        return next(iter(best)) if len(best)==1 else ""


def same_place(a,b):
    if not a or not b:return False
    aa=a.removesuffix("门口");bb=b.removesuffix("门口")
    return bool(aa and bb and (aa in bb or bb in aa))
