"""Companion, speech, outfit, and owner-order wording guards for FishWorld actions."""
import hashlib
import re
import time

from dafeiyu.dialogue.free_expression import fact, plain

from . import companion_scene, locker, owner_orders, speech_receipt
from .action_state import (
    CLAIM,
    HYPOTHETICAL,
    ID_AT,
    JOIN,
    KEY,
    PEER,
    QUESTION,
    failed,
    is_local,
    still_bound,
)
from .experience import tool_started
from .live_progress import fresh
from .route_receipts import ROUTE, fish_tool
from .world_activity import add_packet, raw_text


def _ac():
    from . import action_continuity
    return action_continuity


def formal_question(human, previous=""):
    if (not QUESTION.search(human) or HYPOTHETICAL.search(human)
            or re.search(r"帮我|替我|去问|去邀|发一个|发个|能不能|要不要|要和|你应该|记得|你先",human)):
        return False
    return bool(JOIN.search(human) or (JOIN.search(previous) and re.search(r"[她他]答应[了没]|接受了[吗没]|同意了[吗没]",human)))


def verified_outfit(plugin,event,text):
    turn=event.get_extra(KEY)
    if not turn or not _ac().still_bound(plugin,event,turn) or not isinstance(text,str):
        return text
    wardrobe=turn["memory"].wardrobe
    since=turn.get("wardrobe_start",0)
    if not any(row.rev>since for row in wardrobe.changes.values()):
        return text
    parts=re.split(r"([。！!?？\n])",text)
    for i in range(0,len(parts),2):
        if "⟦" in parts[i]:continue
        result=wardrobe.contradiction(parts[i],since,time.time())
        if result:
            name,worn=result
            parts[i]=fact("配饰",name+("仍戴着" if worn else "已摘下"),name,"戴" if worn else "摘下")
    return "".join(parts)


def inspection(event):
    turn=event.get_extra(KEY)
    return bool(turn and not turn["auto"] and (turn.get("managed") or turn.get("companion") or turn.get("speech_receipts")
                or formal_question(turn["human"],turn["previous"])))


def private_action_turn(plugin, event, tool):
    if getattr(tool, "mcp_server_name", None) != "fish-world" or tool.name not in ("world_say", "world_go"):
        return None
    turn = event.get_extra(KEY)
    if turn and not turn["auto"] and _ac().still_bound(plugin, event, turn):
        return turn
    return None


def speech_wording(plugin, event, text):
    turn = event.get_extra(KEY)
    if (not turn or turn["auto"] or not (turn.get("speech_receipts") or turn.get("speech_check_movement"))
            or not _ac().still_bound(plugin, event, turn)):
        return text
    fish = plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
    return speech_receipt.wording(turn, text, fish.store.data.get("talk_at") or {})


async def prepare_companions(plugin,event,req):
    turn=event.get_extra(KEY)
    if not turn or turn["auto"] or not _ac().still_bound(plugin,event,turn):
        return
    fish=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
    contacts=set(fish.store.data.get("talk_at") or {})
    history=event.get_extra("jingjing_actual_chat",[]) or []
    now=time.time()
    mode=companion_scene.related_intent(turn["human"],turn["previous"],history,contacts,now)
    if not mode or turn.get("companion"):
        return
    from . import fact_check
    from .route_receipts import ROUTE
    from .world_activity import FLOW
    from .world_outing import read_world
    mem=turn["memory"]
    revision=mem.revision
    scope=mem.identity[0]
    scene=None
    if mem.scene and mem.scene[0]==revision and mem.scene[1] and -5<=now-mem.scene[1]["at"]<=90:
        scene=mem.scene[1]
    view=None
    for key in (fact_check.KEY,ROUTE,FLOW):
        holder=event.get_extra(key) or {}
        candidate=holder.get("view")
        if (holder.get("scope")==scope and fresh(candidate,now)
                and (mode not in ("escort","proximity") or "crew" in candidate and "activities" in candidate)):
            view=candidate
            break
    if not view and mode in ("status","escort","proximity"):
        candidate=await _ac().current_view(plugin,event,turn)
        if fresh(candidate,time.time()):
            view=candidate
    if not _ac().still_bound(plugin,event,turn) or mem.revision!=revision:
        return
    def labels_for_scene():
        labels=contacts | set((scene or {}).get("nearby",{})) | set((view or {}).get("crew") or [])
        for task in (view or {}).get("activities",[]):
            labels.update(task.get("with") or [])
        return {n for n in labels if isinstance(n,str) and companion_scene.LABEL.fullmatch(n)}
    labels=labels_for_scene()
    target=companion_scene.subject(turn["human"],turn["previous"],history,labels,now)
    plural=bool(re.search("你们|你俩|你两个",turn["human"]))
    covered=view and (view.get("kind")=="trip" or plural and not target and companion_scene.known_joint(view)
                      or target and (target in (view.get("crew") or [])
                      or any(target in (a.get("with") or []) for a in view.get("activities",[]))))
    if not scene and not covered and (target or mode not in ("escort","proximity")):
        raw=await read_world(dict(tools=req.func_tool,context=plugin.context,event=event,scope=scope),"world_now",{})
        if not _ac().still_bound(plugin,event,turn) or mem.revision!=revision:
            return
        scene=companion_scene.parse_scene(raw,time.time())
        if scene:
            mem.scene=(revision,scene)
            labels=labels_for_scene()
            target=companion_scene.subject(turn["human"],turn["previous"],history,labels,time.time())
    if view and scene and view.get("text","").removeprefix("在")!=scene["place"].removeprefix("在"):
        scene=None
    single_peer=""
    if mode in companion_scene.NEW_MODES and not target:
        single_peer=companion_scene.single_escort_peer(turn["human"],turn["previous"],history,labels,now,view,mode)
    quote=None
    if mode=="escort":
        from .handovers import recent_escort_quote
        peer=target or single_peer
        if peer:
            quote=await recent_escort_quote(plugin,event,req.func_tool,peer)
            if not _ac().still_bound(plugin,event,turn) or mem.revision!=revision:
                return
            if quote:
                target=peer
    data=companion_scene.packet(view,scene,target,plural=plural,mode=mode)
    if not target and not single_peer:
        data.pop("当前唯一同行的鱼友",None)
    if quote:
        data["近期送返原话"]=quote
    turn["companion"]=dict(mode=mode,data=data,revision=revision,scene=scene,prepared=time.time())
    add_packet(req,"WORLD_CONTINUITY",data)


def companion_wording(plugin,event,text):
    turn=event.get_extra(KEY)
    record=turn.get("companion") if turn else None
    if not record or not _ac().still_bound(plugin,event,turn):
        return text
    if record["revision"]!=turn["memory"].revision:
        # A native action may have changed the scene after the prompt. Its own
        # post-action receipt is authoritative; never reinsert the old scene.
        return text
    data=record["data"]
    now=time.time()
    if now-record["prepared"]>90 or record["scene"] and now-record["scene"]["at"]>90:
        data=companion_scene.packet(None,None,data.get("正在聊的鱼友",""),mode=record["mode"])
    current=turn["memory"].scene
    if current and current[0]==record["revision"] and current[1]:
        scene=current[1]
        if scene is not record["scene"] and -5<=now-scene["at"]<=90:
            # A tool read during this turn can supersede the earlier overview.
            data=companion_scene.packet(None,scene,data.get("正在聊的鱼友",""),mode=record["mode"])
    return companion_scene.wording(record["mode"],text,data)


def referred(text, labels):
    numbers=set(ID_AT.findall(text))
    named={label.split("#")[0] for label in labels if PEER.fullmatch(label) and label.split("#")[0] in text}
    named={n for n in named if not any(n!=other and n in other for other in named)}
    ids={PEER.fullmatch(n)[1] for n in labels if PEER.fullmatch(n) and n.split("#")[0] in named}
    return (ids & numbers if ids and numbers else ids or numbers), bool(ids or numbers)


async def crew_wording(plugin,event,text):
    """Check a claim about formal membership independently of conversational assent."""
    turn=event.get_extra(KEY)
    if not text or not turn or event.get_extra("dafeiyu_semantic_forgetting"):
        return None
    human=turn["human"] if not turn["auto"] else ""
    direct=formal_question(human,turn["previous"])
    def claims(s):
        return not (HYPOTHETICAL.search(s) or re.search(r"打算|准备|希望|要不要|[？?]|你说[“「]",s)) and (CLAIM.search(s) or
            (turn["said"] and re.search(r"(?:他|她|对方)(?:已经)?(?:答应|接受)了",s)))
    parts=re.findall(r"[^。！？!?\n]+[。！？!?\n]*|[。！？!?\n]+",text)
    if not direct and not any(claims(s) for s in parts):
        return None
    if not _ac().still_bound(plugin,event,turn):
        return fact("结伴","会话已变更，无法核实",mode="未核实")
    view=await _ac().current_view(plugin,event,turn)
    if not _ac().still_bound(plugin,event,turn):
        return fact("结伴","核实期间会话已变更",mode="未核实")
    crew=_ac().crew_ids(view)
    fish=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
    labels=set(fish.store.data.get("talk_at") or {}) | set((view or {}).get("crew",[]))
    def answer(subject):
        ids, explicit=referred(subject,labels)
        if not explicit and re.search(r"她|他|你们|我们|我俩|你俩",subject):
            ids,_=referred(turn["previous"],labels)
        if not ids and not explicit and len(turn["said"])==1:
            ids=set(turn["said"])
        if not ids and not explicit and direct and formal_question(human,turn["previous"]):
            # With no named referent report only current membership.
            if crew is not None:
                names=[n.rpartition("#")[0] for n in view["crew"]]
                return (fact("结伴","当前同队 "+"、".join(names),*names,mode="已确认")
                        if names else fact("结伴","现在没有同队鱼友",mode="未完成"))
        if len(ids)!=1:
            return fact("结伴邀请","缺少可区分的鱼友线索",mode="待澄清")
        peer=next(iter(ids))
        label=next((n.rpartition("#")[0] for n in labels if n.endswith("#"+peer)),"这位鱼友")
        row=turn["memory"].recent(peer,time.time())
        phase=row[0] if row else turn["said"].get(peer)
        if crew is not None and peer in crew:
            return fact("结伴",label+" 当前已经结伴，同一支队",label,mode="已确认")
        if phase=="pending":
            detail="已发正式邀请，当前同行名单没有对方" if crew is not None else "已发正式邀请，是否结伴未核实"
        elif phase=="ended":
            return fact("结伴邀请",label+" 此前的邀请已经结束",label,"结束",mode="已确认")
        elif phase=="joined":
            detail="曾经结伴，现在不在同一队" if crew is not None else "当时在同一队，当前状态不明"
        elif phase=="left":
            detail="听澜先出发，那一趟没有同行证据"
        elif phase=="unknown":
            detail="正式邀请无回执，送达情况未知"
        elif phase=="unsent":
            return fact("结伴邀请",label+" 正式邀请发送失败",label,mode="未完成")
        elif phase=="talk":
            return fact("结伴邀请",label+" 只有口头提议，没发正式邀请",label,mode="未完成")
        else:
            detail="当前同行名单里没有此人，邀请是否接受未知" if crew is not None else "结伴状态未知"
        return fact("结伴",label+" "+detail,label,mode="部分" if phase in ("joined","pending") else "未核实")
    if direct:
        return answer(human)
    return "".join(answer(s) if claims(s) else s for s in parts)


async def order_wording(plugin,event,text):
    turn = event.get_extra(KEY)
    if not turn or not turn.get("order") or turn["auto"] and not text:
        return text
    if not _ac().still_bound(plugin,event,turn):
        return fact("托办事项","会话已变化，结果不明",mode="未核实") if turn.get("managed") else text
    if turn.get("managed"):
        return turn["managed"]["answer"]
    stale = owner_orders.cancelled_draft(turn,text)
    if stale:
        return stale
    mark = turn["order"]
    for kind, pattern in owner_orders.STOP_CLAIM.items():
        if kind in mark[0].holding and pattern.search(text or "") and not turn["auto"]:
            async with turn["memory"].lock:
                _, view, _ = await _ac().read_order_view(plugin,event,turn)
            return owner_orders.stop_answer(kind,view)
    return text


async def prepare_owner_order(plugin, event, req):
    """Only an explicit bound private instruction may initiate this work."""
    turn = event.get_extra(KEY)
    if (not turn or turn["auto"] or not turn.get("order") or turn.get("managed")
            or not _ac().still_bound(plugin,event,turn)):
        return
    mem = turn["memory"]
    control, seq, stop = turn["order"]
    if control.scope != mem.identity[0]:
        return
    mid = str(getattr(getattr(event,"message_obj",None),"message_id","") or "")
    if mid and mid in mem.order_replies:
        turn["managed"] = {"answer": mem.order_replies[mid]}
        return
    last = mem.last_locker_result
    contexts = getattr(req,"contexts",[]) or []
    if last and re.fullmatch(r"(?:怎么样|好了没|放好了?吗|放完了吗|都收好了吗)[？?。！! ]*",turn["human"].strip()):
        from .prompt_cache import previous_reply
        if (0 <= time.time()-last[0] <= 900 and contexts and isinstance(contexts[-1],dict)
                and (last[2] if len(last)>2 else last[1]) in previous_reply(contexts[-1])):
            turn["managed"] = {"answer": last[1]}
            return
    offer = mem.locker_offer
    options = offer[2:] if offer and offer[0]+1 == seq and 0 <= time.time()-offer[1] <= 900 else None
    clock = event.get_extra("dafeiyu_clock_snapshot")
    age = (clock[1][0].get("听澜上条消息",{}).get("距本条分钟") or 0) if clock and clock[1] else 0
    intent = None if stop else locker.request(turn["human"],contexts,options,age)
    if not stop and intent is None:
        return
    # An unrelated answer to our offer must stay an ordinary conversation turn.
    if intent and intent[0] == "names" and not any(i.name in intent[1] or i.code in intent[1] for i in options[0]):
        return
    async with mem.owner_order_lock:
        if not _ac().still_bound(plugin,event,turn) or turn.get("managed"):
            return
        if mid and mid in mem.order_replies:
            turn["managed"] = {"answer": mem.order_replies[mid]}
            return
        await apply_owner_order(plugin,event,req,turn,mid,intent)


async def apply_owner_order(plugin,event,req,turn,mid,intent):
    from astrbot.core.agent.run_context import ContextWrapper
    from types import SimpleNamespace
    mem = turn["memory"]
    control, seq, stop = turn["order"]
    fallback = owner_orders.stop_answer(stop,None) if stop else fact("储物柜","随身清单未核实，未收纳",mode="未完成")
    managed = turn["managed"] = {"answer": fallback}
    tool = fish_tool(req.func_tool, "world_do")
    ctx = ContextWrapper(context=SimpleNamespace(event=event), tool_call_timeout=6)
    async with mem.lock:
        raw, view, menu = await _ac().read_order_view(plugin,event,turn)
        revision = mem.revision
    if not view or not _ac().still_bound(plugin,event,turn):
        return

    async def perform(action, rev, **extra):
        if not tool or getattr(tool,"_action_turn",None) is not turn:
            return ""
        managed.update(context=ctx,action=action,rev=rev)
        arguments = dict(id=action,**extra)
        if mid and "request_id" in tool.parameters.get("properties",{}):
            key = repr((mem.scope_id,mid,action,extra.get("count"))).encode()
            arguments["request_id"] = "owner-" + hashlib.sha256(key).hexdigest()[:36]
        try:
            tool_started(event)
            reply = await tool.call(ctx,**arguments)
        except Exception:
            # A lost receipt may follow a successful write. Let the next request read stock afresh.
            return ""
        if not _ac().still_bound(plugin,event,turn) or is_local(reply) or failed(reply):
            return ""
        collect = getattr(plugin,"collect_tool_evidence",None)
        if collect:
            await collect(event,tool,arguments,reply)
        return raw_text(reply)

    if stop:
        answer = owner_orders.stop_answer(stop,view)
        choices = {code for label in owner_orders.CANCEL_LABELS[stop] for code, reason in menu.names.get(label, {}).items()
                   if not reason and owner_orders.CANCEL_CODE.fullmatch(code) and code in menu.cancel_actions}
        if len(choices) == 1 and owner_orders.active(stop,view):
            receipt = await perform(next(iter(choices)),revision)
            if receipt:
                async with mem.lock:
                    _, latest, _ = await _ac().read_order_view(plugin,event,turn)
                if latest:
                    answer = owner_orders.stop_answer(stop,latest,confirmed=not owner_orders.active(stop,latest))
    else:
        carried = locker.inventory(raw,view.place)
        if carried is None:
            managed["answer"] = fact("储物柜","随身或柜内清单不完整，未收纳",mode="未完成")
            return
        items, note = locker.selection(intent,carried)
        if items is None:
            candidates = tuple(carried.values())
            if candidates:
                names=[i.name for i in candidates]
                scope="需指定物品" if note else "待确认是否全部存入储物柜"
                answer=fact("储物柜","随身清单 "+"、".join(names)+"；"+scope,*names,mode="待澄清")
                if control.sequence == seq:
                    mem.locker_offer = (seq,time.time(),candidates,answer,not note)
            else:
                answer = fact("储物柜","需要明确要放的物品",mode="待澄清")
        elif not items:
            answer = note or fact("储物柜","未查到仍随身携带的指定物品，未重复存放",mode="未完成")
        else:
            moved = []
            for item in items:
                receipt = await perform("leave-"+item.code,revision,count=item.count)
                if not locker.receipt(receipt,item):
                    break
                moved.append(item)
                revision += 1
            saved=[f"{i.count}{i.unit}{i.name}" for i in moved]
            answer=fact("储物柜已存入","、".join(saved),*saved,mode="已确认") if saved else ""
            if len(moved) != len(items):
                remaining=[i.name for i in items[len(moved):]]
                answer+=fact("储物柜","、".join(remaining)+" 存放未确认",*remaining,mode="未核实")
            if _ac().still_bound(plugin,event,turn):
                mem.last_locker_result = (time.time(),answer)
    if _ac().still_bound(plugin,event,turn):
        managed["answer"] = answer
        if mid:
            mem.order_replies[mid] = answer
            if len(mem.order_replies) > 32:
                del mem.order_replies[next(iter(mem.order_replies))]
        add_packet(req,"WORLD_CONTINUITY",{"本人刚交代的事":plain(answer)})
