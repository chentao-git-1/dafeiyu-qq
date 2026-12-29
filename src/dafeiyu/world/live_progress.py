"""Compare a private status report with FishWorld's current transit leg and running tasks."""
from datetime import datetime
from dafeiyu.dialogue.free_expression import fact, SPAN
import re

from dafeiyu.world.observation import SHANGHAI
from dafeiyu.world import spoken_activity
from dafeiyu.world import transit_scene


# Match a whole question to the addressee. A substring such as 到家了吗
# can just as easily be about a friend, or part of reported speech.
STATUS_QUERY = re.compile(
    r"(?:那|所以|对了|请问|想问下|我想问问)?(?:听澜)?(?:你)?(?:现在|这会儿|这时候|目前)?(?:你)?"
    r"(?:(?P<activity>在(?:忙|干|做)(?:啥|什么|嘛)|忙(?:啥|什么))"
    r"|(?P<place>(?:人)?(?:在|到)哪(?:儿|里|了|边)?|(?:还)?在家(?:吗|没)|(?:到(?:家|站)?|回家|上车|下车)(?:了(?:吧|吗|没(?:有)?)|没(?:有)?))"
    r"|(?P<meal>(?:那?锅|你的)?(?:饭|菜|米饭|白米饭|碗)(?:已经|都|还)?(?:煮|做|洗|焖|熟)?(?:好|完|熟)?了(?:没(?:有)?|吗))"
    r"|(?P<trip_time>(?:大概|预计)?(?:几点|什么时候|还(?:要|有|得)多久)(?:能|会|才)?到(?:家|站)?)"
    r"|(?P<task_time>(?:大概|预计)?(?:几点|什么时候|还(?:要|有|得)多久)(?:能|会|才)?(?:忙完|结束|弄完)))"
    r"(?:了|呢|呀|啊|啦|哦|嘛)*"
)
QUOTATION = re.compile(r'“[^”]*(?:”|$)|「[^」]*(?:」|$)|『[^』]*(?:』|$)|"[^"]*(?:"|$)')
RIDE = re.compile(r"(?:我|这会儿|现在|人|已经|刚|还|正)?(?:在|坐在|站在|上了)(?:\d+路|公交车?|出租车|地铁|列车|车)(?:上|里)|"
                  r"上车了|车上(?:没有|没|找不到)(?:座|位)|站着晃回来|"
                  r"(?:我|现在|正|还)骑(?:着)?(?:单|自行)?车(?:去|回|在|往)")
ARRIVED = re.compile(r"^(?:嗯[，, ]*)?(?:我|人|刚刚?|这会儿|已经|现在|总算|可算|早就)*(?:到家了|到站了|回到家了|到了(?:[，,。！!]|$))")
END = re.compile(r"完毕|结束了|已(?:经)?完成|(?:洗|吃|煮|做|焖|读|看|跑|练|收拾|整理|收|换)(?:完|好)|(?:跳闸|熟了)")
NOT_STARTED = re.compile(r"(?:还|都|也)?(?:没(?:有)?|尚未)(?:开始|上电|插电|通电|开锅|开火|下锅|淘米|淘|洗米|动锅|煮饭|焖饭)|"
                         r"(?:米|锅).{0,5}(?:还没|没)(?:淘|洗|开|上电)")
CHECKED = re.compile(r"(?:我)?(?:刚才|刚刚|刚|已经|又)?(?:翻|查|核对|看)(?:过|了)(?:下|一下)?"
                     r"(?:你我|咱俩|我俩|我们|我和.{1,12}的|她的|鱼世界的)?(?:聊天|往来|消息)?记录|"
                     r"^(?:翻了|查了|查过了|核对过了)[，,。！!\s]")
RETRACT = re.compile(r"(?:刚才|之前|先前).{0,38}(?:说[错岔早]了|讲[错岔早]了|记[错岔]了|说反了)")
NONFACT = re.compile(r"^(?:要是|如果|假如|听说|比如|等(?:到|我)?|你(?:刚才)?说)|"
                     r"(?:打算|准备|希望|想要|想着|预计|计划|可能|应该|不确定|不敢说|还没确认|还没查清|我去|我得|我会|待会|等会儿|一会儿再|晚点|"
                     r"等.{0,10}(?:再|就))")
PAST = re.compile(r"昨天|前天|昨晚|上(?:次|回|一锅)|今早|早上.{0,10}(?:那|吃|做|煎)|中午那|以前")
RICE = re.compile(r"白米饭|焖饭|煮饭|蒸饭|煮米饭")
TIME = re.compile(r"(?<!\d)(?:[01]\d|2[0-3]):[0-5]\d(?!\d)")
FRAME = re.compile(r"^(?:要是|如果|假如|假设|听说|比如|等(?:到|我)?|你(?:刚才)?说)|[“「『\"]|(?:小说|故事)里")
NATURAL_END = re.compile(r"(?:好了?|完)(?:以后|之后|再|了再|的话|了就)")


def parts(text):
    return re.findall(r"[^。！？!?；;\n]+[。！？!?；;\n]*|[。！？!?；;\n]+", text)


def status_question(text):
    # A quote occupies its position so removing it cannot create a direct question.
    for sentence in re.split(r"[。！？!?；;\n]+", QUOTATION.sub("…", text)):
        clauses = re.split(r"[，,：:]", sentence)
        for index, clause in enumerate(clauses):
            prior = clauses[index-1].strip() if index else ""
            if re.search(r"(?:问|说|写|发来)(?:过|了|道|我|你|她|他|一句|一声|的是)*$", prior):
                continue
            if re.fullmatch(r"(?:那|在)?(?:昨天|昨晚|前天|上次|那天|明天|后天)(?:呢|的时候)?", prior):
                continue
            clause = clause.strip()
            if (prior and "你" not in clause and "听澜" not in clause
                    and not re.fullmatch(r"(?:你|听澜|对了|欸|诶|喂|那|嗯+|哦+|好[呀的]?|对呀)",prior)):
                continue
            match = STATUS_QUERY.fullmatch(clause)
            if match:
                if match.lastgroup == "trip_time" and match["trip_time"].endswith("到家"):
                    return "home_time"
                if match.lastgroup == "meal" and "碗" in match["meal"]:
                    return "dishes"
                return match.lastgroup
    return ""


def factual(part, names=()):
    return not (NONFACT.search(part) or NATURAL_END.search(part) or part.rstrip().endswith(("？", "?"))
                or any(part.lstrip().startswith(n) for n in names if n)
                or re.match(r"^(?:你|[她他]们?|乘客|司机|店员|别人)(?!问我)",part.strip())
                or re.search(r"(?:听说|听.{0,8}说|曾说|比如|小说里|故事里)",part))


def self_report(sentence, names):
    first = sentence.lstrip()
    return not (FRAME.search(first) or first.rstrip().endswith(("？","?"))
                or first.startswith(("你","她","他","司机","乘客","店员", *names)))


def claims_progress(text, names=()):
    return any(factual(p,names) and not PAST.search(p) and (RIDE.search(p) or transit_scene.INTERIOR.search(p)
               or transit_scene.ALIGHTED.search(p) or transit_scene.CYCLE.search(p) or transit_scene.TURNED.search(p) or ARRIVED.search(p)
               or END.search(p) or NOT_STARTED.search(p)) for s in parts(text)
               if self_report(s,names) for p in re.split(r"[，,]",s))


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def fresh(view, now, *, check_sleep=False):
    stamp = timestamp((view or {}).get('time'))
    if stamp is None or not -10 <= now - stamp <= 90:
        return False
    if view.get("departure") and stamp < view["departure"] <= now:
        return False
    # A fresh observation can still show the fish sleeping after a projected wake.
    deadlines = [a.get('until') for a in view.get('activities', [])
                 if not (check_sleep and a.get('name') == '睡觉'
                         and (end := timestamp(a.get('until'))) is not None and end <= stamp)]
    if view.get('kind') == 'trip':
        deadlines.append(view.get('arrive'))
    return not any(end <= now for value in deadlines if (end := timestamp(value)) is not None)


def casual_route(text):
    return re.sub(r"[，,]\s*\d{1,2}:\d{2}\s*到(?:达)?[。.]?$", "", text).replace("去家的路上", "回家的路上")


def state_summary(view, focus=""):
    if not view or not view.get("text"):
        return fact("当前状态","没有可核实的观察",mode="未核实")
    if view.get("waiting_for") and focus in ("", "place", "activity"):
        vehicle=view["waiting_for"]
        departure=(datetime.fromtimestamp(view["departure"],SHANGHAI).strftime("%H:%M")
                   if view.get("departure") else "")
        return fact("候车","等"+vehicle+("，"+departure+" 出发" if departure else ""),vehicle,departure)
    if view.get("leg") and focus in ("", "place", "activity"):
        return fact("当前路段",view["leg"],view["leg"])
    place = view["text"].removeprefix("你现在").removeprefix("你")
    if focus in ("activity", "place") and view.get("kind") == "trip":
        place = casual_route(place)
    place=place.rstrip("。")
    active = [a for a in view.get("activities", []) if a.get("name")]
    if focus in ("trip_time","home_time"):
        end = arrival_time(view,focus)
        eta=datetime.fromtimestamp(end, SHANGHAI).strftime("%H:%M") if end else ""
        return fact("行程时间",place+("，预计"+eta+"到" if eta else "，到达时间未知"),
                    place,eta,mode="事实" if eta else "部分")
    if focus in ("meal", "dishes"):
        active = [a for a in active if kitchen_task(a["name"],focus)]
        if not active:
            return fact("洗碗" if focus=="dishes" else "做饭","是否完成未知",mode="未核实")
    if active and focus != "place":
        task = active[0]
        name = task["name"]
        doing = (place+"，" if not focus else "")+name
        if focus == "task_time":
            end = timestamp(task.get("until"))
            eta=datetime.fromtimestamp(end, SHANGHAI).strftime("%H:%M") if end is not None else ""
            return fact("进行中",doing+("，预计"+eta+"结束" if eta else "，结束时间未知"),
                        name,eta,mode="事实" if eta else "部分")
        return fact("进行中",doing,name,place if not focus else "")
    return fact("当前位置",place,place)


def _same_task(name, part):
    verb, subject = name[:1], name[1:].strip("《》「」")
    if not subject:
        return False
    if RICE.search(name):
        return bool(re.search(r"米|饭|电饭煲|锅", part))
    if verb == "读" and "《" in name:
        return subject in part or bool(re.search(r"(?:这本|这段)(?:书)?(?:看|读)完",part))
    return verb in part and any(piece in part for piece in re.split(r"[、与和]", subject) if piece)


def arrival_time(view, focus):
    if view.get("kind") != "trip":
        return None
    if focus == "home_time" and not (view.get("to") == "home" or view.get("to_name") == "家"):
        return None
    return timestamp(view.get("arrive"))


def kitchen_task(name, focus):
    return bool(re.search(r"洗.*碗" if focus == "dishes" else r"做饭|做.*(?:菜|饭)|煮|焖|蒸|炒|烧菜|煎",name))


def conflicts(text, view, names=()):
    """An active interval contradicts 'already finished' and 'not started', not 'not ready'."""
    for sentence in parts(text):
        if not self_report(sentence,names):
            continue
        for part in re.split(r"[，,]", sentence):
            if not factual(part,names) or PAST.search(part) or RETRACT.search(sentence):
                continue
            negative = bool(re.search(r"没|尚未|还未|并未|不是|别|不在", part))
            walking = view.get("leg") == "步行" or "（步行）" in view.get("text", "")
            if not negative and transit_scene.TURNED.search(part) and (
                    walking or view.get("waiting_for") or "准备出发" in view.get("text", "")):
                return True
            if not negative and (
                    (view.get("before_boarding") or view.get("waiting_for")) and transit_scene.ALIGHTED.search(part)
                    or walking and (transit_scene.INTERIOR.search(part) or transit_scene.CYCLE.search(part))):
                return True
            if view.get("waiting_for") and not negative and (transit_scene.INTERIOR.search(part) or
                    transit_scene.RIDE_DETAIL.search(part)):
                return True
            if (RIDE.search(part) or transit_scene.CYCLE.search(part) or transit_scene.INTERIOR.search(part)) and not re.search(r"没(?:有)?(?:在|坐|上|骑)|不在|不是(?:坐|在)|尚未上|还未上",part):
                place = view.get("text", "")
                if re.search(r"车上(?:没有|没|找不到)(?:座|位)|站着晃回来",part):
                    # A route receipt describes transport, not which seats are occupied.
                    return True
                if view.get("waiting_for") or view.get("before_boarding") or view.get("boarding_unverified") or view.get("kind") != "trip" or re.search(r"等(?:公交|车|出租|地铁)|步行|准备出发|步行去", place):
                    return True
                if "骑" in part:
                    if "骑" not in place and not re.search(r"（(?:自行车|单车|电动车)）", place):
                        return True
                elif not re.search(r"（(?:打车|坐|乘|公交|出租车|地铁)|(?:正在|正坐|乘坐)\d*路|坐在.{0,8}车上",place):
                    return True
            if ARRIVED.search(part) and not negative:
                if view.get("kind") == "trip":
                    return True
                if "家" in part and view.get("kind") == "place" and not (
                        view.get("home") or view.get("at") == "home" or view.get("text") in ("家", "在家", "你在家")):
                    return True
            for task in view.get("activities", []):
                name = task.get("name", "")
                if RICE.search(name) and NOT_STARTED.search(part):
                    return True
                if END.search(part) and not negative and _same_task(name, part):
                    return True
    return False


def corrected(text, view, names=(), focus=""):
    """Keep independently supported sentences (e.g. breakfast) in a mixed answer."""
    output = []
    inserted = False
    for sentence in parts(text):
        if RETRACT.search(sentence) or not self_report(sentence,names):
            output.append(sentence)
            continue
        for clause in re.findall(r"[^，,。！？!?；;\n]+[，,。！？!?；;\n]*",sentence):
            bad = conflicts(clause, view, names) if view else claims_progress(clause,names)
            if bad:
                if not inserted:
                    output.append(state_summary(view, focus) + ("\n" if clause.endswith("\n") else ""))
                inserted = True
            else:
                output.append(clause)
    return "".join(output) if inserted else text


def mentions_state(text, view, focus):
    place = view.get("text","").removeprefix("你现在").removeprefix("你").removeprefix("在")
    active = [a for a in view.get("activities", []) if a.get("name")]
    if focus in ("trip_time", "home_time", "task_time"):
        if focus == "task_time":
            stamp = timestamp(active[0].get("until")) if active else None
        else:
            stamp = arrival_time(view,focus)
        return stamp is not None and set(TIME.findall(text)) == {datetime.fromtimestamp(stamp, SHANGHAI).strftime("%H:%M")}
    if focus == "place" or (focus == "activity" and not active):
        if view.get("kind") == "trip":
            return bool(place and place in text or re.search(r"路上|还没到", text))
        if view.get("home") or place == "家":
            return bool(re.search(r"(?<![不没])(?:在家|到家了|回到家了)|^家里",text)
                        and not re.search(r"(?:没(?:有)?|不)(?:在|到|回到)家",text))
        return bool(place and place in text and not re.search(r"(?:没(?:有)?|不)(?:在|到|回到)\s*" + re.escape(place),text))
    for task in active:
        name = task["name"]
        if focus in ("meal", "dishes") and not kitchen_task(name,focus):
            continue
        for clause in re.split(r"[，,。！？!?；;\n]",text):
            if (not factual(clause) or re.search(r"没(?:有)?在|不是在|没看|没读|没做|没洗",clause)):
                continue
            if name in clause or _same_task(name,clause):
                return True
            if name.startswith("读《") and re.search(r"(?:看|读|翻)(?:着|会儿|了会儿)?书",clause) and "《" not in clause:
                return True
    return False


PLACE_CLAIM = re.compile(r"(?:^|我|人)(?:现在|这会儿|还|就)?在(家(?:里)?|[\w·]{1,16}?(?:车站|车场|影院|电影院|图书馆|超市|市场|商场|公园|书店|餐厅|面馆))")
TRIP_DESTINATION = re.compile(r"(?:去|往|回)([\w·]{1,20}?)的?路上")


def wrong_detail(clause, view, activities):
    if PAST.search(clause) or not factual(clause) and not re.match(r"^我去[\w·]{1,20}路上", clause):
        return False
    titles = re.findall(r"《[^》]+》", clause)
    if any(not any(title in name for name in activities) for title in titles):
        return True
    where = PLACE_CLAIM.search(clause)
    if where and view.get("kind") == "place":
        place = where[1].removesuffix("里")
        if place not in view["text"] and not (place == "家" and view.get("home")):
            return True
    destination = TRIP_DESTINATION.search(clause)
    if destination and view.get("kind") == "trip" and view.get("to_name"):
        if destination[1] != view["to_name"]:
            return True
    times = set(TIME.findall(clause))
    if times:
        expected = [view.get("arrive"), *(a.get("until") for a in view.get("activities", ()))]
        clocks = {datetime.fromtimestamp(stamp, SHANGHAI).strftime("%H:%M")
                  for value in expected if (stamp := timestamp(value)) is not None}
        return not times.issubset(clocks | set(TIME.findall(view["text"])))
    return False


def status_clause(clause, view, focus, activities, place):
    if wrong_detail(clause, view, activities):
        return "wrong"
    if spoken_activity.aside(clause):
        return "aside"
    predicate = spoken_activity.predicate(clause, "")
    if view.get("waiting_for") and (wait := re.fullmatch(r"等(?:着)?(车|公交车?|出租车|地铁|列车)", predicate)):
        if wait[1] == "车" or wait[1].removesuffix("车") == view["waiting_for"].removesuffix("车"):
            return "grounded"
        return "wrong"
    if view.get("leg") == "步行" and predicate in ("步行", "走着", "走路"):
        return "grounded"
    if not factual(clause) or PAST.search(clause):
        return "other"
    if focus == "activity" and view.get("kind") == "place" and "activities" in view:
        match = spoken_activity.matches(clause, activities, place)
        if match is not None:
            return "grounded" if match else "wrong"
    if view.get("kind") == "place" and (focus == "place" or not activities):
        if spoken_activity.just_place(clause, place, view.get("home")):
            return "grounded"
    if (focus != "activity" or activities or view.get("kind") == "trip") and mentions_state(clause, view, focus):
        return "grounded"
    if spoken_activity.REPORT.match(clause.lstrip()) or spoken_activity.DETAIL.search(clause):
        return "unconfirmed"
    return "other"


def casual_reply(text, view, focus, reviewed):
    """Keep the speaker's clauses and line breaks; repair only unsupported status claims."""
    activities = [task["name"] for task in view.get("activities", ()) if task.get("name")]
    place = view["text"].removeprefix("你现在").removeprefix("你").removeprefix("在")
    # A previous correction may contain commas or immediately precede the
    # speaker's own aside. Never split or re-interpret a verified observation.
    clauses = []
    cursor = 0
    for match in SPAN.finditer(text):
        clauses.extend(spoken_activity.CLAUSE.findall(text[cursor:match.start()]))
        clauses.append(match.group())
        cursor = match.end()
    clauses.extend(spoken_activity.CLAUSE.findall(text[cursor:]))
    replacement = state_summary(view, focus)
    kinds = ["grounded" if clause==replacement else "aside" if SPAN.fullmatch(clause) else
             status_clause(clause, view, focus, activities, place) for clause in clauses]
    if reviewed and "wrong" not in kinds:
        return text
    anchored = "grounded" in kinds
    if anchored and "wrong" not in kinds and "unconfirmed" not in kinds:
        return text
    if focus == "activity" and kinds and all(kind == "aside" for kind in kinds):
        if any(spoken_activity.ASIDE.match(c.strip()) and not c.lstrip().startswith("你") for c in clauses):
            return text
    # Keep the author's asides, their order and bubble breaks. Add the checked
    # fact only when the remaining clauses would otherwise lose the answer.
    output = []
    inserted = anchored
    for clause, kind in zip(clauses, kinds):
        if kind in ("grounded", "aside") or anchored and kind == "other":
            output.append(clause)
        elif not inserted:
            output.append(replacement + ("\n" if clause.endswith("\n") else ""))
            inserted = True
    if not inserted:
        output.insert(0, replacement)
    return re.sub(r"[，,][ \t]*(?=\n|$)", "。", "".join(output))


def focused_reply(text, view, focus, *, reviewed=False, previous=""):
    if focus in ("activity", "place"):
        if view and view.get("text"):
            reply = casual_reply(text, view, focus, reviewed)
            if previous:
                summary = state_summary(view, focus)
                lead = parts(reply)[0].strip() if reply and not reply.lstrip().startswith(summary) else summary
                if (lead and (lead==summary or mentions_state(lead,view,focus))
                        and previous.lstrip().startswith(lead) and reply.lstrip().startswith(lead)):
                    tail = reply.lstrip()[len(lead):].lstrip()
                    # Only use her own continuation, and only when it can stand
                    # as a checked reply on its own. Never replay old wording.
                    if tail and casual_reply(tail, view, focus, False) == tail:
                        return tail
            return reply
        clauses = spoken_activity.CLAUSE.findall(text)
        if (any(spoken_activity.UNCERTAIN.fullmatch(c) for c in clauses)
                and all(spoken_activity.UNCERTAIN.fullmatch(c) or spoken_activity.aside(c) for c in clauses)):
            return text
    if view and mentions_state(text, view, focus):
        return text
    # A correction to my location/activity needn't swallow a separate question
    # about the owner. Only carry across a clearly addressed question.
    followup = re.search(r"(?:^|[，,。！？!?\n])\s*(你(?:自己|那边)?[^，,。！？!?\n]{1,48}[？?])\s*$",text)
    return state_summary(view,focus) + (followup[1] if followup else "")
