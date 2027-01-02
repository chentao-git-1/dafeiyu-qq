"""Public facts about the bound fish from its authenticated system completion stream."""
import hashlib
import json
import re

from dafeiyu.dialogue.growth import ATTEMPTS, OUTCOMES, WORLD_ACTIONS
from dafeiyu.world import exercise_receipts as exercise
from dafeiyu.world import fishing_receipts as fishing
from dafeiyu.world import meal_receipts
from .core import day_at


ACTIVITIES = {
    "看书":"reading", "阅读":"reading", "自习":"study", "洗碗":"housework", "做运动":"exercise",
    "游泳":"exercise", "跑步":"exercise",
    "在瑜伽垫上做瑜伽":"yoga", "瑜伽":"yoga", "做瑜伽":"yoga", "拉伸":"exercise",
    "钓鱼":"fishing", "打零工":"shift", "上班":"shift", "打工":"shift", "做饭":"cooking",
    "浇水":"garden", "施肥":"garden", "除草":"garden", "捉虫":"garden", "播种":"planting", "收获":"harvest",
    "买东西":"purchase", "购物":"purchase", "洗衣服":"laundry", "洗衣":"laundry", "打扫":"cleaning",
    "泡个脚":"foot_soak", "泡脚":"foot_soak", "泡杯茶慢慢喝":"tea", "散步":"walk",
    "洗脸刷牙":"hygiene", "在笔记本上写几行":"journal", "写日记":"journal", "赴约":"meeting",
    "下五子棋":"game", "出行":"visit", "帮忙":"help",
}
PLACES = {"图书馆": "visit_library", "书店": "visit_bookstore"}
KINDS = frozenset(WORLD_ACTIONS)
BOOK = re.compile(r"读《[^《》#\r\n]{1,64}》")
ARRIVED = re.compile(r"(?:到达[：:][ \t]*|(?:你)?(?:已经|已)?(?:到达了?|到了))([\u3400-\u9fffA-Za-z0-9· -]{1,35})[。！]?")
NOTIFY_FIELDS = {"kind", "text", "t", "time", "from", "wake"}
PRIVATE_MARKS = re.compile(r"https?[:：]|www\.|[@＠#＃<>]|[\r\n]|[0-9０-９]{5,}|(?:微信|QQ|扣扣)号|手机号|验证码|密码|密钥", re.I)
# Only native, first-person details can leave the notification stream.
DAILY_OUTCOMES = {
    "洗碗": {"碗筷都洗干净了": ("手还是湿的",)},
    "泡杯茶慢慢喝": {"泡的茶喝完了": ("嘴里留着一点茶味",), "一杯茶喝见了底": ("手心被杯子捂热了",)},
    "吃一碗面": {"面吃完了": ("碗底剩一点汤", "额头出了一层细汗")},
    "看看车": {"看了一圈车": ("手上沾了一点车把上的橡胶味",)},
}
MEAL = re.compile(r"吃([\u3400-\u9fff]{0,10}(?:饭|面|蛋|粥|饼|饺子|包子|馄饨|面包|米线|三明治|套餐|早餐|午餐|晚餐))结束了")


def digest(parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def scope_for(state):
    bound = state.get("binding")
    key = state.get("key_hash")
    if (not isinstance(bound, dict) or not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key)
            or bound.get("group_id") != "" or bound.get("message_type") != "FriendMessage"
            or bound.get("umo") != f"{bound.get('platform_id')}:FriendMessage:{bound.get('sender_id')}"
            or bound.get("session_id") != bound.get("sender_id") or not bound.get("self_id")):
        return None
    return digest([bound, key])


def bound_ledger(state, now):
    scope = scope_for(state)
    if not scope:
        return None
    ledger = state.get("growth_actions")
    if isinstance(ledger, dict) and ledger.get("scope") == scope:
        return ledger
    return {"scope": scope, "since": int(now * 1000), "days": {}}


def native(item):
    return (isinstance(item,dict) and item.get("from") is None and not item.keys()-NOTIFY_FIELDS
            and ("wake" not in item or type(item["wake"]) is bool))


def _kind(label):
    if BOOK.fullmatch(label):return "reading"
    if MEAL.fullmatch(label+"结束了"):return "meal"
    return ACTIVITIES.get(label)


def classify(kind,text):
    """Only classify native event bodies. Retain no titles, dialogue or names."""
    if not isinstance(text,str) or not 0<len(text)<=320 or PRIVATE_MARKS.search(text):return None
    text=text.strip().rstrip("。！")
    if kind=="arrive":
        match=ARRIVED.fullmatch(re.split(r"[，。（]",text,1)[0].strip())
        if match and not re.search(r"路上|即将|预计|还没|未到|出发|取消|找人|等人|去找",match[1]):
            place=match[1].strip()
            if place in PLACES:return PLACES[place]
            if re.fullmatch(r"(?:家|[\u3400-\u9fffA-Za-z0-9· -]{1,30}(?:店|馆|站|园|场|市|院|码头|堤|岸|街|岛|广场|区|港|滩|商场|中心|农田|湾|湖|餐厅|路|小学|大学|山|农场|宠物))",place):
                return "visit"
        return None
    if kind!="done":return None
    # The daily ledger retains only a tag and timestamp. Reject contradictory
    # or prospective results before they can become a completed milestone.
    if re.match(r"(?:做饭[：:]\s*)?(?:你)?做好了[：:]",text) and meal_receipts.DISPUTED_COOK.search(text):
        return None
    if re.match(r"下班了[：:]",text) and re.search(
            r"[：:，,。；;（(]\s*(?:预计|计划|假如|如果|尚未|未能?完成|没[能有]?完成|(?:操作)?失败|已取消|已回滚)",text):
        return None
    if re.fullmatch(r"下班了[：:]在[^：:\n]{1,35}(?:打零工|上了一班)(?:[（(，,。 ].*)?",text):
        return "shift"
    if re.fullmatch(r"做好了[：:]\s*[^，。；：:]{1,48}(?:[，。；].*)?",text):
        return "cooking"
    if text.startswith(exercise.SPORTS):
        result=exercise.outcome(text)
        if not result:return None
        return "exercise" if result[1]=="done" else "exercise:"+result[1]
    if re.fullmatch(r"你(?:决定|主动)(?:放弃|取消)了?(.{1,72})",text):
        label=re.sub(r"^你(?:决定|主动)(?:放弃|取消)了?","",text)
        k=_kind(label)
        return k+":abandoned" if k in ATTEMPTS else None
    if m:=re.fullmatch(r"(.{1,72}?)(没做完就停了|被打断了|中断了|提前结束了|失败了|没成功|完成了|结束了)",text):
        k=_kind(m[1])
        if not k:return None
        if m[2] in ("失败了","没成功"):return k+":failed"
        if m[2] not in ("完成了","结束了"):return k+":interrupted"
        if k in ("garden","planting") and m[2]!="完成了":return None
        # Merely finishing a cast does not prove a catch or a purchase.
        return None if k in ("fishing","purchase","harvest","meeting","visit","help") else k
    parts=re.split("[：:]",text,1)
    if len(parts)!=2:return None
    label,body=parts[0],parts[1].strip()
    k=_kind(label)
    if not k or not body or re.search(r"^(?:预计|将要|你准备|你开始|正在|打算|可以|别的鱼|朋友说)",body):return None
    if k in ("reading","study","yoga","exercise","cooking","shift"):
        if re.match(r"(?:你)?(?:计划|打算|预计|准备|如果|假如|假设|要是|可能|想要|未开始|尚未|明天|下次)",body):return None
        if body in ("失败","未成功","未能完成","没完成"):return k+":failed"
        if body in ("中断","中断了","被打断了"):return k+":interrupted"
    if re.match(r"(?:你)?(?:主动放弃|主动取消|决定放弃|决定不再继续)",body):return k+":abandoned"
    if label in FIELD_VERBS and garden_action(body,label=label):return k
    if re.search(r"没做完就停了|还没等到鱼咬钩就收回了竿|提前收竿|被打断|中途停|提前结束",body):
        return k+":interrupted"
    if re.search(r"失败了|没成功|没有成功|没能完成|没能做成|未完成|没做完|没有完成|没能收获",body):
        return k+":failed"
    if k=="fishing":
        if fishing.UNCONFIRMED.search(body):return None
        if fishing.EMPTY.search(body) or fishing.bycatch(text):return "fishing:failed"
        return k if fishing.caught(body) else None
    if re.search(r"没(?:有|能|洗|吃|写|做|读|种|收)|无法|还没|尚未|取消了",body):return None
    if k=="meal" and label.endswith(("套餐","早餐","午餐","晚餐")):
        return k if re.search(r"吃完了|吃好了|吃光了|吃饱了|用完了|吃了个精光",body) else None
    # A signed completion can include a short sensory description, with
    # no literal '结束了'. No part of that prose is stored in growth.
    if k in ("reading","study","yoga","foot_soak","walk","journal","tea","hygiene","cleaning","meal"):
        return k
    patterns={"housework":"洗干净了|洗好了|洗完了","laundry":"洗好了|洗完了|晾在",
              "cooking":"做好了|做完了","meeting":"碰头了|会合了|见到了",
              "purchase":"买到了|买了","help":"帮到了|帮忙完成了","game":"下完了|赢了|输了|和棋"}
    return k if k in patterns and re.search(patterns[k],body) else None


FIELD_VERBS={"浇水":"water","除草":"weed","捉虫":"bug","施肥":"fert","播种":"sow","收获":"pick"}
FIELD_PREFIX=re.compile(r"你?[给在把从]?第?(?P<plot>[1-9]\d*)(?P<unit>号畦|畦地|畦)")
FIELD_RESULTS={
    "water":r"浇[好完]?了水",
    "weed":r"(?:拔掉了|除掉了|清除了)\S{0,8}杂草|的杂草拔掉了",
    "bug":r"捉了\S{0,10}虫",
    "fert":r"施了\S{0,10}肥",
    "sow":r"(?:种下了|播下了)[\u3400-\u9fff·]{1,28}",
    "pick":r"(?:收获了|采收了|摘了|收了)(?:[1-9]\d*)?[\u3400-\u9fff·]{1,28}(?:[×x*][1-9]\d*|[1-9]\d*[棵颗根斤件个把])?",
}


def garden_action(body,code=None,*,label=None):
    """Only the current result proves an activity. Later clauses can describe unripe remainders."""
    if len(body)>320 or PRIVATE_MARKS.search(body):return None
    first,*details=re.split(r"[，,。！；;（(]",body.replace(" ",""))
    field=FIELD_PREFIX.match(first)
    if not label and (not field or not first.startswith(("你给","你在","你从","你把"))):return None
    result=first[field.end():] if field else first.removeprefix("你")
    result=re.sub(r"^(?:这次|本次)?(?:已经|已)?(?:只|部分)?","",result)
    if label=="收获" and re.match(r"得到了[1-9]\d*[棵颗根把]",result):
        result="收获了"+result.removeprefix("得到了")
    if re.search(r"没|未|失败|无法|上次|之前|预计|取消|预览|零|(?<!\d)0|经验|金币|贝壳",result):return None
    verb=next((v for v,p in FIELD_RESULTS.items() if re.fullmatch(p,result)),None)
    if not verb or label and FIELD_VERBS.get(label)!=verb:return None
    if field and field["unit"]=="畦地" and verb in ("sow","fert","pick"):return None
    for part in details:
        if part.startswith(("剩","还剩","余下","其余","另外","其他","其它")):continue
        other=FIELD_PREFIX.match(part)
        if field and other and field["plot"]!=other["plot"]:continue
        if re.search(r"上次|预览|失败|未完成|没成功|被打断|取消|回滚",part):return None
        if verb=="pick" and re.search(r"没[有能]?收|(?:未|没)成?熟|^(?:共|实际|本次)?[0零](?!\d)",part):return None
        if verb=="water" and re.search(r"没[有能]?浇|未浇",part):return None
    if code is not None:
        plot=field["plot"]
        if verb=="sow":
            if not re.fullmatch(rf"(?:sow-{plot}|seed)-[a-z][a-z0-9-]*",code):return None
        elif verb in ("pick","fert"):
            if code!=f"{verb}-{plot}":return None
        elif code!=verb:return None
    return {"sow":"planting","pick":"harvest"}.get(verb,"garden")


def historical_action(text):
    """Allow only dated personal timeline events. Never parse a fish's chat thread."""
    if not isinstance(text,str) or not text or len(text)>320 or re.search(r'[\n\r#@<>]|留言|消息|说[：:]|转述|聊天记录',text):return None
    if text.startswith("到达："):return classify("arrive",text)
    if re.match(r"^(?:买了|购入：)\s*\d+\s*[\u3400-\u9fff]",text):return "purchase"
    if re.match(r"^卖(?:出)?了\s*\d+\s*[\u3400-\u9fff]",text):return "sale"
    if re.match(r"^(?:给|在|从)\s*\d+\s*(?:号)?畦",text):return garden_action("你"+text)
    if re.match(r"^交易取消[：:]",text):return "purchase:interrupted" if "购买" in text else None
    if re.match(r"^购买失败[：:]",text):return "purchase:failed"
    return classify("done",text)


def activity(item):
    return classify(item.get("kind"),item.get("text")) if native(item) else None


def ends_cast(state,cast,item,now):
    """Only a terminal, native result later than this exact cast can release it."""
    binding=state.get("binding") or {}
    if (not scope_for(state) or not isinstance(cast,dict)
            or cast.get("scope")!=[binding.get("umo"),state.get("key_hash")]
            or not native(item) or item.get("kind")!="done"):return False
    start,stamp=cast.get("at"),item.get("t")
    if (type(start) not in (int,float) or type(stamp) is not int
            or not start*1000<stamp<=min(now+5,start+360)*1000):return False
    tag=activity(item)
    return (tag in ("fishing","fishing:failed","fishing:interrupted","fishing:abandoned")
            or item.get("text") in ("钓鱼结束了","钓鱼完成了","钓鱼结束了。","钓鱼完成了。"))


def daily_note(item):
    if not native(item) or item.get("kind") != "done":
        return None
    text = item.get("text")
    if not isinstance(text, str) or len(text) > 160 or PRIVATE_MARKS.search(text):
        return None
    text = text.rstrip("。")
    if text == "在门口试骑一辆新车结束了":
        return "在门口试骑了一辆新车"
    if meal := MEAL.fullmatch(text):
        return "吃了" + meal[1]
    action, _, result = text.partition("：")
    outcome, *details = result.split("，")
    allowed = DAILY_OUTCOMES.get(action, {}).get(outcome)
    if allowed is not None:
        return "，".join([outcome, *(s for s in details if s in allowed)])
    return None


def collect(state, items, now):
    ledger = state.get("growth_actions")
    if ledger is None:
        ledger = bound_ledger(state, now)
    if (not isinstance(ledger, dict) or not ledger.get("scope") or ledger.get("scope") != scope_for(state)
            or type(ledger.get("since")) is not int or ledger["since"] <= 0 or not isinstance(ledger.get("days"), dict)):
        return ledger
    days = ledger["days"]
    today = day_at(now)
    additions = set()
    for item in items:
        stamp = item.get("t")
        if type(stamp) is not int or not ledger["since"] <= stamp <= int((now + 5) * 1000):
            continue
        if note := daily_note(item):
            additions.add((stamp, note))
        action = activity(item)
        if action is None:
            continue
        day = day_at(stamp / 1000)
        previous = days.get(day, {})
        if not isinstance(previous, dict) or action in previous:
            continue
        if days is ledger["days"]:
            days = dict(days)
        # One witnessed occurrence per activity per local day. A second poll,
        # receipt, or real repetition cannot inflate the same day's experience.
        days[day] = {**previous, action: stamp}
    if days is not ledger["days"]:
        ledger = dict(ledger, days=days)
    if additions:
        previous = daily_notes(ledger, today, now + 5)
        latest = [list(row) for row in sorted(set(previous).union(
            (stamp, text) for stamp, text in additions if day_at(stamp / 1000) == today))[-12:]]
        if latest != ledger.get("daily_notes"):
            ledger = dict(ledger, daily_notes=latest)
        # Preserve only allow-listed, first-person system completions. Public
        # growth still reads the separate, deduplicated activity ledger.
        from dafeiyu.memory.owner_days import DAYS, ORIGIN, OWNER
        if state["binding"]["umo"] == ORIGIN and state["binding"]["sender_id"] == OWNER:
            archive = {(row[0], row[1]) for row in ledger.get("private_days", [])
                       if isinstance(row, list) and len(row)==2 and type(row[0]) is int and isinstance(row[1], str)}
            keep = int((now-DAYS*86400)*1000)
            ledger = dict(ledger, private_days=[list(r) for r in sorted(
                r for r in archive.union(additions, previous) if keep <= r[0] <= int((now+5)*1000))[-2048:]])
    return ledger


def receipt_action(tool,args,raw):
    """A server receipt is required even when the model chose the ID itself."""
    if not isinstance(args,dict) or not isinstance(raw,str):return None
    head=raw.partition("\n")[0].strip()
    if not head or head.startswith(("[","错误","Error")):return None
    if tool=="world_say":
        if args.get("give") and re.search(r"^(?:好的[，。]\s*)?你把.{1,45}(?:送给|交给)了",head):return "gift"
        if args.get("invite") is True and re.match(r"^(?:好的[，。]\s*)?(?:你(?:已)?邀请了|已邀请|邀请已发出)",head):return "invitation"
        if re.match(r"^(?:已说出[。，,]|消息已(?:送到|送达|发出|发送)|已给.{1,25}发(?:去|了)|留言已(?:留|送|发))",head):
            # The city places the invitation receipt after delivery. A later
            # mail attachment or an invitation alone cannot prove a meeting.
            second=raw.partition("\n")[2].partition("\n")[0].strip()
            if args.get("invite") is True and re.match(r"^你邀请[她他]跟你结伴出去逛[：:]",second):
                return "invitation"
            return "conversation"
        return None
    if tool=="world_go":
        if re.match(r"^(?:好的[，。]\s*)?你(?:已经|已)?(?:会合|碰头|汇合)了",head):return "meeting"
        return classify("arrive",head.removeprefix("好的，").removeprefix("好的。"))
    if tool!="world_do":return None
    code=args.get("id")
    if not isinstance(code,str):return None
    if re.fullmatch(r"task-[1-9]\d*",code) and re.match(r"^好的[，。]",head):
        if re.search(r"没处理好|没办成|处理失败",head):return "shift_task:failed"
        return "shift_task"
    body=re.sub(r"^好的[，。]\s*","",head)
    if re.match(r"^你买(?:到|下)?了\s*(?:\d+|[一两三四五六七八九十])",body):return "purchase"
    if code.startswith("sell-") and re.match(r"^你卖出?了",body):return "sale"
    if (code.startswith("sell-") and re.match(
            r"^你在[\u3400-\u9fffA-Za-z0-9·（）() -]{1,38}卖出?了\s*(?:[1-9]\d*|[一两三四五六七八九十]+)"
            r"[^，。#@<>：:]{1,42}[，,]\s*(?:共)?(?:得到|获得|收到|卖得)\s*[1-9]\d*\s*贝",body)):
        return "sale"
    if action:=garden_action(body,code):return action
    if code.startswith("help-") and re.match(r"^你(?:帮|协助).{1,32}(?:完成了|办好了)",body):return "help"
    if re.match(r"^你(?:自己|主动|决定)(?:放弃|取消)了?",body):
        return classify("done",body.replace("你自己","你主动",1))
    return None


def add_result(state,tag,stamp):
    """Merge a verified, pre-classified result without modifying the delivery queue."""
    ledger=state.get("growth_actions")
    if (not tag or not isinstance(ledger,dict) or ledger.get("scope")!=scope_for(state)
            or not ledger.get("scope") or type(stamp) is not int or stamp<ledger.get("since",stamp+1)
            or not isinstance(ledger.get("days"),dict)):return False
    key,sep,outcome=tag.partition(":")
    if key not in KINDS or sep and (key not in ATTEMPTS or outcome not in OUTCOMES):return False
    day=day_at(stamp/1000)
    rows=ledger["days"].get(day,{})
    if not isinstance(rows,dict) or tag in rows:return False
    state["growth_actions"]=dict(ledger,days={**ledger["days"],day:{**rows,tag:stamp}})
    return True


def add_bound_trade(state,event,scope,args,raw,stamp):
    """Only the city's successful action can cross from a bound chat to the public activity ledger."""
    if (not scope or not raw or not isinstance(args,dict) or not args.get("id")
            or event.get_extra("dafeiyu_world_action_scope")!=(*scope,event.get_extra("dafeiyu_context_epoch"))
            or any(event.get_extra(k) for k in ("fishworld_manual_wake","fishworld_manual_test",
                    "dafeiyu_semantic_forgetting","dafeiyu_public_privacy","fishworld_wake_id","cron_job","cron_payload"))):
        return False
    binding=state.get("binding") or {}
    if scope!=(binding.get("umo"),state.get("key_hash")):return False
    tag=receipt_action("world_do",args,raw)
    if tag not in ("purchase","sale"):return False
    # Keep only a dated activity. No chat text, speaker, motive or emotion is inferred.
    if not add_result(state,tag,stamp):return False
    ledger=state["growth_actions"]
    ledger.setdefault("evidence_only",{}).setdefault(day_at(stamp/1000),{})[tag]=stamp
    return True


MOTIVES=("好奇","享受过程","想看看结果","练习","生活需要","赚取收入","约定","放松","想尝新","顺手")
OUTLOOKS=("还想再试","想换做法","暂时放下","还没想好")


def reflection_invitation():
    return ("仅对自己做过且有本轮回执的事，有明确想法时可在对应的感受项另填 motive（"+
            "、".join(MOTIVES)+"）或 outlook（"+"、".join(OUTLOOKS)+"）。不贴切就省略，不用猜，也不构成计划。")


def notification_links(rows):
    """Match only the exact city notifications offered to the mood writer."""
    from .core import fingerprint
    from .self_mood import audience
    result={}
    for row in rows:
        if not isinstance(row,dict) or not isinstance(row.get("item"),dict):continue
        item=row["item"]
        tag=activity(item)
        if tag and type(item.get("t")) is int and row.get("id")==fingerprint(item):
            result[audience("world event\0"+row["id"])]=("event",tag,item["t"])
    return result


def offer_receipt(event,name,raw,tag,stamp):
    """Temporary join key. No dialogue, name or receipt body is persisted."""
    if not tag or name not in ("world_go","world_do","world_say"):return
    head=raw.strip().splitlines()[0].strip()
    key=digest([name,head])
    marks=dict(event.get_extra("fishworld_growth_receipts") or {})
    # Two identical acknowledgements in one turn cannot identify which
    # occurrence was felt. Keep the action and discard the ambiguous join.
    marks[key]=None if key in marks else (name,tag,stamp,head)
    event.set_extra("fishworld_growth_receipts",marks)


def feeling_links(event):
    """Both tool callbacks have run by the time feelings are committed."""
    if (not event.get_extra("fishworld_heartbeat_admitted") or
            any(event.get_extra(k) for k in ("fishworld_manual_test","fishworld_manual_wake",
                                             "dafeiyu_semantic_forgetting","dafeiyu_public_privacy"))):
        return {}
    links=dict(event.get_extra("fishworld_growth_events") or {})
    native=event.get_extra("fishworld_growth_receipts") or {}
    context=event.get_extra("dafeiyu_self_mood_turn") or {}
    by_key={}
    for slot,(source,_,text) in context.get("sources",{}).items():
        name=slot.partition(":")[0]
        if name not in ("world_do","world_say","world_go") or not text.strip():continue
        key=digest([name,text.strip().splitlines()[0].strip()])
        by_key[key]=None if key in by_key else source
    for key,source in by_key.items():
        if source and native.get(key):links[source]=native[key]
    return links


def with_feelings(state,accepted,links,now,changes=()):
    """Annotate the existing day, never create another experience or change its ID."""
    from .self_mood import audience
    ledger=state.get("growth_actions")
    scope=scope_for(state)
    if not links or not scope or not isinstance(ledger,dict) or ledger.get("scope")!=scope:return ledger
    viewer=audience(state["binding"]["umo"])
    felt=dict(ledger.get("felt") or {})
    choices={}
    for change in changes:
        if not isinstance(change,dict):continue
        identity=(change.get("source"),change.get("tone"))
        if all(isinstance(s,str) for s in identity):
            choices.setdefault(identity,{k:change[k] for k,values in (("motive",MOTIVES),("outlook",OUTLOOKS))
                                        if change.get(k) in values})
    changed=False
    for item in accepted:
        ref=links.get(item["source"])
        if not ref or item["scope"]!=viewer:continue
        kind,tag,observed,*head=ref
        if item["cause"].get("kind",kind)!=kind or not ledger["since"]<=observed<=int((now+5)*1000):continue
        # Never attribute a feeling about attached mail to the preceding tool.
        if kind!="event" and (not head or not item["cause"].get("text") or item["cause"]["text"] not in head[0]):continue
        date=day_at(observed/1000)
        anchor=ledger["days"].get(date,{}).get(tag)
        if type(anchor) is not int or not ledger["since"]<=anchor<=observed:continue
        key=digest([scope,tag,anchor])
        # A repeated activity can have mixed reactions, but is still one
        # occasion in the review. Store no private text, even from city mail.
        entry={k:item[k] for k in ("source","at","tone")}
        entry.update(choices.get((item["source"],item["tone"]),{}))
        entries=felt.get(key,[])
        if entry not in entries:
            felt[key]=[*entries,entry]
            changed=True
    return dict(ledger,felt=felt) if changed else ledger


def reflections(state,now):
    """Public, activity-bound feeling labels only. No QQ or private conversation lookups."""
    from .self_mood import ranked,TONES,marked,number,audience
    scope=scope_for(state)
    book=state.get("growth_actions") or {}
    if not scope or book.get("scope")!=scope or not book.get("felt"):return {}
    viewer=audience(state["binding"]["umo"])
    active={(f["source"],f["tone"]) for f in ranked((state.get("self_mood") or {}).get("feelings",[]),now)
            if f["scope"]==viewer}
    result={}
    # History imports can't supply a new feeling. Use the native ledger
    # and its original millisecond timestamp as the only valid join.
    for date,entries in book["days"].items():
        for tag,stamp in entries.items():
            key=digest([scope,tag,stamp])
            values=book["felt"].get(key,())
            if not values:continue
            name,sep,outcome=tag.partition(":")
            if name not in KINDS or sep and (name not in ATTEMPTS or outcome not in OUTCOMES):continue
            if not book["since"]<=stamp<=int((now+5)*1000) or day_at(stamp/1000)!=date:continue
            tones={};current=[];notes=[]
            for item in values:
                src,tone,at=item.get("source"),item.get("tone"),item.get("at")
                if not (marked(src) and tone in TONES and number(at) and stamp/1000-90<=at<=now+5):continue
                tones[tone]=max(at,tones.get(tone,0))
                if (src,tone) in active and tone not in current:current.append(tone)
                note={k:item[k] for k,values in (("motive",MOTIVES),("outlook",OUTLOOKS)) if item.get(k) in values}
                if note:
                    note["tone"]=tone
                    if note not in notes:notes.append(note)
            if tones:
                result[key]=dict(day=date,tag=tag,at=max(tones.values()),tones=sorted(tones,key=tones.get,reverse=True),
                                 current=current,reflections=notes)
    return dict(scope=scope,items=result)


def attach_daily_notes(rows, ledger, scope, day, now):
    """Join two projections of a completion only in the private sharing view."""
    by_event = {(round(row["at"] * 1000), row["activity"]): row for row in rows}
    for stamp, note in daily_notes(ledger, day, now):
        # Legacy notes have no event id. Require a known first-person outcome
        # and the original millisecond, never just a matching day or topic.
        head = note.partition("，")[0]
        kinds = {_kind(label) for label, outcomes in DAILY_OUTCOMES.items() if head in outcomes}
        if note.startswith("吃了") and MEAL.fullmatch("吃" + note[2:] + "结束了"):
            kinds.add("meal")
        action = by_event.get((stamp, next(iter(kinds)))) if len(kinds) == 1 else None
        note_id = digest([scope, stamp, note])
        if action is None:
            rows.append(dict(id=note_id, at=stamp / 1000, note=note))
            continue
        action.setdefault("also_recorded_as", []).append(note_id)
        if not action.get("note"):
            action["note"] = note
        elif note not in action["note"]:
            action["note"] += "；" + note


def daily_notes(ledger, day, now):
    notes = ledger.get("daily_notes", [])
    if not isinstance(notes, list):
        return []
    return [(row[0], row[1]) for row in notes[-12:]
            if isinstance(row, list) and len(row) == 2 and type(row[0]) is int
            and ledger["since"] <= row[0] <= now * 1000 and day_at(row[0] / 1000) == day
            and isinstance(row[1], str) and 0 < len(row[1]) <= 80 and not PRIVATE_MARKS.search(row[1])]


def wording_sample(quote):
    if (not isinstance(quote, str) or not 4 <= len(quote) <= 48
            or not quote.isprintable() or PRIVATE_MARKS.search(quote)):
        return None
    words = re.sub(r"[\W_]+", "", quote).casefold()
    return digest(words) if len(words) >= 3 else None


def wording_rows(state, now):
    book = state.get("heartbeat") or {}
    binding = state.get("binding") or {}
    if book.get("scope") != [binding.get("umo"), state.get("key_hash")]:
        return []
    rows = book.get("noticed_wording")
    if not isinstance(rows, list):
        return []
    return [row for row in rows[-96:] if isinstance(row, dict) and isinstance(row.get("id"), str)
            and re.fullmatch(r"[0-9a-f]{64}", row["id"]) and type(row.get("at")) in (int, float)
            and 0 < row["at"] <= now + 5 and row.get("sample") and row["sample"] == wording_sample(row.get("quote"))]


def remember_wording(state, post, quote, now):
    """One deliberately noticed, verified public excerpt per thread and per wording."""
    scope = scope_for(state)
    book = state.get("heartbeat") or {}
    sample = wording_sample(quote)
    if (not scope or book.get("scope") != [state["binding"]["umo"], state["key_hash"]]
            or not isinstance(post, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", post) or not sample):
        return
    source = digest([scope, "tieba", post])
    rows = wording_rows(state, now)
    if any(row["id"] == source or row["sample"] == sample for row in rows):
        return
    book["noticed_wording"] = [*rows[-95:], dict(id=source, sample=sample, quote=quote, at=now)]


def action_rows(state, scope, now, *, on_day=None, include_attempts=False):
    ledger = state.get("growth_actions")
    if ledger is None:
        return []
    if (not isinstance(ledger, dict) or ledger.get("scope") != scope or type(ledger.get("since")) is not int
            or ledger["since"] <= 0 or not isinstance(ledger.get("days"), dict)):
        raise RuntimeError("FishWorld activity journal is unavailable")
    rows = []
    days = ledger["days"]
    # Imported timeline minutes are retrospective, never a new notification
    # or an occasion to message the owner. Live receipts have precedence.
    archive=ledger.get("history_days",{}) if include_attempts else {}
    if not isinstance(archive,dict):raise RuntimeError("Invalid FishWorld history")
    if archive:
        days=dict(days)
        for date,events in archive.items():
            if not isinstance(events,dict):raise RuntimeError("Invalid FishWorld history day")
            days[date]={**events,**days.get(date,{})}
    if on_day is not None:
        days = {on_day: days.get(on_day, {})}
    for day, recorded in days.items():
        if not isinstance(recorded, dict):
            raise RuntimeError("Invalid FishWorld activity journal entry")
        for action, stamp in recorded.items():
            key,sep,outcome=action.partition(":") if isinstance(action,str) else ("","","")
            if (key not in KINDS or sep and (key not in ATTEMPTS or outcome not in OUTCOMES)
                    or type(stamp) is not int or not ledger["since"] <= stamp <= int((now + 5) * 1000)
                    or day_at(stamp / 1000) != day):
                raise RuntimeError("Invalid FishWorld activity journal entry")
            if sep and not include_attempts:continue
            if not include_attempts and any(ledger.get(k,{}).get(day,{}).get(action)==stamp
                                            for k in ("restored","evidence_only")):
                # A recovered or already shared receipt is not a fresh occasion to send a message.
                continue
            rows.append({"id": digest([scope, action, stamp]), "version": 1,
                         "at": stamp / 1000, "activity": key})
            if sep:rows[-1]["outcome"]=outcome
            if action not in ledger["days"].get(day,{}):rows[-1]["source"]="world_history"
    return sorted(rows, key=lambda row: (row["at"], row["activity"]))


def public_view(state, now):
    scope = scope_for(state)
    if scope is None:
        return None
    result = {"scope": scope, "actions": action_rows(state, scope, now,include_attempts=True)}
    samples = wording_rows(state, now)
    if samples:
        result["wording"] = [{k:row[k] for k in ("id", "quote", "at")} for row in samples]
    return result
