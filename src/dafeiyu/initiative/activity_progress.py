"""Compare owner speech with the latest activity. Never infer a receipt from a draft."""
from dataclasses import dataclass
import re
import unicodedata

from dafeiyu.world import live_progress
from dafeiyu.world.recent_activity import local_day

OPEN, READY, ACTIVE, DONE = 1, 2, 3, 4
_PHASE = {OPEN: "开始", READY: "已备好", ACTIVE: "进行中", DONE: "完成"}


@dataclass(frozen=True)
class Observation:
    phase: int
    start: float = 0


def _native(label):
    """Only native action labels are eligible. Cooking is distinct from eating."""
    if re.search(r"[写记](?:一篇|一页|今天的)?日记", label):
        return "日记", ACTIVE
    if re.search(r"洗澡|冲澡|冲个澡|淋浴|泡澡", label):
        return "洗澡", ACTIVE
    if re.search(r"洗碗|刷碗|清洗餐具", label):
        return "洗碗", ACTIVE
    if re.match(r"(?:吃|煮|做|烧|烹饪).*面(?:条|食)?$", label):
        return "吃面", ACTIVE if label.startswith("吃") else OPEN
    if label in _ROUTINE:
        return label, ACTIVE
    if label.startswith(("吃早饭", "吃午饭", "吃晚饭", "吃早餐", "吃午餐", "吃晚餐")):
        return label[1] + "饭", ACTIVE
    if label.startswith("喝") and (drink := _DRINK.search(label)):
        return drink[0], ACTIVE
    return None


def observations(memory, now, *, view=None, cutoff=0):
    """Build an ephemeral projection of the current binding's receipts and live view."""
    live = {}
    starts = {}
    for key in ("recent_meal", "recent_activity"):
        record = getattr(memory, key, None)
        step = getattr(record, "step", None)
        if not step or not cutoff <= step.start <= now or not (native := _native(step.label)):
            continue
        topic, phase = native
        if not step.finished:
            starts[step.label] = step.start
        if record.finished(now):
            live[topic] = Observation(READY if phase == OPEN else DONE, step.start)
    # A passed deadline is never proof of completion. Prefer a fresh snapshot
    # over a previous completion of the same kind.
    if live_progress.fresh(view, now):
        for task in view.get("activities", ()):
            name = task["name"]
            if native := _native(name):
                since = live_progress.timestamp(task.get("since")) or starts.get(name, 0)
                live[native[0]] = Observation(native[1], since if cutoff <= since <= now else 0)
    elif (local := getattr(memory, "view", None)) and local.fresh(now) and local.observed >= cutoff:
        for name, end in local.running.items():
            if (end is None or end > now) and (native := _native(name)):
                live[native[0]] = Observation(native[1], starts.get(name, 0))
    return live


def labels(live):
    return {name: _PHASE[step.phase] for name, step in live.items()}


_PAGE = re.compile(r"第([一二两三四五六七八九十百零〇\d]{1,5})页")
_DRINK = re.compile(r"热饮|热水|奶茶|咖啡|热牛奶|牛奶|果汁|可可|热茶")
_DIARY = re.compile(r"日记|一句句写|碎碎念|(?:翻|合|写).{0,6}本子|本子.{0,9}(?:页|翻|合|写)")
_BATH = re.compile(r"洗澡|冲澡|淋浴|泡澡|[洗冲]完澡|澡洗完|热水[冲浇]|换上家居服|手指肚泡")
_SHOP = re.compile(r"车行|修车|换电瓶|卷帘门|电瓶仓|车靠墙|车被撬")
_ROUTINE = {"洗衣服": "洗完衣服", "晾衣服": "晾完衣服", "刷牙": "刷完牙", "洗脸": "洗完脸",
            "扫地": "扫完地", "拖地": "拖完地", "收拾房间": "收拾完房间", "散步": "散完步"}
_TOPICS = {
    **{name: re.compile(name + "|" + done) for name, done in _ROUTINE.items()},
    "日记": _DIARY, "洗澡": _BATH, "车行": _SHOP,
    "吃面": re.compile(r"煮面|吃面|面条|面(?:刚|已经|都|也)?(?:盛|吃|煮|做好)|汤面|热汤"),
    "洗碗": re.compile(r"[刷洗]碗|碗(?:筷)?洗|锅和盘子"),
    "打工": re.compile(r"打零工|这班|下工|开工|打工|下班|上班"),
    "充电": re.compile(r"充电|充满|插上电|电量"),
    "租房": re.compile(r"租金|房租|租房|房价|置业"),
    "下棋": re.compile(r"下棋|棋盘|象棋|棋子|将军了|这步棋"),
    "找原话": re.compile(r"哪件事|给我个关键词|翻到原话|找找原话"),
}


def topics(text):
    return {name for name, pattern in _TOPICS.items() if pattern.search(text)} | set(_DRINK.findall(text))


def repeated_topics(history):
    rows = [r for r in history if r.source not in ("interim", "pending")]
    return topics(rows[0].text) & topics(rows[1].text) if len(rows) >= 2 else set()


# Only match standalone factual clauses. A quoted sentence, a relative clause,
# a next batch, a corrected plan or a question must keep its own meaning.
_PAST = re.compile(r"昨天|昨晚|那天|那次|上次|那会儿|当时|回想|想起|曾经|如果|要是|假如|[“”「」『』\"?？]")
_NEW = re.compile(r"又(?:煮|吃|泡|喝|倒|写|洗|做|去)|再(?:煮|吃|泡|喝|倒|写|洗|做)|重(?:新|写)|下一(?:杯|碗|篇|页)|第[二三四2-9](?:杯|碗|篇|次)|另[一外]|新一(?:碗|杯|篇)|改到|改成|说错|其实没")
_TRIM = "，,。！？!?；;～~… \n\t"
_LEAD = re.compile(r"^(?:我|这会儿|现在|已经|刚刚?|终于|总算|可算|才|把|也|都|果然)+")
_END = re.compile(r"[了啦呀啊哦呢咯喽吧嘛哈]+$")
_PARTS = re.compile(r"(?<=[，,。！？!?；;～~\n])|(?<=\s)(?=\d{1,2}[:：]\d{2})")
_QUOTED = re.compile(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"]*"')
_ETA = re.compile(r"(?:估计|大概|预计|到)?(\d{1,2}:\d{2})(?:左右|就|能|正好|才|可以)*(?:写完|写好|收笔)")
_NOODLES = r"(?:这碗|一碗)?(?:番茄鸡蛋|番茄|鸡蛋|热汤|汤|牛肉|葱油|清汤|阳春)?面(?:条)?"
_SHOP_TIME = re.compile(r"(?:明(?:早|天早上|天上午|天))?([零一二三四五六七八九十\d]{1,3}点半?|\d{1,2}:\d{2})?(?:一开门|就|再|去|来|到|车行|问|换|电瓶|的事|那边)+")


@dataclass(frozen=True)
class Report:
    topic: str
    phase: int
    # Page or changed ETA, never the message itself.
    page: int = 0
    eta: str = ""


def _report(p, context, page):
    if not p or _PAST.search(p) or _NEW.search(p):
        return None
    p = _END.sub("", _LEAD.sub("", p))
    if (routine := re.fullmatch(r"(?:正在|开始|还在|正|在)(.+)", p)) and routine[1] in _ROUTINE:
        return Report(routine[1], ACTIVE)
    if p in _ROUTINE.values():
        return Report(next(name for name, done in _ROUTINE.items() if p == done), DONE)
    if "日记" in context:
        if eta := _ETA.fullmatch(p):
            return Report("日记", ACTIVE, page, eta[1])
        if re.fullmatch(r"(?:日记本?|本子)?(?:翻开|翻到|打开)(?:了)?(?:今天这[一]?页|第[\d一二三四五六七八九十百零两]+页)?|第[\d一二三四五六七八九十百零两]+页", p):
            return Report("日记", OPEN, page)
        if re.fullmatch(r"(?:日记)?(?:正(?:在)?|还在|在|开始)(?:一[句笔行]一?[句笔行])?写(?:着|今天的碎碎念|今天的日记|日记|这页)?|日记还没写完", p):
            return Report("日记", ACTIVE, page)
        if re.fullmatch(r"(?:日记本?|本子)?(?:第[\d一二三四五六七八九十百零两]+页|今天这[一]?页)?(?:已经|刚|都|又)?(?:写完|写好|写满|合上|填得满满的|收笔)(?:了?日记)?", p):
            return Report("日记", DONE, page)
    if "洗澡" in context:
        if re.fullmatch(r"(?:(?:洗澡|澡)?还没洗完|(?:还在|正(?:在)?|在)(?:冲|洗|泡)(?:着)?澡|洗澡中)", p):
            return Report("洗澡", ACTIVE)
        if re.fullmatch(r"(?:澡|洗澡)?(?:洗|冲|泡)(?:完|好)(?:了?澡)?", p):
            return Report("洗澡", DONE)
    if re.fullmatch(r"(?:还在|正在|在|正)(?:刷|洗)碗(?:筷)?", p):
        return Report("洗碗", ACTIVE)
    if re.fullmatch(r"(?:碗筷?(?:都)?(?:洗|刷)(?:完|好)|(?:洗|刷)(?:完|好)了?碗筷?)", p):
        return Report("洗碗", DONE)
    if re.fullmatch(r"(?:正在|还在|在|正)煮" + _NOODLES, p):
        return Report("吃面", OPEN)
    if re.fullmatch(_NOODLES + r"(?:刚刚?|都|已经)?(?:盛出来|盛好|出锅|煮好|做好)|(?:盛好|煮好)" + _NOODLES, p):
        return Report("吃面", READY)
    if re.fullmatch(r"(?:正在|还在|在|正)吃(?:着)?" + _NOODLES, p):
        return Report("吃面", ACTIVE)
    if re.fullmatch(_NOODLES + r"(?:刚刚?|都|已经|也)?吃(?:完|好|光)|吃完了?" + _NOODLES, p):
        return Report("吃面", DONE)
    if "热汤" in context and re.fullmatch(r"(?:热汤(?:一喝|喝下去)(?:整个人|身上|胃里)?(?:都|一下)?暖(?:和|起来|过来)?|白天那点凉总算缓过来)", p):
        return Report("热汤暖身", DONE)
    if meal := re.fullmatch(r"(正在|正|还在|在)?(吃完了?|吃)?([早午晚])(?:饭|餐)(?:刚|已经|都)?(吃完|吃好|做好|出锅)?", p):
        if meal[4] in ("做好", "出锅"):
            return Report(meal[3]+"饭", READY)
        if meal[4] or (meal[2] or "").startswith("吃完"):
            return Report(meal[3]+"饭", DONE)
        if meal[1] and meal[2]:
            return Report(meal[3]+"饭", ACTIVE)
    if drink := _DRINK.search(p):
        rest = p[:drink.start()] + p[drink.end():]
        if re.fullmatch(r"(?:那杯|这杯|一杯)?(?:也|都|刚|已经)?喝(?:完|光|好)|喝完了?(?:那杯|这杯|一杯)?", rest):
            return Report(drink[0], DONE)
        if re.fullmatch(r"(?:正在|还在|在|正)喝(?:着)?(?:一杯)?", rest):
            return Report(drink[0], ACTIVE)
    if "车行" in context:
        if re.fullmatch(r"(?:车行的?)?卷帘门(?:果然|还是|已经)?(?:锁着|关着|锁上|关上|拉下|没开)", p):
            return Report("车行关门", DONE)
        if re.fullmatch(r"车(?:子)?靠墙(?:停|放|搁)(?:在)?(?:好|那儿|那边|那|稳)?", p):
            return Report("车行停车", DONE)
        if (p.startswith("明") or ("明天" in context and "车行" in p)) and (plan := _SHOP_TIME.fullmatch(p)):
            return Report("再去车行", OPEN, eta=plan[1] or "")
    return None


def _parse(body):
    from .continuity import _number

    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", body))
    context = topics(text)
    context.update(k for k in ("热汤","明天") if k in text)
    numbers = {_number(match[1]) for match in _PAGE.finditer(text)}
    page = next(iter(numbers)) if len(numbers) == 1 else 0
    if len(numbers) > 1:
        context.discard("日记")
    offset = 0
    quoted = [m.span() for m in _QUOTED.finditer(body)]
    for part in _PARTS.split(body):
        if part:
            protected = any(a < offset+len(part) and b > offset for a,b in quoted)
            offset += len(part)
            plain = re.sub(r"\s+", "", unicodedata.normalize("NFKC", part.strip(_TRIM)))
            yield part, None if protected or "?" in part or "？" in part else _report(plain, context, page)


def has_report(body):
    return any(mark for _, mark in _parse(body))


def _different_page(a, b):
    return a.page and b.page and a.page != b.page


def _latest(history, now, live):
    seen = {}
    day = local_day(now)
    for row in reversed(history):
        if row.source == "interim" or local_day(row.at) != day:
            continue
        for _, report in _parse(row.text):
            if not report:
                continue
            key = report.topic
            obs = live.get(key)
            if obs and obs.start > row.at:
                continue
            prior = seen.get(key)
            if not prior or _different_page(prior, report):
                seen[key] = report
            else:
                seen[key] = Report(key, max(prior.phase, report.phase), report.page or prior.page,
                                   report.eta or prior.eta)
    return seen


def guidance(history, now):
    seen = _latest(history, now, {})
    return dict(reported_activities={k: _PHASE[v.phase] for k, v in seen.items()},
                repeated_topics=sorted(repeated_topics(history)))


def _stale(mark, prior, observed):
    if observed:
        if observed.phase == DONE and mark.phase < DONE:
            return True
        if observed.phase == READY and mark.phase < READY:
            return True
        if observed.phase in (OPEN, ACTIVE) and mark.phase > observed.phase:
            return True
        if observed.phase == ACTIVE and mark.phase == READY:
            return True
    if not prior or _different_page(mark, prior):
        return False
    if mark.eta and prior.phase < DONE and mark.eta != prior.eta:
        return False
    return prior.phase >= mark.phase


def trim(body, history, now, live):
    """Remove only recognized old statuses. Preserve punctuation between independent thoughts."""
    parts = list(_parse(body))
    if not any(m for _, m in parts):
        return body, False
    seen = _latest(history, now, live)
    kept = []
    changed = False
    for part, mark in parts:
        if mark and _stale(mark, seen.get(mark.topic), live.get(mark.topic)):
            if kept and kept[-1].endswith(("，", ",")) and part[-1] in "。！!\n":
                kept[-1] = kept[-1][:-1] + part[-1]
            continue
        if mark and (mark.topic in seen or (mark.topic in live and live[mark.topic].start)):
            changed = True
        kept.append(part)
    if len(kept) == len(parts):
        return body, changed
    result = "".join(kept).strip("，,；; \n")
    result = re.sub(r"^爸爸[。！!]\s*(?=\S)", "爸爸，", result)
    if re.fullmatch(r"(?:爸爸|嗯|好|啦|嘿嘿)[，,。！!~～\s]*", result):
        return "", False
    return result, changed
