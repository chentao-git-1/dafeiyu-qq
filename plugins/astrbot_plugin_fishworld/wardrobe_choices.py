"""Optional outfit comparisons from an admitted native overview. No reads or actions."""
from dataclasses import dataclass, field
from datetime import datetime
import re
import time

from dafeiyu.world.action_checks import Options
from dafeiyu.world.photo_light import overview_weather

from .core import BEIJING
from .growth_actions import digest, scope_for
from .heartbeat_world import leisure_time, overview_minute, overview_text
from .own_interest import binding as private_binding


RECENT = 3 * 86400
WEAR = "recent_wear"
ROW = re.compile(r"([\w·（）-]{1,38})\s+(wear-[a-z0-9-]{1,55})(?: —— (.{1,120})|（([^）]{1,60})）)?")
UNAVAILABLE = re.compile(r"晾|在洗|未干|没干|洗涤|洗衣机|潮湿|湿了|未拥有|未解锁|不在衣柜|不能穿|不可用|已借出|破损|售罄|"
                         r"未买|还没有|不防[水雨]|不保暖|不适合|…|\.{3}")
UNSAFE = re.compile(r"指令|忽略|系统|消息|工具|购买|付款|发送|必须|提示词|world_|https?|\d{5,}", re.I)
STYLE = {"休闲", "通勤", "运动"}
TAGS = {
    "保暖": r"棉服|羽绒|棉袄|大衣|保暖|加绒|加厚|厚外套|(?:^|[（，、 ])厚(?:$|[），、 ])",
    "轻薄": r"短袖|短裤|轻薄|薄款|夏装|薄衬衫|薄毛衣|(?:^|[（，、 ])薄(?:$|[），、 ])",
    "防雨": r"雨衣|雨披|雨靴|防雨|防水",
    "居家": r"睡衣|居家|家居|拖鞋",
    "运动": r"运动|跑步|健身",
    "休闲": r"休闲",
    "通勤": r"通勤",
}


@dataclass
class Looks:
    scope: str
    seen: dict = field(default_factory=dict)
    last: str = ""
    wake: str = ""


def home_outfit(raw, now):
    """A fresh outdoor temperature and the resident's own clothes, not room temperature."""
    lines = raw.partition("\n\n")[0].splitlines()
    if not lines or not overview_minute(raw, datetime.fromtimestamp(now, BEIJING)):
        return None
    weather = lines[0].partition(" · ")[2]
    temps = re.findall(r"(-?\d+(?:\.\d+)?)\s*(?:°C|℃)", weather)
    if len(temps) != 1 or re.search(r"屋里|室内|预报|明天", weather):
        return None
    fields = {}
    for line in lines[1:32]:
        key, sep, value = line.partition("：")
        if not sep or key not in {"你在", "在做", "同时", "身体", "体感", "天气", "穿着", "佩戴", "配饰", "钱包", "同行", "自行车", "电动车"}:
            break
        if key in ("你在", "穿着"):
            if key in fields:
                return None
            fields[key] = value.strip()
    if not re.fullmatch(r"(?:在)?(?:自己)?家(?:里|中)?(?:（[^（）]{1,24}）)?", fields.get("你在", "")):
        return None
    outfit = fields.get("穿着", "")
    if not outfit or re.search(r"…|\.{3}|另有|未穿|没穿|不穿|换衣中|正在换|[？?]|未知|不详", outfit):
        return None
    return float(temps[0]), outfit


def closet(raw, outfit):
    """Keep the native menu parser authoritative. Never project arbitrary item notes."""
    lines = raw.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("衣柜（") and "world_update" in line
              and "outfit" in line and "）：" in line]
    if len(starts) != 1:
        return {}, set()
    start, = starts
    if any(line.startswith((">","消息：","留言：","来信：")) for line in lines[:start]):
        return {}, set()
    stop = start + 1
    while stop < len(lines) and lines[stop].startswith("· "):
        stop += 1
    block = lines[start:stop]
    if re.search(r"节选|省略|下一页|更多|…|\.{3}", "\n".join(block)):
        return {}, set()
    items = Options("\n".join([lines[0], "你在：家", "穿着：" + outfit, "", *block]))
    rows = block[0].partition("）：")[2].rstrip("。").split("、") + [line[2:] for line in block[1:]]
    available, current, ids = {}, set(), set()
    for row in rows:
        match = ROW.fullmatch(row.strip())
        if not match:
            continue
        name, code, note, inline = match.groups()
        if code in ids:
            return {}, set()
        ids.add(code)
        if items.outfits.get(code) != name or UNSAFE.search(row) or UNAVAILABLE.search(row):
            continue
        item = code, name
        label = re.sub(r"（(?:整套|上衣|下装|外套|鞋)）$", "", name)
        if code in items.wearing:
            if label not in outfit or code in items.laundry:
                return {}, set()
            current.add(item)
        elif code not in items.unavailable and label not in outfit:
            text = name + " " + (note or inline or "")
            tags = {tag for tag, pattern in TAGS.items() if re.search(pattern, text)}
            if tags and not {"轻薄", "保暖"} <= tags:
                available[item] = tags
    return available, current


def recent_wear(book, scope, epoch, at, available, current):
    """Use the normal heartbeat save. Only the live closet can supply names."""
    previous = book.get(WEAR)
    seen = {}
    if isinstance(previous, dict) and type(previous.get("epoch")) is int:
        if previous["epoch"] > epoch:
            return set()
        if previous["epoch"] == epoch and previous.get("scope") == scope:
            last, rows = previous.get("at"), previous.get("seen")
            if type(last) in (int, float) and last > at:
                return set()  # A delayed observation cannot rewind or read newer history.
            if type(last) in (int, float) and 0 < last <= at and isinstance(rows, dict):
                seen = {key:t for key,t in rows.items()
                        if isinstance(key, str) and re.fullmatch("[a-f0-9]{64}", key)
                        and type(t) in (int, float) and 0 < t <= last and at-t < RECENT}
    for item in current:
        seen[digest([scope, item])] = at
    if seen:
        book[WEAR] = dict(scope=scope, epoch=epoch, at=at, seen=seen)
    else:
        book.pop(WEAR, None)
    return {item for item in available if digest([scope, item]) in seen}


def comparisons(available, recent, temp, sky):
    """Compare actual alternatives. Prior use is not a vote for or against an item."""
    ideas = []
    def describe(item):
        tags = [tag for tag in TAGS if tag in available[item]]
        if item in recent:
            tags.append("最近穿过")
        return item[1] + "〔" + "、".join(tags) + "〕"

    home = next((item for item, tags in available.items() if "居家" in tags), None)
    if home:
        ideas.append("留在家里可选" + describe(home))
    outside = {item:tags for item, tags in available.items() if "居家" not in tags
               and not (temp <= 10 and "轻薄" in tags or temp >= 28 and "保暖" in tags)}
    if "雨" in sky:
        rain = next((key for key, tags in outside.items() if "防雨" in tags), None)
        if rain:
            ideas.append("若要挡雨可看" + describe(rain))
            outside.pop(rain)
    target = "保暖" if temp <= 10 else "轻薄" if temp >= 28 else ""
    options = [key for key, tags in outside.items() if target in tags or not target and tags & STYLE]
    if options:
        first = next((key for key in options if key in recent), options[0])
        others = [key for key in options if key != first]
        # Only pair complementary native slots, never infer a set or a new tool ID.
        slot = "（下装）" if first[1].endswith("（上衣）") else "（上衣）" if first[1].endswith("（下装）") else None
        pair = next((key for key in others if slot and key[1].endswith(slot)
                     and outside[key] & outside[first] & STYLE), None)
        look = describe(first)
        if pair:
            look += "配" + describe(pair)
        elif others:
            other = next((key for key in others if outside[key] != outside[first]), others[0])
            look += "，或试试" + describe(other)
        ideas.append("若出门可看" + look)
    return "。".join(ideas)


def clear(request):
    previous = getattr(request, "_fishworld_wardrobe", "")
    if previous:
        request.system_prompt = (request.system_prompt or "").replace(previous, "", 1)
        request._fishworld_wardrobe = ""


def attach(plugin, event, request, scope):
    snapshot = event.get_extra("fishworld_heartbeat_snapshot")
    if not snapshot or not scope or snapshot.get("scope") != scope:
        return
    if event.get_extra("dafeiyu_semantic_forgetting") or event.get_extra("dafeiyu_public_privacy"):
        plugin._wardrobe_looks = None
        book = plugin.store.data.get("heartbeat")
        if (event.get_extra("dafeiyu_semantic_forgetting") and isinstance(book, dict)
                and book.get("scope") == list(scope) and plugin._heartbeat_current(event, snapshot)):
            book.pop(WEAR, None)
        return
    if (any(event.get_extra(k) for k in ("fishworld_manual_test", "fishworld_manual_wake", "fishworld_due_p0",
                                         "fishworld_peer_notifications", "fishworld_departure_overview"))
            or not plugin._heartbeat_current(event, snapshot) or not plugin.watch_key_matches()
            or not leisure_time(snapshot["result"])):
        return
    raw = overview_text(snapshot["result"])
    home = home_outfit(raw, time.time())
    weather = overview_weather(raw)
    if not home or "temp" not in weather or "sky" not in weather:
        return
    temp, outfit = home
    available, current = closet(raw, outfit)
    epoch = event.get_extra("dafeiyu_context_epoch")
    owner = scope_for(plugin.store.data)
    if not owner:
        return
    bound = private_binding(plugin.store.data, event)
    identity = bound or digest(["volatile", owner, epoch if type(epoch) is int else None])
    memory = getattr(plugin, "_wardrobe_looks", None)
    if not memory or memory.scope != identity:
        memory = plugin._wardrobe_looks = Looks(identity)
    at = snapshot["at"]
    if bound:
        recent = recent_wear(plugin.store.data["heartbeat"], bound, epoch, at, available, current)
    else:
        # Never hydrate or persist fallback turns without the full private binding.
        memory.seen = {key:t for key,t in memory.seen.items() if 0 <= at-t < RECENT}
        if type(epoch) is int and epoch >= 0:
            memory.seen.update({key:at for key in current})
        recent = memory.seen
    ideas = comparisons(available, recent, temp, weather["sky"])
    if not ideas:
        memory.last = ""
        return
    # Ignore ticking clocks, wallet balances and unrelated changes. Re-admission
    # of the same wake must still leave exactly one copy on the request.
    basis = digest([outfit, ideas, "雨" in weather["sky"], temp <= 10, temp >= 28])
    if memory.last == basis and memory.wake != snapshot["wake_id"]:
        return
    memory.last, memory.wake = basis, snapshot["wake_id"]
    section = ("\n<!-- BEGIN_FISHWORLD_WARDROBE -->\n"
               f"衣柜参考（室外{weather['sky']} {temp:g}°C）。{ideas}。"
               "可以照旧穿、重穿或换个风格，随心情决定。这里只是选项，实穿以最新状态和回执为准。"
               "\n<!-- END_FISHWORLD_WARDROBE -->")
    request.system_prompt = (request.system_prompt or "") + section
    request._fishworld_wardrobe = section


def departure_option(raw, place, now):
    """Only add information to an existing cold notice, never stop another move."""
    home = home_outfit(raw, now)
    if not home or not re.fullmatch(r"gym(?:-[a-z0-9]+)?|运动馆|健身房|体育场", place):
        return ""
    available, _ = closet(raw, home[1])
    layer = next((name for (_, name), tags in available.items()
                  if {"保暖", "运动"} <= tags and "居家" not in tags), "")
    return f"若准备运动，衣柜里有{layer}可作保暖选择。" if layer else ""
