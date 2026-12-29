"""Keep a fish's last choice between observations and notice when it needs attention."""
from datetime import date, datetime, timedelta
import hashlib
import re

from .core import BEIJING
from .heartbeat_world import body_needs, body_needs_attention, overview_minute, overview_text


CLOCK = r"(?:[01]\d|2[0-3]):[0-5]\d"
END = re.compile(rf"(?P<clock>{CLOCK})\s*(?:结束|完成|读完)")
ARRIVAL = re.compile(rf"(?P<route>的路上(?:（[^（）\n]*）)?)[，,]\s*(?P<clock>{CLOCK})\s*到")
ELAPSED = re.compile(r"(还剩|剩余|已经|已)\s*(\d{1,4})\s*分钟")
APPOINTMENT = re.compile(rf"^(?:(今天|明天|后天|\d{{4}}-\d\d-\d\d)\s*)?({CLOCK})(?!\d)")
INTERVAL = 5 * 60
MAX_MINUTES = 24 * 60
IDLE_NO_ACTIVITY_CAP_MINUTES = 15
_NO_ACTIVITY_VALUES = frozenset({"", "无", "没有", "空闲", "发呆"})


def _has_ongoing_activity(result):
    raw = overview_text(result)
    for line in raw.splitlines()[1:32]:
        if not line or line.endswith(("：", ":")) or line.startswith(("· ", "> ")):
            break
        name, _, value = line.partition("：")
        if name in ("在做", "同时") and value.strip() not in _NO_ACTIVITY_VALUES:
            return True
    return False


def _time_on(day, clock):
    hour, minute = map(int, clock.split(":"))
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=BEIJING)


def current_activity(result, at):
    """Read only the fish's own location and activity fields, never speech or menu items."""
    raw = overview_text(result)
    local = overview_minute(raw, datetime.fromtimestamp(at, BEIJING))
    if local is None:
        return None, None
    fields, ends = [], []
    for line in raw.splitlines()[1:32]:
        if not line or line.endswith(("：", ":")) or line.startswith(("· ", "> ")):
            break
        name, _, value = line.partition("：")
        if name not in ("你在", "在做", "同时"):
            continue
        timer = ARRIVAL if name == "你在" else END
        label = timer.sub(r"\g<route>" if name == "你在" else "", value)
        label = re.sub(r"[（(][\s，,]*[)）]", "", ELAPSED.sub("", label))
        fields.append(name + "：" + label.strip())
        for match in timer.finditer(value):
            end = _time_on(local.date(), match["clock"])
            if end < local - timedelta(hours=12):
                end += timedelta(days=1)
            ends.append(end.timestamp())
        if name != "你在":
            for label, minutes in ELAPSED.findall(value):
                if label in ("还剩", "剩余"):
                    ends.append(local.replace(second=0, microsecond=0).timestamp() + int(minutes) * 60)
    return hashlib.sha256("\n".join(fields).encode()).hexdigest(), min(ends, default=None)


def waiting(pace, at):
    if not isinstance(pace, dict):
        return False
    until = pace.get("until")
    return type(until) in (int, float) and at < until <= at + MAX_MINUTES * 60


RESUME=("消息","到达","钓鱼","打工","活动完成","其他变化")


def resume_note(record,at):
    wait=record.get("resume_on")
    if (not isinstance(wait,dict) or wait.get("kind") not in RESUME or
            type(wait.get("at")) not in (int,float) or not 0<wait["at"]<at):return ""
    return "\n上次想等「"+wait["kind"]+"」。结合这次实际通知、现场和原有待办，自己决定接下去做什么。没有回执不能当成已完成。"


def observe(record, result, at):
    """A changed scene or an earlier native end can shorten, never renew, a choice."""
    pace = record.get("pace")
    if not waiting(pace, at):
        record.pop("pace", None)
        return
    scene, end = current_activity(result, at)
    if scene is None or pace.get("scene") not in (None, scene):
        record.pop("pace")
        return
    needs = body_needs(result)
    if needs is not None:
        if body_needs_attention(pace.get("body", ()), needs):
            record.pop("pace")
            return
        pace["body"] = needs
    pace["scene"] = scene
    if pace.pop("await_activity", False):
        if not end or not at < end <= at + MAX_MINUTES * 60:
            record.pop("pace")
            return
        pace["until"] = end
    elif end is not None:
        pace["until"] = min(pace["until"], end)
    if pace["until"] <= at:
        record.pop("pace")


def choose(record, choice, result, at, last_action=""):
    scene, end = current_activity(result, at)
    if scene is None:
        return
    minutes = choice.get("reconsider_after_minutes")
    if type(minutes) is int and 0 <= minutes <= MAX_MINUTES:
        record.pop("pace", None)
        if minutes:
            if (not last_action and end is None and not _has_ongoing_activity(result)
                    and minutes > IDLE_NO_ACTIVITY_CAP_MINUTES):
                minutes = IDLE_NO_ACTIVITY_CAP_MINUTES
            until = at + minutes * 60
            if not last_action and end is not None:
                until = min(until, end)
            if until > at:
                record["pace"] = {"until": until, "scene": None if last_action else scene}
    elif last_action:
        record.pop("pace", None)
        if last_action == "progress":
            # A starting action invalidates the pre-action snapshot. On the next
            # scheduled read, only a real timed activity can supply its deadline.
            record["pace"] = {"until": (int(at // INTERVAL) + 2) * INTERVAL, "await_activity": True}
    elif not waiting(record.get("pace"), at) and end and at < end <= at + MAX_MINUTES * 60:
        record["pace"] = {"until": end, "scene": scene}
    if "pace" in record and (needs := body_needs(result)) is not None:
        record["pace"]["body"] = needs


def appointment(task, seen, at):
    """Anchor a P0's date the first time this version of the task is presented."""
    key = hashlib.sha256((task["id"] + "\0" + task["text"]).encode()).hexdigest()
    if key in seen:
        return key, seen[key]
    match = APPOINTMENT.match(task["text"])
    if not match:
        return key, None
    label, clock = match.groups()
    if label and "-" in label:
        try:
            day = date.fromisoformat(label)
        except ValueError:
            return key, None
    else:
        today = datetime.fromtimestamp(at, BEIJING).date()
        day = today + timedelta(days={"明天": 1, "后天": 2}.get(label, 0))
    return key, _time_on(day, clock).timestamp()
