"""Remove stale wearing phrases from a single frame, never from the person's record."""
import json
import re

from . import portrait_traits as traits


# Deliberately exclude accessories. Match the item at the verb, not arbitrary text
# between a verb and a later item (e.g. a coat being carried or a scarf on a sofa).
_KIND = re.compile(
    r"羽绒服|棉服|棉袄|大衣|外套|外搭|夹克|风衣|雨衣|斗篷|披风|睡衣|睡袍|毛衣|羊毛衫|针织衫|"
    r"开衫|卫衣|衬衫|衬衣|棉衣|上衣|背心|西装|校服|制服|礼服|汉服|泳装|套装|短袖|长袖|"
    r"T恤|褙子|襦裙|百[迭叠褶]裙|鱼尾裙|连衣裙|半身裙|长裙|短裙|裙子?|牛仔裤|阔腿裤|长裤|短裤|裤子?")
_ITEM = re.compile(
    r"(?!的)(?:一[件身条套])?(?:格子|条纹|格纹|碎花|纯棉|棉布|棉质|羊绒|羊毛|针织|粗针|加厚|宽松|轻薄|修身|连帽|"
    r"卡其色|燕麦色|灯芯绒|翻领|圆领|长款|短款|厚实|海军蓝|蓬蓬|绒面|加绒|[长短](?=褙子|棉服)|"
    r"[的旧新厚薄深浅淡明亮藏酒雾奶米姜天海靛橘橙黄褐棕咖黑白灰红粉绿青蓝紫银金色]){0,16}"
    r"(?:" + _KIND.pattern + ")")
_JOIN = re.compile(r"搭配|配着?|和|与|、")
_PIECES = re.compile(r"[，,。；;、]|搭配|配着|和|与")
_COLOR = re.compile(r"燕麦|卡其|[橙黄褐棕黑白灰红粉绿青蓝紫]")
_SCARF = re.compile(r"(?P<worn>(?:围着|戴着)(?:一条)?)?"
                    r"(?P<item>(?:燕麦色|卡其色|[深浅]?[橙黄褐棕黑白灰红粉绿青蓝紫]色?)"
                    r"(?:粗针织|针织|羊绒|羊毛|毛线)?围巾)")
_USUAL = re.compile(
    r"(?:(?:平时|平日|通常|总是|经常|常常|日常|常|习惯|喜欢|爱)(?:身穿|穿着?|披着)|常服(?:是|为)?|身穿|身着|穿着"
    r"|(?<=女孩|男孩|少女|少年)穿)")
_WORN = re.compile(
    r"(?:本人)?(?:此刻|现在|正)?(?:身上|上身|下身|里面|外面|里头|外头|内搭|外搭)?"
    r"(?:穿着|穿了|穿的是|身穿|身着|披着|裹着|套着|穿(?!上))"
    r"|(?:身上|上身|下身|里面|外面|里头|外头|内搭|外搭)(?:是|为)")
_GROUP = re.compile(r"合影|合照|同框|两人|二人|双人|一起|并肩|她们|他们")
_SELF = re.compile(r"陈?听澜")
_SOLO = re.compile(r"一个人|独自|独照|单人")
_OTHER = re.compile(r"路人|旁人|另一[位人个]|别人|朋友|店员|男孩|女孩|小孩|玩偶|娃娃|模特|小猫|小狗")
_DIRECTIVE = re.compile(r"(?:让|给|请|帮|要求|指定|希望|想看|别让|不许)(?:鱼友)?$")

# A loan requires a wearing verb, an owner and an item. Only controlled clothing
# tokens may be projected into the anonymous review, never text between them.
_LOAN = re.compile(
    r"(?:借穿|试穿|试试|穿上|穿着|穿的是|身穿|身着|穿|换上|换穿|套上)(?:了|一下)?"
    r"(?:陈?听澜|你)(?:借给[她他它]的|的|(?=[那这一][件套身条]))"
    r"(?P<which>[那这]一?[件套身条]|一[件套身条])?")
_TONE = r"(?:(?:雾蓝|天蓝|灰粉|蓝白|藏蓝|米白|浅棕|深蓝|[浅深淡]?[黑白蓝红粉黄绿灰紫棕青])色?)?"
_SKIRT = r"(?:襦裙|百[迭叠褶]裙|鱼尾裙|连衣裙|半身裙|[长短]裙|裙子?)"
LOAN_ITEM = re.compile(
    _TONE + r"(?:绒面|加绒|棉布|针织|格子|碎花|羊毛|绒边)?"
    r"(?:[长短]?褙子|外搭|外套|大衣|夹克|棉服|棉袄|羽绒服|毛衣|卫衣|衬衫|睡衣|汉服|礼服|套装|牛仔裤|长裤|短裤|"
    + _SKIRT + r")")
_LOWER = re.compile(
    r"(?P<trim>[，,]" + _TONE + r"(?:绒边|绒毛滚边|滚边)(?P<contact>贴着(?:下巴|脸颊|脖子|手腕|手背|手))?)?"
    r"[，,、](?:下面|下身|下装|搭配|配)?(?:是|穿着)?"
    r"(?P<skirt>" + _TONE + _SKIRT + r")(?=[，,。；;！？!?\n]|$)")
_DECLINE = re.compile(r"(?:不要|别|不用|不必|取消|不想|没有|不是|没|未|不)(?!出镜|入镜|露脸|同框)[^，。；\n]{0,10}$")


def _loan_spans(text):
    """Keep offsets for draft cleanup. A trim or nearby prop is not an extra garment."""
    for match in _LOAN.finditer(text):
        end = match.end()
        item = LOAN_ITEM.match(text, end)
        terms = ()
        preserve = ""
        if item:
            end = item.end()
            if text.startswith(("的玩偶", "的娃娃", "的照片", "图案"), end):
                continue
            terms = (item[0],)
            if item[0].endswith("褙子") and (lower := _LOWER.match(text, end)):
                terms += (lower["skirt"],)
                if lower["contact"]:
                    preserve = lower["trim"]
                end = lower.end()
        elif not (match["which"] or text.startswith(("衣服", "衣裳", "衣物", "穿搭", "服装"), end)):
            continue
        yield match, end, terms, preserve


def loans(text):
    """Only the two garment terms can reach the review. Keep actions in the draft."""
    for match, end, terms, _ in _loan_spans(text):
        yield match, end, terms


def loan_wearer(index, match):
    before = re.split(r"[，,。；;！？!?\n]", match.string[:match.start()])[-1]
    if _DECLINE.search(before) or re.search(r"照片里|画中|海报|玩偶|娃娃", before):
        return None
    clause = before + match[0]
    for n, a, b in index.mentions(clause):
        if b > len(before) or not re.fullmatch(r"(?:本人|正|正在|刚|已经|身上|这次|现在)*", before[b:]):
            continue
        if clause[a] == "#" and a and not before[:a].endswith("鱼友"):
            continue  # An unmatched name followed by a known number cannot be rebound.
        if traits.in_frame(clause, a, b) and not before[:a].endswith(("和", "与", "跟", "、")):
            return n
    if len(index.people) == 1 and before.endswith(("她", "他", "它")):
        return next(iter(index.people))


def verified(row):
    if row.get("本轮借穿") is True:
        return ""
    live = row.get("本次查到的衣饰")
    value = live.get("穿着") if isinstance(live, dict) else None
    if not isinstance(value, str) or re.search(r"未能?核实|未知|不详|未确认|未设置|未填写|^暂无$|^无$", value):
        return ""
    return traits.card_text(value, 260)


def _items(text, start):
    """Return contiguous clothes only. A connector before an action belongs to that action."""
    match = _ITEM.match(text, start)
    while match:
        yield match
        join = _JOIN.match(text, match.end())
        match = _ITEM.match(text, join.end()) if join else None


def without_usual(text):
    """Keep the other half of e.g. '茶色短发的女孩平时穿酒红色大衣'."""
    if not _USUAL.search(text):
        return text
    kept = []
    changed = False
    for part in re.split(r"[，,；;。]", text):
        pos = 0
        chunks = []
        for verb in _USUAL.finditer(part):
            items = list(_items(part, verb.end()))
            if not items or part.startswith(("的玩偶", "的娃娃", "的模特"), items[-1].end()):
                continue
            changed = True
            chunks.append(part[pos:verb.start()])
            pos = items[-1].end()
            if not verb.start() and part.startswith("的", pos):
                pos += 1
        if clean := ("".join(chunks) + part[pos:]).strip():
            kept.append(clean)
    return "，".join(kept) if changed else text


def _different_color(item, live):
    colors = set(_COLOR.findall(item))
    actual = set(_COLOR.findall(live))
    return bool(colors and actual and colors.isdisjoint(actual))


def _conflicts(item, live):
    # A scarf's colour is not evidence for a sweater of the same colour.
    kind = _KIND.search(item)[0]
    if kind not in live and live not in item:
        return True
    same = [s for s in _PIECES.split(live) if kind in s]
    return len(same) == 1 and _different_color(item, same[0])


def _verified_scarf(row, live):
    """Accept one unambiguous wearable, never a held object or a negative statement."""
    accessories = row["本次查到的衣饰"].get("配饰")
    if isinstance(accessories, str):
        live += "；" + traits.card_text(accessories, 260)
    found = set()
    # A qualifier such as 手里拿着 or 摘下 governs the whole coordinated
    # phrase. Never split it at 和, 与 or 、 to recover a bare scarf.
    for field in re.split(r"[。；;]", live):
        for clause in re.split(r"[，,]", field):
            if "围巾" not in clause:
                continue
            match = _SCARF.fullmatch(clause.strip())
            if not match or (not match["worn"] and clause != field):
                return ""
            found.add(match["item"])
    return next(iter(found)) if len(found) == 1 else ""


def _clean(part, start, live, continuation, scarf):
    if scarf and (match := _SCARF.fullmatch(part, start)) and match["worn"]:
        if _different_color(match["item"], scarf):
            return part[:match.start("item")] + scarf, False
    # "里面是毛衣" can also describe the contents of a box.
    if not continuation and part.startswith(("里面是", "外面是", "里头是", "外头是"), start):
        return part, False
    verb = _WORN.match(part, start)
    if not verb and not continuation:
        return part, False
    items = list(_items(part, verb.end() if verb else start))
    if not items:
        return part, False
    tail = part[items[-1].end():]
    if (not verb and tail.strip()) or tail.startswith(("的", "图案", "造型", "玩偶", "要拍", "特写", "别改")):
        return part, False
    keep = [m for m in items if not _conflicts(m[0], live)]
    if len(keep) == len(items):
        return part, not tail.strip()
    if keep:
        first = part[start:verb.end()] if verb else ""
        replacement = first + "和".join(m[0] for m in keep)
    else:
        replacement = ""
        tail = re.sub(r"^(?:并且|并|、|和(?=戴|围))", "", tail)
    return part[:start] + replacement + tail, not tail.strip()


def reconcile_draft(text: str, peer_text: str, *, photographer_only=False) -> str:
    """Use only this shot's structured cast. The guidance already carries the verified outfit."""
    if not text or not isinstance(peer_text, str) or "{" not in peer_text:
        return text
    try:
        packet = json.loads(peer_text[peer_text.index("{"):])
    except (ValueError, RecursionError):
        return text
    if not isinstance(packet, dict) or packet.get("场景类型") != "当下场景":
        return text
    rows = packet.get("出镜鱼友")
    if not isinstance(rows, list) or not rows:
        return text
    people, outfits, scarves = {}, {}, {}
    for row in rows:
        role = row.get("角色") if isinstance(row, dict) else None
        tag = traits.CARD_HEADER.fullmatch(role) if isinstance(role, str) else None
        if not tag or tag[2] in people:
            return text
        people[tag[2]] = {"name": tag[1]}
        live = verified(row)
        if _KIND.search(live):
            outfits[tag[2]] = live
            scarves[tag[2]] = _verified_scarf(row, live)
    if not outfits:
        return text
    index = traits.Index(people)
    prefix, marker, action = text.partition("动作与场景：")
    if not marker:
        prefix, action = "", text
    # A verified outfit survives on this role only if the loan is not active,
    # e.g. after a new request to use the person's actual wardrobe instead.
    for match, end, terms, preserve in reversed(list(_loan_spans(action))):
        live = outfits.get(loan_wearer(index, match))
        if live and terms and any(_conflicts(item, live) for item in terms):
            action = action[:match.start()] + preserve + action[end:]
    solo = len(people) == 1 and not _GROUP.search(action) and (photographer_only or bool(_SOLO.search(action)))
    active = next(iter(outfits)) if solo and photographer_only else None
    continuation = False
    result = []
    for match in re.finditer(r"([^，,；;。！？\n]+)([，,；;。！？\n]*)", action):
        part, sep = match.groups()
        names = list(index.mentions(part))
        if names:
            active, continuation = None, False
            # Work backwards to keep the original name offsets. "甲和乙穿着" is
            # ambiguous, but "甲穿着…和乙穿着…" has two explicit wearers.
            for number, left, start in reversed(names):
                before = part[:left]
                if (number not in outfits or not traits.in_frame(part, left, start)
                        or _DIRECTIVE.search(before)
                        or (before.endswith(("和", "跟", "与", "、")) and not _WORN.search(before))):
                    continue
                part, layer = _clean(part, start, outfits[number], False, scarves[number])
                if len(names) == 1 and not (_SELF.search(part) or _GROUP.search(part) or _OTHER.search(part)):
                    active, continuation = number, layer
        elif _SELF.search(part) or _OTHER.search(part) or "#" in part or _GROUP.search(part):
            active, continuation = None, False
        elif active:
            start = 1 if solo and part.startswith(("她", "他", "它")) else 0
            part, continuation = _clean(part, start, outfits[active], continuation, scarves[active])
            if not continuation and not solo:
                active = None
        if part:
            result.append(part + sep)
        elif result and sep not in ("，", ","):
            result[-1] = result[-1].rstrip("，,") + sep
        if sep not in ("，", ","):
            active, continuation = None, False
    return prefix + marker + "".join(result)
