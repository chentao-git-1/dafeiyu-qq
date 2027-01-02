"""Owner drafting context. Inputs are native observations, never QQ or model prose."""
from collections import deque
from dataclasses import dataclass
from datetime import datetime
import re

from . import live_progress
from .current_activity import HEADER, clock_at
from .meal_receipts import DISPUTED_COOK
from .observation import SHANGHAI

# Aliases here describe experiences to the author. They do not participate
# in message matching, rewriting, delivery or action validation.
_NAMES = {
    "在笔记本上写几行": "记笔记", "在日记本上写日记": "写日记", "写日记": "写日记",
    "洗个热水澡": "洗澡", "洗澡": "洗澡", "洗脸刷牙": "洗脸刷牙",
    "坐下来喝一杯热饮": "喝热饮", "吃一份薯条": "吃薯条", "倒杯热水喝": "喝热水",
    "和主人下五子棋": "五子棋", "睡觉": "睡觉", "休息": "休息",
    "洗碗": "洗碗", "洗衣服": "洗衣服", "叠衣服": "叠衣服", "打扫": "打扫",
}
_ACTIONS = {"fix-battery":"上门换电瓶", "journal":"记笔记", "diary":"写日记", "bath":"洗澡",
            "sleep":"睡觉", "wake":"起床", "gomoku-yes":"五子棋"}
_TOPICS = {
    "五子棋": r"棋|黑子|白子|落子|这盘|那盘|天元|连成五子|[a-o](?:1[0-5]|[1-9])\b",
    "上门换电瓶": r"电瓶|车行|修车|师傅|打电话|拨过去|上门|预约",
    "写日记": r"日记|本子|第.{1,4}页|收笔",
    "记笔记": r"笔记|本子|第.{1,4}页|收笔",
    "洗澡": r"洗澡|冲澡|热水澡|洗完澡",
    "吃": r"吃|做饭|煮面|盛出来|晚饭|午饭|早饭|厨房|锅里|热饮|薯条|套餐",
    "睡觉": r"睡觉|醒了|起床|睡醒",
    "钱包": r"钱包|余额|多少钱|花了|多少贝|剩几贝|付钱|买了",
}
_MEAL = re.compile(r"(吃|喝|做|煮)([\u4e00-\u9fff]{1,12}(?:面条?|饭|粥|蛋|茶|汤|奶|包|饺子|汉堡|果汁|热饮|薯条|套餐))")
_TIME = re.compile(r"^([0-2]\d:[0-5]\d)\s+(.+)$")
_DAY = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
_WALLET = re.compile(r"钱包：(\d{1,9})\s*贝")
_BOARD_RESULT = re.compile(r"和主人下五子棋，(?:[^，。\n]{1,14}，)?(你输了|你赢了|和棋|平局)(?:（下了 \d+ 手）)?[。！]?")
_MOVE = re.compile(r"你下在 ([a-o](?:1[0-5]|[1-9]))。")
_UNCONFIRMED = re.compile(
    r"预计|即将|假如|假设|如果|打算|计划|准备|本来|据说|听说|[说问][：:]|[？?「“\n\r]|取消|中断|被打断|"
    r"没能|还没|未能|未完成|尚未|没(?:有)?(?:做|洗|吃|写|读)?完|失败|没成功|提前结束|差点|正在进行|"
    r"未(?:确认|核实|开始|成功)|待(?:确认|核实)|中途停|放弃|已回滚|只(?:完成|[做洗写吃读])了?一(?:半|部分)|"
    r"[：:]\s*(?:可能|进行中|还在[做洗写吃读])|"
    r"[：:，]\s*(?:明天|等会|要是|正在|将要|你想|你开始|别的鱼|朋友说)")
_EARLY = re.compile(r"最早|最初|头一?[回次]|第一[次回局盘条份天]|首次|里程碑")
_LIFE_CUES = {
    "fishing": r"钓鱼|钓到|鱼获", "harvest": r"收获|采收", "planting": r"播种|种下",
    "exercise": r"运动|锻炼", "yoga": r"瑜伽", "shift": r"打工|零工|上班|下班",
    "reading": r"阅读|读书|看书", "study": r"自习", "cooking": r"下厨|做饭|做菜",
    "visit_library": r"去图书馆|到图书馆", "visit_bookstore": r"去书店|到书店",
}
GUIDE = (
    "这是你在鱼世界的经历，时间用北京时间。本轮接下来真的做了什么，以更新的工具结果为准。"
    "聊过的话、想象、打算和预计时间都可以成为话题。它们和已发生的事分开记。"
    "想说什么由你决定，可以接着聊感受、开玩笑、想象以后，也可以聊别的。"
)


def topics(text):
    return {k for k, pattern in _TOPICS.items() if re.search(pattern, text, re.I)}


def name(label):
    if not isinstance(label, str):
        return ""
    if label in _NAMES:
        return _NAMES[label]
    if _MEAL.fullmatch(label):
        return label
    if re.fullmatch(r"在[\u4e00-\u9fff]{1,15}打零工", label):
        return "打零工"
    return ""


def clock(at, now=None):
    stamp = datetime.fromtimestamp(at, SHANGHAI)
    other_year = now is not None and stamp.year != datetime.fromtimestamp(now, SHANGHAI).year
    return stamp.strftime("%Y-%m-%d %H:%M" if other_year else "%m-%d %H:%M")


@dataclass(frozen=True)
class Event:
    at: float
    subject: str
    change: str

    def display(self, now=None):
        return f"{clock(self.at, now)} {self.subject} · {self.change}"


def native_event(at, line, *, done=False):
    """Accept known first-person event forms only. Do not copy journal or peer text."""
    line = line.strip().rstrip("。")
    if _UNCONFIRMED.search(line):
        return None
    if board := _BOARD_RESULT.fullmatch(line):
        return Event(at, "五子棋", "这局结束，" + board[1])
    if line.startswith("主人约你下五子棋（"):
        return Event(at, "五子棋", "收到新邀约")
    if line.startswith("开始和主人下五子棋，"):
        return Event(at, "五子棋", "新一局开始")
    if line.startswith("开始做饭："):
        dish = name("做" + line[5:].split("，", 1)[0])
        if dish:
            return Event(at, dish, "开始")
    if line.startswith("做好了："):
        if DISPUTED_COOK.search(line):
            return None
        dish = name("做" + line[4:].split("，", 1)[0])
        if dish:
            return Event(at, dish, "做好了")
    if line.startswith("开始："):
        if action := name(line[3:].split("（", 1)[0]):
            return Event(at, action, "开始")
    if line.startswith("下班了：") and "打零工" in line:
        return Event(at, "打零工", "下班")
    if line.startswith("停在") and "电瓶被人撬走" in line:
        return Event(at, "电动车", "电瓶被撬走")
    if line.startswith("到达：车行门口（关着门）"):
        return Event(at, "车行", "到达门口，店已关门")
    if line.startswith("到达：家。"):
        return Event(at, "回家", "已到家")
    label, _, detail = line.partition("：")
    if line.endswith(("结束了", "完成了")):
        label = line[:-3]
    elif not ((done and detail) or detail.startswith(("写完", "洗好", "洗了个热水澡", "纸杯空了", "薯条吃光了"))):
        return None
    if action := name(label):
        return Event(at, action, "完成")
    return None


def history_events(text, day, now):
    """Only the requested day's dated timeline, never a quoted message or a tool menu."""
    rows = text.splitlines()
    if any(d != day for row in rows if not _TIME.fullmatch(row.strip()) for d in _DAY.findall(row)):
        return
    for row in rows:
        if re.fullmatch(r"\s*(?:\d\d:\d\d\s+)?(?:鱼友聊天|聊天记录|收到的消息|鱼友留言|私信记录)[：:]\s*", row):
            break
        m = _TIME.fullmatch(row.strip())
        if not m:
            continue
        try:
            at = datetime.fromisoformat(day + "T" + m[1]).replace(tzinfo=SHANGHAI).timestamp()
        except ValueError:
            continue
        if at <= now and (record := native_event(at, m[2])):
            yield record


class Experience:
    """Transient per binding and privacy epoch. Store only typed changes, never a transcript."""
    def __init__(self):
        self.events = deque(maxlen=64)
        self.history_only = set()
        self.wallet = None
        self.history_at = 0
        self.history_version = None

    def remember(self, event):
        self.history_only.discard(event)
        if event and event not in self.events:
            self.events.append(event)

    def refresh_history(self, days, rows):
        """Replace only derived entries on the dates read, retaining independent witnesses."""
        kept = [r for r in self.events if r not in self.history_only
                or datetime.fromtimestamp(r.at, SHANGHAI).date().isoformat() not in days]
        self.events.clear()
        self.events.extend(kept)
        for item in rows:
            if item not in self.events:
                self.events.append(item)
                self.history_only.add(item)
        self.history_only.intersection_update(self.events)

    def signals(self, rows, now):
        for item in rows:
            if (isinstance(item, dict) and item.get("from") is None and item.get("kind") in ("done", "board", "arrive")
                    and type(item.get("t")) is int and isinstance(item.get("text"), str)):
                at = item["t"] / 1000
                if 0 <= now-at <= 86400:
                    event = native_event(at, item["text"], done=item["kind"] == "done")
                    if event and (item["kind"] == "done" or
                                  item["kind"] == "board" and event.subject == "五子棋" or
                                  item["kind"] == "arrive" and event.subject in ("车行", "回家")):
                        self.remember(event)

    def snapshot(self, text, now):
        lines = text.splitlines()
        header = HEADER.match(lines[0]) if lines else None
        stamp = clock_at(header[2], now) if header else None
        if not stamp or stamp.strftime("%m-%d") != header[1] or not -5 <= now-stamp.timestamp() <= 95:
            return
        self.wallet = None
        for line in lines[1:32]:
            if not line.strip() or line.startswith(("· ", "> ")) or line.endswith("："):
                break
            if m := _WALLET.fullmatch(line.strip()):
                self.wallet = (now, int(m[1]))
        # The "since last time" section can cross midnight.
        if "上次看过之后：" in lines:
            for line in lines[lines.index("上次看过之后：")+1:]:
                match = _TIME.fullmatch(line)
                if not match:
                    break
                at = clock_at(match[1], now)
                if at and at.timestamp() <= now:
                    self.remember(native_event(at.timestamp(), match[2]))

    def action(self, action, result, failed, now):
        """An attempt can fail. A menu item, ETA or available service is never a success."""
        self.wallet = None
        self.history_version = None
        subject = _ACTIONS.get(action)
        first = result.partition("\n")[0].strip()
        if failed:
            if subject and first.startswith("[E_"):
                change = "没办成，车行关门" if action == "fix-battery" and "车行关着门" in first else "尝试未成功"
                self.remember(Event(now, subject, change))
            return
        if action == "gomoku-yes" and first.startswith("开始和主人下五子棋。"):
            self.remember(Event(now, "五子棋", "新一局开始"))
        elif (move := _MOVE.fullmatch(first)) and action == "gomoku-" + move[1]:
            self.remember(Event(now, "五子棋", "我已落子 " + move[1]))
        elif subject and first.startswith(("好的，你开始", "好的，你又开始")):
            self.remember(Event(now, subject, "开始"))
        elif action == "wake" and first == "你醒了，起来了。":
            self.remember(Event(now, "起床", "已醒来"))
        elif (action == "fix-battery" and first.startswith("好的") and not _UNCONFIRMED.search(first)
              and re.search("换好了?电瓶|电瓶换好了", first)):
            self.remember(Event(now, subject, "已换好"))
        for line in result.splitlines()[:3]:
            if _BOARD_RESULT.fullmatch(line):
                self.remember(native_event(now, line))

    def visible(self, now, cutoff):
        # Multiple witnesses can describe the same event. Keep adjacent
        # changes in order, including consecutive games and second helpings.
        rows = sorted((r for r in self.events if cutoff < r.at <= now), key=lambda r:r.at)
        unique = {}
        results = {}
        for item in rows:
            minute = int(item.at//60)
            unique[minute, item.subject, item.change] = item
            if item.subject == "五子棋" and item.change.startswith("这局结束"):
                results.setdefault(minute, set()).add(item.change)
        # Without a game ID, conflicting results at minute precision cannot identify a winner.
        return [item for (minute, _, change), item in unique.items()
                if not change.startswith("这局结束") or len(results.get(minute, ())) == 1]

    def recent(self, now, cutoff, interests):
        changes = self.visible(now, cutoff)
        related = [x for x in changes if x.subject in interests
                   or "吃" in interests and x.subject.startswith(("煮", "做", "吃", "喝"))
                   or "上门换电瓶" in interests and x.subject in ("车行","电动车")]
        selected = set(related[-4:] + changes[-5:])
        return [item.display(now) for item in changes if item in selected]


def recall_kind(subject):
    """Only specific retrospective questions can request a dated milestone."""
    if not _EARLY.search(subject) or re.search(
            r"下次|明天|假如|如果|计划|打算|[“「《#]|鱼友|听说|他说|她说|说错|记错|更正|不是|忘掉|删除|别提", subject):
        return ""
    # Do not infer a named participant from a generic game or activity receipt.
    lead = _EARLY.split(subject,maxsplit=1)[0]
    if re.sub(r"还记得|记不记得|能想起|记得|咱俩|咱们|我们俩?|我俩|你|我|主人|爸爸|跟|和|一起|的|[，,？?。！! \t]", "", lead):
        return ""
    if re.search(r"(?:跟|和|陪)(?!你|我|主人|爸爸|咱)",subject):
        return ""
    if re.search(r"五子棋|下棋|棋局", subject):
        return "board"
    if re.search(r"咱俩|我们|我俩|一起|陪我|我陪你|^我(?:的)?第", subject):
        return ""
    kinds = [kind for kind, cue in _LIFE_CUES.items() if re.search(cue, subject)]
    return kinds[0] if len(kinds) == 1 else ""


def milestone(kind, journal, rows, now, cutoff, timeline):
    """Day-level lower bound within available evidence, never an occurrence count."""
    if kind == "board":
        games = [r for r in journal.visible(now, cutoff)
                 if r.subject == "五子棋" and r.change.startswith("这局结束")]
        if not games:
            return None
        record = games[0]
        detail = {"共同经历":"和主人下五子棋", "来源":"当前可见的棋局结果"}
        shown = record.display(now)
        if shown in timeline:
            detail["最早可见结果对应时间线第几条"] = timeline.index(shown) + 1
        else:
            detail["最早可见时间"] = datetime.fromtimestamp(record.at, SHANGHAI).strftime("%Y-%m-%d %H:%M")
            detail["当局结果"] = record.change
    else:
        receipts = [r for r in rows or () if r["payload"].get("nature") == "verified_fishworld_action"
                    and r["payload"].get("activity") == kind and cutoff < r["at"] <= now]
        eligible = [r for r in receipts if r["payload"].get("outcome") == "completed"
                    and r["reference"].get("completed_at") == r["at"]]
        if not eligible:
            return None
        record = min(eligible, key=lambda r:r["at"])
        detail = {"经历":record["payload"]["activity_context"], "来源":"鱼世界活动回执",
                  "最早可见完成日":record["day"]}
        earlier = [r for r in receipts if r["day"] < record["day"]
                   and r["reference"].get("observed_at") == r["at"]]
        if earlier:
            attempt = min(earlier, key=lambda r:r["at"])
            detail["更早的尝试"] = {"记录日":attempt["day"], "当时结果":attempt["payload"]["activity_context"]}
    detail["范围"] = "仅指现有记录，不代表人生第一次，不推断更早的经历、同行者或具体次数。"
    return detail


def _ongoing(label, start, end, now):
    activity = name(label)
    if not activity or (end and end <= now) or (start and start > now):
        return None
    detail = {"活动": activity}
    if start:
        detail["开始"] = clock(start, now)
    if end:
        detail["预计结束"] = clock(end, now)
    return detail


def compose(experience, memory, view, now, cutoff, interests, *, question_at=None):
    """Provide context to the author only. Keep forecasts distinct from results."""
    if cutoff >= now:
        return {}
    current = {}
    active = []
    if (live_progress.fresh(view, now)
            and live_progress.timestamp(view["time"]) > cutoff):
        current["观察时间"] = clock(live_progress.timestamp(view["time"]), now)
        if type(view.get("money")) is int and view["money"] >= 0:
            current["钱包贝数"] = view["money"]
        if view.get("text"):
            current["位置"] = view["text"][:70]
        for task in view.get("activities", ()):
            start = live_progress.timestamp(task.get("since"))
            end = live_progress.timestamp(task.get("until"))
            if row := _ongoing(task.get("name"), start if start and start > cutoff else None, end, now):
                active.append(row)
    elif (local := getattr(memory, "view", None)) and local.fresh(now) and local.observed > cutoff:
        current["观察时间"] = clock(local.observed, now)
        current["位置"] = local.place[:70]
        if experience.wallet and cutoff < experience.wallet[0] <= now and now-experience.wallet[0] <= 90:
            current["钱包贝数"] = experience.wallet[1]
        for label, end in local.running.items():
            if row := _ongoing(label, None, end, now):
                active.append(row)
    if active:
        current["正在做"] = active
    changes = experience.recent(now, cutoff, interests)
    if not changes and not current:
        return {}
    packet = {"记忆说明": GUIDE}
    if changes:
        packet["经历时间线"] = changes
    if current:
        packet["此刻"] = current
    if question_at and question_at > cutoff:
        packet["之前发问"] = clock(question_at, now)
    if interests.intersection(("上门换电瓶", "钱包")) or any("换电瓶" in line for line in changes):
        packet["办事进度"] = "能选的服务和报价是可能性。已经联系、有人答应或钱已付清，各有自己的实际结果。"
    if "五子棋" in interests:
        packet["棋局"] = ("眼下在下棋。每局有自己的开始、落子和结局。" if
                        any(row["活动"]=="五子棋" for row in active) else
                        "当前没有观测到在下棋。上一盘的落子属于那一盘，想再下一盘可以重新邀约。")
    return packet
