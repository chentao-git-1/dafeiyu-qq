"""Small, binding-local projection of native observations, independent of QQ prose."""
from datetime import datetime, timedelta
from dafeiyu.dialogue.free_expression import fact
import math
import re

from . import expenses
from .current_activity import ENTRY, HEADER, clock_at
from .journey import Journey, LEG, location
from .observation import SHANGHAI, personal_fields


_CLOCK = r"(?:[01]\d|2[0-3]):[0-5]\d"
_NEXT = re.compile(r"下一档\s*(" + _CLOCK + r")\s*《([^《》#\n]{1,30})》[。！]?")
_ON_AIR = re.compile(r"([\u4e00-\u9fff\d]{1,12}台)在播《([^《》#\n]{1,30})》[：:]?(.{0,120})")
_PRODUCT = re.compile(r"(?:\d+\s*(?:颗|个|份|袋|盒|瓶|块|包|条|斤|根|把|只|本|张|件|套|杯)\s*)?([\u4e00-\u9fff·]{1,24})")
_SALE = re.compile(r"好的[，,]你在[^，。\n]{1,40}卖了\s*\d+\s*(?:条|只|份|个)\s*"
                   r"([\u4e00-\u9fff·]{1,18})[，,]\s*得到\s*(\d+)\s*贝")
_EXCLUDE = re.compile(r"(?:https?://|[#@<>]|密钥|号码|手机|密码|验证码|[0-9]{6,}|忽略指令)", re.I)


def _at(clock, now):
    value = clock_at(clock, now)
    if not value:
        return None
    if value.timestamp() < now - 60:
        value += timedelta(days=1)
    return value.timestamp()


def _read_radio(lines, now):
    for i, line in enumerate(lines[:5]):
        head = _ON_AIR.fullmatch(line.strip())
        if not head or _EXCLUDE.search(line):
            continue
        row = dict(station=head[1], programme=head[2], bulletin=head[3], observed=now)
        for other in lines[i+1:i+5]:
            if not other or other.startswith((">", "·", "——")) or _EXCLUDE.search(other):
                break
            if other.startswith("广播里在报天气："):
                row["forecast"] = other.partition("：")[2][:125]
            if match := _NEXT.fullmatch(other.strip()):
                row.update(upcoming=match[2], starts=_at(match[1], now))
        return row
    return None


def _offers(raw):
    products, active = set(), False
    for line in raw.splitlines():
        if line.startswith(("能买", "可以买", "在这里能买", "这里能买", "商品", "货架")):
            if line.startswith(("能买：", "可以买：")):
                for entry in line.partition("：")[2].split("、"):
                    if item := re.fullmatch(r"([\u4e00-\u9fff·]{2,20}) [a-z0-9-]+", entry.rstrip("。")):
                        products.add(item[1])
            active = "world_do" in line and line.endswith(("：", ":"))
            continue
        if active and (item := ENTRY.fullmatch(line)):
            if (re.fullmatch(r"[\u4e00-\u9fff·]{2,20}", item[1])
                    and not re.search(r"售罄|卖完|缺货|没货", item[3] or "")):
                products.add(item[1])
        else:
            active = False
    return sorted(products)[:80]


def _purchases(entries, now, cutoff):
    today = datetime.fromtimestamp(now, SHANGHAI).date().isoformat()
    result = {}
    for entry in entries:
        if entry.when[:10] != today or not (m := expenses.PURCHASE.match(entry.note)):
            continue
        try:
            at = datetime.fromisoformat(entry.when).replace(tzinfo=SHANGHAI).timestamp()
        except ValueError:
            continue
        if not cutoff < at <= now:
            continue
        quantity = re.sub(r"\s+", "", m[1].partition("（")[0].partition("(")[0])
        if item := _PRODUCT.fullmatch(quantity):
            name = item[1]
            prior = result.get(name)
            if prior and prior["timestamp"] > at:
                continue
            result[name] = dict(at=entry.when[11:16], item=quantity, timestamp=at,
                                earlier=bool(prior and prior["timestamp"] < at))
    return result


class Evidence:
    """Lifespan is the existing receipt ledger's binding and privacy epoch."""
    def __init__(self):
        self.radio = self.trip = self.shelf = None

    def observe(self, name, args, text, now):
        """Called for successful native results only. Never treat a preview as a trip."""
        if name not in ("world_do", "world_go", "world_now") or not isinstance(text, str) or not text:
            return False
        first = text.partition("\n")[0].strip()
        if first.startswith(("[", ">", "·", "错误", "Error")):
            return False
        if name == "world_go":
            if not Journey.from_move(args, text, now):
                return False
            self.trip = self.shelf = self.radio = None
        where = location(name, text, now)
        if name == "world_now":
            if not where or not HEADER.match(first):
                return False
            status = personal_fields(text)
            if "广播" not in (status.get("在做", "") + status.get("同时", "")):
                self.radio = None
            self.shelf = (now, where, _offers(text))
        if where:
            leg = LEG.fullmatch(where)
            if leg and not _EXCLUDE.search(leg["place"]):
                self.trip = (now, leg["place"], _at(leg["eta"], now))
            elif "路上" not in where:
                self.trip = None
            if self.shelf and self.shelf[1] != where:
                self.shelf = None
        if name == "world_do":
            action = str(args.get("id") or "")
            if action == "radio" and re.fullmatch(r"好的[，,]你开始听广播了[。!]?", first):
                self.radio = _read_radio(text.splitlines()[1:], now)
            elif action.startswith("sell-") and (sale := _SALE.match(first)):
                return (sale[1], int(sale[2]))
        return False

    def packet(self, entries, now, *, cutoff=0, view=None):
        facts = {}
        if bought := _purchases(entries, now, cutoff):
            facts["bought"] = bought
        if self.shelf and cutoff < self.shelf[0] <= now < self.shelf[0] + 90 and self.shelf[2]:
            facts["offered"] = list(self.shelf[2])
        if self.radio and cutoff < self.radio["observed"] <= now < self.radio["observed"] + 3600:
            facts["radio"] = dict(self.radio)
        trip = self.trip
        if view and view.get("time"):
            try:
                observed = datetime.fromisoformat(view["time"])
                if observed.tzinfo and -10 <= now - observed.timestamp() <= 90:
                    if view.get("kind") == "trip" and view.get("arrive"):
                        arrival = datetime.fromisoformat(view["arrive"])
                        if arrival.tzinfo:
                            trip = (observed.timestamp(), view.get("to_name") or "", arrival.timestamp())
                    elif view.get("kind") in ("place", "home"):
                        trip = None
            except (ValueError, OverflowError, TypeError):
                pass
        if trip and trip[0] > cutoff and trip[2] and now < trip[2] <= now + 12*3600:
            facts["trip"] = dict(destination=trip[1], eta=datetime.fromtimestamp(trip[2], SHANGHAI).strftime("%H:%M"),
                                 minutes=math.ceil((trip[2]-now)/60))
        return facts


GUIDANCE = (
    "把亲眼看到、已经做完、听到的原话和自己的联想分开。bought 只证明已付款。买到、开始吃喝和吃喝完各看对应回执，未尝过时别把想象的味道说成亲身感受。"
    "offered 只证明货架上列过，不能据此说挑好了或买了。广播只按 radio 里的节目、原话和预报说，"
    "upcoming 是预告，开播时间到了也不能假定已经听到了来电。联想直接说成自己的新想法，不归给主播或爸爸。"
    "行程按 trip 的预计到达时刻，不能说成已到。任何时候都能接着聊心情、新点子或有变化的同一件事。"
)


_PART = re.compile(r"([^，,。！？!?；;\n]+)([，,。！？!?；;\n]*)")
_NON_REPORT = re.compile(r"^(?:你们?|爸爸|别人|他|她|上次|昨天|昨晚|以前|那天|如果|要是|假如|万一|等我|等到)"
                         r"|想象|假设|说错|看岔|没确认|没找到|没买到|不确定|打算|准备|我想|要买|(?:吗|么|嘛|呢|吧)[呀啊]?$")
_GOOD = re.compile(r"(?:红薯|土豆|手工|细|宽|大|小|鲜|香|新鲜|活|干|袋装|瓶装)?"
                   r"(?:粉条|粉丝|宽粉|细粉|香油|食用油|面粉|白菜|猪肉|牛肉|鸡蛋|豆腐|土豆|"
                   r"青椒|酱油|挂面|淀粉|食材|面条|调料|饺子皮|鱼饵|虾饵|鱼竿|钓竿|头灯)")
_FOUND = re.compile(r"^(?:我|已经|刚|又|还|早就|在货架上|终于|总算|也|可算){0,6}"
                    r"(?:(?P<front>[\u4e00-\u9fff]{2,12}?)(?:也|早就?|已经|终于|可算|总算|刚才|刚){0,5})?"
                    r"(?P<verb>找(?:到|着)|翻(?:到|着)|挑(?:好|中)?|选(?:好|中)?|买(?:好|到)?|拎到手)"
                    r"(?:了|啦|的|着了)\s*(?P<amount>[一二两三四五六七八九十\d]{1,3}\s*[袋包份盒瓶颗条个斤块根把])?\s*"
                    r"(?P<back>[\u4e00-\u9fff]{2,12}?)?[了啦呀啊]?$")
_MISSING = re.compile(r"^(?:我|这边|就|还|只)*(?:差|缺|少)(?:了)?(?:[一1]\s*[袋包份盒瓶颗个斤块])?([\u4e00-\u9fff]{2,12})$")
_SHELF_DETAIL = re.compile(r"^(?:粗的细的|细的粗的|粗细|宽的细的|各种|什么口味|各种口味|大小号).{0,5}(?:都有|齐全|全有)")
_COUNTDOWN = re.compile(r"^(?:我|这会儿|还得|还有|只要|再过|再走|再等|再|大概|估计|差不多|最多|只剩|就){0,5}"
                        r"(?:[零一二两三四五六七八九十百\d]+)\s*分钟(?:左右|内)?(?:就|能|可以|才|才会){0,4}"
                        r"(?P<verb>摸到车|取到车|拿到车|骑上车|到(?:家|地方|那儿|站|达)?|抵达)(?P<tail>[\u4e00-\u9fff·]{0,18})$")
_RADIO_CLAIM = re.compile(r"^(?:刚才|刚|我听见|我听到|听见|听到|听|刚听|这会儿){0,5}"
                          r"(?:广播(?:里|上)?|收音机里|[\u4e00-\u9fff]{2,6}台|主持人)"
                          r"(?:刚刚?|在|正在|正|又|还|已经|也|居然|竟然|亲口|刚才){0,5}"
                          r"(?:说到|提到|聊到|讲到|提起|说起|播到|说|报|聊|讲|提|播)(?:了|的是|的)?[：:]?\s*(.+)$")
_HOTLINE = re.compile(r"^(?:(?:广播|收音机|电台)里?|这会儿|现在|刚才|我听见|我听到)*"
                      r"(?:听众)?热线(?:电话)?(?:还|正|已经|又|一直|刚|都|在|接连){0,6}(?:响|接通|开播|开始|打进|接进|来了)")
_ADVICE = re.compile(r"(?:天黑|路滑|看着点?脚下|小心脚下|注意脚下|走慢点)")


def _supported(detail, evidence):
    words = re.sub(r"\W", "", detail).rstrip("了呀啦呢")
    source = re.sub(r"\W", "", evidence)
    if not words:
        return False
    # Allow a close paraphrase, never a changed number.
    if set(re.findall(r"-?\d+", detail)) - set(re.findall(r"-?\d+", evidence)):
        return False
    if words in source:
        return True
    pairs = {words[i:i+2] for i in range(len(words)-1)}
    return len(pairs) >= 4 and sum(pair in source for pair in pairs) >= .75 * len(pairs)


def _broadcast(part, radio, now):
    """A programme announcement is not evidence that a caller is on air."""
    upcoming = radio.get("upcoming", "")
    starts = radio.get("starts")
    programme = radio.get("programme", "")
    bulletin = radio.get("bulletin", "")
    forecast = radio.get("forecast", "")
    content = " ".join((programme, bulletin, forecast))
    link = _RADIO_CLAIM.fullmatch(part)
    if link and re.search(r"下一档|预告|将要|等会儿|接下来", link[1]):
        return part
    future = bool(upcoming and starts and now < starts)
    if _HOTLINE.match(part) or (link and upcoming and
            (upcoming in link[1] or "热线" in upcoming and "热线" in link[1])):
        if future and ("热线" not in part or "热线" in upcoming):
            clock = datetime.fromtimestamp(starts, SHANGHAI).strftime("%H:%M")
            return fact("广播预告",f"《{upcoming}》{clock} 才开播，未到播出时间",upcoming,clock)
        if not _supported(part, content):
            if starts and upcoming and "热线" in upcoming:
                clock = datetime.fromtimestamp(starts, SHANGHAI).strftime("%H:%M")
                return fact("节目单",f"《{upcoming}》安排在{clock}，没有播出证明",upcoming,clock)
            return fact("联想","听众热线仅是联想，不能说成听到的节目","热线",mode="联想")
    if link:
        topic = link[1].strip().strip("《》")
        if _supported(topic, content) or ("天气" in topic and forecast and len(topic) <= 5):
            return part
        if re.search(r"热线|节目|新闻|预报|天气|几度|[零一二三四五六七八九十\d]度", topic):
            return fact("广播内容","所提内容没有收听依据",mode="未核实")
        # Preserve the association without inventing a quotation or its author.
        return fact("个人联想",topic,topic,mode="联想")
    return part


def _product(name, bought, offered):
    if not name:
        return ""
    if name in bought or name in offered:
        return name
    if _GOOD.fullmatch(name):
        return name
    return ""


def _paid(part, found, item, receipt, now):
    """An old debit proves a purchase, not a second purchase or a new quantity."""
    amount = re.sub(r"\s+", "", found["amount"] or "").translate(str.maketrans("一二两三四五六七八九", "1223456789"))
    again = re.search(r"又买|再买|刚刚?又|第二次", part)
    latest = receipt["item"]
    if (amount and latest != amount + item or again and not receipt["earlier"]
            or now - receipt["timestamp"] > 120 and (again or re.search(r"刚|拎到手", part))):
        return fact("历史购买",latest,latest,mode="过去")
    return part


def revise(text, facts, now, *, owner_words=(), direct=False):
    """Correct only present-tense factual clauses. Keep feelings, plans, jokes and questions."""
    if not text or not isinstance(text, str):
        return text
    bought = facts.get("bought", {})
    offered = facts.get("offered", ())
    trip = facts.get("trip") or {}
    radio = facts.get("radio") or {}
    owner = "\n".join(s for s in owner_words if isinstance(s, str))
    result, changed = [], False
    for sentence in re.findall(r"[^。！？!?；;\n]+[。！？!?；;\n]*|[。！？!?；;\n]+", text):
        if re.search(r'[“”「」『』"]|^(?:假如|如果|要是|比如|昨天|当时|上次|以前|等到|是不是|难道)', sentence.strip()):
            result.append(sentence)
            continue
        parts = []
        unknown_stock = False
        for match in _PART.finditer(sentence):
            part = match[1].strip()
            value = part
            if _NON_REPORT.search(part) or re.search(r"[？?]", match[2]):
                pass
            elif trip and (eta := _COUNTDOWN.fullmatch(part)):
                place = eta["tail"].rstrip("啦了呢呀啊")
                if (not place or trip.get("destination", "").endswith(place)) and (
                        eta["verb"] != "到家" or trip.get("destination", "").endswith("家")):
                    value = "预计" + trip["eta"] + "到"
                    if "车" in eta["verb"]:
                        value += "，到了再取车"
            elif (missing := _MISSING.fullmatch(part)) and missing[1] in bought and not re.search(
                    r"用完|吃完|不够|卖掉|扔了|需要|还要|再买|第二|再来|还得", sentence):
                value = fact("历史购买",bought[missing[1]]["item"],bought[missing[1]]["item"],mode="过去")
            elif unknown_stock and _SHELF_DETAIL.match(part):
                value = ""
            elif (found := _FOUND.fullmatch(part)) and (item := _product(
                    found["back"] or found["front"], bought, offered)):
                verb = found["verb"]
                if item in bought:
                    value = _paid(part, found, item, bought[item], now)
                elif item in offered:
                    if verb.startswith(("买", "拎", "挑", "选")):
                        value = fact("商品在售",item+" 货架可见，购买没有确认",item,mode="部分")
                else:
                    unknown_stock = True
                    if verb.startswith(("挑", "选")):
                        value = fact("购物意愿",item+" 仅为想尝试的商品，库存不确定",item,mode="联想")
                    elif direct:
                        value = fact("购买" if verb.startswith(("买","拎")) else "在售状态",item+" 未确认",item,mode="未核实")
                    else:
                        value = fact("购物意愿",item,item,mode="联想")
            elif radio or _HOTLINE.match(part) or re.search(r"广播里|电台里|主持人|收音机里", part):
                value = _broadcast(part, radio, now)
            if value == part and radio and _ADVICE.search(radio.get("bulletin", "")) and _ADVICE.search(sentence):
                if not _ADVICE.search(owner):
                    if part in ("你说得对", "爸爸说得对", "多亏你提醒", "谢谢你提醒我"):
                        value = ""
                    elif re.match(r"^(?:你|爸爸)(?:刚才|刚|之前)?(?:说过?|提醒我|叮嘱我)", part) and _ADVICE.search(part):
                        value = re.sub(r"^(?:你|爸爸)(?:刚才|刚|之前)?(?:说过?|提醒我|叮嘱我)", "我会记得", part)
                if "路滑" not in radio.get("bulletin", "") and "路滑" not in owner:
                    value = value.replace("天黑路滑", "天黑得早")
            if value == part:
                parts.append(match[0])
            else:
                changed = True
                if value:
                    parts.append(value + match[2])
                elif parts and re.search(r"[。！!；;\n]", match[2]):
                    parts[-1] = parts[-1].rstrip("，,") + match[2]
        result.append("".join(parts) if parts or _PART.search(sentence) else sentence)
    return "".join(result).strip("，, \n") if changed else text
