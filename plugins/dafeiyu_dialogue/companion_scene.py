"""Current, attributed facts for private questions about the fish and a companion."""
import re
from dafeiyu.memory.continuity import SELF_ADDRESS, SELF_SPEAKERS

from .current_activity import HEADER, clock_at


CHAT_SPEAKERS = ("本人", *SELF_SPEAKERS)
LABEL = re.compile(r"[^#\s，,。！!？?：:<>]{1,20}#\d{1,12}")
PEOPLE = re.compile(r"这里有 \d+ 只鱼(?:（第 \d+/\d+ 页）)?[：:]")
ROW = re.compile(r"· (" + LABEL.pattern + r")(?: —— ([^<>\n]{1,90}))?")
SUBJECT = r"(?:你们(?:俩|两个)?|你俩|你两个|你(?:现在)?(?:和|跟|陪)(?:她|他|[^，。？！,\s]{1,20}?))"
STATUS = re.compile(rf"^(?:那|所以|哦+|嗯+|{SELF_ADDRESS})?[，, ]*" + SUBJECT + r"(?:俩|现在|这会儿|这时|还|都|一块儿?|一起)*"
                    r"(?:在(?:干|做|忙)(?:啥|嘛|什么)|干嘛|忙啥|在哪(?:儿|里)?|在一起(?:吗|没)|在一块(?:吗|没))(?:了|呢|啊|呀|哦|吗|嘛)*$")
SUGGEST = re.compile(rf"^(?:那|所以|{SELF_ADDRESS}|要不|那就|可以|嗯+|哦+)?[，, ]*" + SUBJECT +
                     r"(?:现在|就|先|一块儿?|一起|出去|可以|去|到|再)*(?:玩(?:一会儿?)?|逛(?:逛)?|走走|散步|出门)(?:去|吧|呀|啊|呗|哦|呢|嘛)*$")
RULE = ("问到你们，接着说两人的事。同场能看见对方，同行是一起走，共同活动才说明在做同一件事。"
        "以前见过只说明当时，现场名单可能还有下一页。想约可以当面说或发消息，送到再说发了。"
        "一两句就说清也行。想多聊可以说自己的感受。天气、周围的动静和对方的表情衣着，有现场依据才说。")

def intent(human):
    if not isinstance(human,str) or len(human)>240:
        return ""
    for sentence in re.split(r"[。！!？?；;\n]",human):
        # Never act on wishes or quoted questions addressed to somebody else.
        if PERSONAL.search(sentence) or re.search(r"[“”「」『』\"'：:]|(?:说|问)[，,]|(?:如果|要是|假如|明天|昨天|上次)",sentence):
            continue
        first=sentence.strip()
        if STATUS.fullmatch(first):
            return "status"
        if SUGGEST.fullmatch(first.split("，")[0].split(",")[0].strip()):
            return "suggestion"
    return ""


ESCORT = re.compile(
    rf"(?:那|对了)?(?:{SELF_ADDRESS}[，, ]*)?(?:你)?"
    r"(?:(?:刚才|刚刚|之前)?不是(?:刚才|刚刚)?(?:说过|说好(?:了)?|说|答应过|答应了)?"
    r"|(?:刚才|刚刚)?(?:说好(?:了)?|答应过|答应了)|还记得)(?:要|会|得)?"
    r"(?:送|陪)(?P<peer>[^，,。！？?!\s]{1,25}?)(?:一(?:块儿?|起))?"
    r"(?:回去|回家|到楼下|回到楼下|回楼下|(?:到|回)[^，,。！？?!\s]{1,12}楼下)(?:的)?(?:吗|嘛|么|吧|呢|呀|啊)*"
)
PROXIMITY = re.compile(
    r"(?P<peer>[^，,。！？?!\s]{1,25}?)(?:现在|这会儿|人)?(?:明明|不是|就|正|还|一直)*"
    r"在你(?:的)?(?:旁边|身边|边上|跟前)(?:呢|吗|嘛|呀|啊|吧|么)*"
)
PERSONAL = re.compile(r"(?:[我你他她](?:的)?(?:爸|妈|爷爷|奶奶|哥|姐|弟|妹|同事|同学|家人|女友|男友|现实中的朋友))")
NONCURRENT = re.compile(r"[“”「」『』\"‘’：:]|(?:问|说)[，,]|如果|要是|假如|明天|昨天|上次|举例|故事里|再说一遍")
NEW_MODES = ("escort", "proximity")


def _direct_reference(text, labels):
    if not isinstance(text,str) or len(text)>240 or NONCURRENT.search(text) or PERSONAL.search(text):
        return "", ""
    for line in re.split(r"[。！？!?；;\n]+",text):
        for mode, pattern in (("escort", ESCORT), ("proximity", PROXIMITY)):
            match=pattern.fullmatch(line.strip())
            if match:
                peer=match["peer"]
                if peer in ("她","他","对方") or any(peer in (n,n.partition("#")[0],"#"+n.partition("#")[2]) for n in labels if isinstance(n,str) and LABEL.fullmatch(n)):
                    return mode,peer
    return "", ""


def related_intent(human, previous, history, labels, now):
    mode,peer=_direct_reference(human,labels)
    if not mode:
        return intent(human)
    if peer not in ("她","他","对方"):
        return mode
    previous=previous or ""
    if not previous and history:
        row=history[-1]
        stamp=row.get("timestamp")
        if row.get("speaker") in CHAT_SPEAKERS and isinstance(stamp,(int,float)) and 0<=now-stamp<=600:
            previous=str(row.get("text") or "")
    if PERSONAL.search(previous):
        return ""
    # A bare statement about "her beside you" can also refer to a picture
    # or to the owner's story. Require the immediately preceding world topic.
    if mode=="proximity" and not (_direct_reference(previous,labels)[0] or intent(previous)):
        return ""
    return mode


def parse_scene(text,now):
    lines=text.splitlines()
    header=HEADER.match(lines[0]) if lines else None
    stamp=clock_at(header[2],now) if header else None
    if not stamp or stamp.strftime("%m-%d")!=header[1] or not -5<=now-stamp.timestamp()<=90:
        return None
    place=next((s[3:].strip() for s in lines[1:12] if s.startswith("你在：")),"")
    if not place:return None
    nearby={}
    away=set()
    in_roster=False
    for line in lines:
        departed=re.fullmatch(r"现在：("+LABEL.pattern+r")已经不在这里了[。]?",line)
        if departed:away.add(departed[1])
        if PEOPLE.fullmatch(line):
            in_roster=True
        elif in_roster:
            entry=ROW.fullmatch(line)
            if entry:
                nearby[entry[1]]=entry[2] or ""
            else:
                in_roster=False
    weather=lines[0][header.end():].strip()[:110]
    return dict(place=place,at=stamp.timestamp(),nearby={n:a for n,a in nearby.items() if n not in away},
                away=away,weather=weather)


def named(text,labels):
    # Contacts can have the same name. An exact ID may disambiguate it.
    ids=set(re.findall(r"#(\d{1,12})(?!\d)",text))
    by_name={n for n in labels if n.partition("#")[0] in text}
    by_name={n for n in by_name if not any(n.partition("#")[0]!=other.partition("#")[0] and
                                          n.partition("#")[0] in other.partition("#")[0] for other in by_name)}
    if ids:
        by_id={n for n in labels if n.partition("#")[2] in ids}
        return by_name & by_id if by_name else by_id
    return by_name


def subject(human,previous,history,labels,now):
    choices=named(human,labels)
    if choices or "#" in human or not (_direct_reference(human,labels)[0] or re.search(r"你们|你俩|你两个|(?:和|跟|陪)[她他]",human)):
        return next(iter(choices)) if len(choices)==1 else ""
    choices=named(previous,labels)
    if choices or "#" in previous:
        return next(iter(choices)) if len(choices)==1 else ""
    # Walk back through *adjacent* delivered turns which keep referring to the
    # fish. Stop at a new subject, an ambiguous name, or a gap in recency.
    continues=re.compile(r"[她他]|你们|你俩|我俩|那个鱼友|这位鱼友|对方")
    if previous and not continues.search(previous):
        return ""
    for row in reversed(history[-5:]):
        if (row.get("speaker") not in CHAT_SPEAKERS or not isinstance(row.get("timestamp"),(int,float))
                or not 0<=now-row["timestamp"]<=600):
            break
        text=str(row.get("text") or "")
        if re.search(r"换个话题|换个事|话说回来|对了[，,]|不说.{0,5}了|我(?:爸|妈|朋友|同事|同学)",text):
            break
        choices=named(text,labels)
        if choices or "#" in text:
            return next(iter(choices)) if len(choices)==1 else ""
        if not continues.search(text):break
    return ""


def known_joint(view):
    pairs=[(label,task["name"]) for task in (view or {}).get("activities",[]) if task.get("name")
           for label in (task.get("with") or []) if isinstance(label,str) and LABEL.fullmatch(label)]
    return pairs[0] if len({label for label,_ in pairs})==1 else None


def single_escort_peer(human,previous,history,labels,now,view,mode):
    """A candidate for looking up an actual promise, never evidence of a promise."""
    crew=(view or {}).get("crew")
    if mode not in NEW_MODES or not isinstance(crew,(list,tuple)) or len(crew)!=1:
        return ""
    candidate=crew[0]
    if not isinstance(candidate,str) or not LABEL.fullmatch(candidate):
        return ""
    labels=set(labels)|{candidate}
    actual,peer=_direct_reference(human,labels)
    if actual!=mode or peer not in ("她","他","对方"):
        return ""
    if related_intent(human,previous,history,labels,now)!=mode:
        return ""
    # An unrelated name or family reference in the active exchange defeats
    # identity resolution. Acknowledgements carry no identity of their own.
    context=[previous] if previous else []
    for row in reversed((history or [])[-5:]):
        stamp=row.get("timestamp")
        if (row.get("speaker") not in CHAT_SPEAKERS or not isinstance(stamp,(int,float))
                or not 0<=now-stamp<=600):
            break
        context.append(str(row.get("text") or ""))
    for message in context:
        mentions=named(message,labels)
        if PERSONAL.search(message) or mentions-{candidate} or ("#" in message and not mentions):
            return ""
        if not (mentions or re.search(r"她|他|对方|你们|我们|鱼友",message)
                or re.fullmatch(r"[哦嗯好啊呀行的，,。！!\s]+",message)):
            return ""
    return candidate


def packet(view,scene,target,*,plural=False,mode=""):
    data={"怎么接话":RULE}
    if target:
        data["正在聊的鱼友"]=target
    if view:
        data["我的位置或行程"]=view.get("text","")
        if view.get("sky"):data["现场天气"]=view["sky"]
        data["我正在做"]=[a["name"] for a in view.get("activities",[]) if a.get("name")]
        known=[a["name"] for a in view.get("activities",[]) if target and target in (a.get("with") or [])]
        if known:data["和这位鱼友共同进行的活动"]=known
        if plural and not target and (pair:=known_joint(view)):
            data["当前实际一起活动的人和事"]=list(pair)
        if target and target in (view.get("crew") or []):
            data["和这位鱼友正式同行"]=True
        elif mode in NEW_MODES and not target and len(view.get("crew") or [])==1:
            only=view["crew"][0]
            if isinstance(only,str) and LABEL.fullmatch(only):
                data["当前唯一同行的鱼友"]=only
    if scene:
        data.setdefault("我的位置或行程",scene["place"])
        if scene.get("weather"):data["现场天气"]=scene["weather"]
        if target and target in scene["nearby"]:
            data["同场看到这位鱼友"]=scene["nearby"][target] or "在这里"
        elif target and target in scene["away"]:
            data["这位鱼友已离开此地"]=True
    if mode in NEW_MODES:
        data["怎么接话"]=("接对方正在提醒的事。已经同行，可以直接商量怎么走。"
                      "结伴名单只能确认同行的人，不能说明两人离得多近、答应了什么或已经动身。"
                      "有近期送返原话才可引用从前的约定，自己的打算照常自己定。")
    return data


ABSENT=r"(?:这会儿|现在|眼下|已经|人)?(?:不在我(?:身边|旁边|这[里儿边])|不在这[里儿边]|已经走了)"
PRESENT=r"(?:这会儿|现在|也|就)*在(?:我(?:身边|旁边|眼前)|旁边)"
TOGETHER=r"(?:俩|都|这会儿|现在|正|正在|还在|一起|一块儿?|在)*(?:散步|逛街|逛超市|走路|读书|玩游戏|做饭|吃饭|看书|步行|路上|往.{1,14}走)"
REQUIRE=re.compile(r"(?:得|只能|必须|要先|一定要)(?:等.{0,6})?(?:当面|见面|正式(?:发|邀)|先结伴)")
CLAUSES=re.compile(r"[^，,。！？!?；;\n]+[，,。！？!?；;\n]*")
# A current activity such as watching the sea does not establish the condition
# of the wind or the motion of the waves. Match bare reports, not "我喜欢海风".
SEASIDE=re.compile(r"(?:(?:这边|这儿|这里|今天|现在|这会儿|外面|北堤上?)的?\s*)?"
                   r"(?:(?:海风|风)(?:力|势|声)?(?:吹|刮|有|挺|很|正|太|不|没|蛮|真|还|大|小|轻|凉|一阵|带|有点|特别)"
                   r"|(?:海面|海水|潮水|浪花|海浪|波浪|浪)(?:上|正|还|在|一下|一阵|一层|一波|拍|扑|打|推|往|涌|翻|卷|荡|闪|起|很|挺|不太|平静))")
def unobserved_seaside(item,data):
    clause=item.strip(" ，,。！？!?；;\n")
    if (not SEASIDE.match(clause) or item.rstrip().endswith(("？","?")) or
            re.search(r"吗|会不会|要是|如果|的话|就好[了啦]|才好|再.{0,6}就",clause)):
        return False
    fields=[data.get("现场天气",""),data.get("我的位置或行程",""),data.get("同场看到这位鱼友",""),
            *data.get("我正在做",[]),*data.get("和这位鱼友共同进行的活动",[])]
    fact=re.sub(r"^(?:这边|这儿|这里|今天|现在|这会儿|外面|北堤上?)的?","",clause)
    fact=fact.rstrip("呢呀啊啦哦")
    if any(fact in field for field in fields):
        return False
    weather=data.get("现场天气","")
    if re.fullmatch(r"(?:海)?风(?:不算|不太|不)大|(?:海)?风(?:很|挺|有点)?小",fact):
        return not re.search(r"微风|轻风|无风|风(?:很小|不大|不算大)",weather)
    if re.fullmatch(r"(?:海)?风(?:挺|有点|很|还挺)大",fact):
        return not re.search(r"强风|大风|疾风|风很大",weather)
    return True


def wording(mode,draft,data):
    if not draft:return draft
    target=data.get("正在聊的鱼友","").partition("#")[0]
    label=target or "对方"
    peer="(?:她|他|对方"+("|"+re.escape(target) if target else "")+")"
    physical=re.compile(peer+"(?:"+ABSENT+"|"+PRESENT+")"+r"|(?:我俩|我们俩)(?:现在)?在一起")
    joint_claim=re.compile("(?:我(?:们|俩)|我(?:和|跟)"+peer+")"+TOGETHER)
    joint=data.get("和这位鱼友共同进行的活动",[])
    if (pair:=data.get("当前实际一起活动的人和事")) and not target:
        label,joint=pair[0].partition("#")[0],[pair[1]]
    crew=data.get("和这位鱼友正式同行")
    seen=data.get("同场看到这位鱼友")
    only=data.get("当前唯一同行的鱼友","").partition("#")[0]
    if joint:detail="我和"+label+"一起"+joint[0]+"。"
    elif seen:
        activity=seen[1:] if seen.startswith("在在") else seen
        detail=("我看见"+label+"也在这儿。" if seen=="在这里" else label+activity+"。")
    elif crew:detail=label+"正跟我同行。"
    elif only:detail="我现在跟"+only+"结着伴呢。"
    elif data.get("这位鱼友已离开此地"):detail=label+"刚才离开这儿了。"
    else:detail=(label+"现在在忙什么，我还说不准。" if mode=="status" else "我还不知道"+label+"这会儿在哪儿。")
    parts=[]
    repaired=False
    escort=mode in NEW_MODES
    located=escort and (crew or joint or seen or only)
    # Only challenge a search for this particular companion. She may still
    # ask where the companion wants to go, and the owner can quote another person.
    if located:
        search_place=re.compile(r"(?:问|找|看看|查|确认|不知道|不清楚)(?:问|一句|一声|下|一下|清楚|一找)*"+peer+
                                r"(?:这会儿|现在)?(?:人)?(?:在哪|在什么地方|到哪|还在不在|在不在)")
        conditional=re.compile(r"^(?:要是?|如果|等)(?:"+peer+r")?(?:还)?在(?:这儿|这边|附近|这里).{0,6}(?:我|就)")
        wait_to_find=re.compile(r"^(?:我)?(?:得|要|先)?等(?:我)?(?:找|见)(?:到|着)"+peer+r"(?:了)?再")
    for item in CLAUSES.findall(draft):
        if (mode=="escort" and only and not target and not data.get("近期送返原话")
                and re.search(r"答应过|(?:答应|说好)了.{0,6}(?:送|陪)|(?:送|陪).{0,18}(?:是我答应|说好了)",item)
                and not NONCURRENT.search(item)):
            if not repaired:parts.append(detail)
            repaired=True
            continue
        if (located and not item.lstrip().startswith(("你", "别人")) and
                ((not NONCURRENT.search(item) and (search_place.search(item) or wait_to_find.search(item.strip())))
                 or conditional.search(item.strip()))):
            if not repaired:parts.append(detail)
            repaired=True
            continue
        if unobserved_seaside(item,data):
            if parts and item.rstrip().endswith(("。","！","!","；",";")):
                parts[-1]=re.sub(r"[，,]$", "。",parts[-1])
            continue
        assertion=not re.search(r"要是|如果|万一|可能|好像|不知道|不清楚|不确定|没看到|没看见|打算|想和|准备|想去|等会|[？?]",item)
        unsupported=(physical.search(item) or REQUIRE.search(item) or
                     joint_claim.search(item) and not any(a in item for a in joint))
        if assertion and unsupported:
            if not repaired:
                if joint and parts and any(a in parts[-1] for a in joint) and parts[-1].endswith(("，",",")):
                    parts.append("和"+label+"一起。")
                else:parts.append(detail)
            repaired=True
        else:
            parts.append(item)
    result="".join(parts)
    if not result:return detail
    if mode in ("status","proximity") and not repaired and (mode!="proximity" or located) and not re.search(r"她|他|对方|我俩|我们|(?:咱|我|你)们俩",result) and (only or label) not in result:
        result=result.rstrip()
        result+=("" if not result or result[-1] in "。！？!?…" else "。")+detail
    return result
