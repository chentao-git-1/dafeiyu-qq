"""Keep the foreground activity from a native heartbeat observation or action footer."""
from datetime import datetime, timedelta
import re

from .core import BEIJING
from .heartbeat_world import MENU, overview_minute


TIMED = re.compile(r"([^（）\n]{1,80})（((?:[01]\d|2[0-3]):[0-5]\d) (下班|结束|吃完|喝完|读完|完成)(?:[；，,][^）]*)?）")
MENU_ITEM = re.compile(r"^\s*· (.+?) ([a-z][a-z0-9-]*) —— (.+)$")
BACKGROUND = re.compile(r"洗衣服|洗衣机洗衣(?:服)?|(?:电饭锅|电饭煲)?(?:煮|焖)(?:白?米)?饭")
COMPATIBLE_ID = re.compile(r"(?:task-[1-9]\d*|(?:fridge|throw)-dish-[a-z0-9-]+)")


def running(fields, stamp, now):
    foreground = None
    for field in fields:
        key, _, value = field.partition("：")
        if key not in ("在做", "同时"):
            continue
        for part in value.split("、"):
            row = TIMED.fullmatch(part.strip())
            if not row or row[3] != "下班" and (key == "同时" or BACKGROUND.fullmatch(row[1])):
                continue
            hour, minute = map(int, row[2].split(":"))
            end = stamp.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if stamp - end > timedelta(hours=12):
                end += timedelta(days=1)
            if end.timestamp() > now:
                activity = (row[1], end.timestamp())
                if row[3] == "下班":
                    return activity
                if foreground is None:
                    foreground = activity
    return foreground


def from_overview(raw, now):
    _, activity, compatible = dated_overview(raw, now)
    return activity, compatible


def dated_overview(raw, now):
    stamp = overview_minute(raw, datetime.fromtimestamp(now, BEIJING))
    if not stamp:
        return None, None, set()
    fields = []
    for line in raw.splitlines()[1:32]:
        if not line or line.endswith(("：", ":")) or line.startswith(("·", ">", "——")):
            break
        fields.append(line)
    compatible = set()
    menu = False
    for line in raw.splitlines():
        if MENU.fullmatch(line) and "（world_do" in line and not re.search(r"做不了|不能做|不可用|解锁后|才能做", line):
            menu = True
        elif menu and (row := MENU_ITEM.fullmatch(line)):
            if re.search(r"(?:^|[，。； ])(?:这件事)?不占手", row[3]):
                compatible.update((row[1], row[2]))
        else:
            menu = False
    return stamp.replace(second=0, microsecond=0), running(fields, stamp, now), compatible


def from_footer(raw, now):
    stamp, activity = dated_footer(raw, now)
    return stamp is not None, activity


def dated_footer(raw, now):
    line = raw.rsplit("\n", 1)[-1]
    match = re.fullmatch(r"—— 现在 (\d\d:\d\d) · 在(.+)", line)
    if match:
        local = datetime.fromtimestamp(now, BEIJING)
        for stamp in (local, local - timedelta(minutes=1), local + timedelta(minutes=1)):
            if match[1] == stamp.strftime("%H:%M"):
                return stamp.replace(second=0, microsecond=0), running(match[2].split(" · ")[1:], stamp, now)
    return None, None


def interrupts(name, args, compatible):
    if name == "world_go":
        return bool(args.get("by"))
    action = args.get("id")
    return name == "world_do" and isinstance(action, str) and action not in compatible and not COMPATIBLE_ID.fullmatch(action)
