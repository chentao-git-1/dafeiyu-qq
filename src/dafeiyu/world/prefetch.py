"""Bound a current FishWorld observation without losing its activity or native action IDs."""
from collections import defaultdict, deque
from dataclasses import dataclass
import json
import re
import time

import logging
logger = logging.getLogger(__name__)
from dafeiyu.dialogue import turn_audit
from dafeiyu.dialogue.prompt_cache import merge_world_snapshot
from dafeiyu.world.observation import WORLD_TIME, binding_scope, current_field


FULL_LIMIT = 5000
EXCERPT_LIMIT = 3800
TEXT_KEY = "dafeiyu_prefetched_world_now"
CACHE = "dafeiyu_world_prefetch_cache"
DIRECT_READ = "dafeiyu_direct_observation"
PENDING = "dafeiyu_direct_reads"
LATEST = "dafeiyu_latest_world_observation"
FULL_READ = "dafeiyu_full_menu_read"
ATTACHED = "dafeiyu_world_prefetch_section"
HEARTBEAT = "fishworld_heartbeat_snapshot"
NOTICE = "本轮 world_now 节选。只据列出的条目判断；缺少所需编号、条件或鱼友原话时可再查对应栏目。"
CORE = ("你在：", "在做：", "同时：")
EXTRA = ("身体：", "穿着：", "自行车：", "钱包：", "同行：", "未读：")
MENU = re.compile(r"^([^>·（：\n]{1,50})（world_(?:do|go|update|find)\b[^）\n]*）[：:]")
PEOPLE = re.compile(r"^这里有 \d+ 只鱼")
PEER_LINE = re.compile(r"^[^#\s（）]{1,20}#\d{1,12}（(?:当面|消息|留言)[，,].{1,90}）[：:]$")
INVENTORY = ("你的东西：", "随身物品：", "背包：", "储物柜（", "冰箱（", "你的食材（")
WORLD_ERROR = re.compile(r"^\[(E_[A-Z0-9_]{1,30})\]")
MENU_REQUEST = re.compile(
    r"(?:请|麻烦|帮我|给我|让我|你|先|去|在|现在|当前|鱼世界里?|看看|看一?下|查查|查一?下|查看|打开|列出|刷新|一下){0,8}"
    r"(?:world_now\(full=true\)|(?:完整|全部)的?(?:鱼世界的?)?(?:现状|状态|概况|总览|操作|动作|可用操作)"
    r"|(?:完整|可用|可选)?(?:操作|行动|动作)(?:菜单|列表|选项)|都?(?:有哪些|有什么)可用(?:操作|动作)"
    r"|(?:在这里|这里|鱼世界里?)(?:现在)?都?能做什么"
    r"|的?衣柜(?:里面?)?(?:都?有(?:些?什么|哪些|哪几[件套]|啥)(?:衣服|衣裳|穿的)?(?:能穿|可换)?)?"
    r"|(?:还|都)?(?:有|能换|可以换|可换)(?:什么|哪些|哪几[件套])衣服(?:可以换|能换|可穿|可以穿)?)"
    r"(?:给我看看|看看|一下|吧|呀|呢|吗|啊)?", re.I)
CHANGE_REQUEST = re.compile(
    r"(?:那|请|先|现在|快|赶紧|你|自己|给自己|去|来|再|就|可以|能不能|要不要){0,8}"
    r"(?:换(?:个?装|一?身)|(?:换上?|穿上|试穿)(?:一?[件套身]|那件|那套)?"
    r"(?:今天新?买的|新买的|新|你?喜欢的|(?:合适|好看|舒服|暖和|厚|薄)(?:一?点)?的)?"
    r"(?:衣服|衣裳|穿搭|新衣|毛衣|卫衣|外套|睡衣|裙子|衬衫|裤子)"
    r"|(?:挑|选)(?:一?[件套身])你?(?:喜欢|合适|好看|舒服|暖和)的(?:衣服)?(?:换上|穿上)"
    r"|把衣服换(?:一下|了))"
    r"(?:给我看看|看看|试试|吧|呀|啦|啊|吗|好不好|好吗){0,3}"
    r"(?:[，,]?(?:再|然后)?(?:拍一?张|拍个照|自拍一?张|发一?张照片)(?:给我看看|给我看|发给我)?)?")


_DIRECT_NOW=re.compile(
    r"(?:(?:听澜|澜澜|女儿|闺女|大肥鱼)[，, ]*)?(?:你|你那边)?(?:现在|眼下|这会儿?|此刻|今天|还)?"
    r"(?:在(?:哪儿?|哪里|什么地方|干嘛|做什么|忙什么|干什么|干啥|做啥|忙啥)|"
    r"忙什么|到哪儿?了|在(?:上班|打工|钓鱼|家|路上)吗|下班了[吗没]|"
    r"那边天气(?:如何|怎么样)|穿(?:着|的|的是)?(?:什么|啥)(?:衣服)?|还有多少贝)"
    r"(?:呀|啊|啦|了|呢|嘛|哇|么|吗|哦|哈|[，,。？！!?~～ ])*")


_PRIVATE_STATUS = re.compile(
    r"(?:(?:陈?听澜|澜澜|女儿|闺女|大肥鱼)[，, ]*)?(?:你|你人|你那边)?(?:现在|这会儿?|眼下|今天|此刻)?"
    r"(?:人?在哪(?:里|儿)?(?:呢|呀)?[，,、 ]*(?:正?在)?(?:干嘛|干啥|做什么|忙什么)|"
    r"在什么位置|到哪(?:里|儿)了|正?在忙(?:什么事|啥呢)|在做什么事(?:情)?|干嘛呢|"
    r"(?:身上)?穿(?:的|着|了)?(?:是)?(?:哪一?件|哪一?套|什么样的)(?:衣服|衣裳|外套|裙子)|"
    r"(?:现在)?是(?:在家|在上班|在钓鱼|在路上)吗)(?:呀|啊|啦|呢|嘛|么|吗|哦|[，,。？！!?~～ ])*")


def current_question(text):
    """Exact questions about the resident, never quoted history or a command."""
    if not isinstance(text,str):return False
    from dafeiyu.runtime.diagnostics import reply_enabled
    line=text.strip()
    return bool(_DIRECT_NOW.fullmatch(line) or reply_enabled(1) and _PRIVATE_STATUS.fullmatch(line))


def outfit_question(text):
    return current_question(text) and "穿" in text


def direct_valid(plugin,event,read):
    return (read["scope"] == binding_scope(plugin.context,event)
            and read["version"] == menu_version(plugin,event)
            and read["human"] == event.message_str
            and not event.get_extra("dafeiyu_semantic_forgetting")
            and 0 <= time.monotonic()-read["started"] <= 90)


def menu_request(text):
    """Direct requests only. A mention of clothing, a photo or a past event is insufficient."""
    if not isinstance(text, str) or not text or len(text) > 90:
        return ""
    words = re.sub(r"\s+", "", text).rstrip("。！？!?").removeprefix("听澜").lstrip("，,")
    if CHANGE_REQUEST.fullmatch(words):
        return "wardrobe"
    if MENU_REQUEST.fullmatch(words):
        if "衣柜" in words and not re.search(r"看|查|打开|列出|有|刷新", words):
            return ""
        return "wardrobe" if "衣柜" in words or "衣服" in words else "menu"
    return ""


def _field(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


@dataclass(frozen=True)
class Observation:
    raw: str
    text: str = ""
    coverage: str = "failed"
    reason: str = "empty_result"
    code: str = ""

    @property
    def successful_read(self):
        # A focused inventory/page read is real evidence for its existing observers
        # even when it cannot supply a complete location/activity overview.
        return bool(self.text) or self.reason in ("unrecognized_header","missing_location","oversized_activity_fields")

    def evidence(self):
        row = {"tool":"world_now", "result":self.text or None, "complete":self.coverage=="full", "coverage":self.coverage}
        if self.reason == "wardrobe_section":
            row["wardrobe_complete"] = True
        return row


def _inventory_line(line):
    if len(line)<=600:
        return line
    label,sep,items=line.partition("：")
    if not sep or len(label)>130:
        return ""
    # Clip between complete items, including their quantity and parenthesized conditions.
    depth=0
    boundary=0
    for index,char in enumerate(items[:600-len(label)]):
        if char in "（(":depth+=1
        elif char in "）)":depth=max(0,depth-1)
        elif char=="、" and not depth:boundary=index
    return label+sep+items[:boundary]+"、…" if boundary else ""


def _groups(lines, start):
    """Collect native rows with the heading that gives their IDs/quotes meaning."""
    groups=defaultdict(list)
    section=None
    for i in range(start,len(lines)):
        line=lines[i]
        if line.startswith("> "):
            continue
        if line.startswith("· "):
            if section and section[0] not in ("message","events"):
                groups[section[0]].append((section[1],i))
            continue
        if section and section[0]=="events" and re.match(r"^\d\d:\d\d\s",line):
            groups["events"].append((section[1],i))
            continue
        section=None
        if PEER_LINE.fullmatch(line):
            stop=i+1
            while stop<len(lines) and lines[stop].startswith("> "):
                stop+=1
            if stop>i+1:
                groups["message"].append(tuple(range(i,stop)))
        elif line=="上次看过之后：":
            section=("events",i)
        elif line.startswith(INVENTORY):
            compact=_inventory_line(line)
            if compact:
                lines[i]=compact
                groups["inventory"].append((i,))
        elif line.startswith(("你的家（","给主人的盒子（")) and "world_do" in line:
            groups["instruction"].append((i,))
        elif (menu:=MENU.match(line)) and not re.search(r"做不了|不能做|不可用|解锁后|才能做",menu[1]):
            section=(menu[1],i)
            if not line.endswith(("：",":")):
                groups[menu[1]].append((i,))
        elif PEOPLE.match(line):
            section=("people",i)
        elif line.startswith("现在：") and "已经不在这里了" in line:
            groups["message"].append((i,))
    # Keep the latest native timeline entries first under budget. Render in original order.
    groups["events"].reverse()
    return groups


def excerpt(raw):
    lines=raw.splitlines()
    if not lines or not WORLD_TIME.fullmatch(lines[0].partition(" · ")[0].strip()):
        return "", "unrecognized_header"
    end=next((i for i,line in enumerate(lines[1:],1) if not line.strip()),len(lines))
    overview=range(1,min(end,32))
    if not any(lines[i].startswith("你在：") and lines[i][3:].strip() for i in overview):
        return "", "missing_location"
    # Reserve the native clock, location, every running task and its original deadline.
    selected={0,*(i for i in overview if lines[i].startswith(CORE))}
    used=sum(len(lines[i])+1 for i in selected)
    if used>EXCERPT_LIMIT:return "", "oversized_activity_fields"
    for i in overview:
        if lines[i].startswith(EXTRA) and len(lines[i])<=240 and used+len(lines[i])+1<=EXCERPT_LIMIT:
            selected.add(i);used+=len(lines[i])+1
    groups=_groups(lines,1)
    order=["在这里能做","能吃的","message","events","instruction","inventory",*groups]
    queues=[deque(groups[k]) for k in dict.fromkeys(order) if groups.get(k)]
    while queues:
        remaining=[]
        for queue in queues:
            piece=queue.popleft()
            new=[i for i in piece if i not in selected]
            cost=sum(len(lines[i])+1 for i in new)
            # A single enormous quote or menu entry must not displace the other sections.
            if cost<=min(1000,EXCERPT_LIMIT-used):
                selected.update(new);used+=cost
            if queue:remaining.append(queue)
        queues=remaining
    return "\n".join(lines[i] for i in sorted(selected)), "source_over_limit"


def _wardrobe_section(raw):
    """Use the native closet in its entirety or fall back to the usual bounded projection."""
    lines = raw.splitlines()
    starts = [i for i,line in enumerate(lines) if line.startswith("衣柜（") and "world_update" in line and "outfit" in line]
    if len(starts) != 1:
        return ""
    start = starts[0]
    stop = start + 1
    while stop < len(lines) and lines[stop].startswith("· "):
        stop += 1
    section = lines[start:stop]
    if (not any("wear-" in line for line in section)
            or any(re.search(r"…|更多|节选|省略|下一页|第\s*\d+\s*[/页]", line) for line in section)):
        return ""
    header = [lines[0]]
    for line in lines[1:min(32,start)]:
        if not line.strip():
            break
        if line.startswith((*CORE,"身体：","穿着：")):
            header.append(line)
    text = "\n".join([*header, "", *section])
    return text if len(text) <= EXCERPT_LIMIT else ""


def inspect_result(result, *, overview=True, wardrobe=False):
    flagged=bool(_field(result,"isError",False))
    if isinstance(result,str):
        raw=result
    else:
        parts=_field(result,"content")
        if not isinstance(parts,(list,tuple)) or not parts:
            return Observation("",reason="mcp_error" if flagged else "empty_content")
        if any(_field(p,"type")!="text" or not isinstance(_field(p,"text"),str) for p in parts):
            return Observation("",reason="mcp_error" if flagged else "non_text_content")
        raw="\n".join(_field(p,"text") for p in parts)
    start=raw.lstrip()
    code=WORLD_ERROR.match(start)
    if code:return Observation(raw,reason="world_error",code=code[1])
    if flagged or start.lower().startswith(("error:","错误：","错误:")):
        reason="session_unavailable" if "MCP session is not available" in start[:350] else "mcp_error"
        return Observation(raw,reason=reason)
    if not start:return Observation(raw,reason="empty_result")
    if len(raw)<=FULL_LIMIT or wardrobe:
        if overview:
            header,_,rest=start.partition("\n")
            if not WORLD_TIME.fullmatch(header.partition(" · ")[0].strip()):
                return Observation(raw,reason="unrecognized_header")
            if not any(line.startswith("你在：") and line[3:].strip() for line in rest.split("\n\n",1)[0].splitlines()[:32]):
                return Observation(raw,reason="missing_location")
        if wardrobe and (closet := _wardrobe_section(raw)):
            return Observation(raw,closet,"excerpt","wardrobe_section")
        if len(raw)<=FULL_LIMIT:
            return Observation(raw,raw,"full","within_limit")
    body,reason=excerpt(raw)
    return Observation(raw,body,"excerpt" if body else "failed",reason)


def heartbeat_current(snapshot, event, scope):
    if not (isinstance(snapshot, dict) and scope and snapshot.get("scope") == scope
            and event.get_extra("fishworld_wake_id") and snapshot.get("wake_id") == event.get_extra("fishworld_wake_id")
            and not event.get_extra("dafeiyu_semantic_forgetting")):
        return False
    stamp = snapshot.get("at")
    return type(stamp) in (int, float) and 0 <= time.time() - stamp < 300


def latest(plugin,event):
    scoped=event.get_extra(LATEST)
    if not scoped or event.get_extra("dafeiyu_semantic_forgetting"):return None
    scope,row=scoped
    direct=event.get_extra(DIRECT_READ)
    if direct and direct["row"] is row and not direct_valid(plugin,event,direct):
        return None
    # The heartbeat's prefetched state must not survive a delayed/rebound first request.
    heartbeat = event.get_extra(HEARTBEAT)
    if (heartbeat is not None and row is event.get_extra("dafeiyu_prefetched_heartbeat_evidence")
            and not heartbeat_current(heartbeat,event,scope)):return None
    saved = event.get_extra(FULL_READ)
    if saved and row is saved[0]:
        if saved[1] != menu_version(plugin,event) or not 0 <= time.monotonic() - saved[2] <= 90:
            return None
    return row if binding_scope(plugin.context,event)==scope else None


def menu_version(plugin, event):
    memory = getattr(plugin, "world_action_memory", None)
    return memory, getattr(memory, "revision", None), event.get_extra("dafeiyu_context_epoch")


def fresh_menu(plugin, event):
    saved = event.get_extra(FULL_READ)
    if saved and latest(plugin,event) is saved[0]:
        return saved[0]


def withdraw(event,request,*,preserve_latest=False):
    section=event.get_extra(ATTACHED)
    if section and section in request.system_prompt:
        request.system_prompt=request.system_prompt.replace(section,"",1)
    event.set_extra(ATTACHED,None)
    if hasattr(request,'_dafeiyu_extra_status'):request._dafeiyu_extra_status=''
    event.set_extra(TEXT_KEY,"")
    event.set_extra(FULL_READ,None)
    event.set_extra(DIRECT_READ,None)
    if not preserve_latest:
        event.set_extra(LATEST,None)
    audit=event.get_extra(turn_audit.EVENT_KEY)
    if audit:audit.expected.pop("WORLD_PREFETCH",None)


def report(plugin,event,outcome,reason,*,source=0,shown=0,slots=0,code=""):
    stats=plugin.review_stats
    stats["world_prefetch_"+outcome]+=1
    if outcome=="failed":stats["world_prefetch_failure_"+reason]+=1
    if slots>=8 and outcome!="failed":stats["world_prefetch_full_evidence_buffer"]+=1
    audit=event.get_extra(turn_audit.EVENT_KEY)
    logger.info("[world-prefetch] turn=%s outcome=%s reason=%s source_chars=%d shown_chars=%d prior_slots=%d code=%s",
                getattr(audit,"tag","private"),outcome,reason,source,shown,slots,code or "-")


def attach(event,request,text,coverage,detailed):
    if detailed:
        field="自行车" if event.get_extra("dafeiyu_detail_is_bicycle",False) else "穿着"
        text=current_field(text,field)
    else:
        # Only compact the model context. Menu/receipt validators continue
        # to use the reconstructed, current local observation.
        snapshot=event.get_extra(HEARTBEAT) or {}
        compact=snapshot.get("city_delta")
        if (compact and snapshot.get("wake_id")==event.get_extra("fishworld_wake_id")
                and len(compact)<len(text) and text==event.get_extra(TEXT_KEY)):
            text,coverage=compact,"excerpt"
        request.system_prompt,saved=merge_world_snapshot(request.system_prompt,text)
        if saved:logger.info("[cache-world-merge] snapshot_characters_saved=%d",saved)
    packet={"evidence_id":"tool:world_now","result":text}
    if event.get_extra(FULL_READ):
        packet["arguments"]={"full":True}
    if coverage=="excerpt":packet.update(coverage="excerpt",范围=NOTICE)
    body=json.dumps(packet,ensure_ascii=False)
    turn_audit.expect(event,"WORLD_PREFETCH",body)
    section="\n<!-- BEGIN_DAFEIYU_WORLD_PREFETCH -->\n"+body.replace("<","\\u003c")+"\n<!-- END_DAFEIYU_WORLD_PREFETCH -->"
    if detailed:section+="\n<!-- BEGIN_DAFEIYU_WORLD_DETAIL -->\n本轮查询当前穿戴或物品位置\n<!-- END_DAFEIYU_WORLD_DETAIL -->"
    prior=event.get_extra(ATTACHED)
    if prior and prior in request.system_prompt:
        request.system_prompt=request.system_prompt.replace(prior,section,1)
    elif section not in request.system_prompt:
        request.system_prompt+=section
    event.set_extra(ATTACHED,section)
    if (event.get_extra('dafeiyu_direct_now_question') and current_question(event.message_str)
            and not _DIRECT_NOW.fullmatch(event.message_str.strip())):
        request._dafeiyu_extra_status=section
