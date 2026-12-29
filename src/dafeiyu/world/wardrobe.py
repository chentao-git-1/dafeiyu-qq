"""Only the bound fish's wardrobe receipts can resolve a toggle."""
from dataclasses import dataclass
import re

from .observation import personal_fields


ACCESSORY = re.compile(r"(?:acc-[a-z0-9-]{1,55}|xmas-hat(?:-[a-z0-9-]+)?)")
# Match complete official labels, not an accessory seen in a shop or in speech.
LABELS = {"acc-scarf-oat":"燕麦色粗针织围巾", "acc-scarf-plaid":"灰格子羊毛围巾",
          "acc-scarf-wine":"酒红羊绒围巾", "xmas-hat":"圣诞帽", "xmas-hat-antler":"鹿角毛线帽"}
ACK = re.compile(r"^(?:好的[。，]\s*)?你(戴上|摘下|取下|围上|穿上|换上|脱下)了?([^，。！；\n]{1,65})[，。！；\n]?")
KINDS = ("围巾","手套","帽子","耳罩","眼镜","项链")


@dataclass(frozen=True)
class Change:
    rev: int
    at: float
    worn: bool | None
    name: str


class Wardrobe:
    """Shared by overlapping turns, called under ActionMemory.lock on writes."""
    def __init__(self):
        self.changes = {}
        self.labels = dict(LABELS)
        self.wearing = None
        self.seen = 0

    def snapshot(self, raw, now):
        fields = personal_fields(raw)
        if fields and ("穿着" in fields or any(line.startswith("衣柜（") and "world_update" in line
                                            for line in raw.splitlines())):
            # A later native wardrobe supersedes even a successful change in
            # another turn. Accessory toggles have their own receipt rules.
            for key in list(self.changes):
                if not ACCESSORY.fullmatch(key):
                    del self.changes[key]
        if not fields or not any(k in fields for k in ("穿着","佩戴","配饰")):
            return
        desc = fields.get("配饰") or fields.get("佩戴") or fields.get("穿着")
        if any(k in desc for k in ("…","...","另有")):
            return
        # A prose portrait is not a complete inventory. Only an explicitly
        # enumerated list can prove an item absent.
        self.wearing = desc
        self.seen = now

    def state(self, code, now):
        change = self.changes.get(code)
        label = self.labels.get(code)
        if self.wearing and label and 0 <= now-self.seen < 90 and (not change or self.seen > change.at):
            if label in self.wearing:
                return True
            if "戴着：" in self.wearing or self.wearing in ("无","没有","未佩戴","没戴配饰"):
                return False
        if change and 0 <= now-change.at < 180:
            return change.worn
        return None

    def check(self, turn, code, goal, now):
        if not isinstance(code,str):
            return ""
        toggle = ACCESSORY.fullmatch(code)
        if goal and (not toggle or goal not in ("wear","remove")):
            return "accessory_goal 只用于单件配饰的 wear 或 remove，未执行。"
        if not toggle and not code.startswith(("wear-", "off-wear-")):
            return ""
        previous = self.changes.get(code)
        if not toggle:
            if previous and 0 <= now-previous.at < 90 and previous.worn == code.startswith("wear-"):
                return "已收到相同穿脱操作的成功回执，未重复执行。可重新查看穿着。"
            return ""
        # A newer receipt wins over a decision made from an older snapshot.
        # Even an explicit reverse stays possible once this turn has seen it.
        known = turn.setdefault("seen_changes", {})
        revision = known.get(code, turn.get("wardrobe_start", turn.get("revision", 0)))
        current = self.state(code, now)
        if previous and previous.rev > revision:
            known[code] = previous.rev
            status = "已戴上" if current is True else "已摘下" if current is False else "结果待核实"
            return f"同一件配饰刚有操作，{status}。没有再切换。若主动改变决定，按现状填 accessory_goal。"
        if current is True and goal != "remove":
            return "这件配饰已经戴着，没重复操作。决定摘下时可填 accessory_goal=remove。"
        if current is False and goal == "remove":
            return "这件配饰目前没有戴着，未执行反向操作。"
        if current is None and previous and previous.worn is None and self.seen <= previous.at:
            return "上次切换的结果未知，先读当前穿戴情况再决定，不重复点击。"
        return ""

    def record(self, code, raw, revision, now):
        if not isinstance(code,str) or not (ACCESSORY.fullmatch(code) or code.startswith(("wear-","off-wear-"))):
            return
        match = ACK.match(raw.strip())
        if not match:
            if ACCESSORY.fullmatch(code):
                self.changes[code] = Change(revision, now, None, "")
            return
        worn = match[1] in ("戴上","围上","穿上","换上")
        name = match[2].strip()
        if ACCESSORY.fullmatch(code):
            self.labels[code] = name
            # A replacement can invalidate a previous positive observation.
            if worn:
                for key, row in list(self.changes.items()):
                    if key != code and row.worn and any(name.endswith(k) and row.name.endswith(k) for k in KINDS):
                        del self.changes[key]
            self.wearing = None
        else:
            for key in list(self.changes):
                if not ACCESSORY.fullmatch(key):
                    del self.changes[key]
        self.changes[code] = Change(revision, now, worn, name)

    def contradiction(self, text, since, now):
        """Return evidence only for a definite contradictory self-report."""
        if not text or re.search(r'[\n「」“”"？?]|以前|刚才说|如果|明天|你说|打算|等会|要不要|没有|不是|别忘|还没', text):
            return
        for code, row in reversed(self.changes.items()):
            if row.rev <= since or not row.name or not ACCESSORY.fullmatch(code):
                continue
            state = self.state(code, now)
            if state is None:
                continue
            kind = next((k for k in KINDS if row.name.endswith(k)),row.name)
            item = re.escape(kind)
            if (not state and re.search(r"(?:戴上|戴着|围上|围着|裹着)了?[^。！]{0,14}"+item+"|"+item+r".{0,6}(?:戴好|戴上|围好|裹好|捂严实)",text)
                    or state and re.search(r"(?:摘下|取下|没戴)了?.{0,10}"+item+"|"+item+r".{0,6}(?:摘下|取下|没戴)",text)):
                return row.name, state
