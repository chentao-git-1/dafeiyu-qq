"""Resolve a FishWorld correspondent and quote dated, attributed conversation records."""
from dataclasses import dataclass
from dafeiyu.dialogue.free_expression import fact
from datetime import date, datetime, timedelta
import re

from .purchase_evidence import PAGE


PEER = re.compile(r"([\w\u3400-\u9fff·-]{1,15})#([0-9]{1,12})(?![0-9])")
ID = re.compile(r"#([0-9]{1,12})(?![0-9])")
HEADER = re.compile(r"^(你|[^\s（）]{1,18}#[0-9]{1,12})（(消息|当面|留言)[，,]\s*"
                    r"(今天|昨天|前天|\d{4}-\d\d-\d\d|\d\d-\d\d)\s+(\d\d:\d\d)(?:[，,]\s*([^（）]{1,40}))?）[：:]$")
LOOKUP = re.compile(r"(?:翻|看|查|核对).{0,9}(?:聊天|往来|消息)?记录|^(?:你)?(?:查一查|查一下|再查查|核实一下|看看鱼世界)(?:看看)?[呀吧呢。！？!?]*$")
PLAN = re.compile(r"约好|约了|约过|有约|没约|约的|约你|邀请|偶遇|碰巧|说好.{0,8}见|约[在着吗]")
MEET = re.compile(r"遇见|遇到|见到|见着|看到|看见|碰见|碰到|碰过面|见过面|见面了")
REPLY = re.compile(r"回(?:没回|过|复|了(?!家|来|去)|你|我|她|他|小|信|话|消息)|有没有回(?!家|来|去)|(?:还)?没回(?!家|来|去)|你(?:刚才|已经|有没有)?回(?!家|来|去|到|头|国|学校)")
OUTGOING = re.compile(r"你(?:刚才|已经|有没有|还没)?回(?!你)|你.{0,6}回复(?:她|他)|给.{1,16}回(?:了|过|复)")
ASK_THEIR_WORDS = re.compile(r"[她他](?:刚才|后来|当时)?(?:怎么(?:说|回复?)(?:的|你)?|(?:说|回(?:复)?)(?:了)?(?:什么|啥))")
ASK_OWN_WORDS = re.compile(r"你(?:是|刚才|当时)?怎么回(?:复)?(?:[她他]|人家)")
QUERY = re.compile(r"[？?]|[吗没吧呢呀啊][。！!]*$|是不是|有没有|不是|到底|怎么|何时|什么时候|说了什么|哪|谁")
DIRECTIVE = re.compile(r"帮我(?:给|问|约|写|回)|(?:去|记得|替我)(?:给|邀|约|问|回)|转告|告诉(?:她|他|小)|给.{1,14}(?:发条|发个|发个?消息|留言|说一声|回一)|要不要(?:去|约)|如果|假如|编个|写个故事|比如")
APPOINTMENT = re.compile(r"约好|约过|有约|没约|约的|取消|不(?:去|来|见|约)了|改天|改约|改到|改成|不用(?:来|去|等)|"
                         r"门口.{0,8}[见等]|[在到].{1,12}等你|等(?:我|你).{0,4}(?:一下|一会)|"
                         r"(?:[零一二两三四五六七八九十\d]+[点时]|\d\d?:\d\d).{0,14}(?:见|到|等)|一起.{0,7}(?:去|看|玩|吃)|占.{0,5}(?:位|座)")
UNSURE = re.compile(r"记不清|没查清|确认不了|不确定|还不知道|没查到|不能确定")
CHANGE = re.compile(r"取消|改天|改约|改到|改成|换个时间|去不了|不(?:去|来|见|约)了|不用(?:来|去|等)|别等我|没空")
TIME_OR_MEETING = re.compile(r"门口|见面|占.{0,5}[座位]|[零一二两三四五六七八九十\d]+[点时]|\d\d?:\d\d|一起.{0,7}(?:去|看|玩|吃)")
ACCEPT = re.compile(r"^(?:好[啊的呀啦]?|行[啊的呀]?|嗯)[，,。！!\s]|说好了|约好了|门口见|门口等你")


def topic(text):
    if DIRECTIVE.search(text):
        return ""
    if PLAN.search(text):
        return "plan"
    if ASK_OWN_WORDS.search(text):
        return "sent"
    if ASK_THEIR_WORDS.search(text):
        return "reply"
    if REPLY.search(text):
        return "sent" if OUTGOING.search(text) else "reply"
    if MEET.search(text):
        return "met"
    return "record" if LOOKUP.search(text) else ""


def mentions_new_name(text):
    """Recognize a possible new correspondent in the subject/object slot of a question."""
    # For an unknown name we need a person-shaped subject, or an explicitly
    # addressed counterpart. A reply/appointment verb alone also occurs in QQ small talk.
    words = text.strip(" \r\n，,。！？!?呀啊呢吧啦")
    words = re.sub(r"^(?:那(?:么)?|请问|今天|昨天|刚才|刚刚|后来|所以|之前)+", "", words)
    name = r"([\w·-]{2,15}?)"
    time_or_question = r"(?:今天|昨天|刚才|后来|已经|有没有|是不是|有没|还没|也|还|又|都|也没){0,3}"
    action = r"(?:给你回|回(?:复|了|没回|过|你|消息|信)|跟你约|和你约|约(?:好|了|过|你)|邀请)"
    ending = r"(?:了|过|你|她|他|消息|一?句|什么|怎么说|没有|没|吗|嘛|的){0,5}$"
    for pattern in (
        r"^" + name + time_or_question + action + ending,
        r"(?:你?(?:和|跟|给)|(?:翻|查|看看)(?:一下)?)" + name
        + r"(?:(?:的|那边的)?(?:聊天|往来|消息)记录$|" + time_or_question + action + ending + r")",
    ):
        found = re.search(pattern, words)
        if found:
            candidate = found[1]
            if not re.search(r"[我你他她它谁哪吗怎为是否没还约]|什么|刚|消息|回信|回复|"
                             r"今天|昨天|明天|晚上|早上|一直|咋|已经|有人|朋友|同事|同学|"
                             r"这[个边次]|那[个边次]|感觉|好像|终于|快点|可以|能不能", candidate):
                return True
    return False


def resolve(text, contacts):
    """Explicit IDs win. A short alias must not select a longer or homonymous name."""
    ids = set(ID.findall(text))
    if ids:
        if len(ids) != 1:
            return "", ""
        ident = ids.pop()
        label = next((n for n in contacts if n.rpartition("#")[2] == ident), "")
        return ident, label.rpartition("#")[0] or "#" + ident
    specific = name_matches(text, contacts)
    if len(specific) == 1:
        name, ident = next(iter(specific))
        return ident, name
    return "", ""


def name_matches(text, contacts):
    matches = [(name, ident) for label in contacts if (m := PEER.fullmatch(label))
               for name, ident in [m.groups()] if re.search(re.escape(name) + r"(?=$|[\s，。？！、,?!#]|[约邀会去来回见碰遇有没也呢了的她他在跟和之说想是不刚昨今明给聊门吗嘛呀啊啦还已要能都])", text)]
    return {(name, ident) for name, ident in matches
            if not any(name != other and name in other for other, _ in matches)}


def relative_day(text, base):
    if re.search(r"前天|前晚", text): return base - timedelta(days=2)
    if re.search(r"昨天|昨日|昨[晚早天下午]", text): return base - timedelta(days=1)
    if re.search(r"后天", text): return base + timedelta(days=2)
    if re.search(r"明天|明[晚早午]", text): return base + timedelta(days=1)
    return base


@dataclass(frozen=True)
class Line:
    day: date
    clock: str
    own: bool
    channel: str
    place: str
    text: str


def read_page(raw, peer_id, today):
    """Only FishWorld's named headers and quoted lines are conversation evidence."""
    records = []
    header = None
    for line in raw.splitlines():
        h = HEADER.fullmatch(line.strip())
        if h:
            author, channel, when, clock, place = h.groups()
            if author != "你" and author.rpartition("#")[2] != peer_id:
                return [], ""
            try:
                if "-" in when:
                    day = date.fromisoformat(when if len(when) == 10 else f"{today.year}-{when}")
                    if len(when) == 5 and day > today:
                        day = day.replace(year=day.year - 1)
                else:
                    day = relative_day(when, today)
                datetime.strptime(clock, "%H:%M")
            except ValueError:
                header = None
                continue
            header = (day, clock, author == "你", channel, place or "")
        elif header and line.startswith("> "):
            words = line[2:].strip()
            if words and len(words) <= 750:
                records.append(Line(*header, words))
        else:
            header = None
    cursor = PAGE.search(raw)
    return records, cursor[1] if cursor else ""


def ordered(records):
    # Native pages list messages oldest first. Stable sorting keeps the order
    # of speaker changes within a minute, including across page boundaries.
    return sorted(dict.fromkeys(records), key=lambda row: (row.day, row.clock))


def select(records, kind, target, anchor=""):
    rows = ordered(records)
    if kind == "plan":
        candidates = [r for r in rows if (APPOINTMENT.search(r.text) or CHANGE.search(r.text))
                      and (relative_day(r.text, r.day) == target or (CHANGE.search(r.text) and r.day == target))]
        if anchor:
            hits = [i for i,r in enumerate(candidates) if anchor in r.text or anchor[-1:]+"门口" in r.text]
            if not hits:
                return []
            # Include nearby acknowledgements or cancellations, not a different
            # appointment hours later in the same chat.
            item = candidates[hits[-1]]
            stamp = lambda r: datetime.fromisoformat(str(r.day)+"T"+r.clock)
            candidates = [r for r in candidates if abs(stamp(r)-stamp(item)) <= timedelta(minutes=12)
                          or (stamp(r) >= stamp(item) and CHANGE.search(r.text))]
        return candidates[-4:]
    rows = [r for r in rows if r.day == target]
    if kind == "met":
        return [r for r in rows if r.channel == "当面"][-2:]
    if kind == "reply":
        return [r for r in rows if not r.own][-1:]
    if kind == "sent":
        last_own = next((i for i in range(len(rows)-1, -1, -1) if rows[i].own), None)
        if last_own is None:
            return []
        return [rows[last_own]] + rows[last_own+1:][-1:]
    return rows[-2:]


def quote(row, name):
    if row.channel == "当面" and row.place:
        who = ("我" if row.own else name) + "在" + row.place + "当面说"
    else:
        who = "我跟" + name + "说" if row.own else name + "说"
    # Quote a complete opening sentence where possible. Never drop a negation or
    # present a clipped exchange as a verbatim complete message.
    words = row.text if len(row.text) <= 105 else row.text[:102] + "…"
    return f"{row.day.month}月{row.day.day}日 {row.clock}，{who}：“{words}”"


def answer(check):
    name = check["name"]
    if not check["id"]:
        if check.get("ambiguous"):
            return fact("鱼友身份","名字匹配到多人，需区分具体对象",mode="待澄清")
        return fact("鱼友身份","缺少姓名或可辨认的线索",mode="待澄清")
    if not check["read"]:
        return fact("鱼友聊天",name+" 的聊天记录未能读取",name,mode="未核实")
    rows = check["selected"]
    if not rows:
        earlier = check.get("earlier", [])
        if earlier:
            return fact("约见安排","指定日期缺少依据，下列是旧记录",mode="未核实")+"\n"+quote(earlier[-1],name)
        return fact("聊天记录",name+" 的这段记录缺少可核实原话",name,mode="未核实")
    if check["topic"] == "plan":
        # A proposal, a reply and a cancellation need their speaker and time.
        # Do not convert one person's invitation into a two-person agreement.
        last = rows[-1]
        counterpart = next((r for r in reversed(rows[:-1]) if r.own != last.own), None)
        rows = [counterpart, last] if counterpart else [last]
    result = " ".join(quote(row, name) for row in rows)
    if check["topic"] == "reply":
        latest = ordered([r for r in check["records"] if r.day == check["target"]])[-1]
        if latest.own:
            result+=" "+fact("鱼友回信",f"听澜在{latest.clock}又发了一句，未看到{name}后续答复",latest.clock,name,mode="未核实")
    return result


def agreed(rows):
    return (len(rows) >= 2 and rows[-1].own != rows[-2].own
            and not any(CHANGE.search(r.text) or re.search(r"还没定|没约|不确定|不一定|到时再说", r.text) for r in rows)
            and TIME_OR_MEETING.search(rows[-2].text) and ACCEPT.search(rows[-1].text)
            and TIME_OR_MEETING.search(rows[-1].text) and not re.search(r"[？?]", rows[-1].text))


def verified_wording(check, text):
    """Let a supported brief acknowledgement through; quote the source on a disputed detail."""
    rows = check["selected"]
    brief = text.strip().strip("。！!呀呢啦啊")
    if rows and check["topic"] == "met" and brief in ("见到了","碰见了","我们见过面了"):
        return text
    if rows and check["topic"] == "reply" and brief in ("她回了","他回了","回了","收到她的回复了"):
        latest = ordered([r for r in check["records"] if r.day == check["target"]])[-1]
        if latest == rows[-1]:
            return text
    if check["topic"] == "plan" and agreed(rows):
        if re.search(r"原话|原文|逐字|聊天记录|怎么说的|怎么回的",check.get("context","")):
            return answer(check)
        clauses = [p.strip() for p in re.split(r"[，,。！!\n]", brief) if p.strip()]
        own_terms = {p.strip() for row in rows if row.own for p in re.split(r"[，,。！!]", row.text)
                     if TIME_OR_MEETING.search(p)}
        if clauses and clauses[0] in ("约好了","我们约好了","是约好的") and all(p in own_terms for p in clauses[1:]):
            return text
        # For an ordinary question, keep one verified clause in her own voice.
        # Replaying both people's entire messages can also repeat unrelated ETAs.
        detail=next((p.strip() for r in reversed(rows[-2:]) if r.own
                     for p in re.split(r"[，,。！？?!；;\n]",r.text)
                     if len(p)<=32 and re.search(r"[点时]|\d:\d\d",p)
                     and re.search(r"见|等你(?!的?(?:消息|回复))|碰头|集合|找你",p)
                     and not re.search(r"如果|要是|不去|还没|不能|未必|改天|想不想|行不行|[吗呢吧]",p)), "")
        if detail:return "跟"+check["name"]+"约好了，"+detail+"。"
        return "跟"+check["name"]+"约好了。"
    return answer(check)
