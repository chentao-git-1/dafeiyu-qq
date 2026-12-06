"""Extract money actually debited on native FishWorld receipts. Prices on menus are offers."""
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import re

from dafeiyu.world.current_activity import FOOTER, clock_at
from dafeiyu.world.observation import SHANGHAI


# These are fields in the world's Chinese receipt format, not phrases from QQ.
DEBIT = re.compile(r"(?:^|[。，,；;：:])\s*(?:你)?(?:进场付了|付了|花了|支付了|扣了|车费)\s*(\d{1,12})\s*贝(?=[。，,；;\s]|$)")
PURCHASE = re.compile(r"^(?:好的[，。]\s*)?(?:你)?买了\s*([^，,。；;\n]{1,58})[，,]\s*花了\s*\d+\s*贝")
BALANCE = re.compile(r"[，,]\s*(?:还剩|剩余)\s*\d+\s*贝")
PACK_HEAD = r"(?:好的[，。]\s*)?你打包了(?P<meal>[^，,。；;\n]+)[，,]\s*(?P<amount>\d{1,12})\s*贝[，,]\s*"
PACK_TAIL = r"带在身上(?:（吃[：:]\s*(?P<dish>[\w-]+)）)?[。.]?"
TAKEAWAY = re.compile(PACK_HEAD+r"(?:还剩|剩余)\s*\d{1,12}\s*贝[，,]\s*"+PACK_TAIL)
PACKED_NOTE = re.compile(PACK_HEAD+PACK_TAIL)
TIMED = re.compile(r"^((?:[01]\d|2[0-3]):[0-5]\d)\s+(.+)$")
OWN_EVENT = re.compile(r"^(?:进了|买了|购入[：:]|出发[：:]|开始[：:]|完成[：:])")


@dataclass(frozen=True)
class Expense:
    when: str
    place: str
    command: str
    amount: int
    note: str
    fingerprint: str

    def data(self):
        return dict(at=self.when, place=self.place, command=self.command, amount=self.amount,
                    currency="贝", receipt=self.note)


def _payment(when, place, command, line, *, direct_action=False):
    if len(line) > 1800 or line.startswith((">", "·", "[")):
        return None
    # Quoted titles and speech cannot attest to a debit.
    outside_quotes = re.sub(r'「[^」]*」|《[^》]*》|“[^”]*”|"[^"]*"', "…", line)
    amounts = DEBIT.findall(outside_quotes)
    if direct_action and not amounts and (packed := TAKEAWAY.fullmatch(outside_quotes)):
        amounts = [packed["amount"]]
    if len(amounts) != 1:
        return None
    amount = int(amounts[0])
    # Retain the original purpose and any same-day entitlement. Omit intermediate
    # route landmarks to keep the evidence small without clipping the payment.
    note = re.sub(r"路上经过[^。\n]*。", "", line)
    note = BALANCE.sub("", note).removeprefix("好的，").removeprefix("好的。")
    return Expense(when, place, command, amount, note, sha256(line.encode()).hexdigest())


def read(tool, args, raw, now):
    """Accept direct actions or dated own history. Never learn a fee from someone's chat."""
    if not isinstance(raw, str) or not raw.strip() or raw.lstrip().startswith(("[", "error:", "错误：")):
        return []
    local = datetime.fromtimestamp(now, SHANGHAI)
    day = local.date().isoformat()
    lines = raw.strip().splitlines()
    if tool in ("world_do", "world_go"):
        line = lines[0].strip()
        if not line.startswith(("好的，", "好的。", "你买了", "你付了", "你花了", "你打包了")):
            return []
        footer = FOOTER.fullmatch(lines[-1].strip())
        place = footer[2].partition(" · ")[0].removeprefix("在") if footer else ""
        command = str(args.get("id" if tool == "world_do" else "place") or "")
        if not command or (tool == "world_go" and not args.get("by")):
            return []
        stamp = clock_at(footer[1], now) if footer else None
        when = (stamp or local).strftime("%Y-%m-%dT%H:%M")
        entry = _payment(when, place, command, line, direct_action=tool == "world_do")
        return [entry] if entry else []
    if tool != "world_history" or args.get("fish") or args.get("date", day) != day:
        return []
    out = []
    place = ""
    for line in lines:
        match = TIMED.fullmatch(line.strip())
        if not match:
            continue
        clock, detail = match.groups()
        if detail.startswith("到达："):
            place = detail[3:].partition("。")[0].strip()
        elif detail.startswith("出发："):
            place = ""
        if OWN_EVENT.match(detail):
            here = detail[2:].partition("，")[0] if detail.startswith("进了") else place
            entry = _payment(day + "T" + clock, here, "", detail)
            if entry:
                out.append(entry)
    return out
