"""Ground private outfit and sleep decisions in the bound fish's native receipts."""
import copy
from dafeiyu.dialogue.free_expression import fact
from datetime import datetime, timedelta
import re

from . import world_prefetch
from .prompt_cache import previous_reply
from .route_receipts import fish_tool, latest_role
from .world_activity import now_facts
from .world_observation import SHANGHAI, WORLD_TIME
from .world_receipts import NATIVE_SLEEP_START, QUOTED, ledger_for


GARMENT = re.compile(r"(?P<style>(?:(?:格子|条纹|碎花|纯棉|棉|厚|薄|砖红|雾蓝|姜黄|[深浅]?青绿|"
                     r"[深浅]?[红蓝黑白黄绿紫灰粉米])色?)*)(?P<kind>睡衣|毛衣|卫衣|棉服|外套|开衫|"
                     r"衬[衣衫]|上衣|长裤|短裤|牛仔裤|连衣裙|裙子|衣服|衣裳)")
CHANGE = re.compile(r"(?:换|穿)(?:上|成|好|一件|一套|件|套|回|了|那件|那套|你的|我的)*(" + GARMENT.pattern + r")")
SLEEP = re.compile(r"睡觉|去睡|睡着|睡了|睡过|睡没|睡醒|睡的|醒的|醒了|醒来|"
                   r"(?:几点|什么时候|几时)[睡醒]|才醒|刚醒")
ASSENT = re.compile(r"(?:嗯[嗯好]?|好[的呀啊嘞]?|行[呀吧]?|那[就你]?|，|,|\s)*(?:去吧|去呀|去啊|去换吧|去做吧)")
DIRECT = re.compile(r"^(?:(?:好[的呀啊]?|嗯+|那就|那你|听澜|你|请|先|现在|就|赶紧|快点?|去|，|,|\s))*")
SUFFIX = re.compile(r"(?:吧|啦|呀|啊|咯|哦|一下|了|先|去)*$")
OFFER = re.compile(r"(?:^|[，,。！？!\s])(?:那)?我(?:这就|马上|现在就|就去|先去|准备|打算|想去|去)")
NON_OFFER = re.compile(r"如果|假如|等你|等会|明天|改天|要是|先不|不想|不去|也许|你说|举例|还是去|或者")
INSPECT = re.compile(r"没|真(?:的)?|到底|到底有没有|已经|是不是|了吗|了么|了没|几点|什么时候|几时|多久|[？?]")
CHECK_PREFIX = re.compile(r"(?:(?:对了|那|听澜|你|这次|这回|那一觉|那会儿|原来|刚才|刚刚|真的?|到底|"
                          r"是(?:不是)?|有(?:没有)?|还|没(?:有)?|已经|都|才|又|在|鱼世界|里(?:面)?|"
                          r"今天|昨[晚天夜]|晚上|早上|几点|什么时候|几时|那[件套]|的|[，,\s]))*")
CLOCK = r"(?:[01]?\d|2[0-3]):[0-5]\d"
HISTORY = re.compile(r"^(?P<clock>" + CLOCK + r")\s+(?:(?P<start>开始)[：:]\s*睡觉(?=$|[（(，,。\s])|"
                     r"(?P<end>完成|结束)[：:]\s*睡觉(?=$|[：:（(，,。\s])|(?P<wake>睡觉[：:]\s*睡了一觉))")
OUTFIT_RECEIPT = re.compile(r"(?:好的[，,]\s*)?(?:你)?(?:(?P<changing>开始换上)|(?P<worn>换上了))"
                            r"(?P<name>[\w·]{1,40})(?:[，,]\s*\d+\s*分钟后换好)?[。！!]?$")
WORN = re.compile(r"换(?:好|完|上|过)(?:了|啦|咯)?|换了|穿上了|已经穿|穿着|穿好了|衣服换了")
CHANGING = re.compile(r"开始换(?:上)?|正(?:在)?换|(?:已经|我|还)在换|换到一半")
SLEEPING = re.compile(r"睡着|睡了|睡过|入睡|在睡|开始睡|(?:钻进|躺进|裹进)(?:了)?被(?:窝|子)|躺下(?:了|啦|睡)|上床(?:了|啦)")
AWAKE = re.compile(r"醒(?:来|了|啦|过|的)|(?:才|就|刚|真)醒|一觉|睡完")
FUTURE = re.compile(r"如果|要是|等(?:我|下|一会|会儿)|待会|一会儿|准备|打算|想去|这就|再去|就去|"
                    r"还想|不想|要不|明天|以后|之前说|快(?:要)?睡着|差点睡着|困得|困到")
NEGATIVE = re.compile(r"没(?:有|能)?|还未|尚未|不确定|说不准|不清楚|不能确认")
OTHER_SUBJECT = re.compile(r"^(?:那)?(?:你|爸爸|[她他]们?|别人)")


def local_now():
    return datetime.now(SHANGHAI)


def classify(human, contexts, event):
    words = human.strip().rstrip("。！! ").strip()
    if not words or len(words) > 90 or QUOTED.search(words) or re.search(r"如果|假如|转告|让他|让她|故事|台词|比如", words):
        return None
    mode = "act"
    confirmed_offer = bool(ASSENT.fullmatch(words))
    if confirmed_offer:
        last = contexts[-1] if contexts and isinstance(contexts[-1], dict) else {}
        reply = previous_reply(last)
        clock = event.get_extra("dafeiyu_clock_snapshot")
        if clock and clock[1][0].get("听澜上条消息", {}).get("距本条分钟", 0) > 15:
            return None
        # Resolve only the adjacent speaker's own imminent offer. Earlier chat and quoted speech are not consent.
        offer = re.split(r"[。！？!?\n]", QUOTED.sub("", reply).rstrip("。！？!?\n"))[-1]
        if not OFFER.search(offer) or NON_OFFER.search(offer) or re.search(r"你(?:快|先|去|要|来|换|睡)", offer):
            return None
        if "去换" in words and not CHANGE.search(offer):
            return None
        words = offer
    else:
        if re.search(r"(?:^|[，,])(?:我|她|他|爸爸)(?!问)|(?:你|我)(?:刚才)?说[：:，,]", words):
            return None
        direct = DIRECT.sub("", words, count=1)
        match = CHANGE.match(direct)
        if not (re.fullmatch(r"睡(?:觉)?(?:吧|啦|呀|啊|咯)?", direct) or match and SUFFIX.fullmatch(direct[match.end():])):
            if not INSPECT.search(words) or re.search(r"睡不着怎么办|能不能|要不要|怎么穿|帮.{0,4}睡|哄.{0,4}睡", words):
                return None
            question = GARMENT.sub("", words)
            verb = re.search(r"[睡醒换穿]", question)
            if not verb or not CHECK_PREFIX.fullmatch(question[:verb.start()]):
                return None
            mode = "check"
    garment = GARMENT.search(words)
    if garment and (CHANGE.search(words) or mode == "check" and re.search(r"换|穿", words)):
        return dict(kind="outfit", mode=mode, target=garment[0], confirmed_offer=confirmed_offer)
    if SLEEP.search(words) or re.fullmatch(r"睡(?:觉)?(?:吧|啦|呀|啊|咯)?", DIRECT.sub("", words, count=1)):
        return dict(kind="sleep", mode=mode, confirmed_offer=confirmed_offer)
    return None


def matches_outfit(target, name):
    match = GARMENT.fullmatch(target)
    return bool(name and match and (match["kind"] in ("衣服", "衣裳") or match["kind"] in name)
                and match["style"].replace("色", "") in name.replace("色", ""))


def wardrobe_choices(raw):
    choices = now_facts(raw)["wardrobe"]
    for line in raw.splitlines():
        if line.startswith("衣柜（") and "）：" in line:
            for entry in line.partition("）：")[2].split("、"):
                match = re.fullmatch(r"\s*([^\s、（）]{1,40})\s+(wear-[\w-]{1,48})(?:（正穿着）)?[。\s]*", entry)
                if match:
                    choices[match[2]] = match[1]
    return choices


def sleep_records(raw, day, now):
    records = []
    for line in raw.splitlines():
        match = HISTORY.match(line.strip())
        if match:
            stamp = datetime.fromisoformat(f"{day}T{match['clock'].zfill(5)}").replace(tzinfo=SHANGHAI)
            if stamp <= now:
                records.append((stamp, "start" if match["start"] else "wake"))
    return records


def sleep_times(records):
    """Only pair adjacent, ordered events. Two wakes do not establish a start for the later one."""
    start = wake = None
    for stamp, kind in sorted(set(records)):
        if kind == "start":
            start, wake = stamp, None
        else:
            if wake:
                start = None
            wake = stamp
    return start, wake


def minute(stamp):
    return stamp.strftime("%m月%d日 %H:%M") if stamp.date() != local_now().date() else stamp.strftime("%H:%M")


async def prepare(plugin, event, check, action, view, read):
    async def lookup(name, args):
        return await read(plugin, event, check, name, args)

    mode = action["mode"]
    activities = (view or {}).get("activities", [])
    if action["kind"] == "outfit":
        target = action["target"]
        worn = ((view or {}).get("outfit") or {}).get("name", "")
        changing = next((a["name"] for a in activities if a["name"].startswith("换") and matches_outfit(target, a["name"])), "")
        already_wearing = target not in ("衣服", "衣裳") and matches_outfit(target, worn)
        choices = {}
        if mode == "act" and not changing and not already_wearing:
            page = world_prefetch.fresh_menu(plugin, event)
            if page and page.get("wardrobe_complete"):
                choices = wardrobe_choices(page["result"])
            if not choices:
                raw = await lookup("world_profile", {})
                choices = wardrobe_choices(raw) or wardrobe_choices(await lookup("world_now", {}))
        action.update(worn=worn, changing=changing, already_wearing=already_wearing,
                      choices={ident:name for ident,name in choices.items() if name != worn and matches_outfit(target,name)})
        return dict(请求="核对穿着" if mode == "check" else "自行决定是否现在换装，愿意就用 world_update 的 outfit 和衣柜里的真实编号；也可以直说想晚点换。",
                    指定衣物=target, 当前穿着=worn, 正在换=changing, 匹配的衣柜条目=action["choices"],
                    核对="开始换、已经穿上分别按本轮世界回执说。")
    now = local_now()
    live = next((a for a in activities if a["name"] == "睡觉"), None)
    records = []
    if mode == "check":
        day = now.date()
        if re.search(r"昨[天晚夜]", check["human"]) and "今" not in check["human"]:
            day -= timedelta(days=1)
        raw = await lookup("world_history", {"date":day.isoformat(), "query":"睡", "limit":30})
        records = sleep_records(raw, day, now)
        fish = plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
        notification = getattr(fish.store, "last_sleep_wake", lambda: None)()
        if notification:
            wake = datetime.fromtimestamp(notification / 1000, SHANGHAI).replace(second=0, microsecond=0)
            if wake.date() == day and wake <= now:
                records.append((wake, "wake"))
        start = ledger_for(plugin).sleep_start(plugin.context, event, now.timestamp())
        if start and start.date() == day:
            records.append((start, "start"))
        if records and not sleep_times(records)[0]:
            earlier = day - timedelta(days=1)
            raw = await lookup("world_history", {"date":earlier.isoformat(), "query":"睡", "limit":30})
            records.extend(sleep_records(raw, earlier, now))
        if day != now.date():
            live = None
    start, wake = sleep_times(records)
    if live:
        # A prior completed sleep cannot date the current, still-active one.
        if wake:
            start = wake = None
        try:
            since = datetime.fromisoformat(live.get("since", ""))
            if since.tzinfo and since <= now:
                start = since.astimezone(SHANGHAI).replace(second=0, microsecond=0)
        except ValueError:
            pass
    action.update(sleeping=bool(live), start=start, wake=wake)
    return dict(请求="只核对这一觉，按下面已知的实际时间回答。" if mode == "check" else
                "自行决定是否睡觉。愿意且还没在睡就用 world_do 的 sleep，也可以说想再待会儿。",
                当前正在睡=bool(live) if view is not None else None, 开始=minute(start) if start else None,
                醒来=minute(wake) if wake else None, 核对="预计结束、QQ消息时间、首次看到通知的时间都不能当成醒来时间。")


def restrict_request(req, action):
    registry = req.func_tool
    if action["mode"] == "check" or action.get("sleeping") or action.get("changing") or action.get("already_wearing"):
        if registry:
            restricted = copy.copy(registry)
            restricted.tools = [t for t in registry.tools if getattr(t, "mcp_server_name", "") != "fish-world"
                                or t.name not in ("world_update", "world_do", "world_go")]
            req.func_tool = restricted
    else:
        req._dafeiyu_personal_action = action


def personal_tools(kwargs):
    ctx = kwargs.get("contexts")
    action = getattr(getattr(ctx, "private_request", None), "_dafeiyu_personal_action", None)
    if not action:
        return kwargs
    registry = kwargs.get("func_tool")
    outfit = action["kind"] == "outfit"
    write = fish_tool(registry, "world_update" if outfit else "world_do")
    if write and (action.get("started_now") or action.get("changed") or action.get("changing")):
        selected = copy.copy(registry)
        selected.tools = [tool for tool in registry.tools if tool is not write]
        return dict(kwargs, func_tool=selected)
    if latest_role(ctx) != "user" or kwargs.get("tool_calls_result"):
        return kwargs
    read = fish_tool(registry, "world_now")
    if not write or not read:
        return kwargs
    options = [read]
    if outfit and (profile := fish_tool(registry, "world_profile")):
        options.append(profile)
    ids = list(action["choices"]) if outfit else ["sleep"]
    key = "outfit" if outfit else "id"
    if ids and key in (getattr(write, "parameters", None) or {}).get("properties", {}):
        tool = copy.copy(write)
        parameters = copy.deepcopy(write.parameters)
        selector = dict(parameters["properties"][key], enum=ids)
        if outfit:
            parameters = {"type":"object", "properties":{}, "required":[key], "additionalProperties":False}
        parameters["properties"][key] = selector
        parameters["required"] = list(dict.fromkeys([*(parameters.get("required") or []), key]))
        tool.parameters = parameters
        options.insert(0, tool)
    selected = copy.copy(registry)
    selected.tools = options
    # A new suggestion can get a plain refusal. An assent to her own offer keeps the native follow-through step.
    scoped = dict(kwargs, func_tool=selected)
    if action.get("confirmed_offer", True):
        scoped["tool_choice"] = "required"
    return scoped


def observe(action, name, args, report):
    head = report.strip().partition("\n")[0].strip()
    if action["kind"] == "sleep" and name == "world_do" and args.get("id") == "sleep" and NATIVE_SLEEP_START.fullmatch(head):
        action.update(sleeping=True, started_now=True, wake=None)
    if action["kind"] == "outfit" and name == "world_update" and args.get("outfit"):
        receipt = OUTFIT_RECEIPT.fullmatch(head)
        if receipt and matches_outfit(action["target"], receipt["name"]):
            if receipt["changing"]:
                action["changing"] = receipt["name"]
            else:
                action.update(changed=receipt["name"], worn=receipt["name"], changing="")
    elif action["kind"] == "outfit" and name == "world_now" and WORLD_TIME.fullmatch(head.partition(" · ")[0]):
        facts = now_facts(report)
        worn = facts["wardrobe"].get(facts.get("worn_id")) or facts.get("穿着")
        if worn:
            if action.get("changing") and matches_outfit(action["target"], worn):
                action.update(changed=worn, changing="")
            action["worn"] = worn


def sleep_summary(action):
    start, wake = action.get("start"), action.get("wake")
    if wake:
        end=minute(wake)
        if start:
            begin=minute(start)
            return fact("睡眠",f"{begin} 入睡，{end} 醒来",begin,end,mode="已确认")
        return fact("睡眠",end+" 醒来，入睡时间不明",end,mode="未核实")
    if action.get("sleeping"):
        begin=minute(start) if start else ""
        return fact("睡眠",begin+" 仍在睡，还没醒",begin,mode="未完成")
    if start:
        begin=minute(start)
        return fact("睡眠",begin+" 入睡，醒来时间未确认",begin,mode="未核实")
    return fact("睡眠","入睡和醒来时间均无可靠记录",mode="未核实")


def correction(action, sentence):
    for clause in re.split(r"[，,。！？!?；;\n]", QUOTED.sub("", sentence)):
        clause = clause.strip()
        if not clause or FUTURE.search(clause) or OTHER_SUBJECT.search(clause):
            continue
        if action["kind"] == "sleep":
            if not (SLEEPING.search(clause) or AWAKE.search(clause) or re.search(CLOCK + r".{0,6}[睡醒躺]", clause)
                    or action["mode"] == "check" and re.search(r"躺下|起床|睁开眼", clause)):
                continue
            if action["mode"] == "check":
                return sleep_summary(action)
            if NEGATIVE.search(clause):
                continue
            if AWAKE.search(clause) or re.search(CLOCK, clause) or not action.get("sleeping"):
                return sleep_summary(action) if action.get("sleeping") else fact("睡眠","入睡未确认",mode="未核实")
        elif WORN.search(clause) or CHANGING.search(clause):
            worn = action.get("changed") or action.get("worn", "")
            if NEGATIVE.search(clause):
                if action["mode"] == "check" and matches_outfit(action["target"], worn):
                    return fact("当前穿着",worn,worn,mode="已确认")
                continue
            clothes = [g[0] for g in GARMENT.finditer(clause)]
            if CHANGING.search(clause) and not WORN.search(CHANGING.sub("", clause)) and action.get("changing"):
                if all(matches_outfit(g, action["changing"]) for g in clothes):
                    continue
            if action.get("changed") and all(matches_outfit(g, worn) for g in clothes):
                if re.search(CLOCK, clause) or CHANGING.search(clause):
                    return fact("已换装",worn,worn,mode="已确认")
                continue
            if action.get("changing"):
                return fact("换装","正在换，还没换好",mode="未完成")
            if worn:
                return fact("当前穿着",worn,worn,mode="已确认")
            return fact("换装","状态未核实",mode="未核实")
    return None


def wording(action, text):
    # Keep independent remarks, emotional reactions and goodnights around a corrected claim.
    output = []
    seen = set()
    for sentence in re.findall(r"[^。！？!?；;\n]+[。！？!?；;\n]*|[。！？!?；;\n]+", text):
        replacement = correction(action, sentence)
        if replacement is None:
            output.append(sentence)
        elif replacement not in seen:
            output.append(replacement)
            seen.add(replacement)
    return "".join(output)
