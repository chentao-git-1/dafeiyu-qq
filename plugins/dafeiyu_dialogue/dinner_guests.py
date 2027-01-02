"""Recover meal RSVPs from attributed, delivered FishWorld speech only.

The existing meeting_lines table remains the sole source of conversations.
A guest's later change of mind supersedes their own earlier answer.
"""
from datetime import datetime
import re

from .meeting_terms import appointment_time, clock_value, date_for, DATED, TIME
from .world_observation import SHANGHAI

HOST = re.compile(r"来(?:我|咱|新)?家(?:里)?|来我这|来.{0,8}吃(?:个|顿)?(?:晚|午|早)?饭|乔迁|暖房|新家|搬家|家宴|我请.{0,6}吃饭")
FOOD = re.compile(r"吃(?:一?[顿个口])?(?:晚|午|早)?饭|聚餐|乔迁(?:宴|饭)|暖房饭|家宴|来.{0,6}(?:尝尝|尝我|吃火锅|吃晚餐)")
NOT_OFFER = re.compile(r"上回|上次|听说|转述|如果|要是|没说|没请|不请|别来|不要来|先不来|不来|取消|你请我|再说|改天|[「“>]")
CANCEL = re.compile(r"不(?:能|会|方便|准备)?(?:去|来|到|赴约)(?:了|啦|[，。！!]|$)|去不了|来不了|赶不过去|赶不上|取消|别等我|不用等我|没法[来去]|到不了|不参加|婉拒|不聚了|别来了|这次算了")
MAYBE = re.compile(r"再看|到时再说|不一定|说不准|还(?:没定|不确定)|尽量|看情况|看能不能|如果|要是|有空再|可能来|可能去|争取|先不确定|晚点回复|不保证")
CHANGE = re.compile(r"改到|改成|改约|推迟到|提前到|换到|能不能改|另约")
SERVICE = re.compile(r"开饭|开席|吃饭|聚餐|家宴|饭局|午饭|晚饭|午餐|晚餐|那场|这场|那桌|这桌")
SLOT = re.compile(r"(?:中午|下午|晚上|午后|傍晚).{0,9}(?:那场|这场|那桌|这桌|开饭|开席)|(?:点|点半)那场")
SEPARATE_MEAL = re.compile(r"另外|另一|第二场也|两场都|再约一|也来一场|还有一场|两顿都")
CONFIRM = re.compile(r"(?:我|本鱼|咱)(?:明天|明晚|到时候)?(?:一定|就|会|准时|肯定|必定|准|按时|保证)?(?:到(?:场|啦|了|哟|啊)?|过去|过来|去|来|上门|赴约|参加)(?=[！!，,。~～、\s]|$)|(?:一定|肯定|准时|按时|必|准)(?:到|去|来)|不见不散|到时(?:候)?见|(?:明晚|明天|今晚|[点时]|[:：]\d\d)见|(?:我|本鱼).{0,6}(?:上门蹭饭|空着肚子上门)")
ASSENT = re.compile(r"^(?:好[呀哇啦啊的嘞耶]?|行[呀啊]?|嗯嗯?|成|我愿意|可以|没问题|说定了|说定啦|一言为定|就这么定了)[!！。~～\s]*$")
CARRY = re.compile(r"(?:带|拿|拎|摘).{0,15}(?:过去|过来|上门)|(?:小菜|生菜|菠菜|喝的|饮料|盆花|绿植|水果|甜点|蛋糕|点心|鲜花|酒水|洗碗|碗归我)")
DECLARATION = re.compile(r"^(?:你|请问|听说|他说|她说|[>「“])|是说|你说的|你说我|不是说")
DINNER_QUERY = re.compile(r"乔迁|请客|暖房饭|聚餐|饭局|家宴|来家里吃|招待|赴宴|(?:几|多少|哪些|都有|有谁|谁).{0,15}(?:来吃|答应.{0,6}来|来你家|来做客|赴约|来聚)|(?:请|约).{0,8}(?:鱼友|朋友).{0,8}吃饭")


def invitation(words):
    return bool(HOST.search(words) and FOOD.search(words) and TIME.search(words)
                and not NOT_OFFER.search(words))


def relevant(words, own):
    if SLOT.search(words) or SERVICE.search(words) and CHANGE.search(words):return True
    if own:
        return invitation(words) or bool((CANCEL.search(words) or CHANGE.search(words)) and FOOD.search(words))
    return bool(CONFIRM.search(words) or ASSENT.fullmatch(words.strip()) or CARRY.search(words)
                or MAYBE.search(words) or CANCEL.search(words) or CHANGE.search(words))


def _answer(words, stamp, due, adjacent):
    # A separate question about what to bring doesn't negate an explicit yes.
    if DECLARATION.search(words) or re.search(r"上回说|转述|听说|原话|[「“>]", words):
        return ""
    expected=datetime.fromtimestamp(due,SHANGHAI).date()
    if not CHANGE.search(words) and DATED.search(words) and date_for(words,stamp)!=expected:
        return ""
    if not adjacent and not FOOD.search(words) and re.search(r"(?:去|来|取消|改约).{0,6}(?:上班|钓鱼|比赛|买东西|看书|上课|跳舞)",words):
        return ""
    if CHANGE.search(words) and (FOOD.search(words) or TIME.search(words)):
        return "待确认"
    if CANCEL.search(words) and not re.search(r"没(?:说|有)取消|没说不[去来]|[去来]不了吗|是不是|如果|要是|不能不去",words):
        return "不来"
    if MAYBE.search(words) and (adjacent or FOOD.search(words) or re.search(r"去|来|到|赴约",words)):
        return "待确认"
    for part in re.split(r"[。！!～~\n]", words):
        part=part.strip()
        if not part or re.search(r"[?？]|行吗|能来吗|你去|你来|别的事|我去买|我去上班",part):
            continue
        if not CONFIRM.search(part):
            continue
        if not (adjacent or FOOD.search(part) or TIME.search(part) or re.search(r"明晚见|明天见|上门蹭饭|一定到|我准到",part)):
            continue
        stamp_given=appointment_time(part,stamp,due)
        if stamp_given and stamp_given != due:
            # A bare "明天六点" can refer back to the invitation's 18:00.
            left=datetime.fromtimestamp(stamp_given,SHANGHAI)
            right=datetime.fromtimestamp(due,SHANGHAI)
            if not (left.date()==right.date() and left.hour+12==right.hour and left.minute==right.minute
                    and not re.search(r"凌晨|清晨|上午|早上|明早|早晨|[:：]",part)):
                continue
        if DATED.search(part) and not TIME.search(part):
            if date_for(part,stamp)!=datetime.fromtimestamp(due,SHANGHAI).date():
                continue
        return "已约好"
    # Only a short, unqualified yes immediately answering the actual invitation.
    if adjacent and ASSENT.fullmatch(words.strip()):return "已约好"
    return ""


def meal_time(words,stamp,prior):
    # The service time is often followed by "开饭", or by an unrelated ETA.
    # Only take the clock tied to the meal, and never roll it forward.
    matches=list(TIME.finditer(words))
    selected=[m for m in matches if re.match(r"(?:那场|这场|开饭|开席|那桌)",words[m.end():])
              or re.search(r"(?:开饭|开席|改到|改成|换到|推迟到|提前到).{0,2}$",words[:m.start()])]
    if len(selected)==1:matches=selected
    if len(matches)!=1:return 0
    return clock_value(matches[0],words,stamp,prior)


def attendance(rows):
    """Project one peer at a time. Unanswered invitations are not agreements."""
    if not any(r["own"] and invitation(r["words"]) for r in rows):return []
    sessions={}
    previous=None
    # Historical backfill can insert the invitation after a same-minute reply.
    for row in sorted(rows,key=lambda r:(r["at"],not (r["own"] and invitation(r["words"])))):
        words=row["words"].strip()
        stamp=row["at"]
        options=[e for e in sessions.values() if e["status"] not in ("已取消","已改约") and stamp<=e["due"]]
        change=CHANGE.search(words) and SERVICE.search(words)
        switch=(SLOT.search(words) or re.search(r"(?:中午|下午|晚上).{0,9}点(?:半)?见.{0,18}(?:碗筷|菜|饭|桌)",words)) and re.search(
            r"好|行|成|就定|记下|那就|准时|等你|见|我到",words)
        if (row["own"] and len(options)==1 and (change or switch)
                and not (SEPARATE_MEAL.search(words) or MAYBE.search(words) or re.search(r"不改|没改|[？?]",words))):
            prior=options[0]
            due=meal_time(words,stamp,prior["due"])
            if due>stamp and due!=prior["due"] and (change or
                    datetime.fromtimestamp(due,SHANGHAI).date().isoformat()==prior["day"]):
                prior.update(status="已改约",update=row)
                sessions[due]=dict(prior,due=due,day=datetime.fromtimestamp(due,SHANGHAI).date().isoformat(),
                    first=row,second=None,update=None,status="待确认",bring=[])
                if (previous and not previous["own"] and SLOT.search(previous["words"])
                        and not MAYBE.search(previous["words"]) and stamp-previous["at"]<=6*3600
                        and meal_time(previous["words"],previous["at"],due)==due
                        and re.search(r"我.{0,7}(?:到|来|去)|就定|方便",previous["words"])):
                    sessions[due].update(second=previous,status="已约好")
                previous=row
                continue
        if row["own"] and invitation(words):
            due=appointment_time(words,stamp)
            if not due or due<=stamp:continue
            clock=datetime.fromtimestamp(due,SHANGHAI)
            if due not in sessions or sessions[due]["status"]=="已取消":
                sessions[due]=dict(dinner=True,peer=row["peer"],name=row["name"],due=due,place="听澜家",
                    day=clock.date().isoformat(),period="",status="待回复",first=row,second=None,update=None,bring=[])
            previous=row
            continue
        if len(options)>1:
            at=appointment_time(words,stamp)
            options=[e for e in options if e["due"]==at]
        if not options:continue
        item=options[0]
        adjacent=previous is item["first"] and stamp-item["first"]["at"]<=6*3600
        previous=row
        if row["own"]:
            if (FOOD.search(words) or SERVICE.search(words)) and CANCEL.search(words) and not re.search("如果|要是|没取消|不取消|[？?]",words):
                item.update(status="已取消",update=row)
            continue
        verdict=_answer(words,stamp,item["due"],adjacent)
        if (not verdict and item["status"]=="待确认" and adjacent and not re.search("如果|可能|不去|不来|[？?]",words)
                and re.match("好|行|收到|嗯|成|没问题",words)
                and (not TIME.search(words) or meal_time(words,stamp,item["due"])==item["due"])):
            verdict="已约好"
        if verdict=="已约好":
            if item["status"]!="已约好":item.update(status=verdict,second=row,update=None)
        elif verdict:
            if item["second"] is not None:item["update"]=row
            else:item["second"]=row
            item["status"]=verdict
        if item["status"]=="已约好" and CARRY.search(words) and not re.search(r"要不要|带什么|[？?]|能不能|不带|别带",words):
            for label in ("生菜","菠菜","小菜","喝的","饮料","水果","点心","甜点","蛋糕","鲜花","绿植","洗碗"):
                if (label in words or (label=="洗碗" and "碗归我" in words)) and label not in item["bring"]:
                    item["bring"].append(label)
    return list(sessions.values())


def integrate(existing,dinners):
    """Replace only duplicate interpretations of the same dinner, never the source lines."""
    if not dinners:return existing
    def same(x,party):
        if x["peer"]!=party["peer"]:return False
        if x["due"]==party["due"] and x["first"]["at"]>=party["first"]["at"] and (
                not x["place"] or x["place"]=="听澜家" or re.search(r"敲门|开饭|开席|摆桌",x["first"]["words"]+x["second"]["words"])):
            return True
        return any(r is x["first"] or r is x["second"] for r in
                   (party["first"],party["second"],party["update"]) if r is not None)
    kept=[x for x in existing if not any(same(x,d) for d in dinners)]
    return kept+[d for d in dinners if d["status"]=="已约好" or (d["status"] in ("已取消","已改约") and d["second"])]


def roster(dinners):
    grouped={}
    for d in dinners:
        if d["status"] in ("已取消","已改约"):continue
        grouped.setdefault(d["due"],{})[d["peer"]]=d
    result={}
    for when,by_peer in grouped.items():
        data={"答应":[],"待回复":[],"待确认":[],"不来":[],"提过愿意带或帮忙":[]}
        for d in by_peer.values():
            name=d["name"]
            if d["status"]=="已约好":
                data["答应"].append(name)
                # Only the kitchen uses this join key. Names alone can collide.
                data.setdefault("_accepted",{})[str(d["peer"])]=name
                if d["bring"]:data["提过愿意带或帮忙"].append([name,*d["bring"]])
            else:data[d["status"]].append(name)
        data["已答应人数"]=len(data["答应"])
        data["含自己预计用餐人数"]=1+len(data["答应"])
        result[when]={k:v for k,v in data.items() if v or isinstance(v,int)}
    return result
