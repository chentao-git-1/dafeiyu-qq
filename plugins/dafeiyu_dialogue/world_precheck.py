"""Resolve questionable world actions under the existing bound action lock."""
import logging
import re
import sys
import time
from datetime import datetime

from dafeiyu.world import garden
from dafeiyu.world.action_checks import Options
from dafeiyu.world import exercise_receipts as exercise
from dafeiyu.world.observation import SHANGHAI
from .current_activity import ActivityView
from .world_choices import NativeMenu
from .world_outing import read_world
from .route_receipts import fish_tool


LOG = logging.getLogger(__name__)
_BARE_CAST = ("cast", "cast-", "抛竿", "甩一竿")
_PAIR = re.compile(r"[\w·（）()-]{1,38}\s+[a-z][a-z0-9-]{0,70}")
_SHOPPING = re.compile(r"买|采购|货架|购物|挑选|粉条|宽粉|香油")
_NON_PRODUCT = {"stroll", "taste", "bench", "sleep", "wake", "work", "journal", "diary", "radio", "rest"}


def mark(tool, result, reason):
    # Fixed categories only. Do not log arguments, text, locations or user identifiers.
    LOG.info("[world-check] tool=%s outcome=%s reason=%s", tool, result, reason)


def stopped(turn, event):
    # Other conversation is not a stop instruction. Travel and meal changes
    # are checked separately at dispatch by owner_orders.
    return bool((event.get_extra("dafeiyu_reply_delivery", {}) or {}).get("expired"))


def _needs_now(tool, args, menu, state, now):
    if tool == "world_go":
        mode = args.get("by")
        route=state.route
        if (mode and route.mode in ("bike","ebike") and mode!=route.mode
                and route.seen<=now<route.eta and now-route.seen>90):
            return True
        return (mode in ("ebike", "bike") and not menu and (mode not in state.route.parking
                or now - state.route.parking[mode][1] > 90 or now - state.route.seen > 90))
    if tool == "world_update":
        outfit = args.get("outfit")
        if outfit and state.route.seen<=now<state.route.eta:
            return now-state.route.seen>90
        return (isinstance(outfit, str) and bool(re.fullmatch(r"[\u4e00-\u9fff（）·]{2,36}", outfit))
                and not (menu and menu.options.outfits))
    if tool != "world_do" or not isinstance(code := args.get("id"), str):
        return False
    if code=="work":
        # Applying is separate from handling a job that already has a deadline.
        return not menu or ("world_do","work",1) in state.obstacles and not menu.full
    if code in ("bug","捉虫") and menu and menu.garden and menu.pests is None:
        return not menu.full
    if plot := re.fullmatch(r"(?:pick|sell)-(\d+)",code):
        return not menu or not menu.full and plot[1] not in menu.options.plots
    if re.fullmatch(r"(?:water|weed|bug|fert)(?:-\d+)?",code) and not menu:
        return True
    if code in _BARE_CAST or code.startswith("cast-"):
        return not (menu and (menu.options.fishing or menu.full))
    if code in ("diary", "journal"):
        return not (menu and (menu.full or getattr(menu.options, "has_" + code)))
    if code.startswith("buy-") or _PAIR.fullmatch(code):
        return not (menu and (menu.full or menu.options.shop or any(code in ids for ids in menu.names.values())))
    return bool(state.at_shop(now) and not menu and re.fullmatch(r"[a-z]{2,36}", code))


def stock_check(event,turn,args,now):
    from dafeiyu.world.availability import evidence
    from dafeiyu.world.home_storage import Home
    from .action_continuity import current_overview
    mem=turn["memory"]
    code=args.get("id")
    if not isinstance(code,str):return ""
    home=None
    if code.startswith(("fridge-","leave-","carry-")) and mem.view.fresh(now):
        home=Home.read(current_overview(event,turn),mem.view.place)
        if home and code.startswith("leave-"):
            row=home.owned.get(code[6:])
            if row and not row.carried() and (home.cabinet or {}).get(row.code)==row:
                return "这件物品已在柜内，没再放。可重新核对随身清单。"
    return evidence(mem).stock_note(code,args.get("count"),now,home)


def _menu_from_snapshot(event, turn, now):
    from . import action_continuity as actions
    mem = turn["memory"]
    menu = actions.current_menu(turn, now)
    if menu or "menu" in turn or turn["revision"] != mem.revision:
        return menu
    text = actions.current_overview(event, turn)
    if text and ActivityView().snapshot(text, now):
        menu = NativeMenu(text)
        turn["menu"] = (mem.revision, now, menu, set())
        mem.checks.snapshot(text, menu, now)
        from dafeiyu.world.event_receipts import invitation
        turn["feast_slot"]=invitation(text,now)
        from dafeiyu.world.availability import evidence
        evidence(mem).overview(text,now)
    return menu


async def _read(plugin, event, turn, kind):
    from . import action_continuity as actions
    mem = turn["memory"]
    version = mem.revision
    reads = turn.setdefault("action_reads", set())
    if (kind, version) in reads:
        return True
    reads.add((kind, version))
    mark(kind, "read", "precondition")
    if kind == "world_now":
        await actions.read_order_view(plugin, event, turn)
    else:
        f = dict(tools=turn.get("tools"), context=plugin.context, event=event, scope=mem.identity[0])
        raw = await read_world(f, "world_profile", {})
        if raw and version == mem.revision and actions.still_bound(plugin, event, turn):
            mem.checks.profile(raw, time.time())
    return bool(actions.still_bound(plugin, event, turn) and version == mem.revision and not stopped(turn, event))


async def prepare(plugin, event, turn, tool, args):
    from . import action_continuity as actions
    mem, now = turn["memory"], time.time()
    state = mem.checks
    menu = _menu_from_snapshot(event, turn, now)
    action = args.get("id")
    condition={}
    if (turn.get("auto") and tool=="world_do" and isinstance(action,str)
            and not action.startswith("task-")):
        from .world_activity import fish_for
        fish=fish_for(plugin,event,mem.identity[0])
        if callable(getattr(fish,"prior_condition",None)):
            candidate=fish.prior_condition(event,action)
            if isinstance(candidate,dict):condition=candidate
    work=tool=="world_do" and action=="work"
    stale_offer=work and (not menu or not vacancy(actions.current_overview(event,turn))) and not (menu and menu.full)
    cooking=(tool=="world_do" and str(action).startswith("cook-") and not menu)
    if stale_offer or cooking or _needs_now(tool, args, menu, state, now):
        if not await _read(plugin, event, turn, "world_now"):
            return "刚才核对时现场或安排有变化，这次没有执行，请根据最新情况决定。"
        menu = actions.current_menu(turn, time.time())
    if work:
        offer=vacancy(actions.current_overview(event,turn)) if menu else None
        if offer and offer[0] and offer[0]<=offer[1]:
            # Don't freeze a full roster as a permanent refusal. A fresh
            # native read in this turn replaces this evidence immediately.
            if not (menu and menu.full):
                if not await _read(plugin,event,turn,"world_now"):
                    return "核对名额时现场发生了变化，尚未申请。"
                offer=vacancy(actions.current_overview(event,turn)) if actions.current_menu(turn,time.time()) else None
            if offer and offer[0] and offer[0]<=offer[1]:
                mark(tool,"choose","full_shift")
                return "当前岗位名额已经满了，尚未申请。"+offer[2]+"可以换个地方或等出现空位再选。"
    if tool=="world_go":
        return riding(turn,args,time.time())
    options = menu.options if menu else Options("")
    if condition.get("no_count") and type(args.get("count")) is int and args["count"]==1:
        # A new menu always supersedes a learned parameter convention.
        # A missing menu or arbitrary quantity is not permission to edit it.
        if (menu and action in options.singular and action not in options.products
                and not action.startswith(("pick-","fert-","throw-","sell-","rent-"))):
            args.pop("count")
            mark(tool,"resolved","confirmed_single")
    if tool == "world_update":
        outfit = args.get("outfit")
        if not isinstance(outfit, str) or not outfit:
            return ""
        if note:=state.check(tool,args,time.time()):return note
        target, note = options.outfit(outfit)
        if note:
            return note
        # The bound state also has exact wash deadlines and newer receipts.
        # Do not keep blocking on an older menu after the stated finish time.
        if target != outfit and (note := state.check(tool,dict(args,outfit=target),time.time())):
            return note
        if target == outfit and re.fullmatch(r"[\u4e00-\u9fff（）·]{2,36}", outfit):
            return "衣柜里还没匹配到唯一的服装编号。这次没换，请查看衣柜后用完整的 outfit 编号。"
        args["outfit"] = target
    if tool != "world_do" or not isinstance(action, str):
        return ""
    if plot:=re.fullmatch(r"(?:pick|sell)-(\d+)",action):
        if plot[1] in options.plots:
            ripe=options.plots[plot[1]]
            if ripe is False and plot[1] not in options.ripe_times:
                return "该畦还没到收获状态，未采摘或出售。可查看其他畦。"
    if (action=="look-sand" and not any(action in ids for ids in (menu.names.values() if menu else ()))
            and not options.outfits.get("sand") and not options.products.get("sand")):
        return "look- 用于衣柜，不是看沙滩。可以从地图核对听澜沙滩或看眼前地点的真实菜单。本次没有行动。"
    if action=="weed" and menu and menu.garden and options.weeds is None:
        # Missing plot details are not proof of an empty garden. Give the
        # resident a choice, and leave the native action available.
        if turn.get("weed_review")!=mem.revision:
            turn["weed_review"]=mem.revision
            return "当前畦况里没看到明确的杂草标记，尚未除草。可核对地块，若仍想试，可再次选 weed。"
    if action in _BARE_CAST and not any(action in codes for codes in (menu.names.values() if menu else ())):
        return options.bait_choices()
    if action.startswith("cast-") and options.fishing and action not in options.baits:
        return options.bait_choices()
    if menu and options.shop and action in ("clay-pot","buy-clay-pot","claypot","砂锅") and (
            "clay-pot" not in options.products and not any(p.name=="砂锅" for p in options.products.values())
            and not any(action in ids for ids in menu.names.values())):
        seen=turn.setdefault("shelf_checks",set())
        key=(state.section,"clay-pot")
        if key not in seen or action!="clay-pot":
            seen.add(key)
            location=state.shelves.get("clay-pot")
            hint=f"上次见到砂锅在{location}，请先核对。" if location and location!=state.section else "可以查看生鲜区或其他分区的实际货架。"
            return "本区菜单未列砂锅，换写法也不能跨区购买，未付款。"+hint+"若已另行核实，可用准确编号。"
    product = options.products.get(options.product(action))
    price_check = (product and product.unit_price and not product.sold_out
                   and (not state.funds or not 0 <= now - state.funds[1] < 90))
    inventory_check = ((action == "diary" and not options.has_diary)
                       or action.startswith("carry-") or (action.startswith("cast-") and not options.fishing))
    fertilizer=bool(re.fullmatch(r"fert-\d+",action))
    if fertilizer and options.manure is not None:
        # A newer explicit field count supersedes an older bag count.
        if state.bag and state.bag.at<=turn.get("menu",(0,0))[1]:
            state.bag.field_manure=options.manure
        elif state.bag and state.bag.fertilizer(now) is not None:
            options.manure=state.bag.fertilizer(now)
    need_fertilizer=bool(fertilizer and options.manure is None and
                         (not state.bag or state.bag.fertilizer(now) is None))
    if 0<=now-condition.get("last",0)<86400:
        if condition.get("reason")=="stock" and not (fertilizer and options.manure is not None):
            inventory_check=True
        if condition.get("reason")=="money" and (not state.funds or not 0<=now-state.funds[1]<90):
            price_check=True
    if price_check or need_fertilizer or inventory_check and (not state.bag or not 0 <= now - state.bag.at < 90):
        if not await _read(plugin, event, turn, "world_profile"):
            return "物品核对期间现场或安排有变化，这次没有执行。"
    if menu and menu.garden and action in ("bug","捉虫") and menu.pests is not True:
        if menu.pests is False:
            return "地里明确显示没虫，这次未捉。地块变化后可再检查。"
        # Absence of a flag is not proof. Offer the uncertainty once and
        # leave the resident free to try the actual native verb.
        if turn.get("pest_review")!=mem.revision:
            turn["pest_review"]=mem.revision
            return "最新畦况没标出虫害，尚未捉虫。若仍想现场尝试，可再次选 bug。"
    # Looking at an item does not buy it. Never strip look- or replace it
    # with the product ID, even in a conversation about buying clothes.
    if (menu and options.shop and not action.startswith("look-")
            and options.product(action) == action and action not in options.products):
        # Partial menus can omit a real native action. Present the discrepancy once
        # without converting an off-screen ID into an order for a different product.
        shopping = ("count" in args or _SHOPPING.search(turn["human"] + turn["previous"])
                    or action in ("vermicelli", "sesame-oil"))
        if (action not in _NON_PRODUCT and action not in menu.names
                and not any(action in ids for ids in menu.names.values())
                and (action.startswith("buy-") or _PAIR.fullmatch(action)
                     or shopping and re.fullmatch(r"[a-z][a-z-]{1,36}", action))):
            seen = turn.setdefault("unlisted_products", set())
            if action not in seen:
                seen.add(action)
                return "当前货架没列出这个编号，尚未付款。可以看完整菜单、换店，或使用已核实的其他动作编号。"
    return ""


def riding(turn,args,now):
    """Only preserve the current ride on an ordinary, live destination change."""
    route=turn["memory"].checks.route
    mode=args.get("by")
    if (not mode or not args.get("place") or route.mode not in ("ebike","bike")
            or mode==route.mode or not (0<=now-route.seen<=90 and now<route.eta)):
        return ""
    mark_order=turn.get("order")
    human="" if turn["auto"] else turn.get("human","")
    specified=(turn.get("travel_mode") or mark_order and mark_order[0].replacement
               or re.search(r"走路|步行|走过去|走回|徒步|下车|换车|停好车|改坐|打车|公交|地铁|骑车|自行车|电动车",human))
    if (mode!="walk" or specified or set(args)-{"place","by","request_id","requestId"}
            or args["place"] in (route.target,route.destination)):
        return f"现正骑车，途中改道需沿用 {route.mode}。尚未改道，想换交通方式可先查停车或结束行程的选项。"
    args["by"]=route.mode
    mark("world_go","resolved","current_ride")
    return ""


def vacancy(raw):
    """A native work offer only. The first number is capacity, the second occupancy."""
    for line in raw.splitlines():
        if not line.startswith(("打零工（world_do","打工（world_do","招工（world_do")) or "work" not in line:continue
        when=re.search(r"最早\s*((?:[01]\d|2[0-3]):[0-5]\d)\s*有人下班",line)
        hint=f"店里说最早 {when[1]} 有人下班。" if when else ""
        match=re.search(r"招\s*(\d{1,4})\s*(?:个|人)[，, ]+\s*现在\s*(\d{1,4})\s*(?:个|人)(?:在)?上班",line)
        if match:return int(match[1]),int(match[2]),hint
        match=re.search(r"(?:人手|已满|在岗|在班|上班中)[^。\d]{0,8}(\d{1,4})\s*/\s*(\d{1,4})",line)
        if match:return int(match[2]),int(match[1]),hint


_FLOOR=re.compile(r"^(?:第|地上|地下)?[一二三四五六七八九十百两\d]{1,4}(?:楼|层)(?:大厅)?$|^(?:B?\d{1,3}F|F\d{1,3})$",re.I)


async def local_floor(plugin,event,turn,args):
    """Only use an exact, currently offered local name. Don't invent a city ID."""
    from . import action_continuity as actions
    place=args.get("place")
    if not isinstance(place,str) or not _FLOOR.fullmatch(place):return ""
    menu=_menu_from_snapshot(event,turn,time.time())
    if (not menu or place not in menu.local_places) and not (menu and menu.full):
        if not await _read(plugin,event,turn,"world_now"):
            return "查看楼层时现场有变化，还没走动。"
        menu=actions.current_menu(turn,time.time())
    options=sorted(menu.local_places) if menu else []
    if place in options and not args.get("by"):return ""
    mark("world_go","choose","local_floor")
    return ("楼层需要用所在场馆列出的分区全名，不填交通方式。还没移动。"+
            ("当前分区有"+"、".join(options)+"。" if options else "没有核实到这个分区，请查看现场或地图中的目的地编号。"))


def presence(raw,number,now):
    """Absence on a partial or paged list cannot prove a fish is away."""
    from dafeiyu.world.companion_scene import parse_scene, PEOPLE
    scene=parse_scene(raw,now) if raw else None
    if not scene:return None
    def matches(labels):return any(x.endswith('#'+number) for x in labels)
    if matches(scene['nearby']):return True
    if matches(scene['away']):return False
    # A current, native presence line may accompany a new message on a
    # compact city page with no roster. Do not infer absence for other IDs.
    for line in raw.splitlines():
        if (re.fullmatch(r"现在[：:](?:[^#\s（）<>，、：]{1,20}#\d{1,12}[、，, ]*)+还在这里[。]?",line)
                and number in re.findall(r"#(\d{1,12})",line)):
            return True
    pages=[s for s in raw.splitlines() if PEOPLE.fullmatch(s)]
    if len(pages)!=1 or "页" in pages[0]:return None
    number_here=int(re.search(r"\d+",pages[0])[0])
    if len(scene['nearby'])==number_here:return False
    return None


async def speech_check(plugin,event,turn,number,args):
    from dafeiyu.world.availability import evidence, day
    from . import action_continuity as actions
    mem=turn["memory"]
    facts=evidence(mem)
    now=time.time()
    raw=actions.current_overview(event,turn) if turn.get("native_overview") or mem.revision==turn.get("revision") else ""
    if not args.get("with") and facts.say_day!=day(now) and not args.get("give"):return ""
    local=presence(raw,number,now) if number else None
    if (not raw or local is None) and facts.say_day==day(now) and number and args.get("text") and not args.get("answer"):
        if not await _read(plugin,event,turn,"world_now"):
            return "刚才核对现场时有变化，消息尚未发出。"
        now=time.time()
        raw=actions.current_overview(event,turn)
        local=presence(raw,number,now)
    return facts.rate(now) or facts.group_note(raw,args,now) or facts.say_note(args,number,local,now)


def roster_status(raw,number):
    """Negative evidence requires the full native friend list, never a bio."""
    labels=directory_labels(raw)
    if any(x.endswith('#'+number) for x in labels):return True
    if re.fullmatch(r"(?:你)?(?:目前|现在)?(?:还)?没有好友[。！]?",raw.strip()):return False
    head=raw.partition("\n")[0].strip()
    m=re.fullmatch(r"(?:你的)?好友(?:列表)?[（( ](?:共)?\s*(\d+)\s*(?:个|位|只)?[）) ]?[：:]",head)
    if m and "页" not in raw and len(labels)==int(m[1]):return False
    return None


async def contact_check(plugin,event,turn,number,*,request=False):
    from . import action_continuity as actions
    mem=turn['memory']
    rev=mem.revision
    view=actions.current_overview(event,turn) if turn.get("native_overview") or rev==turn["revision"] else ""
    local=presence(view,number,time.time())
    denied=number in turn.get('remote_nonfriends',set())
    if local is True:
        turn.get('remote_nonfriends',set()).discard(number)
        return ""
    if (request or denied) and local is None:
        if not await _read(plugin,event,turn,"world_now"):
            return "现场变化，尚未联系对方。"
        local=presence(actions.current_overview(event,turn),number,time.time())
        if local is True:
            turn.get('remote_nonfriends',set()).discard(number)
            return ""
    if not denied and local is not False:return ""
    if request:
        mark("world_friends","choose","meet_first")
        return "还没有确认和对方在同一处，好友申请尚未发送。等实际见面或查看当前在场名单后再决定。"
    if not denied:
        if not fish_tool(turn.get("tools"),"world_friends"):return ""
        if "friend_raw" not in turn:
            f=dict(tools=turn["tools"],event=event,scope=mem.identity[0],context=plugin.context)
            raw=await read_world(f,"world_friends",{"action":"list"})
            if not actions.still_bound(plugin,event,turn) or rev!=mem.revision or stopped(turn,event):
                return "会话或地点已改变，消息未发。"
            turn["friend_raw"]=raw
            turn["friend_directory"]=directory_labels(raw)
        if roster_status(turn['friend_raw'],number) is not False:return ""
    mark("world_say","choose","needs_friend")
    return "对方目前不在场，异地传话需要好友关系。这次还没发出。可以等见面、查看对方位置或核实最新好友关系。"


def directory_labels(raw):
    """Only roster rows. Ignore quotations, bios, forwarded messages and tool mail."""
    from .peer_history import PEER
    if raw.startswith("[E_"):return set()
    labels=set()
    for line in raw.splitlines():
        if line.startswith((">","——","新消息：","未读：")):break
        line=re.sub(r"^(?:你的)?(?:好友|朋友)(?:列表)?[：:]\s*","",line)
        fields=line.removeprefix("· ").partition(" —— ")[0].split("、")
        if all(PEER.fullmatch(s.strip()) for s in fields):
            labels.update(s.strip() for s in fields)
    return labels


async def recipient(plugin,event,turn,args):
    """Resolve only an exact name on this fish's current, bound evidence."""
    from . import action_continuity as actions, handovers, peer_history
    from dafeiyu.world.companion_scene import parse_scene
    value=args.get("fish")
    if not value or actions.PEER.fullmatch(str(value)):return ""
    if not isinstance(value,str) or not re.fullmatch(r"[\w·-]{1,15}",value) or value.isdecimal():
        return "尚未发送。请核对收件鱼的完整 名字#编号 或 #编号。"
    mem=turn["memory"]
    now=time.time()
    rev=mem.revision
    live=set()
    if turn["auto"] and not event.get_extra("fishworld_manual_wake"):
        live.update(f"{name}#{num}" for num,(name,_) in handovers.signals(event).items())
    overview=actions.current_overview(event,turn)
    if overview and (turn.get("native_overview") or turn["revision"]==rev):
        scene=parse_scene(overview,now)
        if scene:
            live.update(scene["nearby"])
            for line in overview.splitlines():
                if re.fullmatch(r"[^>#\s（）]+#\d{1,12}（(?:消息|当面|留言)[，,]\s*(?:今天|昨天|前天|(?:\d{4}-)?\d\d-\d\d)\s+\d\d:\d\d(?:[，,]\s*[^（）]{1,60})?）[：:]",line):
                    live.add(line.partition("（")[0])
    def matching(labels):
        return {p[2] for label in labels if (p:=peer_history.PEER.fullmatch(label)) and p[1]==value}
    # An old talk record may warn of a namesake but cannot authorise a send.
    state=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls.store.data
    known=matching(state.get("talk_at") or {})
    if not matching(live) and fish_tool(turn.get("tools"),"world_friends"):
        if "friend_directory" not in turn:
            f=dict(tools=turn["tools"],event=event,scope=mem.identity[0],context=plugin.context)
            mark("world_friends","read","recipient")
            raw=await read_world(f,"world_friends",{"action":"list"})
            if not actions.still_bound(plugin,event,turn) or rev!=mem.revision or stopped(turn,event):
                return "会话或现场已经变化，消息尚未发送。"
            turn["friend_directory"]=directory_labels(raw)
            turn["friend_raw"]=raw
    live.update(turn.get("friend_directory",()))
    ids=matching(live)
    if len(ids|known)>1:
        mark("world_say","choose","namesakes")
        return "同名鱼友不止一位，尚未发送。请按你想联系的那位的完整编号选择。"
    if (len(ids)!=1 or not args.get("text") or args.get("invite") not in (None,False)
            or set(args)-{"fish","text","invite"}):
        mark("world_say","choose","verify_recipient")
        return "尚未发送。请按现场或好友名单核实完整的名字和编号，涉及邀请或物品时请直接填编号。"
    args["fish"]=value+"#"+next(iter(ids))
    mark("world_say","resolved","unique_peer")
    return ""


def exercise_choice(event,turn,now):
    from .action_continuity import current_menu, current_overview, raw_text, recent_activity
    if (not turn.get("auto") or event.get_extra("fishworld_manual_test")
            or event.get_extra("fishworld_manual_wake") or event.get_extra("dafeiyu_semantic_forgetting")):
        return True,{}
    mem=turn["memory"]
    if mem.revision!=turn.get("revision"):return False,{}
    raw=current_overview(event,turn)
    snapshot=event.get_extra("fishworld_heartbeat_snapshot")
    observed=(turn.get("menu") or (None,None))[1]
    if snapshot:
        if (tuple(snapshot.get("scope") or ())!=mem.identity[0]
                or snapshot.get("wake_id")!=event.get_extra("fishworld_wake_id")):
            return False,{}
        # Receiving a queued heartbeat again is not a new body observation.
        if raw==raw_text(snapshot.get("result")):observed=snapshot.get("at")
    return exercise.choices(raw,mem.view,current_menu(turn,now),recent_activity.genuine_signals(event),
                            observed,now,mem.recent_activity.step)


def live_hint(plugin,event,turn):
    """Current turn only. A later tool footer can supersede the wake's packet."""
    from . import action_continuity as actions
    if (event.get_extra(actions.KEY) is not turn
            or not actions.still_bound(plugin,event,turn) or stopped(turn,event)):
        return ""
    now=time.time()
    mem=turn["memory"]
    shared=mem.shared.hint(turn,mem.checks.route,now)
    if not turn["auto"]:return shared
    guard=event.get_extra("fishworld_heartbeat_travel_guard")
    snapshot=event.get_extra("fishworld_heartbeat_snapshot")
    hints=[shared] if shared else []
    current,choice=exercise_choice(event,turn,now)
    if choice:
        hints.append("运动与休息："+"，".join(k+"="+("、".join(v) if isinstance(v,list) else v) for k,v in choice.items()))
    elif not current and turn.get("exercise_observed"):
        hints.append("先前体感只代表观察当时，当前精力和恢复情况未核实。")
    if receipt:=event.get_extra("fishworld_practice_outcome"):
        hints.append("最近一次城市操作核对："+receipt+"。开始或预计结束不等于做完。")
    if (snapshot and guard and getattr(guard,"snapshot",None) is snapshot
            and tuple(snapshot.get("scope") or ())==mem.identity[0]
            and snapshot.get("wake_id")==event.get_extra("fishworld_wake_id")
            and guard.activity and now<guard.activity[1]):
        label,end=guard.activity
        until=datetime.fromtimestamp(end,SHANGHAI).strftime("%H:%M")
        hints.append(f"当前「{label}」预计 {until} 结束。想接着做下一件事，可以先结束本轮，等完成后再决定。"
                     f"想现在换活动，可为新动作填 interrupt_activity={label}。")
        if getattr(guard,"conflict",None)==guard.activity:
            hints.append("刚才冲突的动作未发送。原参数重试不会推进时间。")
    if running:=mem.view.packet(now).get("正在执行的动作"):
        hints.append("已在做，无需重开："+"、".join(f"{name}（{code}）" for code,name in running.items()))
    if not hints:return ""
    return "本轮活动提示（仅供选择，仍可聊天或另作安排）："+" ".join(hints)


def _garden_needs(event,fish,now):
    """Use only the bound kitchen's current menu estimate. Never load or refresh its cache."""
    kitchen=getattr(fish,"kitchen",None)
    cache=getattr(kitchen,"cache",None)
    if not cache or kitchen.closed or kitchen.pending_at or (kitchen.job and not kitchen.job.done()):return {}
    module=sys.modules.get(type(kitchen).__module__)
    if not callable(getattr(module,"eligible",None)) or not module.eligible(fish,event):return {}
    epoch=event.get_extra("dafeiyu_context_epoch")
    token,home=cache
    if token!=module.evidence.scope(fish.store.data,epoch) or home.get("epoch")!=epoch:return {}
    book=home.get("book",{})
    pantry=module.evidence.current_pantry(book,now)
    estimate=home.get("estimate") or {}
    if not pantry or not home.get("menu") or not pantry["at"]<=estimate.get("at",0)<=now:return {}
    needs=estimate.get("need",{})
    shortages=module.evidence.current_shortages(book,needs,now)
    result={}
    for name,total in needs.items():
        if name in pantry.get("unknown",()) or name in estimate.get("unverified",()):continue
        missing=shortages.get(name)
        if type(total)is not int or total<=0 or estimate.get("missing",{}).get(name)!=missing:continue
        # An empty shortage result alone does not establish that the pantry covers the dish.
        held=pantry["stock"].get(name,0)
        if type(held)is not int or held<0:continue
        if type(missing)is int and missing>0:result[name]=missing
        elif held>=total:result[name]=0
    return result


def decision_hints(event,turn,menu,fish,now):
    """Display current constraints before action selection, without filtering tools."""
    mem=turn["memory"]
    from dafeiyu.world.availability import evidence
    out=evidence(mem).hints(now)
    current_energy,choice=exercise_choice(event,turn,now)
    if choice:
        out["运动与休息"]=choice
        turn["exercise_observed"]=True
    guard=event.get_extra("fishworld_heartbeat_travel_guard")
    snapshot=event.get_extra("fishworld_heartbeat_snapshot")
    def clock(t):return datetime.fromtimestamp(t,SHANGHAI).strftime("%H:%M:%S")
    activity,compatible=None,()
    if snapshot and guard and getattr(guard,"snapshot",None) is snapshot:
        activity,compatible=guard.activity,guard.compatible
    elif (snapshot and tuple(snapshot.get("scope") or ())==mem.identity[0]
            and type(snapshot.get("at")) in (float,int)
            and mem.revision==turn.get("revision") and 0<=now-snapshot.get("at",0)<=90):
        # Dialogue context is usually built before the travel guard attaches.
        # Use its very same parser, including the native hands-free list.
        from .action_continuity import current_overview
        # Both plugin loaders already import this helper through fishing.
        # Never initialise another copy of FishWorld while building a hint.
        parent=type(fish).__module__.rpartition(".")[0]
        for package in dict.fromkeys((parent,"data.plugins.astrbot_plugin_fishworld","astrbot_plugin_fishworld")):
            if package.rpartition(".")[2]!="astrbot_plugin_fishworld":continue
            parser=getattr(sys.modules.get(package+".heartbeat_activity"),"from_overview",None)
            if callable(parser):
                activity,compatible=parser(current_overview(event,turn),now)
                break
    if activity and now<activity[1]:
        label,end=activity
        out["进行中"]=dict(活动=label,结束=clock(end),可同时做=sorted(compatible),
                选择="能聊天、等到结束或另作安排。若确实决定提前结束再填 interrupt_activity，别重开正在做的事。")
        if "打零工" in label or "上班" in label:
            out["班上安排"]="先看是否有待处理的活和截止时间。打窝、抛竿要在钓点，若打算继续上班，可留到下班后再做。"
    if menu and menu.options.shop:
        if "clay-pot" not in menu.options.products:
            location=mem.checks.shelves.get("clay-pot")
            if location and location!=mem.checks.section:out["砂锅上次所在货架"]=location
        out["看衣服"]="看款式和购买是不同操作。查看用现场提供的 look- 编号，真的决定购买才用商品编号。"
        if any(k.startswith('acc-') or k=='xmas-hat' for k in menu.options.products):
            out["配饰"]="货架不代表持有。按已有物品选，配饰要单独穿脱，别拼到衣服编号中。"
    if (getattr(mem,"pending_food_event",0) and mem.view.fresh(now) and mem.view.place.partition(" · ")[0]=="家"
            and not event.get_extra("fishworld_due_p0")):
        out["食品待核对"]="有一次厨房检查尚未完成。空闲时会看最新清单，若想先忙别的，可选 skip_tidy。"
    if fish and getattr(fish,"store",None):
        state=fish.store.data
        cast=state.get("fishing") or {}
        at=cast.get("at")
        if (cast.get("scope")==list(mem.identity[0]) and type(at) in (int,float) and 0<=now-at<300):
            out["本竿"]=dict(开始=clock(at),四分钟复查=clock(at+240),最晚复查=clock(at+300),
                           等待="可以正常聊天。系统核对这竿结束后再选下一步。")
    route=mem.checks.route
    if mem.view.fresh(now) and mem.view.place.partition(" · ")[0]=="家":
        out["出门前"]="结合天气、身上穿的和接下来的活动，自行决定是否先换装、带上用品或收好其他物品。出发后路上不能换装。"
    if route.seen<=now<route.eta:
        out["换衣时机"]="已经在路上，换装需等到达。"
    vacancy=mem.checks.obstacles.get(("world_do","work",1))
    if vacancy and vacancy[2]=="staff" and vacancy[0]==route.place and now<vacancy[1]:
        out["当前招工"]=vacancy[3]
    if route.mode in ("bike","ebike") and 0<=now-route.seen<=90 and now<route.eta:
        out["途中改道"]=dict(当前方式=route.mode,预计到达=clock(route.eta),走法="途中换目的地沿用当前方式")
    if menu and menu.garden:
        out["地里的活"]=dict(几畦一起=menu.garden,虫害={True:"有虫",False:"明确无虫",None:"未见明确标记"}[menu.pests])
        if getattr(menu,"field_rows",None):
            seen=(turn.get("menu") or (None,now))[1]
            try:
                needs=_garden_needs(event,fish,now) if turn.get("auto") else {}
            except (AttributeError,TypeError,KeyError,ValueError,OverflowError):
                # Optional kitchen evidence must not make the native menu unusable.
                needs={}
            out["地里的活"].update(garden.summary(menu.field_rows,seen,now,needs))
        out["地里的活"]["杂草"]={True:"有草",False:"明确无草",None:"未见明确标记"}[menu.options.weeds]
        amount=menu.options.manure
        bag=mem.checks.bag
        if amount is None and bag:amount=bag.fertilizer(now)
        out["地里的活"]["农家肥"]=amount if amount is not None else "按实际袋数和畦号决定，不从菜单猜有货"
        out["地里的活"]["参数"]="播种、盖膜、揭膜、浇水、除草和捉虫按原编号，不填 count。施肥和采收按现场单位自行选数量。"
    laundry=[name for until,name in mem.checks.laundry.values() if until>now]
    if laundry and mem.view.place.startswith("家"):out["仍在洗或晾晒"]=laundry
    pending=[note for place,end,code,note in mem.checks.obstacles.values()
             if code in ("unripe","cookware","admission") and end>now and place==mem.checks.route.place]
    if book:=getattr(mem,"event_receipts",None):
        slots=[datetime.fromtimestamp(t,SHANGHAI).strftime("%m-%d %H:%M") for t in book.upcoming(now)]
        if slots:out["已确认报名的宴席"]=slots
    if pending:out["最近核实的条件"]=list(dict.fromkeys(pending))
    work=turn.get("work_view")
    if work and work[0]==mem.revision and 0<=now-work[1]<=90 and work[2].offer:
        out["班上这件活"]="同一件活的 task 编号是备选项，只选自己决定的一项。后续新活即使同编号也独立处理。"
    if turn.get("auto") and snapshot and mem.revision==turn.get("revision"):
        from .action_continuity import current_overview
        from dafeiyu.world.observation import personal_fields
        stamp=(turn.get("menu") or (None,snapshot.get("at",0)))[1]
        view=personal_fields(current_overview(event,turn)) if 0<=now-stamp<=90 else {}
        if view:
            facts={"核对时间":clock(stamp),"位置":view["你在"]}
            body=view.get("身体","")
            if body and not current_energy:
                body=" · ".join(p.strip() for p in body.split("·") if not exercise.energy(p.strip()))
            if body:facts["身体"]=body
            funds=mem.checks.funds
            if funds and 0<=now-funds[1]<90:facts["钱包贝"]=funds[0]
            bag=mem.checks.bag
            if bag and 0<=now-bag.at<90:
                facts["随身已核实的物品种类"]=sum(n>0 for n in bag.carried.values())
                if not bag.complete:facts["清单"]="部分，未列出不代表没有"
            facts["判断"]="按现场地点、余时、体力、库存和实价选行动。缺少决定所需的信息才查，回执有变化以新的为准。"
            out["行动前"]=facts
        if callable(getattr(fish,"practice_advice",None)):
            try:
                advice=fish.practice_advice(event,menu,turn.get("tools"),now)
                if isinstance(advice,dict) and advice:
                    out["生活经验"]=advice
                    LOG.info("[city-practice] choices=ready habits=%d explore=%d rules=%d",
                             len(advice.get("跨日记录",{})),int("探索" in advice),len(advice.get("曾遇到的条件",[])))
            except (AttributeError,TypeError,KeyError,ValueError,OverflowError):
                LOG.warning("[city-practice] skipped unavailable context")
    return out


def validate(turn, tool, args, now):
    from . import action_continuity as actions
    from .world_attempts import payment_goal
    state = turn["memory"].checks
    if note := state.check(tool, args, now):
        return note
    if tool != "world_do":
        return ""
    menu = actions.current_menu(turn, now)
    options = menu.options if menu else Options("")
    order = turn.get("order")
    if (order and order[0].changed_purchase_at > order[1] and
            (args.get("id") in options.products or str(args.get("id")).startswith("buy-"))):
        return "刚才购买安排已经改变，旧的这一笔没有付款。"
    if note := options.validate(args, state.funds, now):
        return note
    if payment_goal(args.get("id"),args.get("repeat_for")) in turn.get("paid_here", set()):
        return "本轮这件商品已经付款。若确实想再买一笔，选好这次的数量并用 repeat_for 说明新打算。"
    return ""
