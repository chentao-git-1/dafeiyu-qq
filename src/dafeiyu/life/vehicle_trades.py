"""Completed FishWorld vehicle transactions, distinct from a shop's price list."""
from dataclasses import dataclass
import re


ITEMS = {"bike": "自行车", "ebike": "电动车", "battery-lock": "电瓶锁"}
BOUGHT = re.compile(r"(?:好的[，。]\s*)?你买了\s*(?:1|一)\s*[辆把]\s*(自行车|电动车|电瓶锁)，花了\s*(\d{1,9})\s*贝，(?:还剩|剩余)\s*(\d{1,9})\s*贝。")
SOLD = re.compile(r"(?:好的[，。]\s*)?[\w·]{1,12}把你的(自行车|电动车|电瓶锁)收了，给了你\s*(\d{1,9})\s*贝。现在有\s*(\d{1,9})\s*贝。")


@dataclass(frozen=True)
class Trade:
    direction: str
    item: str
    amount: int
    balance: int

    def description(self):
        verb, money = ("卖出", "收到") if self.direction == "sell" else ("买入", "花了")
        return f"{verb}{self.item}，{money}{self.amount}贝，成交后当时有{self.balance}贝"


def product(command):
    return ITEMS.get(command.removeprefix("trade-")) if isinstance(command, str) else None


def receipt(command, text):
    item = product(command)
    if not item or not isinstance(text, str):
        return None
    sell = command.startswith("trade-")
    match = (SOLD if sell else BOUGHT).match(text.lstrip().partition("\n")[0])
    if match and match[1] == item:
        return Trade("sell" if sell else "buy", item, int(match[2]), int(match[3]))


SAVINGS = r"(?:等)?(?:攒|存|凑)够(?:了)?钱(?:以后|之后)?[，,]?再?"


def satisfied_inspection(task, owned):
    match = re.fullmatch(SAVINGS + r"(?:去车行|去)?看看?(?:那辆|一辆)?(电动车|自行车)", task.strip(" 。！"))
    return bool(match and match[1] in owned)


def settles(task, trade):
    # Cover a purchase already achieving a savings/inspection goal. Another
    # person's errand, a compound task or a subsequent repair still has work left.
    item = re.escape(trade.item)
    if trade.direction == "sell":
        pattern = rf"(?:去车行)?(?:把)?(?:旧的?|我的)?{item}(?:卖掉|卖了|卖出)|(?:去车行)?(?:卖掉|卖出|卖)(?:那辆|我的)?(?:旧的?)?{item}"
    else:
        pattern = rf"(?:{SAVINGS})?(?:去车行|去)?(?:看看?|买下?|购买|入手)(?:那[辆把]|一[辆把]|那台)?{item}"
    return bool(re.fullmatch(pattern, task.strip(" 。！")))
