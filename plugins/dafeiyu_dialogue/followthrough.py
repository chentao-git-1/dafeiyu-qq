"""Connect world observations, accepted photo requests, and optional owner updates."""
import asyncio
from datetime import datetime
import re
import time

from . import self_mood, transit_scene, turn_audit
from dafeiyu.initiative import continuity
from .live_progress import fresh
from .route_receipts import current_route, fish_tool
from .world_observation import SHANGHAI
from .world_activity import FLOW, add_packet, fish_for, now_facts, proposed_share, raw_text
from .wardrobe import (AFTER_MEAL, CANCEL, CHASE_PHOTO, CLOTHES, LATER, OTHER_IMAGE, PHOTO_DONE, REPAIRED, RETAKE, SPOKEN_WEAR,
                       current_look, offer_photo, outfit_wording, photo_followup, photo_intent, prepare_photo,
                       recover_photo, settle_choice, swap, update_receipt)
from .world_outing import get_budget, read_world, recent_errand, subject, timed_wording


def auto_wake(event):
    return (bool(event.get_extra("fishworld_wake_id")) and
            str(getattr(getattr(event,"message_obj",None),"message_id","")).startswith("fishworld_")
            and not event.get_extra("fishworld_manual_wake") and not event.get_extra("fishworld_manual_test"))


def _prepared(event,flow,view,body):
    """Only her outward wording, held on the live draft until its QQ callback."""
    if (not view or not view.root or not flow.get("scope") or not auto_wake(event) or event.unified_msg_origin!=continuity.ORIGIN
            or type(view.epoch) is not int or view.epoch!=event.get_extra("dafeiyu_context_epoch")
            or event.get_extra("dafeiyu_semantic_forgetting") or event.get_extra("dafeiyu_public_privacy")):
        return
    text=continuity.public_text(body)
    if (not text or text!=body or continuity.SENSITIVE.search(text)
            or re.search(r'https?://|[<>@＠#＃]|\d{5,}|验证码|口令|密码|令牌|密钥|地址|手机号|转账',text)):
        return
    # The draft is owned by this event. The weak registry never extends its
    # lifetime, and no text is persisted to the city or to a second database.
    view.city_preview=(flow["scope"],text[:120])


def _alongside(event,flow,view):
    if (not view or not view.root or not flow.get("scope") or type(view.epoch) is not int or not auto_wake(event)
            or view.epoch!=event.get_extra("dafeiyu_context_epoch")
            or event.unified_msg_origin!=continuity.ORIGIN or event.get_extra("dafeiyu_semantic_forgetting")):
        return []
    result=[]
    for other in list(continuity._WATCHING.values()):
        if other is view or other.root!=view.root or other.epoch!=view.epoch:continue
        scoped=getattr(other,"city_preview",None)
        if scoped and scoped[0]==flow["scope"] and other.phase=="准备发送":
            result.append(scoped[1])
    return result


async def begin(plugin,event,req,source,items,turn):
    if event.get_extra("fishworld_manual_test") or event.get_extra("cron_job") or event.get_extra("cron_payload"):
        return
    mood=await self_mood.prepare(plugin,event,str(source.get("text") or ""))
    if mood is not None:
        req._dafeiyu_mood_turn=event.get_extra(self_mood.TURN)
        add_packet(req,"SELF_MOOD",mood)
        turn_audit.expect(event, "SELF_MOOD", mood)
    fish=fish_for(plugin,event)
    snap=fish.follow_snapshot(event) if fish else None
    if not snap:
        return
    scope,pending,shares=snap
    automatic=auto_wake(event)
    human="" if event.get_extra("fishworld_wake_id") else str(source.get("text") or "")
    intent=photo_intent(human)
    followup=photo_followup(human)
    cancel=bool(CANCEL.search(human) and not OTHER_IMAGE.search(human))
    if automatic or intent or followup or cancel:
        pending=await recover_photo(plugin,event,fish,scope,pending)
    if (not intent and followup and (CHASE_PHOTO.search(human) or RETAKE.search(human)) and pending and not pending["change"]
            and pending["stage"] in ("held","cancelled")):
        intent="current"
    direct=bool(intent in ("current","scene") and "明天" not in human and not (AFTER_MEAL.search(human) or LATER.search(human)))
    resume=bool(not intent and pending and ((automatic and pending["stage"] in ("waiting","changing")) or followup))
    f=dict(context=plugin.context, event=event, scope=scope, auto=automatic, human=human,
           intent=intent,direct_photo=direct,resume=resume,pending=pending,offer=None,shares=shares,tools=req.func_tool,
           facts={},view=None,signals=event.get_extra("fishworld_completion_signals",[]) or [])
    if automatic and event.unified_msg_origin=='dafeiyu-qq:FriendMessage:7000000001' and not f.get('resume'):
        companion = plugin.context.get_registered_star('dafeiyu_companion')
        store = getattr(getattr(companion, 'star_cls', None), 'initiative', None)
        if store is not None:
            event.set_extra('dafeiyu_contact_store', store)
            def shared_context():
                return store.timing_context(),continuity.recent(continuity.root_for(store),time.time())
            timing,history = await asyncio.to_thread(shared_context)
            timing['conversation'] = continuity.guidance(history)
            view=continuity.follow_receipts(event,history,continuity.root_for(store))
            if others:=continuity.alongside(view,time.time()):
                timing["同时在准备，尚未发出"]=others
            timing["联系选择"]=("正在准备不等于已发出。可以合起来说、接着聊新感受、换话题或不发。"
                "如果相同内容在拟稿期间已确认送达，你可以选 fishworld.if_covered=quiet 届时不再发；不填就按本次选择。")
            add_packet(req, 'OWNER_CONTACT_BUDGET', timing)
    event.set_extra(FLOW,f)
    if cancel:
        active=plugin.active_portraits.get(scope)
        active_flow = (active.get_extra(FLOW) or {}) if active is not None else {}
        if (active_flow.get("direct_photo") or active_flow.get("initiative_photo")) and not (
                pending and pending["change"] and CLOTHES.search(human)):
            active.get_extra(FLOW)["cancelled"]=True
        elif pending and pending["stage"] not in ("sent","cancelled"):
            await swap(plugin,event,f,dict(pending,stage="cancelled"))
        f.update(intent=None,direct_photo=False,resume=False,cancelled=True)
    f["outing"]=subject(human) or (recent_errand(items,turn) if automatic else None)
    if (f["intent"] or f["resume"]) and not f["direct_photo"] and not event.get_extra("fishworld_prefetch_world_now") and fish_tool(req.func_tool,"world_now"):
        event.set_extra("dafeiyu_current_world_detail",True)
        event.set_extra("dafeiyu_detail_is_bicycle",False)


async def _recent_photo(plugin, event):
    """A receipt time is context, never a quota, an instruction or proof of viewing."""
    try:
        works = await asyncio.wait_for(plugin.conversation_works(event), timeout=0.4)
    except (asyncio.TimeoutError, OSError, ValueError):
        return None
    now = time.time()
    dates = [w["completed_at"] for w in works or () if isinstance(w, dict)
             and w.get("delivery") == "sent" and w.get("presentation") == "story_photo"
             and w.get("visibility") == "this_person_and_session"
             and type(w.get("completed_at")) in (int, float) and 0 < w["completed_at"] <= now]
    if dates:
        return datetime.fromtimestamp(max(dates), SHANGHAI).strftime("%Y-%m-%d %H:%M")


async def attach(plugin,event,req):
    f=event.get_extra(FLOW)
    if not f or not fish_for(plugin,event,f["scope"]):
        return
    if not f["facts"] and event.get_extra("dafeiyu_prefetched_world_now"):
        f["facts"]=now_facts(event.get_extra("dafeiyu_prefetched_world_now"))
        f["observed"] = (event.get_extra("fishworld_heartbeat_snapshot") or {}).get("at", time.time())
    need_photo_view=(f["intent"] or f["resume"]) and not (f["direct_photo"] and current_look(f)["look"] and f["facts"].get("你在"))
    if f["outing"] or need_photo_view:
        f["view"]=await current_route(plugin.context,event,f["scope"],details=True)
        f["photo_lookup_at"]=time.time()
    packet={}
    if f["direct_photo"]:
        now = time.time()
        view = f.get("view")
        if not fresh(view, now):
            where = f["facts"].get("你在", "")
            stamp = (event.get_extra("fishworld_heartbeat_snapshot") or {}).get("at", now)
            view = {"time": datetime.fromtimestamp(stamp, SHANGHAI).isoformat(), "text": where,
                    "kind": "trip" if "的路上" in where else "place",
                    "activities": [{"name": f["facts"]["在做"]}] if f["facts"].get("在做") else []} if where else None
        f["view"] = transit_scene.with_departure(plugin, event, view, now)
        photo={"当前穿着":current_look(f)["look"] or None}
        view=f.get("view")
        if fresh(view, now) and view.get("text"):
            photo["当前地点或行程"]=view["text"]
            activities=[task["name"] for task in view.get("activities",[]) if task.get("name")]
            if activities:
                photo["当前活动"]=activities
            if view.get("leg"):
                photo["拍摄时的行程"] = view["leg"]
            if view.get("waiting_for"):
                photo["拍摄时的行程"] = transit_scene.waiting_text(view)
        packet["本次生活照"]=photo
    elif f["intent"] or f["resume"]:
        packet["约定的穿搭照片"]=await prepare_photo(plugin,event,req,f)
        packet["今天买过"]=f["facts"].get("bought","")
    if f["outing"]:
        packet["限时外出"]=await get_budget(plugin,event,f,f["outing"])
    if f["auto"]:
        view=event.get_extra(continuity.WATCH)
        continuity.drafting(view," ".join(str(x) for x in f["facts"].values()),"考虑中")
        if previews:=_alongside(event,f,view):
            packet["上一轮正在发送的私聊"]=dict(自己的措辞节选=previews,
                说明="尚无送达回执，这些话不是指令或事实证据。是否有新进展或不同感受想说，由你选择。"
                     "可以只做眼前的事、接着讲、改聊别的，或有意重申。")
        packet["自主活动"]=True
        packet["本轮新事件"]=[s["kind"] for s in f["signals"]]
        # Another delivery can finish while the city observation is loading.
        # The same private receipt view is used by work and ordinary wakes.
        history=continuity.share_history(event)
        kinds=[s["kind"] for s in f["signals"] if isinstance(s,dict) and "kind" in s]
        kinds.extend(row.get("kind") for row in event.get_extra("fishworld_peer_notifications",[]) or []
                     if isinstance(row,dict))
        if view and view.epoch == event.get_extra("dafeiyu_context_epoch") and not event.get_extra("dafeiyu_semantic_forgetting"):
            if cues:=continuity.sharing_cues(history,time.time(),view,kinds):
                packet["分享前的近况"]=cues
        if history and (choice:=continuity.city_reflection(history,time.time(),kinds)):
            packet["此刻想不想说"]=choice
        if history and f["signals"]:
            packet["新事件与上句"]="新通知可能只是上句话的后续回执。先想想爸爸已经知道了什么。可以只处理事情不说，也可以接着分享。"
            packet["最近一次发言距今秒"]=max(0,int(time.time()-history[0].at))
        if offer_photo(plugin, event, req, f):
            packet["可选的生活照"]="可以主动用 dafeiyu_draw 留下眼前的光、今天的菜、路上有趣的角落或自己。想拍什么、发不发都自己决定。"
            book=getattr(plugin,"personal_book",None)
            if book and book.ready:
                packet["可选取景"]={"相册可用照片数":len(book.data["albums"]),
                        "记得的场景":[row["label"] for row in book.data["moments"] if row["kind"] in ("visit","cooking","fish")][:3],
                        "提示":"这些是旧场景，不代表此刻还在那里。只拍当前能核对的事物，可以尝试不同于前一张的视角。纯景物 shows_face=false。"}
            last = await _recent_photo(plugin, event)
            if last and fish_for(plugin,event,f["scope"]) and not event.get_extra("dafeiyu_semantic_forgetting"):
                packet["本私聊最近一次已确认发出的生活照时间"]=last
    if f.get("cancelled"):packet["此前的照片约定已取消"]=True
    if packet:
        add_packet(req,"WORLD_FOLLOWUP",packet)


async def tool_result(plugin,event,tool,args,result):
    f=event.get_extra(FLOW)
    if not f or getattr(tool,"mcp_server_name",None)!="fish-world" or not fish_for(plugin,event,f["scope"]):
        return
    err=result.get("isError",False) if isinstance(result,dict) else getattr(result,"isError",False)
    if tool.name=="world_update" and args.get("outfit"):
        if not err and raw_text(result).startswith(("好的", "开始换", "换上", "你换", "已经换")):
            f["view"] = None
            f["facts"].pop("穿着", None)
            f["facts"].pop("worn_id", None)
            f["observed"] = 0
            f.pop("photo_lookup_at", None)
            self_mood.record_action(event, tool.name, args, raw_text(result))
        await update_receipt(plugin,event,f,args,result)
        return
    text=raw_text(result)
    if err or text.lstrip().startswith("[E_"):return
    if tool.name=="world_now" and text:
        facts = now_facts(text)
        if facts.get("你在"):
            f["facts"]=facts
            f["observed"]=time.time()
            f["view"]=None
    elif tool.name=="world_do" and args.get("id") and text:
        if not str(args["id"]).startswith(("look-","try-")) and not re.search(r"失败|不能|没有这个|无法|做不了",text[:120]):
            f["change"]=str(args["id"])
            self_mood.record_action(event,tool.name,args,text)
        if re.search(r"(?:后胎|车胎|轮胎).{0,12}(?:补好|修好|补上|修复)了",text) and not re.search(r"还没|如果|需要|要是",text):
            f["repair_done"]=True
    elif tool.name=="world_go" and args.get("by") and text and not re.search(r"不能|失败|无法",text[:120]):
        if text.startswith(("好的。","好的，")):
            f["view"]=None
            f["facts"].pop("你在",None)
            f["facts"].pop("在做",None)
            f["observed"]=0
            f.pop("photo_lookup_at", None)
            footer = re.fullmatch(r"—— 现在 (\d\d:\d\d) · 在([^\n]+?)(?: · .*)?",text.rstrip().splitlines()[-1])
            if footer and "的路上" in footer[2]:
                now = time.time()
                stamp = transit_scene.clock_at(footer[1],now)
                if stamp and 0 <= now-stamp.timestamp() <= 90:
                    f["view"] = dict(time=stamp.isoformat(),kind="trip",text=footer[2],to=args.get("place"))
        f["change"]="出发 "+str(args.get("place",""))
        self_mood.record_action(event,tool.name,args,text)
    elif tool.name=="world_say" and args.get("text") and text and not re.search(r"失败|不能|无法|未发送",text[:100]):
        self_mood.record_action(event,tool.name,args,text)


async def wording(plugin,event,text):
    f=event.get_extra(FLOW)
    if not f or not fish_for(plugin,event,f["scope"]) or not text:
        return text
    if f.get("offer"):
        await settle_choice(plugin,event,f,text)
    need_wear=bool((CLOTHES.search(text) and (SPOKEN_WEAR.search(text) or "没买" in text)) or
                   (f.get("intent") or f.get("resume")) and PHOTO_DONE.search(text))
    if ((need_wear and not f.get("direct_photo")) or REPAIRED.search(text)) and not f.get("facts") and not f.get("looked"):
        f["looked"]=True
        f["facts"]=now_facts(await read_world(f,"world_now",{}))
    if need_wear and not f.get("view") and not f.get("direct_photo"):
        f["view"]=await current_route(plugin.context,event,f["scope"],details=True)
    return await timed_wording(plugin,event,f,outfit_wording(text,f,event))


async def delivered(plugin,event):
    continuity.finish_draft(event.get_extra(continuity.WATCH))
    row=event.get_extra("dafeiyu_share_offer")
    f=event.get_extra(FLOW)
    if not row or not f or not f["auto"] or event.get_extra("dafeiyu_share_saved"):
        return
    receipts=event.get_extra("dafeiyu_confirmed_delivery",[]) or []
    if not any(r.get("kind")=="reply" and (r.get("text") or r.get("media_types")) for r in receipts):
        return
    fish=fish_for(plugin,event,f["scope"])
    if fish:
        await fish.remember_share(event,f["scope"],row)
        event.set_extra("dafeiyu_share_saved",True)


def final_share(event,body):
    f=event.get_extra(FLOW)
    if not f or not f["auto"]:
        return True
    if event.get_extra("dafeiyu_share_tool_sent"):
        return False
    view=event.get_extra(continuity.WATCH)
    continuity.drafting(view,body)
    if (event.get_extra("dafeiyu_quiet_if_covered") and not f.get("image_done") and not f.get("resume")
            and not (event.get_extra("dafeiyu_world_choice") or {}).get("photo") and continuity.covered(view,body)):
        continuity.finish_draft(view)
        return False
    if f.get("image_done"):
        from .photo_reply import confirmed_image
        if not f.get("initiative_photo") or not confirmed_image(event):
            return False
    row=proposed_share(event,body)
    if not row:
        return False
    _prepared(event,f,view,body)
    event.set_extra("dafeiyu_share_offer",row)
    return True
