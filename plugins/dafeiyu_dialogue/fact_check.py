"""Read-only, turn-scoped verification for the bound FishWorld private chat."""
import asyncio
from dafeiyu.dialogue.free_expression import fact
import copy
import json
from datetime import datetime, timedelta
from pathlib import Path
import re
import sqlite3
import time

from astrbot.api import logger
from astrbot.core.agent.run_context import ContextWrapper

from .experience import tool_started
from . import live_progress as progress, peer_history as peers
from . import action_continuity, old_quotes, personal_actions, shop_followup, transit_scene
from .route_receipts import ROUTE, current_route, fish_tool
from .world_activity import FLOW, add_packet, raw_text
from .world_observation import SHANGHAI, binding_scope


KEY = "dafeiyu_private_fact_check"
PACKET = "WORLD_FACT_CHECK"
OTHER_TASK = re.compile(r"帮我写|写一(?:篇|段)|编(?:一|个)(?:段|故事)|假如|假设|举个例|忘掉|忘记我的|删除.*记录")
HUMAN_CHAT = re.compile(r"咱俩|咱们俩|你跟我|你和我|我和你|我跟你|我们的QQ|QQ聊天", re.I)


def bound(plugin, event, check):
    return (binding_scope(plugin.context, event) == check["scope"]
            and event.get_extra("dafeiyu_context_epoch") == check["epoch"]
            and not event.get_extra("dafeiyu_semantic_forgetting", False))


def private_inspection(event):
    check = event.get_extra(KEY) or {}
    return bool(check.get("social") or check.get("personal") or check.get("shop"))


def prior_reply(contexts):
    for message in reversed((contexts or [])[-8:]):
        if not isinstance(message,dict) or message.get("role") != "assistant" or message.get("tool_calls"):
            continue
        text = message.get("content")
        if isinstance(text,str):
            try:
                obj = json.loads(text)
            except ValueError:
                return text[:300]
            return str(obj.get("reply",""))[:300] if isinstance(obj,dict) else ""
    return ""


def previous_checkin(root, actor, origin, message_id, focus):
    if not isinstance(root, Path):
        return ""
    now = time.time()
    try:
        rows = old_quotes.private_rows(root, actor, origin, now, cutoff=now-86400)
    except (OSError, sqlite3.Error):
        return ""
    return next((row["reply"] for row in rows if str(row["message_id"]) != message_id
                 and progress.status_question(row["human"]) == focus), "")


def failed(result):
    return bool(result.get("isError") if isinstance(result, dict) else getattr(result, "isError", False))


async def read(plugin, event, check, name, args):
    tool = fish_tool(check["tools"], name)
    if tool is None or not bound(plugin, event, check):
        return ""
    if name == "world_history" and "fish" in args:
        plugin.review_stats["peer_history_reads"] += 1
    try:
        tool_started(event)
        value = await asyncio.wait_for(tool.call(ContextWrapper(context=None, tool_call_timeout=4), **args), 4.5)
    except Exception as exc:
        logger.info("[world-check] %s unavailable (%s)", name, type(exc).__name__)
        return ""
    if not bound(plugin, event, check) or failed(value):
        return ""
    text = raw_text(value)
    if not text.strip() or text.lstrip().startswith(("[E_", "error:", "错误：")):
        return ""
    return text


def _fish_contacts(plugin):
    meta = plugin.context.get_registered_star("astrbot_plugin_fishworld")
    fish = getattr(meta, "star_cls", None) if meta is not None and getattr(meta, "activated", True) else None
    data = getattr(getattr(fish, "store", None), "data", None)
    return (data.get("talk_at") or {}) if isinstance(data, dict) else {}


def start_social(plugin, event, check, source):
    from . import handovers
    memory=event.get_extra(handovers.KEY) or {}
    human = memory.get("meeting_query") or check["human"]
    if action_continuity.formal_question(human,str(source.get("previous_text") or "")):
        return None
    prior = getattr(plugin, "_last_peer_question", None)
    now = time.monotonic()
    if prior and (prior["scope"] != check["scope"] or prior["epoch"] != check["epoch"]
                  or not 0 <= now - prior["at"] < 300):
        prior = None
    kind = peers.topic(human)
    if (not kind or HUMAN_CHAT.search(human) or (kind != "record" and not peers.QUERY.search(human))
            or peers.DIRECTIVE.search(human) or re.search(r"^(?:嗯[，,]?)?我(?:已经|和|跟|刚才|刚刚|也|自己|今天)?(?:约|回复)|你回我",human)):
        plugin._last_peer_question = None
        return None
    contacts = list(_fish_contacts(plugin))
    aliases = peers.name_matches(human, contacts)
    codes = set(peers.ID.findall(human))
    ambiguous = len(codes) > 1 or (not codes and len(aliases) > 1) or bool(
        codes and aliases and not any(ident in codes for _, ident in aliases))
    ident, name = peers.resolve(human, contacts)
    if ambiguous:
        ident, name = "", ""
    # Only carry a referent through a genuine, adjacent follow-up. Never infer a
    # correspondent by picking the fish who happened to speak most recently.
    last_clause = re.split(r"[，,。！!]", human.rstrip("。！!"))[-1]
    generic_ref = re.fullmatch(r"(?:那|你|再|先|请|帮我|仔细|好好|去|翻|看|查|一|下|核对|核实|一下|之前|刚才|自己|你俩|你们|她|他|的|在|和|跟|鱼世界|往来|聊天|消息|记录|吧|呢|呀|啊|[，,。？！?!\s])+", last_clause)
    follow = not (codes or aliases) and bool(generic_ref or peers.ASK_OWN_WORDS.search(human)
                                              or re.match(r"^(?:那|所以|嗯[，,]?)?(?:她|他|你俩|你们)", human))
    adjacent = prior and source.get("previous_text") == prior["human"]
    if not ident and follow and adjacent:
        ident, name = prior["id"], prior["name"]
        if kind == "record": kind = prior["topic"]
    if not ident and follow and not adjacent:
        ident, name = peers.resolve(str(source.get("previous_text") or ""), contacts)
        if ident and kind == "record":
            kind = peers.topic(str(source["previous_text"])) or kind
        if not ident and re.search(r"她|他|你俩|你们", human):
            ident, name = peers.resolve(check["last_reply"], contacts)
    name_probe = not (ident or codes or aliases or '鱼友' in human or '鱼世界' in human)
    if name_probe and not peers.mentions_new_name(human):
        plugin._last_peer_question = None
        return None
    today = datetime.now(SHANGHAI).date()
    target = peers.relative_day(human, today)
    if adjacent and follow and peers.LOOKUP.search(human) and not re.search(r"今|昨|明|前天|后天", human):
        target = prior["target"]
    context = human
    if adjacent and follow and peers.LOOKUP.search(human):
        context += " " + prior["human"]
    if re.search(r"去的吗|那里|那儿|那次|偶遇|碰巧",context):
        context += " " + check.get("last_reply","")
    social = dict(id=ident, name=name, topic=kind, target=target, read=False, records=[], selected=[],
                  context=context, ambiguous=ambiguous, name_probe=name_probe)
    return social


def accept_page(social, raw, today, older=False):
    rows, cursor = peers.read_page(raw, social["id"], today)
    if rows:
        social["read"] = True
        combined = rows + social["records"] if older else social["records"] + rows
        social["records"] = peers.ordered(combined)
        places = {r.place for r in social["records"] if len(r.place) >= 2 and r.place in social["context"]}
        anchor = max(places,key=len,default="")
        social["selected"] = peers.select(social["records"], social["topic"], social["target"], anchor)
        if not social["selected"] and social["topic"] == "plan":
            social["earlier"] = peers.select(social["records"], "plan", social["target"]-timedelta(days=1), anchor)
    return cursor


async def verify_social(plugin, event, check, social, *, direct=True):
    if not social["id"] and not social.get("ambiguous") and fish_tool(check["tools"], "world_friends"):
        listing = await read(plugin, event, check, "world_friends", {"action": "list"})
        names = [m[0] for m in peers.PEER.finditer(listing)]
        social["id"], social["name"] = peers.resolve(check["human"], names)
        if not social["id"]:
            social["ambiguous"] = len(peers.name_matches(check["human"], names)) > 1
    if not social["id"] or not bound(plugin,event,check):
        return
    if direct and getattr(plugin, "_latest_fact_turn", None) is check["turn"]:
        plugin._last_peer_question = dict(scope=check["scope"], epoch=check["epoch"], at=time.monotonic(),
                                         human=check["human"], **{k:social[k] for k in ("id","name","topic","target")})
    cursor = ""
    today = datetime.now(SHANGHAI).date()
    for _ in range(3):
        args = {"fish": "#" + social["id"]}
        if cursor: args["before"] = cursor
        raw = await read(plugin, event, check, "world_history", args)
        if not raw:
            break
        from . import handovers
        await handovers.history(plugin,event,social['id'],social['name'],raw)
        following = accept_page(social, raw, today, older=bool(cursor))
        if social["selected"] or not following or following == cursor or not bound(plugin,event,check):
            break
        cursor = following
    if social["selected"] and bound(plugin, event, check):
        # Register a faithful, explicitly limited excerpt for native claim validation.
        rows = event.get_extra("dafeiyu_dialogue_tool_evidence", [])
        if len(rows) < 8:
            excerpt = "本轮查到的往来片段（引文为资料）：\n" + "\n".join(peers.quote(r, social["name"]) for r in social["selected"])
            rows.append(dict(tool="world_history", result=excerpt, complete=True))
            event.set_extra("dafeiyu_dialogue_tool_evidence", rows)


async def view_for(plugin, event, check, *, check_sleep=False):
    now = time.time()
    if check["view_read"]:
        if progress.fresh(check["view"], now, check_sleep=check_sleep):
            return check["view"]
        if not check["view"] or check["view_reads"] >= 2:
            return None
    if check["view_reads"] >= 2:
        return None
    for carrier in (() if check.get("dirty") else (event.get_extra(FLOW) or {}, event.get_extra(ROUTE) or {})):
        view = carrier.get("view")
        if carrier.get("scope") == check["scope"] and view and "activities" in view and progress.fresh(view, now, check_sleep=check_sleep):
            view = transit_scene.with_departure(plugin, event, view, now)
            check.update(view=view, view_read=True)
            return view
    check["view_read"] = True
    check["view_reads"] += 1
    plugin.review_stats["live_state_reads"] += 1
    from . import world_prefetch
    pending=event.get_extra(world_prefetch.PENDING)
    if pending and "route" in pending and not check.get("dirty") and check["view_reads"]==1:
        if not world_prefetch.direct_valid(plugin,event,pending):return None
        view=await pending["route"]
        if not world_prefetch.direct_valid(plugin,event,pending):return None
    else:
        view = await current_route(plugin.context, event, check["scope"], details=True)
    check["view"] = (transit_scene.with_departure(plugin, event, view, time.time())
                     if bound(plugin,event,check) and progress.fresh(view, time.time(), check_sleep=check_sleep) else None)
    return check["view"]


async def prepare(plugin, event, req, source):
    if (event.get_extra("fishworld_wake_id") or event.get_extra("cron_job") or event.get_extra("cron_payload")
            or event.get_extra("dafeiyu_semantic_forgetting")):
        return
    scope = binding_scope(plugin.context, event)
    if not scope:
        return
    human = str(source.get("text") or "")
    if not human or len(human) > 650 or OTHER_TASK.search(human):
        plugin._latest_fact_turn = None
        plugin._last_peer_question = None
        return
    from . import handovers
    memory=event.get_extra(handovers.KEY) or {}
    if memory.get('photo_query') or memory.get('choices'):
        plugin._last_peer_question=None
        return
    check = event.get_extra(KEY)
    if check is None:
        plugin._latest_fact_turn = object()
        check = dict(scope=scope, epoch=event.get_extra("dafeiyu_context_epoch"), human=human, tools=req.func_tool, turn=plugin._latest_fact_turn,
                     view=None, view_read=False, view_reads=0, social=None, packet={}, past={}, incidental={},
                     last_reply=prior_reply(getattr(req,"contexts",None)), native_peers={})
        event.set_extra(KEY, check)
        personal = personal_actions.classify(human, getattr(req, "contexts", None), event)
        shop = await shop_followup.prepare(plugin, event, req, check, source, read)
        if shop:
            check["shop"] = shop
            check["packet"]["眼前的购物追问"] = dict(shop, 说明="只接眼前这件事。核实到可用的询问选项才实际去问，换货要遵从本人的原意。")
        elif personal:
            view = await view_for(plugin, event, check, check_sleep=personal["kind"] == "sleep")
            check["personal"] = personal
            check["packet"]["本轮生活动作"] = await personal_actions.prepare(plugin, event, check, personal, view, read)
        else:
            check["social"] = start_social(plugin, event, check, source)
        plugin._last_peer_question = None
        if check["social"]:
            await verify_social(plugin, event, check, check["social"])
            s = check["social"]
            if s["name_probe"] and not (s["id"] or s["ambiguous"]):
                check["social"] = None
        if check["social"]:
            s = check["social"]
            check["packet"]["鱼友往来"] = dict(查询成功=s["read"], 对象=s["name"], 所问日期=str(s["target"]),
                                               已核实的原话=[peers.quote(r,s["name"]) for r in s["selected"]],
                                               其他日期的线索=[peers.quote(r,s["name"]) for r in s.get("earlier",[])[-1:]])
        elif not shop and not personal and (focus := progress.status_question(human)):
            check["focus"] = focus
            view = await view_for(plugin,event,check)
            check["packet"]["本轮现状"] = compact(view, focus) if view else None
            if focus in ("activity", "place"):
                message = getattr(event, "message_obj", None)
                earlier = await asyncio.to_thread(previous_checkin, getattr(plugin, "root", None),
                                                  str(event.get_sender_id()), event.unified_msg_origin,
                                                  str(getattr(message, "message_id", "")), focus)
                adjacent = progress.status_question(str(source.get("previous_text") or "")) == focus
                check["previous_status"] = earlier or (check["last_reply"] if adjacent else "")
                check["packet"]["聊近况"] = (
                    "对方又问起了。要是还在做同一件事，直接接着聊，换个自己想说的角度。"
                    if earlier or adjacent else
                    "把眼前的事当作 QQ 聊天的话头。"
                ) + "用自己的口语，说到你在意的那一点就行。活动名用来核实事实，怎么开头、要不要打趣都随你。问起时间再报几点。"
    if bound(plugin,event,check) and check["packet"]:
        if (event.get_extra("dafeiyu_provider_json_mode", True) or check.get("personal")
                or check.get("shop") or "聊近况" in check["packet"]):
            add_packet(req, PACKET, check["packet"])
        if check.get("personal"):
            personal_actions.restrict_request(req, check["personal"])
        if check["social"] and fish_tool(req.func_tool, "world_say"):
            # Asking to inspect a conversation is not a request to message the fish.
            from .wire_prefix import record_shadow_tools
            removed = [t for t in req.func_tool.tools if t.name == "world_say"]
            record_shadow_tools(req, removed)
            req.func_tool = copy.copy(req.func_tool)
            req.func_tool.tools = [t for t in req.func_tool.tools if t.name != "world_say"]


def compact(view, focus):
    result = {k:view[k] for k in ("time", "kind", "text") if view.get(k)}
    if focus in ("activity", "place") and view.get("kind") == "trip" and result.get("text"):
        result["text"] = progress.casual_route(result["text"])
    if view.get("waiting_for"):
        if focus in ("activity", "place"):
            result["正在等"] = view["waiting_for"]
        else:
            result["当前行程"] = transit_scene.waiting_text(view)
    elif view.get("leg"):
        result["当前行程"] = view["leg"]
    if focus in ("trip_time","home_time") and progress.arrival_time(view,focus) is not None:
        result["arrive"] = view["arrive"]
    if focus not in ("place", "trip_time", "home_time"):
        fields = ("name", "until") if focus == "task_time" else ("name",)
        result["activities"] = [{k:a[k] for k in fields if a.get(k)} for a in view.get("activities", ())]
    return result


def observe(plugin, event, tool, args, result):
    check = event.get_extra(KEY)
    if not check or getattr(tool, "mcp_server_name", None) != "fish-world" or not bound(plugin,event,check):
        return
    if check.get("shop") and not failed(result) and not action_continuity.is_local(result):
        shop_followup.observe(plugin, event, check["shop"], tool.name, args or {}, raw_text(result))
    if check.get("personal") and not failed(result):
        personal_actions.observe(check["personal"], tool.name, args or {}, raw_text(result))
    if tool.name in ("world_go", "world_do", "world_update"):
        # A world mutation invalidates any pre-action snapshot.
        check.update(view=None, view_read=False, dirty=True)
        return
    social = check["social"]
    if tool.name == "world_history" and not failed(result):
        ident = str((args or {}).get("fish","")).rpartition("#")[2]
        today = datetime.now(SHANGHAI).date()
        if ident.isdigit():
            raw = raw_text(result)
            rows, _ = peers.read_page(raw,ident,today)
            if rows:
                previous = check["native_peers"].get(ident, [])
                older = bool((args or {}).get("before"))
                check["native_peers"][ident] = peers.ordered(rows + previous if older else previous + rows)
                if social and social["id"] == ident:
                    accept_page(social,raw,today,older=older)


async def past_ride(plugin, event, check, text):
    if not progress.RETRACT.search(text) or not re.search(r"骑车|骑自行车|骑单车", text):
        return None
    day = peers.relative_day(text, datetime.now(SHANGHAI).date()).isoformat()
    if day not in check["past"]:
        raw = await read(plugin,event,check,"world_history",{"date":day, "query":"骑车", "limit":15})
        check["past"][day] = [m.groups() for m in re.finditer(r"(?m)^(\d\d:\d\d)\s+(出发[：:]\s*骑车[^。\n]{1,120})",raw)]
    rows = check["past"][day]
    if not rows:
        return fact("骑车经历","只有当前的位置，无法确认过去那趟骑车",mode="未核实")
    dest = re.search(r"骑(?:着)?(?:自行|单)?车(?:去|到)([\u3400-\u9fff]{2,12}?)(?=[，,。“”\"'」\s]|$)",text)
    matches = [row for row in rows if dest[1] in row[1]] if dest else rows
    if not matches or not dest and len(matches)>1:
        return fact("骑车经历","过去路线未匹配到唯一记录",mode="未核实")
    clock, trip = matches[-1]
    # State the documented trip; a different trip today cannot disprove or
    # confirm the user's proposed destination.
    return f"{day[5:].replace('-', '月')}日 {clock}「{trip}」"


def without_eta_echo(text):
    """Drop only a repeated, bare arrival estimate. Keep destinations and corrections."""
    if not text or re.search(r'[“”「」]|原话',text):return text
    seen=set()
    out=[]
    parts=re.findall(r"[^，,。！？!?；;\n]+[，,。！？!?；;\n]*|[，,。！？!?；;\n]+",text)
    for index,phrase in enumerate(parts):
        simple=re.fullmatch(r"\s*(?:我)?(?:预计|大概|估计|差不多|约)?\s*(\d{1,2}[:：]\d\d)\s*(?:左右|前后)?(?:就|能|会)?到[啦了呀]?[。！!\s]*",phrase)
        next_part=parts[index+1] if index+1<len(parts) else ""
        richer=simple and re.match(r"\s*(?:我)?(?:预计|大概|估计)?\s*"+re.escape(simple[1])+r"\s*到家[啦了呀，,。！!\s]",next_part)
        if simple and (simple[1].replace("：",":") in seen or richer):
            if out and out[-1].endswith(("，",",")):out[-1]=out[-1][:-1]+"。"
            continue
        if not re.search(r"[？?]|你|她|他|没到|不到|不一定|别|可能赶不上",phrase):
            seen.update(t.replace("：",":") for t in re.findall(r"(\d{1,2}[:：]\d\d)\s*(?:左右|前后)?(?:就|能|会)?到",phrase))
        out.append(phrase)
    return "".join(out)


async def wording(plugin, event, text):
    from . import photo_reply, world_observation, world_prefetch
    checked = await _verified_wording(plugin, event, text)
    checked = action_continuity.companion_wording(plugin, event, checked)
    checked = action_continuity.speech_wording(plugin, event, checked)
    checked = await action_continuity.order_wording(plugin,event,checked)
    question = getattr(event, "message_str", "")
    if (event.is_private_chat() and not event.get_extra("fishworld_wake_id")
            and world_observation.asks_body_status(question)):
        row = world_prefetch.latest(plugin, event) or {}
        return world_observation.body_wording(question, checked, row.get("result"))
    if event.is_private_chat() and not event.get_extra("fishworld_wake_id"):
        checked=without_eta_echo(checked)
    return photo_reply.shot_wording(event, checked)


async def _verified_wording(plugin, event, text):
    from . import handovers
    shopping = event.get_extra(KEY) or {}
    if shopping.get("shop"):
        return shop_followup.wording(shopping["shop"], text) if bound(plugin,event,shopping) else fact("店内情况","来源失效",mode="未核实")
    memory=await handovers.wording(plugin,event,text)
    if memory is not None:return memory
    crew = await action_continuity.crew_wording(plugin,event,text)
    if crew is not None:
        return crew
    check = event.get_extra(KEY)
    if not check or not text or event.get_extra("dafeiyu_semantic_forgetting"):
        return text
    if not bound(plugin,event,check):
        return fact("鱼世界记录","无法核实当前记录",mode="未核实")
    if check.get("personal"):
        text = personal_actions.wording(check["personal"], text)
    social = check["social"]
    contacts = _fish_contacts(plugin)
    names = tuple(n.partition("#")[0] for n in contacts if n.partition("#")[0])
    if social:
        # On a direct disputed fact, the utterance and its author/time are the
        # answer. Avoid endorsing a denial, a guessed invitation or a fictitious
        # check, even when the draft omitted its structured claims.
        if not bound(plugin,event,check):return fact("聊天记录","来源已变化",mode="未核实")
        return peers.verified_wording(social,text)
    answer = await past_ride(plugin,event,check,text)
    if answer:
        if not bound(plugin,event,check):return fact("先前行程","来源已变化",mode="未核实")
        view = await view_for(plugin,event,check)
        return answer + (progress.state_summary(view) if view and bound(plugin,event,check) else "")
    focus = check.get("focus", "")
    if focus or progress.claims_progress(text,names):
        view = await view_for(plugin,event,check)
        if not bound(plugin,event,check):return fact("当前状态","来源已变化",mode="未核实")
        text = progress.corrected(text,view,names,focus)
        if focus:
            reviewed = any(view is observed and text == accepted
                           for observed, accepted in check.get("reviewed_status", ()))
            text = progress.focused_reply(text,view,focus,reviewed=reviewed,previous=check.get("previous_status", ""))
    if not peers.DIRECTIVE.search(check["human"]):
        # Verify a named social claim the fish added to an otherwise unrelated
        # answer. Keep separate sentences about the user's actual question.
        parts = progress.parts(text)
        for i,part in enumerate(parts):
            kind = peers.topic(part)
            if (kind not in ("sent","reply","met","plan") or progress.FRAME.search(part)
                    or part.rstrip().endswith(("？","?")) or not any(
                        peers.topic(c) == kind and not progress.NONFACT.search(c) for c in re.split(r"[，,]",part))):
                continue
            ident,name = peers.resolve(part,contacts)
            if not ident or not any(n.endswith("#"+ident) for n in contacts):
                continue
            target = peers.relative_day(part,datetime.now(SHANGHAI).date())
            key = (ident,kind,target)
            s = check["incidental"].get(key)
            if s is None:
                s = dict(id=ident,name=name,topic=kind,target=target,read=False,records=[],selected=[],context=part)
                if ident in check["native_peers"]:
                    s.update(read=True,records=check["native_peers"][ident])
                    s["selected"] = peers.select(s["records"],kind,target)
                elif len(check["incidental"]) < 2:
                    await verify_social(plugin,event,check,s,direct=False)
                check["incidental"][key] = s
            if not bound(plugin,event,check):return fact("聊天记录","来源已变化",mode="未核实")
            parts[i] = peers.verified_wording(s,part)
        text = "".join(parts)
    if (progress.CHECKED.search(text) and (not check["view"] or "记录" in text) and not any(
            r.get('complete') and r.get('result') and r.get('tool') in
            ('world_history','dafeiyu_recall','get_friend_msg_history','dafeiyu_chat_history')
            for r in event.get_extra('dafeiyu_dialogue_tool_evidence', []))):
        return fact("记录核对","未取得相关查询回执",mode="未核实")
    return text
