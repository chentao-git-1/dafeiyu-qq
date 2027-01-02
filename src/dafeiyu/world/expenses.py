"""Verified FishWorld debits and separate comparisons with the observed wallet."""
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
HISTORY_DAY = re.compile(r"^(?:日期[：:]?\s*)?((?:\d{4}-)?\d\d-\d\d|昨天|前天|大前天)(?=的?记录|[：:\s]|$)")
# Match the payment/result clause, not unrelated details such as 送达时间未确认.
DISPUTED = re.compile(
    r"(?:^|[。，,；;：:（(])\s*(?:但(?:是)?|实际(?:上)?|本次|本笔|这笔)?"
    r"(?:扣款|扣费|支付|付款|实付|交易|操作|订单|金额|费用|车费|结果|状态|回执){0,3}"
    r"(?:仍|暂|尚|还|已)?(?:失败|回滚|取消了?(?=[，,。；;\s]|$)|未知|不明|不确定|待确认|待核实|是否确认|"
    r"未能扣[款费](?=[。，,；;！!]|$)|"
    r"(?:未|没(?:有)?)(?:实际)?(?:确认|核实|成功|执行|完成|扣款|扣费|支付|付款|成交))"
    r"|(?:车费|金额|费用)(?:仅?为|是)?(?:预估|估算)")
PAYMENT_STATUS = re.compile(
    r"(?:(?:支付|付款|扣款|扣费|交易)(?:结果|状态)?\s*[：:]?|余额不足[，,]|(?=未能?扣[款费]))"
    r"\s*([^。，,；;！!]+)")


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
    if DISPUTED.search(outside_quotes):
        return None
    # A standalone fare is a quote unless the receipt also records a trip or its balance.
    if (re.search(r"车费\s*\d+\s*贝", outside_quotes)
            and not re.search(r"出发[：:]|(?:还剩|剩余|现在有)\s*\d+\s*贝", outside_quotes)):
        return None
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
        status = lines[1].strip() if len(lines) > 1 else ""
        if DISPUTED.match(status):
            return []
        # A payment field may follow one blank line. Never search later menus or advice.
        if not status and len(lines) > 2:
            status = lines[2].strip()
        if (field := PAYMENT_STATUS.match(status)) and DISPUTED.fullmatch(field[1].strip()):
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
    latest = local.strftime("%H:%M")
    for line in lines:
        match = TIMED.fullmatch(line.strip())
        if not match:
            if (header := HISTORY_DAY.match(line.strip())) and not day.endswith(header[1]):
                return []
            continue
        clock, detail = match.groups()
        # A late page can still show yesterday's 23:59. Never stamp it as tonight.
        if clock > latest:
            continue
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


# Only an explicit total can be compared with the wallet. "再攒 100 贝"
# would need a starting balance, and an income target is not a balance target.
_AMOUNT = r"\s*(?P<amount>[1-9][0-9]{0,9})\s*贝"
_INTENT = r"我?(?:打算|计划|想|准备|先|等)?"
_BUY = r"(?:购买|买下?|入手)(?!了|过|完|不[起到])[\u3400-\u9fff·]{1,20}"
_TARGET = re.compile(rf"(?:{_INTENT}[攒存凑](?:够|到)|(?:(?:我的)?(?:储蓄|存款|攒钱|存钱|钱包余额)|"
                     rf"{_INTENT}[攒存]钱{_BUY}[，,])目标[：:是为]?){_AMOUNT}"
                     rf"(?:[，,]?(?:后|以后)?(?:再|用来)?去?{_BUY})?")
_ESTIMATE = re.compile(rf"{_INTENT}{_BUY}(?:[，,]|(?P<bracket>（))(?:预算|预计花?|估价)[：:]?{_AMOUNT}(?(bracket)）)")
_UNCERTAIN = re.compile(r"取消|暂缓|放弃|算了|改成|改为|已经|别买|作废|不[要用想买再]|再借|[吗呢么吧]$")
_WALLET = re.compile(r"钱包：\s*([0-9]{1,10})\s*贝[。]?")


def _overview_cash(raw):
    """Use only the own status block. A receipt, task, quote or subtotal is never a wallet."""
    cash = None
    lines = raw.splitlines()
    for line in lines[1:32]:
        key, sep, value = line.partition("：")
        if not sep or not value or key not in ("你在", "在做", "同时", "身体", "穿着", "配饰", "佩戴", "钱包",
                                               "自行车", "电动车", "同行", "体感", "天气"):
            break
        if key == "钱包":
            match = _WALLET.fullmatch(line)
            if not match or cash is not None:
                return None
            cash = int(match[1])
    if lines and lines[-1].startswith("—— 现在 "):
        for field in lines[-1].split(" · "):
            if field.startswith("钱包：") and (not (m := _WALLET.fullmatch(field)) or int(m[1]) != cash):
                return None
    return cash


def wallet_goals(raw, offered):
    """One current private overview, only the tasks actually shown. No action or reservation."""
    rows = []
    for index, task in enumerate(offered, 1):
        text = task["text"].strip(" 。！")
        if _UNCERTAIN.search(text):
            continue
        goal = _TARGET.fullmatch(text)
        match = goal or _ESTIMATE.fullmatch(text)
        if match:
            rows.append((index, int(match["amount"]), bool(goal)))
    if not rows:
        return []
    cash = _overview_cash(raw)
    if cash is None:
        return ["钱包对照：本轮钱包未核实，无法计算差额。手账收支不能代替余额。"]
    lines = [f"钱包对照：本轮概况列出 {cash} 贝。各项独立比较，不累计，不代表已付款或办妥。"]
    for index, amount, saving in rows:
        diff = cash - amount
        if saving:
            if diff < 0:
                detail = f"还差 {-diff} 贝"
            elif diff > 0:
                detail = f"高出目标金额 {diff} 贝"
            else:
                detail = "钱包正好达到目标金额"
            lines.append(f"第{index}项储蓄目标 {amount} 贝，{detail}。")
        else:
            detail = f"估算还差 {-diff} 贝" if diff < 0 else f"预计余 {diff} 贝"
            lines.append(f"第{index}项若按待办金额 {amount} 贝支出，{detail}，未核实成交价。")
    return lines
