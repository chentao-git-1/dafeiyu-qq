"""Connect the current native encounter to a still-open, scoped world commitment."""
import asyncio
from collections import deque
from datetime import datetime
import json
import re
import sqlite3

from dafeiyu.dialogue.catalog import MemoryCatalog
from dafeiyu.life import friends

from . import self_mood
from .companion_scene import LABEL, named
from .world_activity import add_packet


def prior_days(root,scope,origin,epoch,cutoff,now,peers):
    """Only closed days in the existing per-binding projection. No names, reasons or scores."""
    path=root/"plugin_data/dafeiyu_dialogue/living.db"
    if not path.is_file() or path.resolve()!=path:return {}
    refs={"F"+friends.peer_key(p):p for p in peers}
    today=datetime.fromtimestamp(now,self_mood.BEIJING).replace(hour=0,minute=0,second=0,microsecond=0)
    rows=MemoryCatalog._read(path,"""
        SELECT json_extract(n.value,'$.ref') AS ref,json_extract(t.value,'$.at') AS at,
               json_extract(t.value,'$.sent') AS sent,json_extract(t.value,'$.received') AS received,
               json_extract(t.value,'$.crew') AS crew,json_extract(t.value,'$.feeling') AS feeling
        FROM friend_view f,json_each(f.payload,'$.nodes') n,json_each(n.value,'$.timeline') t
        WHERE f.origin=? AND f.scope=? AND f.epoch=? AND f.updated BETWEEN ? AND ?
        AND json_extract(n.value,'$.ref') IN (SELECT value FROM json_each(?))
        AND json_extract(t.value,'$.at') BETWEEN ? AND f.updated
        ORDER BY at DESC""",(origin,scope,epoch,cutoff,now,json.dumps(list(refs)),cutoff))
    result={}
    resumed=set()
    for r in rows:
        if type(r["at"]) not in (float,int):continue
        mutual=all(type(r[k]) is int and r[k]>0 for k in ("sent","received"))
        peer=refs[r["ref"]]
        if r["at"]>=today.timestamp():
            if mutual:resumed.add(peer)
            continue
        if peer in resumed:continue
        day=datetime.fromtimestamp(r["at"],self_mood.BEIJING).date()
        # A roll-up for a day cut in half by forgetting cannot be split safely.
        if cutoff and day<=datetime.fromtimestamp(cutoff,self_mood.BEIJING).date():continue
        summary=result.setdefault(peer,{})
        if mutual:
            summary.setdefault("上次有双向交谈的日期",day.isoformat())
        if r["crew"]==1:summary.setdefault("一起同行过",day.isoformat())
        # Do not keep surfacing an old judgement after newer mutual contact.
        if r["feeling"] in friends.MOODS and day.isoformat()>=summary.get("上次有双向交谈的日期",""):
            summary.setdefault("当时的感受",{"日期":day.isoformat(),"感受":r["feeling"]})
    return {p:r for p,r in result.items() if "上次有双向交谈的日期" in r}


async def prepare_history(plugin,event):
    """Link only verified incoming events. Keep storage off the event loop."""
    from . import handovers
    ctx=event.get_extra(handovers.KEY)
    mood=event.get_extra(self_mood.TURN)
    if not ctx or not mood or not ctx["auto"] or event.get_extra("fishworld_manual_test"):return
    boundary=handovers.receipt_scope(plugin,event)
    if not boundary or mood["scope"]!=ctx["binding"]:return
    sources={v[0] for slot,v in mood["sources"].items() if slot.startswith("event")
             and ctx["cutoff"]<=v[1]<=ctx["now"]+5}
    owners={}
    for peer,(_,ids) in handovers.signals(event).items():
        for ident in ids:
            if self_mood.mark("world event",ident) in sources:
                owners.setdefault(ident,set()).add(peer)
    verified={i:next(iter(ids)) for i,ids in owners.items() if len(ids)==1}
    peers=set(verified.values())
    if not peers:return
    try:
        past=await asyncio.to_thread(prior_days,plugin.root,ctx["scope"],ctx["origin"],ctx["epoch"],
                                     ctx["cutoff"],ctx["now"],peers)
    except (OSError,ValueError,sqlite3.Error,OverflowError):
        return
    if past and boundary==handovers.receipt_scope(plugin,event):
        mood["past"]=(boundary,past,verified)


def attach(plugin,event,request,ctx,notifications):
    mood=event.get_extra(self_mood.TURN)
    fish=self_mood.fish_instance(plugin)
    if (not mood or not fish or not ctx["auto"] or fish.follow_scope(event)!=mood["scope"]
            or event.get_extra("fishworld_manual_wake") or event.get_extra("fishworld_manual_test")):
        return
    state=fish.store.data
    due,_=event.get_extra("fishworld_plan_reminders",([],[]))
    plans={r["id"]:r for r in [*state.get("world_plans",[]),*due] if r["created"]>=ctx["cutoff"] and r["until"]>ctx["now"]}
    candidates=[]
    scene=ctx.get("mood_scene") or {}
    if (not -5<=ctx["now"]-scene.get("at",0)<=90 or scene.get("at",0)<ctx["cutoff"]
            or "的路上" in scene.get("place","")):
        scene={}
    away={label.rpartition("#")[2] for label in scene.get("away",())}
    roster={label.rpartition("#")[2]:label for label in scene.get("nearby",{})
            if LABEL.fullmatch(label) and label.rpartition("#")[2] not in away}
    sources={value[0]:slot for slot,value in mood["sources"].items() if slot.startswith("event")}
    event_slots={ident:sources[self_mood.mark("world event",ident)] for _,(_,ids) in notifications.items()
                 for ident in ids if self_mood.mark("world event",ident) in sources}
    def add(identity,info,peer="",slot=""):
        if not slot:
            for ident in notifications.get(peer,("",[]))[1]:
                if ident in event_slots:
                    slot=event_slots[ident]
                    break
        if slot or peer in roster:
            candidates.append((identity,info,peer,slot))

    for item in ctx.get("mood_meetings",[]):
        identity=f'meeting:{item["peer"]}:{item["first"]["id"]}:{item["second"]["id"]}'
        info={"鱼友":item["name"]+"#"+item["peer"],"双方已约好":item["first"]["words"][:110]}
        add(identity,info,item["peer"])
    for pid,ident in event.get_extra("fishworld_mood_plan_links",[]) or []:
        slot=sources.get(self_mood.mark("world event",ident))
        if pid in plans and slot:
            add((pid,plans[pid]["created"]),plans[pid]["intent"],slot=slot)
    known=set(roster.values()) | {name+"#"+peer for peer,(name,_) in notifications.items()}
    known.update(label for label in state.get("talk_at",{}) if LABEL.fullmatch(label))
    for plan in plans.values():
        text=plan["title"]+" "+plan["intent"]
        ids=set(re.findall(r"#(\d{1,12})(?!\d)",text))
        if not ids:
            named_peers=named(text,known)
            if len(named_peers)==1:
                ids={next(iter(named_peers)).rpartition("#")[2]}
        for peer in sorted(ids & ctx.get("mood_peer_ids",set())):
            add((plan["id"],plan["created"]),plan["intent"],peer)
    boundary,past,verified=mood.get("past",(None,{},{}))
    if boundary==(ctx["scope"],ctx["cutoff"]):
        for peer,prior in past.items():
            slot=next((event_slots[i] for i in notifications.get(peer,("",[]))[1]
                       if i in event_slots and verified.get(i)==peer),None)
            if slot:
                add(("return",peer),prior,peer,slot)
    if not candidates:
        return
    seen=getattr(plugin,"mood_link_seen",None)
    if seen is None:
        seen=plugin.mood_link_seen=deque(maxlen=128)
    used={ref[2] for ref in (state.get("self_mood") or {}).get("seen",[])}
    links=[]
    encounter_slots={}
    for identity,info,peer,slot in candidates:
        if slot:
            key=mood["sources"][slot][0]
        else:
            # One sighting can be relevant to two agreements. It is still one source.
            plans_for_peer=sorted({str(pid) for pid,_,p,s in candidates if p==peer and not s})
            key=self_mood.mark("planned encounter",repr((ctx["scope"],peer,scene["place"],plans_for_peer)))
        cue=(ctx["scope"],identity,key)
        if cue in seen or key in used:
            continue
        seen.append(cue)
        if not slot:
            if key not in encounter_slots:
                slot="encounter"+str(1+len(encounter_slots))
                encounter_slots[key]=slot
                mood["sources"][slot]=(key,scene["at"],f'{scene["place"]}的现场名单里有{roster[peer]}')
            slot=encounter_slots[key]
        link={"本轮来源":slot,"当前记录":mood["sources"][slot][2][:100]}
        if identity==("return",peer):
            link.update(鱼友="#"+peer,以往相处=info,此刻="对方这次有来信或当面交谈，过去的感受只属于当时")
        else:
            link["原有约定或打算"]=info
        links.append(link)
    if links:
        add_packet(request,"MOOD_CONNECTIONS",links)
