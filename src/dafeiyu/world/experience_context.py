"""Owner drafting context. Inputs are native observations, never QQ or model prose."""
from collections import deque
from dataclasses import dataclass
from datetime import datetime
import re

from . import live_progress
from .current_activity import HEADER, clock_at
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
_DAY = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_WALLET = re.compile(r"钱包：(\d{1,9})\s*贝")
_BOARD_RESULT = re.compile(r"和主人下五子棋，[^，。\n]{0,14}，?(你输了|你赢了|和棋|平局)(?:（下了 \d+ 手）)?[。！]?")
_MOVE = re.compile(r"你下在 ([a-o](?:1[0-5]|[1-9]))。")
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


def clock(at):
    return datetime.fromtimestamp(at, SHANGHAI).strftime("%m-%d %H:%M")


@dataclass(frozen=True)
class Event:
    at: float
    subject: str
    change: str

    def display(self):
        return f"{clock(self.at)} {self.subject} · {self.change}"


def native_event(at, line, *, done=False):
    """Accept known first-person event forms only. Do not copy journal or peer text."""
    line = line.strip().rstrip("。")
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
    if re.search(r"取消|中断|没能|未完成|提前结束|还没|没有完成", line):
        return None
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
        self.wallet = None
        self.history_at = 0
        self.history_version = None

    def remember(self, event):
        if event and event not in self.events:
            self.events.append(event)

    def signals(self, rows, now):
        for item in rows:
            if (isinstance(item, dict) and item.get("kind") in ("done", "board", "arrive")
                    and type(item.get("t")) is int and isinstance(item.get("text"), str)):
                at = item["t"] / 1000
                if 0 <= now-at <= 86400:
                    self.remember(native_event(at, item["text"], done=item["kind"] == "done"))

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
        elif action == "fix-battery" and first.startswith("好的") and re.search("换好了?电瓶|电瓶换好了", first):
            self.remember(Event(now, subject, "已换好"))
        for line in result.splitlines()[:3]:
            if _BOARD_RESULT.fullmatch(line):
                self.remember(native_event(now, line))

    def recent(self, now, cutoff, interests):
        # Multiple witnesses can describe the same event. Keep adjacent
        # changes in order, including consecutive games and second helpings.
        rows = sorted((r for r in self.events if cutoff < r.at <= now), key=lambda r:r.at)
        unique = {}
        for item in rows:
            unique[int(item.at//60), item.subject, item.change] = item
        changes = list(unique.values())
        related = [x for x in changes if x.subject in interests
                   or "吃" in interests and x.subject.startswith(("煮", "做", "吃", "喝"))
                   or "上门换电瓶" in interests and x.subject in ("车行","电动车")]
        selected = set(related[-4:] + changes[-5:])
        return [item.display() for item in changes if item in selected]


def _ongoing(label, start, end, now):
    activity = name(label)
    if not activity or (end and end <= now) or (start and start > now):
        return None
    detail = {"活动": activity}
    if start:
        detail["开始"] = clock(start)
    if end:
        detail["预计结束"] = clock(end)
    return detail


def compose(experience, memory, view, now, cutoff, interests, *, question_at=None):
    """Provide context to the author only. Keep forecasts distinct from results."""
    if cutoff >= now:
        return {}
    current = {}
    active = []
    if (live_progress.fresh(view, now)
            and live_progress.timestamp(view["time"]) > cutoff):
        current["观察时间"] = clock(live_progress.timestamp(view["time"]))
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
        current["观察时间"] = clock(local.observed)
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
        packet["之前发问"] = clock(question_at)
    if interests.intersection(("上门换电瓶", "钱包")) or any("换电瓶" in line for line in changes):
        packet["办事进度"] = "能选的服务和报价是可能性。已经联系、有人答应或钱已付清，各有自己的实际结果。"
    if "五子棋" in interests:
        packet["棋局"] = ("眼下在下棋。每局有自己的开始、落子和结局。" if
                        any(row["活动"]=="五子棋" for row in active) else
                        "当前没有观测到在下棋。上一盘的落子属于那一盘，想再下一盘可以重新邀约。")
    return packet
