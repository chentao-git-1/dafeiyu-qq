"""Track live activity from FishWorld's own status and action menu."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import re

from dafeiyu.world.observation import SHANGHAI


HEADER = re.compile(r"^(\d\d-\d\d) \S+ (\d\d:\d\d) · ")
FOOTER = re.compile(r"^—— 现在 (\d\d:\d\d) · (.+)$")
ENTRY = re.compile(r"^· (.+?) ([a-z0-9][a-z0-9-]*)(?: —— (.*))?$")
DEADLINE = re.compile(r"(\d\d:\d\d) (?:结束|做好|读完|吃完|喝完|完成|到点)")
# Quantities, purchases, cooking and meals can add items to an existing activity.
ADDITIVE = re.compile(r"^(?:eat|drink|cook|buy|sell|take|give|order)(?:-|$)")


def clock_at(clock, now):
    local = datetime.fromtimestamp(now, SHANGHAI)
    try:
        hour, minute = map(int, clock.split(":"))
        value = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError:
        return None
    return min((value + timedelta(days=i) for i in (-1, 0, 1)),
               key=lambda dt: abs((dt-local).total_seconds()))


@dataclass
class ActivityView:
    place: str = ""
    observed: float = 0
    menu: dict = field(default_factory=dict)
    running: dict = field(default_factory=dict)
    finished_books: set = field(default_factory=set)
    away: set = field(default_factory=set)

    def fresh(self, now):
        return bool(self.place and -5 <= now - self.observed <= 90)

    def set_activity(self, place, activity, now):
        if place != self.place:
            self.menu.clear()
            self.finished_books.clear()
            self.away.clear()
        self.place, self.observed = place, now
        self.running.clear()
        for value in activity:
            for part in value.split("、"):
                label = part.split("（")[0].strip()
                deadline = DEADLINE.search(part)
                end = clock_at(deadline[1], now) if deadline else None
                if label and (not deadline or end is not None):
                    self.running[label] = end.timestamp() if end else None

    def snapshot(self, text, now):
        lines = text.splitlines()
        header = HEADER.match(lines[0]) if lines else None
        stamp = clock_at(header[2], now) if header else None
        if (not stamp or stamp.strftime("%m-%d") != header[1]
                or not -5 <= now - stamp.timestamp() <= 95):
            return False
        place = next((s[3:] for s in lines[1:12] if s.startswith("你在：")), "")
        if not place:
            return False
        tasks = [s.split("：",1)[1] for s in lines[1:12] if s.startswith(("在做：","同时："))]
        self.set_activity(place, tasks, now)
        self.away = {m[1] for line in lines if (m := re.fullmatch(
            r"现在：[^#\s]+#(\d+)已经不在这里了[。]?",line))}
        menu, finished = {}, set()
        section = None
        for line in lines:
            if line == "在这里能做（world_do）：":
                section = "actions"
            elif line.startswith("能读的书（world_do"):
                section = "books"
            elif section and (row := ENTRY.fullmatch(line)):
                label, action, detail = row.groups()
                if section == "books":
                    menu[action] = "读" + label
                    if "读完了，再读从头开始" in (detail or ""):
                        finished.add(action)
                elif not ADDITIVE.match(action) and not re.search(r"贝|一下子的事|count", detail or ""):
                    menu[action] = label
            else:
                section = None
        self.menu, self.finished_books = menu, finished
        return True

    def footer(self, text, now):
        # A footer current to this action supersedes the pre-action activity.
        footer = FOOTER.fullmatch(text.strip().splitlines()[-1]) if text.strip() else None
        stamp = clock_at(footer[1], now) if footer else None
        if not stamp or not -5 <= now - stamp.timestamp() <= 95:
            self.observed = 0
            return
        pieces = footer[2].split(" · ")
        if not pieces[0].startswith("在"):
            self.observed = 0
            return
        self.set_activity(pieces[0].removeprefix("在"),
                          [p.split("：",1)[1] for p in pieces[1:] if p.startswith(("在做：","同时："))], now)

    def duplicate(self, action, now):
        name = self.menu.get(action)
        if self.fresh(now) and name in self.running:
            end = self.running[name]
            if end is None or now < end:
                return name
        return ""

    def packet(self, now):
        if not self.fresh(now):
            return {}
        active = {action:name for action in self.menu if (name := self.duplicate(action, now))}
        return {"正在执行的动作":active} if active else {}
