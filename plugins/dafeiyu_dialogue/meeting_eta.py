"""Check a precise first-person arrival estimate against this fish's actual route."""
from datetime import datetime
import hashlib
import re
import time

from astrbot.api import logger
from .current_activity import FOOTER,clock_at
from .live_progress import fresh,timestamp
from .meeting_terms import NUM,TIME,Places,clock_value,number,without_clock_ranges
from .world_observation import SHANGHAI
from .world_outing import LINE,read_world


DURATION=re.compile(r"("+NUM+r"{1,4}|半)\s*(?:个)?(小时|钟头|分钟)\s*(以?内|之内|左右|以后|之后|后)?\s*(?:我)?(?:就|准|能|会|才|可|赶|可以){0,3}到")
UPPER=re.compile(r"内|最迟|最晚|不晚于|之前|前到")
EXEMPT=re.compile(r"如果|要是|假如|明天|明早|明晚|后天|下周|昨天|上次|听说|[你他她]说|我说过|说不准|不一定|不保证|不能保证|到不了|赶不到")
MODES=re.compile(r"步行|走路|走过去|打车|出租车|坐公交|公交车|坐地铁|乘地铁|骑自行车|骑电动车|骑车")
MODE_NAME={"走路":"步行","走过去":"步行","出租车":"打车","坐公交":"公交","公交车":"公交","坐地铁":"地铁",
           "乘地铁":"地铁","骑自行车":"骑车","骑电动车":"电动车"}
ROUTE_MODE=re.compile(r"(步行|打车|公交|地铁|骑车|骑自行车|骑电动车|电动车)\s*(\d+)\s*分钟")
ARRIVAL=re.compile(r"^(?:我)?(?:左右|前|之前|就|能|会|才|准时|可以|预计|大概|赶)*到(?!不了|底|期|账|手|岗时间|的|时候|中午|半夜|天黑|傍晚|下班|周末|点)")
QUOTED=re.compile(r"""“[^”]*”|「[^」]*」|『[^』]*』|《[^》]*》|"[^"]*"|‘[^’]*’|'[^']*'""")
REPORTED=re.compile(r"(?:别人|[你他她]|[\u3400-\u9fff]{1,6})(?:说[过了]?|告诉我|问我|提醒我|以为我|猜我)[：:\s]*$")
SUBJECT=re.compile(r"(?:你们?|他们?|她们?|我)")
OTHER_QUESTION=re.compile(r"\s*(?:你|那你|他|她|请问|对了|哪|谁|还要|要不要一起|能不能帮|要我带|想吃|想看)")
AFTER_ARRIVAL=re.compile(r"到[^，。！？,]{0,12}(?:了|后)(?:我)?(?:就|再|会|才|给你|跟你|告诉你)")
MOVING=re.compile(r"(?:^|[，,。])\s*我(?:这会儿|现在|已经|正|都)?(?:在(?:去[^，。]{1,18}的)?路上|快到(?:了|啦)|马上就到(?:了|啦|[。，,]|$))")
AT_MEETING=re.compile(r"(?:^|[，,。])\s*我(?:也|刚|已经)?(?:到啦|到你那(?:儿|边)了|到了(?:[。！!，,]|$)|到[^。！？，,]{1,16}了)")


def _arrival(text,now):
    plain=QUOTED.sub("…",text)
    for sentence in re.findall(r"[^。！？!?\n；;]+[？?]?",without_clock_ranges(plain)):
        # Questions, timetables and somebody else's ETA do not turn into ours.
        # Conversely, a separate question must not hide "我十点到书店，你在哪儿？".
        if re.match(r"\s*(?:如果|假如|要是|比如|我说过|明天|明早|明晚|后天|下周|昨天|上次)",sentence):
            continue
        if re.match(r"\s*(?:听说|你说|他说|她说)",sentence):
            fresh=re.search(r"[，,]\s*(?=我(?!说|听|问|想|记得))",sentence)
            if not fresh:continue
            sentence=sentence[fresh.end():]
        clauses=re.split(r"[，,]",sentence)
        if sentence.endswith(("？","?")) and not OTHER_QUESTION.match(clauses[-1]):
            continue
        for index,clause in enumerate(clauses):
            if EXEMPT.search(clause) or re.search(r"[？?]|(?:吗|么|行不行|好不好|可不可以)[呀啊]?$",clause):continue
            if index and not re.search("我",clause):
                previous=clauses[index-1]
                if (REPORTED.search(previous) or re.search(r"[他她](?:说|回复|答应).{0,10}$",previous)
                        or re.search(r"明早|明晚|明天|后天|下周",previous)):continue
            relative=DURATION.search(clause)
            if relative and re.match(r"(?:不了|期|账|手|底)|\s*"+NUM+r"{1,4}\s*(?:小时|分钟|钟头)",clause[relative.end():]):
                relative=None
            clocks=[m for m in TIME.finditer(clause) if ARRIVAL.match(clause[m.end():].lstrip())]
            match=relative or (clocks[0] if len(clocks)==1 else None)
            if not match:continue
            pre=clause[:match.start()].strip()
            people=SUBJECT.findall(pre)
            if not relative and not people:
                tail=clause[match.end():].strip()
                # The clock striking an hour isn't a journey. A bare "五点到"
                # still needs the normal check, as does "我五点到门口".
                if re.match(r"(?:一到|到[了啦]?(?:就|正好|[～~—\s])*(?:开饭|开席|开吃|动筷|上菜|开锅))",tail):continue
                if re.fullmatch(r"到[了啦][呀啊～~]*",tail) and not pre and not index:continue
            if people and people[-1]!="我":continue
            if REPORTED.search(pre.removesuffix("我").strip()) or REPORTED.search(pre):continue
            if not people and index and re.search(r"[你他她](?:在路上|还没到|先走|坐车|出发|开车|骑车)",clauses[index-1]) and not re.match(r"\s*我",clause[match.end():]):continue
            # A named third party or an impersonal timetable is not the fish's promise.
            if not people and pre and not re.fullmatch(r"(?:嗯|好|行|那|最多|最迟|最晚|预计|大约|大概|再过|差不多|还有|约|再|过|赶在|[，, ])+",pre):continue
            if re.search(r"我(?:看|听|问|猜|提醒|让|记得|的(?:车|航班)|坐的车).{0,16}$|提前$",pre):continue
            if relative:
                val=0.5 if match[1]=="半" else number(match[1])
                limit=now+val*(3600 if match[2]!="分钟" else 60)
            else:
                limit=clock_value(match,clause,now)
                if not limit:continue
                if now-limit>12*3600 and not re.search(r"今[早天晚日]",sentence):limit+=86400
            return (limit,bool(UPPER.search(clause)),bool(re.search(r"约|左右|大概|差不多",clause))),clause.strip()
    return None,""


def promised(text,now):
    return _arrival(text,now)[0]


def matches(eta,claim):
    limit,upper,approx=claim
    diff=int(eta//60)-int(limit//60)
    return diff<=0 if upper else abs(diff)<=(2 if approx else 1)


def mode(text):
    values={MODE_NAME.get(m[0],m[0]) for m in MODES.finditer(text)}
    return next(iter(values)) if len(values)==1 else ""


def options(raw,origin,target,now):
    lines=raw.strip().splitlines()
    footer=FOOTER.fullmatch(lines[-1]) if lines else None
    stamp=clock_at(footer[1],now) if footer else None
    where=footer[2].split(" · ")[0].removeprefix("在") if footer else ""
    if not stamp or not -5<=now-stamp.timestamp()<=95 or where!=origin.removeprefix("在"):return {}
    for line in lines:
        m=LINE.match(line)
        if m and m[2]==target[0] and m[1]==target[1]:
            return {MODE_NAME.get(k,k):int(minutes) for k,minutes in ROUTE_MODE.findall(m[3])}
    return {}


def context(event,peer):
    ctx=event.get_extra("dafeiyu_private_handover") or {}
    return ctx,(ctx.get("peer_dialogues") or {}).get(peer,{})


def destination(places,text,entry):
    # A direction in this message takes precedence over the previous meeting.
    named=""
    for clause in reversed(re.split(r"[，,。；;\n]",text)):
        if not re.search(r"到|去|往",clause) or re.search(r"刚从|刚到|回到家后|路过",clause):continue
        if re.search(r"到家(?:了|啦|门口)?$",clause):return "家",("home","家")
        named=places.spoken(clause)
        if named:break
    wait=entry.get("等待的来由",{})
    for loc in (named,wait.get("谈到的会面地点"),entry.get("双方约的地点")):
        if loc:return loc,places.resolve(loc)
    return "",None


async def check(plugin,event,turn,peer,text):
    from .action_continuity import current_view,still_bound
    from .handovers import for_recipient
    ctx,entry=context(event,peer)
    now=time.time();claim,clause=_arrival(text,now)
    turn.pop("peer_eta_evidence",None)
    status=None
    if not claim:
        for part in re.findall(r"[^。！？!?\n]+[。！？!?]?",QUOTED.sub("…",text)):
            if EXEMPT.search(part) or re.search(r"[？?]",part) or AFTER_ARRIVAL.search(part):continue
            status="trip" if MOVING.search(part) else "arrived" if AT_MEETING.search(part) else None
            if status:break
        if not status:return "",None
    mem=turn["memory"];version=mem.revision
    if ctx and not entry:
        entry=await for_recipient(plugin,event,ctx,peer)
        if entry:ctx.setdefault("peer_dialogues",{})[peer]=entry
    if status and not (entry.get("等待的来由") or entry.get("双方约的地点")):return "",None
    places=ctx.get("places")
    if not places:
        fish=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
        catalog=await mem.public_map.read(getattr(fish,"session",None)) or mem.public_map.rows
        places=Places(catalog.get("places",()))
    plain=without_clock_ranges(QUOTED.sub("…",text))
    focus=clause if clause and (places.spoken(clause) or "到家" in clause) else plain
    if clause and focus==plain:
        # An unrelated question about their next stop cannot retarget our trip.
        focus=plain.partition(clause)[0]+clause
    label,target=destination(places,focus,entry)
    detail="只需核对「"+clause[:64]+"」这句到达承诺，其他聊天内容可以保留。" if clause else ""
    view=await current_view(plugin,event,turn)
    def bound():return still_bound(plugin,event,turn) and version==mem.revision
    if not bound() or not fresh(view,time.time()):
        return detail+"当前位置和行程尚未核实，这句到达信息尚未发出。可以先说此刻能确定的事。","unknown"
    here=view.get("text","")
    if status:
        on_route=view.get("kind")=="trip"
        at_target=bool(target and (view.get("at")==target[0] or here.removeprefix("在")==target[1]))
        if status=="trip" and on_route and (not target or view.get("to")==target[0] or view.get("to_name")==target[1]):
            turn["peer_eta_evidence"]={"在途终点":view.get("to_name",""),"核实时刻":view["time"]}
            return "","trip_state"
        if status=="arrived" and not on_route and at_target:
            turn["peer_eta_evidence"]={"所在地点":here,"核实时刻":view["time"]}
            return "","onsite"
        return f"当前世界位置是{here}，这句到达信息和眼下的位置、行程还没对上。原句尚未发出。","location"
    if view.get("kind")=="trip":
        arrive=timestamp(view.get("arrive"))
        exact=(label and label==view.get("to_name") and not places.entries(label))
        if ((target and (view.get("to")==target[0] or view.get("to_name")==target[1])) or exact) and arrive:
            dest=target[1] if target else label
            if matches(arrive,claim):
                turn["peer_eta_evidence"]={"终点":dest,"在途预计到达":datetime.fromtimestamp(arrive,SHANGHAI).isoformat()}
                return "","trip"
            return detail+"当前这趟去"+dest+"的行程预计"+datetime.fromtimestamp(arrive,SHANGHAI).strftime("%H:%M")+"到。原句尚未发出，可以按这趟行程说。","trip"
        return detail+"现在在途中，尚未对上对方所在地点与这趟行程的终点。这句具体时间尚未发出。","unknown"
    if target and view.get("at")==target[0]:
        return detail+f"已经在{target[1]}，走到对方具体位置要多久尚未核实。可以说自己在哪、怎么碰面。原句尚未发出。","onsite"
    tasks=view.get("activities",[])
    untils=[timestamp(a.get("until")) for a in tasks if a.get("name")]
    task="，正在"+str(tasks[0]["name"]) if tasks and tasks[0].get("name") else ""
    prefix=f"当前在{here.removeprefix('在')}{task}。"+detail
    selected=mode(clause) or mode(plain.partition(clause)[0])
    if not target or not selected:
        return prefix+"尚未核实"+(label or "对方所在地点")+"的到达时间。可以先回自己的打算，或选定走法再估时。原句尚未发出。","no_route"
    cache=turn.setdefault("peer_route_previews",{})
    key=(version,here,target[0])
    cached=cache.get(key)
    if not cached or time.monotonic()-cached[0]>15:
        raw=await read_world(dict(context=plugin.context,event=event,scope=mem.identity[0],tools=turn.get("route_read_tools")),"world_find",{"query":target[1]})
        cached=(time.monotonic(),options(raw,here,target,time.time()));cache[key]=cached
    if not bound() or not fresh(view,time.time()):return "现场刚有变化，原句尚未发出。","unknown"
    routes=cached[1]
    if selected not in routes or any(t is None for t in untils) or (untils and selected in ("公交","地铁")):
        return prefix+"按这个走法和出发时间还没有可靠的估时，原句尚未发出。","no_route"
    depart=max([time.time(),*untils])
    eta=(int(depart//60)+1+routes[selected])*60
    if matches(eta,claim):
        turn["peer_eta_evidence"]={"出发地":here,"终点":target[1],"走法":selected,"路程分钟":routes[selected],
                                   "最早预计到达":datetime.fromtimestamp(eta,SHANGHAI).isoformat()}
        return "","preview"
    return prefix+f"按{selected}到{target[1]}约 {routes[selected]} 分钟，按眼下安排最早约 "+datetime.fromtimestamp(eta,SHANGHAI).strftime("%H:%M")+" 到。原句尚未发出，换成有依据的说法即可。","preview"


def assessment(words,footer,basis,evidence,now):
    """State exactly what the first real delivery proves, using its own native footer."""
    data=dict(evidence)
    evidence_time=FOOTER.fullmatch(footer) if footer else None
    stamp=clock_at(evidence_time[1],now) if evidence_time else None
    if not stamp or not -5<=now-stamp.timestamp()<=95:
        data["核对"]="缺少同时刻的位置回执"
        return data
    sender=evidence_time[2].partition(" · ")[0].removeprefix("在")
    claim=promised(words,now)
    if claim:
        eta=timestamp(data.get("在途预计到达") or data.get("最早预计到达"))
        same_origin=basis!="preview" or sender==str(data.get("出发地","")).removeprefix("在")
        data["核对"]="所报时间与在途回执或所选走法相符" if eta and same_origin and matches(eta,claim) else "发送时的行程需复核"
    elif basis in ("trip_state","onsite"):
        data["核对"]="发出前已核对在途或到场状态"
    else:data["核对"]="原话没有报具体到达时间，已附发送当时的世界状态"
    return data


def record(event,peer,phase,kind,basis,words="",evidence=None):
    from .followthrough import auto_wake
    if not auto_wake(event):return
    seen=event.get_extra("dafeiyu_peer_first_speech",set())
    if (phase,peer) in seen:return
    seen.add((phase,peer));event.set_extra("dafeiyu_peer_first_speech",seen)
    wake=str(event.get_extra("fishworld_wake_id"))
    tag=hashlib.sha256(wake.encode()).hexdigest()[:12]
    fingerprint=hashlib.sha256(words.strip().encode()).hexdigest()
    if phase=="sent":
        receipts=event.get_extra("dafeiyu_peer_trip_receipts",{})
        receipts[(peer,fingerprint)]=(basis,evidence or {})
        event.set_extra("dafeiyu_peer_trip_receipts",receipts)
    logger.info("[peer-meeting] turn=%s phase=%s topic=%s proof=%s line=%s",tag,phase,kind,basis,fingerprint[:12])
