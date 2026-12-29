"""Remove already delivered units of an unsolicited update, without a topic quota."""
import re
import unicodedata


_SENTENCE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;\n]*")
_CLAUSE = re.compile(r"[^，,]+[，,]*")
_KEEP = re.compile(r'[?？“”「」"]|改口|更正|说错|算错|又卖|再卖|另一[条笔次]|又一[笔条次]|第二[次条笔]|重新|这次又|还记得|你问|你说过')
_DEPENDENT = re.compile(r'^(?:等|等到|要是|假如|如果|因为|虽然|趁|一旦|不管|无论|只要|除非)|(?:以前|之后|的时候|的话)$')
_NUMBER = r"[零〇一二两三四五六七八九十百千\d]{1,8}"
_MONEY = re.compile(r"(" + _NUMBER + r")\s*贝")
_BALANCE = re.compile(r"(?:钱包|余额|还剩下?|剩下|现在有|手头有|手里有)(?:里|有|现在|还|剩|到|是|了|变成|一共|只剩){0,6}\s*(" + _NUMBER + ")")
_SALE_ITEM = re.compile(r"(?:卖了?|卖掉了?)\s*(?:" + _NUMBER + r"\s*(?:条|只|斤|个|份)\s*)?([\u4e00-\u9fff]{1,12})(?=[，,。！!\n]|$)")
_GOING = re.compile(r"(?:我)?(?:已经|现在|正|又|还在|在)*(?:走回|往|去|回|走去)([\u4e00-\u9fff·]{1,12}?)(?:去|拿|取|找)(?:电动|自行)?车(?:了|啦)?$")


def _number(text):
    """Compare written and numeric amounts without discarding quantity changes."""
    if text.isdecimal():
        return int(text)
    digits = "零一二三四五六七八九"
    value = total = 0
    for char in text.replace("两", "二").replace("〇", "零"):
        if char in digits:
            value = value * 10 + digits.index(char)
        elif char in "十百千":
            total += (value or 1) * {"十":10, "百":100, "千":1000}[char]
            value = 0
        else:
            return None
    return total + value


def _compact(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).lower())


def _meaning(text):
    # Use only conservative paraphrases. Keep predicates, names, quantities
    # and negation intact so a different action does not disappear.
    s = _compact(text)
    s = re.sub(r"一?坐下(?:去|来)?(?:就)?不想(?:再)?(?:起来|起身|动弹|挪窝|挪动|挪|动)$", "坐下不想动", s)
    return s


def _sale(text):
    if not re.search(r"卖(?:掉)?了|卖出|卖得|卖了个", text) or _KEEP.search(text):
        return None
    price = _MONEY.search(text)
    if not price:
        return None
    subject = _SALE_ITEM.search(text)
    if subject and not subject[1].endswith("贝"):
        item = subject[1]
    else:
        subject = re.search(r"(?:^|[，,。\n])(?:我|刚|把|那条|这条|一条)*([\u4e00-\u9fff]{1,12}?)卖(?:掉)?了", text)
        item = subject[1] if subject else ""
    if item and not re.search(r"[零一二三四五六七八九十百千贝]", item) and _number(price[1]) is not None:
        return item, _number(price[1])
    return None


def confirms_sale(text, receipt):
    """A new sale exempts its own report, never an unrelated old transaction."""
    return bool(receipt and receipt[0] in text and "卖" in text
                and any(_number(amount) == receipt[1] for amount in _MONEY.findall(text)))


def trim(text, history, now, *, new_sale=False):
    """Retain the writer's original non-repeated sentences and punctuation."""
    if not history or not text:
        return text
    spoken, clauses = set(), set()
    sale = _sale(text)
    repeated_sale, balances, trips = False, set(), set()
    for row in history:
        if row.source == "interim" or not 0 <= now - row.at <= 18 * 3600:
            continue
        for unit in _SENTENCE.findall(row.text):
            if not _KEEP.search(unit):
                spoken.add(_meaning(unit))
                clauses.update(_compact(c) for c in _CLAUSE.findall(unit))
        if (now + 28800) // 86400 != (row.at + 28800) // 86400:
            continue
        if sale and not new_sale and sale == _sale(row.text):
            repeated_sale = True
            balances.update(_number(v) for v in _BALANCE.findall(row.text))
            for part in re.split(r"[，,。！？!?\n]", row.text):
                if going := _GOING.fullmatch(part.strip()):
                    trips.add(going[1])
    # A different balance can indicate a new event with the same unit price.
    if balances and any(_number(v) not in balances for v in _BALANCE.findall(text)):
        repeated_sale = False
    kept = []
    for sentence in _SENTENCE.findall(text):
        if _KEEP.search(sentence) or (new_sale and re.search("卖|贝|钱包|余额", sentence)):
            kept.append(sentence)
            continue
        key = _meaning(sentence)
        if len(key) >= 9 and key in spoken:
            continue
        parts = []
        for part in _CLAUSE.findall(sentence):
            plain = part.strip("，,。！!；;\n ")
            norm = _compact(plain)
            if len(norm) >= 10 and norm in clauses and not _DEPENDENT.search(plain):
                continue
            if repeated_sale:
                value = _BALANCE.fullmatch(plain.rstrip("啦了贝"))
                trip = _GOING.fullmatch(plain)
                if (value and _number(value[1]) in balances) or (trip and trip[1] in trips):
                    continue
                # Only the transaction itself, not a new reaction to it.
                if sale[0] in plain and "卖" in plain and re.search(r"卖(?:掉)?了\s*" + _NUMBER + r"\s*贝[了啦]?$", plain):
                    continue
            parts.append(part)
        if parts:
            tail = re.search(r"[。！!；;\n]+$", sentence)
            if tail and parts[-1].endswith(("，", ",")):
                parts[-1] = parts[-1].rstrip("，,") + tail[0]
            kept.extend(parts)
    result = "".join(kept).strip("，, \n")
    return text if _compact(result) == _compact(text) else result
