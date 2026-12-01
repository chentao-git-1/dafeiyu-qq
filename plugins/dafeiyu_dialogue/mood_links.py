"""Connect the current native encounter to a still-open, scoped world commitment."""
from collections import deque
import re

from . import self_mood
from .companion_scene import LABEL, named
from .world_activity import add_packet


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
    roster={label.rpartition("#")[2]:label for label in scene.get("nearby",{})}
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
        links.append({"本轮来源":slot,"当前记录":mood["sources"][slot][2][:100],"原有约定或打算":info})
    if links:
        add_packet(request,"MOOD_CONNECTIONS",links)
