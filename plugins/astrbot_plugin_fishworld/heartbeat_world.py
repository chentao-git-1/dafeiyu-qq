"""Read the bound fish's native overview before deciding whether to wake the model."""
import asyncio
import re
from datetime import datetime, timedelta
from itertools import zip_longest

from astrbot.api import logger
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.run_context import ContextWrapper

from .core import BEIJING

CLOCK = re.compile(r"(\d{2}-\d{2})\s+\S+\s+((?:[01]\d|2[0-3]):[0-5]\d)")
SLEEP = re.compile(r"(?:正在)?(?:上床睡觉|睡觉|睡眠|补觉|午睡|小睡|打个?盹)(?:中)?")
MESSAGE = re.compile(r"[^#\s（）]{1,20}#\d{1,12}（(?:消息|当面|留言)[，,]\s*"
                     r"(?:今天|昨天|前天|(?:\d{4}-)?\d\d-\d\d)\s+\d\d:\d\d(?:[，,]\s*[^（）]{1,60})?）[：:]")
MENU = re.compile(r"^[^>·（：\n]{1,50}（world_(?:do|go|update|find)\b[^）\n]*）[：:]$")
EXCERPT_NOTICE = "〔本轮 world_now 节选，未列出的菜单与消息仍可按需查看。〕"
EXCERPT_LIMIT = 3800
OVERVIEW_TIMEOUT = 10
COMFORTABLE = {"没感到饿", "不饿", "饱了", "有点饱", "精神不错", "精力充沛", "体感正合适"}
DISCOMFORT = re.compile(r"(?:体感|肚子)?(有点|很|非常)?([冷热饿累困冻])(?:([死坏])了?|了)?")


def parked_vehicles(raw):
    owned = set()
    for line in raw.splitlines()[1:32]:
        key, sep, value = line.partition("：")
        if not sep or key not in {"你在", "在做", "同时", "身体", "穿着", "配饰", "同行", "钱包", "电动车", "自行车"}:
            break
        if key in ("电动车", "自行车") and re.fullmatch(r"停在[^？?。\n]+", value):
            owned.add(key)
    return owned


def body_needs(result):
    """Return reported discomforts, or None if the fish's own body wasn't observed."""
    for line in overview_text(result).splitlines()[1:32]:
        if not line or line.endswith(("：", ":")) or line.startswith(("> ", "· ")):
            break
        if line.startswith("身体：") and 3 < len(line) <= 240:
            parts = [re.sub(r"（(?:外面|屋里|室内|室外)[^（）]*[°℃]C?）", "", p).strip()
                     for p in line[3:].split("·")]
            return sorted({p for p in parts if p and p not in COMFORTABLE})
    return None


def body_needs_attention(previous, current):
    def levels(parts):
        result = {}
        for part in parts:
            key, level = part, 1
            if match := DISCOMFORT.fullmatch(part):
                key = "冷" if match[2] == "冻" else match[2]
                level = 5 if match[3] else {"有点": 1, None: 2, "很": 3, "非常": 4}[match[1]]
            result[key] = max(level, result.get(key, 0))
        return result

    before = levels(previous)
    return any(level > before.get(key, 0) for key, level in levels(current).items())


def overview_text(result):
    """Return the native text only when it represents a successful full overview read."""
    if result is None or getattr(result, "isError", False):
        return ""
    parts = getattr(result, "content", ())
    if not parts or not all(getattr(p, "type", None) == "text" and isinstance(p.text, str) for p in parts):
        return ""
    raw = "\n".join(p.text for p in parts).strip()
    header, _, rest = raw.partition("\n")
    if not CLOCK.fullmatch(header.partition(" · ")[0].strip()):
        return ""
    fields = rest.split("\n\n", 1)[0].splitlines()[:31]
    if not any(line.startswith("你在：") and line[3:].strip() for line in fields):
        return ""
    core = [header, *(line for line in fields if line.startswith(("你在：", "在做：", "同时：")))]
    if sum(len(line)+1 for line in [*core, EXCERPT_NOTICE]) > EXCERPT_LIMIT:
        return ""
    if any(CLOCK.fullmatch(line.partition(" · ")[0].strip()) for line in rest.splitlines()):
        return ""  # Multiple native pages cannot establish one coherent current overview.
    return raw


def bounded_overview(result):
    """Standalone prompt projection. Keep complete quotes and pair menu IDs with their source heading."""
    raw = overview_text(result)
    if not raw:
        return ""
    lines = raw.splitlines()
    core = [lines[0]]
    details = []
    for line in lines[1:32]:
        if not line or MENU.match(line) or MESSAGE.fullmatch(line):
            break
        if line.startswith(("你在：", "在做：", "同时：")):
            core.append(line)
        elif line.startswith(("未读：", "穿着：", "身体：", "钱包：", "自行车：", "同行：")) and len(line) <= 240:
            details.append(line)
    used = sum(len(line)+1 for line in [*core, EXCERPT_NOTICE])
    if len(raw) <= 5000:
        return raw
    menus = []
    current = None
    for line in lines:
        if MENU.fullmatch(line) and not re.search(r"做不了|不能做|不可用|解锁后|才能做", line):
            current = []
            menus.append((line, current))
        elif current is not None and line.startswith("· "):
            current.append(line)
        else:
            current = None
    # Give each menu and the inbox a chance even when another section has dozens of entries.
    columns = [("", details), ("", unread_rows(result)), *menus]
    selected = [[] for _ in columns]
    for entries in zip_longest(*(values for _, values in columns)):
        for index, entry in enumerate(entries):
            if entry is None:
                continue
            title = columns[index][0] if not selected[index] else ""
            cost = len(entry) + 1 + (len(title) + 1 if title else 0)
            if cost <= min(1200, EXCERPT_LIMIT - used):
                if title:
                    selected[index].append(title)
                selected[index].append(entry)
                used += cost
    return "\n".join([*core, *(line for group in selected for line in group), EXCERPT_NOTICE])


def sleeping(result):
    """Match the fish's current activity, excluding menu choices, history and quoted speech."""
    overview = overview_text(result).partition("\n\n")[0]
    for line in overview.splitlines()[1:32]:
        if line.startswith(("· ", "> ")) or line.endswith(("：", ":")):
            break
        field, _, value = line.partition("：")
        if field in ("在做", "同时"):
            for activity in value.split("、"):
                if SLEEP.fullmatch(re.split(r"[（(]", activity, 1)[0].strip()):
                    return True
    return False


def leisure_time(result):
    """Use only the fish's own live fields to decide if her hands are free."""
    raw = overview_text(result)
    if not raw or sleeping(result) or unread(result):
        return False
    for line in raw.splitlines()[1:32]:
        if not line or line.endswith(("：", ":")) or line.startswith(("· ", "> ")):
            break
        name, _, value = line.partition("：")
        if name == "你在" and re.search(r"的路上|赴约|刚(?:睡?醒|起床)", value):
            return False
        if name in ("在做", "同时"):
            for task in value.split("、"):
                label = re.split(r"[（(]", task, 1)[0].strip()
                if not re.fullmatch(r"(?:无事?|没有|没在做什么|空闲|闲着|休息|发呆|等(?:饭|餐|外卖)|等饭煮好|晒太阳|"
                                    r"(?:电饭[锅煲])?(?:煮|焖)(?:白?米)?饭|洗衣机洗衣(?:服)?)?", label):
                    return False
    return not any(re.search(r"(?:很|非常)[冷热饿困累冻]|[冻热饿困累][死坏]了?|肚子疼|身体不舒服", need)
                   for need in body_needs(result) or ())


def unread_rows(result):
    """Keep attributed speech together with its native timestamp and channel."""
    return speech_rows(overview_text(result).splitlines())


def speech_rows(lines):
    """The native speaker heading and indented quote also appear on action replies."""
    rows = []
    index = 0
    while index < len(lines):
        heading = lines[index]
        index += 1
        if "已经看到过" in heading or not MESSAGE.fullmatch(heading):
            continue
        start = index
        while index < len(lines) and lines[index].startswith("> "):
            index += 1
        if any(line[2:].strip() for line in lines[start:index]):
            rows.append("\n".join(lines[start - 1:index]))
    return rows


def unread(result):
    if unread_rows(result):
        return True
    fields = overview_text(result).partition("\n\n")[0].splitlines()[1:32]
    return any(re.match(r"^未读：\s*[1-9]\d*\s*(?:条|封|则|个|$)", line) for line in fields)


def _binding_key(plugin, binding):
    state = plugin.store.data
    if (not plugin.config.get("enabled", True) or state.get("paused") or not binding
            or binding.get("group_id") or state.get("binding") is not binding):
        return None
    return state.get("key_hash") or None


def overview_minute(raw, local):
    """Resolve the native minute (including its day) around the time of the read."""
    if not raw:
        return None
    source = CLOCK.fullmatch(raw.splitlines()[0].partition(" · ")[0].strip())
    if source:
        for offset in (0, -1, 1):
            candidate = local + timedelta(minutes=offset)
            if (candidate.strftime("%m-%d"), candidate.strftime("%H:%M")) == source.groups():
                return candidate
    return None


async def read_overview(plugin, binding, *, full=False):
    """Return one freshly dated MCP result, with the same binding before and after I/O."""
    key = _binding_key(plugin, binding)
    if not key:
        return None
    try:
        tool = plugin.context.get_llm_tool_manager().get_func("world_now")
        if not isinstance(tool, MCPTool) or tool.mcp_server_name != "fish-world" or not tool.active:
            return None
        async def call(**arguments):
            return await tool.call(ContextWrapper(context=None, tool_call_timeout=OVERVIEW_TIMEOUT), **arguments)

        # A compact read and a necessary resync share the original time budget.
        link = getattr(plugin, "resident_link", None)
        if link:
            read = link.read(binding,key,tool,call,full,lambda: datetime.now(BEIJING))
        else:
            read = call(**({"full": True} if full else {}))
        result = await asyncio.wait_for(read, timeout=OVERVIEW_TIMEOUT)
    except Exception as exc:
        logger.warning("[鱼世界] 心跳读取 world_now 失败（%s）", type(exc).__name__)
        return None
    if key != _binding_key(plugin, binding):
        return None
    raw = overview_text(result)
    # The native timestamp has minute precision. Allow for one minute of clock skew.
    return result if overview_minute(raw, datetime.now(BEIJING)) else None
