"""Resolve an owner's locker request against a complete, native inventory at home."""
import re
from dafeiyu.dialogue.free_expression import fact
from dataclasses import dataclass

from dafeiyu.dialogue.prompt_cache import previous_reply


ASSENT = re.compile(r"(?:是的|是|对(?:的)?|好(?:的|啊|呀)?|嗯嗯?|可以|行|就这些)")
PUT = re.compile(r"(?:放|塞|收|存)(?:进|入|到|在|回)?(?:去|家里(?:的)?)?(?:储物柜|柜子|柜)(?:里|中|去)?")
OFFER = re.compile(r"(?:要不要|要我|让我|帮你|一起|都|这几样|这些).{0,55}(?:放|收|塞|存).{0,6}柜|(?:放|收|塞|存).{0,6}柜.{0,8}(?:吗|么|行不行)")
GENERAL = re.compile(r"(?:把|将|你|我|请|帮我|麻烦|先|赶紧|就|那|再|都|也|一起|剩下|其余|这些|那几样|所有|和|跟|与|身上|随身|带着|东西|能放|全部|的|吧|啦|啊|呀|[，,、\s])*")
GEAR = re.compile(r"(?:钓鱼(?:用的)?(?:装备|东西|工具)|钓具|渔具)")
ITEM = re.compile(r"([^\s、]+) ([a-z][a-z0-9-]*) (\d+)\s*([^\d\s、]+)")
NEGATED = re.compile(r"[“”「」？?]|如果|要是|别|不用|不要|不是|除外|除了|留着|能不能|怎么|转告|以前|待会|明天|等会|^我(?:已经|把)|有没有|哪些|什么|[吗么]|放过|放好了")
FIXED = re.compile(r"^(?:bike(?:-.*)?|car|house-key|home-.*|outfit-.*)$")


@dataclass(frozen=True)
class Item:
    name: str
    code: str
    count: int
    unit: str


def request(words, contexts, recent_offer, age):
    words = words.strip().rstrip("。！! ")
    if not words or len(words) > 140 or NEGATED.search(words):
        return None
    last = contexts[-1] if contexts and isinstance(contexts[-1], dict) else {}
    offer = previous_reply(last)
    nearby = recent_offer and age <= 15 and recent_offer[1] in offer
    if ASSENT.fullmatch(words):
        if age > 15:
            return None
        if nearby:
            # The scope of the previous offer is data, independent of the phrasing.
            whole=len(recent_offer)>2 and recent_offer[2]
            return ("confirmed",recent_offer[0]) if whole else ("names","")
        if len(offer) <= 160 and OFFER.search(offer) and not re.search(r"如果|明天|别人|[“”「」]", offer):
            return ("offer", offer)
        return None
    if PUT.search(words):
        return ("direct", words)
    if nearby:
        return ("names", words)
    return None


def rows(text):
    # Drop native per-item annotations before splitting on the Chinese list separator.
    value = re.sub(r"（[^（）]*）", "", text.split("。")[0]).strip()
    if value in ("", "空", "空的", "无", "没有", "还没有东西", "空着", "什么也没有"):
        return {}
    result = {}
    for part in value.split("、"):
        m = ITEM.fullmatch(part.strip())
        if m:
            name, code, count, unit = m.groups()
            if code in result or int(count) < 1:
                return None
            result[code] = Item(name, code, int(count), unit)
        elif (dish := re.fullmatch(r"(\S+) (dish-\d+)", part.strip())):
            result[dish[2]] = Item(dish[1], dish[2], 1, "盘")
        else:
            return None
    return result


def inventory(raw, place):
    if place.partition(" · ")[0] != "家":
        return None
    lines = raw.splitlines()
    homes = [i for i, line in enumerate(lines) if line.startswith("你的家（")]
    if len(homes) != 1:
        return None
    start = homes[0]+1
    end = next((i for i in range(start,len(lines)) if not lines[i].strip()),len(lines))
    lines = lines[start:end]
    def single(prefix):
        found = [line for line in lines if line.startswith(prefix)]
        return found[0].partition("：")[2] if len(found) == 1 else None
    owned, locker, fridge = single("你的东西："), single("储物柜（"), single("冰箱（")
    if owned is None or locker is None or "world_do 填 leave- 加 id" not in locker:
        return None
    fridge_visible = fridge is not None
    owned, locker, fridge = rows(owned), rows(locker), rows(fridge) if fridge_visible else {}
    if any(x is None for x in (owned, locker, fridge)):
        return None
    carried = {}
    for code, item in owned.items():
        already = sum(stock[code].count for stock in (locker, fridge) if code in stock)
        # In the living room the native overview often omits the kitchen. Only
        # identifiable non-food gear can then be distinguished from chilled stock.
        portable = fridge_visible or code.startswith(("rod-", "bait-", "card-", "scrap-")) or code in {
            "fish-stool", "headlamp", "cat-wand", "keychain", "glow-bracelet"}
        if portable and not FIXED.fullmatch(code) and item.count > already:
            carried[code] = Item(item.name, code, item.count - already, item.unit)
    return carried


def selection(intent, carried):
    mode, words = intent
    if mode == "confirmed":
        selected = []
        for old in words:
            current = carried.get(old.code)
            if current is None or current.count < old.count:
                return [],fact("储物柜",old.name+" 随身数量变了，未存放",old.name,mode="未完成")
            selected.append(old)
        return selected, ""
    if not carried:
        return [],fact("储物柜","清单里没看到可放入的随身物品",mode="未完成")
    names = sorted(carried.values(), key=lambda i: -len(i.name))
    if mode == "direct":
        subject = PUT.sub("", words)
        if GENERAL.fullmatch(subject):
            if re.search(r"全部|全都|都放|都收|所有", words):
                return list(carried.values()), ""
            return None, ""
        if GEAR.search(subject) and GENERAL.fullmatch(GEAR.sub("", subject)):
            gear = [item for item in names if item.code.startswith(("rod-", "bait-")) or item.code == "fish-stool"]
            return (gear, "") if gear else ([],fact("钓具","随身清单中没有钓具",mode="未完成"))
    else:
        subject = words
    selected = []
    rest = subject
    numerals = {s:i for i,s in enumerate("零一二三四五六七八九十")}
    numerals["两"] = 2
    for item in names:
        quantity = r"(?:(\d+|[一二两三四五六七八九十])\s*" + re.escape(item.unit) + r"\s*)?"
        named = re.compile(quantity + "(?:" + re.escape(item.name) + "|(?<![a-z0-9-])" +
                           re.escape(item.code) + "(?![a-z0-9-]))")
        m = named.search(rest)
        if not m:
            continue
        count = item.count if not m[1] else int(m[1]) if m[1].isdecimal() else numerals[m[1]]
        if not 1 <= count <= item.count:
            amount=f"{item.count}{item.unit}{item.name}"
            return [],fact("储物柜","随身有"+amount+"，数量不符未存放",amount,mode="未完成")
        selected.append((subject.find(m[0]), Item(item.name,item.code,count,item.unit)))
        rest = rest[:m.start()] + " " + rest[m.end():]
    selected = [item for _, item in sorted(selected, key=lambda pair:pair[0])]
    if mode == "offer":
        # Only our own adjacent question with an explicit, unqualified list is executable.
        rest = PUT.sub("", rest)
        rest = re.sub(r"要不要|要我|让我|帮你|吗|么|[？?]", "", rest)
    if selected and GENERAL.fullmatch(rest):
        return selected, ""
    # A reply to a clarification may instead be ordinary conversation.
    if mode == "names" and not selected:
        return [], None
    return None, "请点名" if selected or mode == "direct" and not GENERAL.fullmatch(subject) else ""


def receipt(raw, item):
    first = raw.splitlines()[0] if raw else ""
    m = re.match(r"^好的[，。]\s*你把\s*(\d+)\s*" + re.escape(item.unit + item.name) +
                 r"(?:（[^（）]*）)*放进了储物柜(?:[，。]|$)", first)
    return bool(m and int(m[1]) == item.count)
