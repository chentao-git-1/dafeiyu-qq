"""Evidence for informal invitations; no schedules, actions or extra transcripts."""
from contextlib import closing
from datetime import datetime
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db

from dafeiyu.life.friends import peer_key
from .meeting_terms import DATED, TIME
from .world_observation import SHANGHAI


# Unlike broad interest categories, these tags can distinguish different
# activities in the same category. Only constants are emitted, never names.
ACTIVITIES={
    "下棋":r"下(?:一盘|盘|一局|局)?棋|象棋|五子棋|围棋|棋局",
    "桌游":r"桌游|桌上游戏",
    "钓鱼":r"钓鱼|钓一会儿?|夜钓|垂钓|抛竿",
    "散步":r"散步|散散步|走一圈|遛弯",
    "看海":r"看海|吹海风",
    "喝茶":r"喝茶|喝杯茶|品茶|泡茶",
    "喝咖啡":r"喝咖啡|喝杯咖啡",
    "看书":r"看书|读书|读小说|看小说",
    "拍照":r"合影|拍照|拍张照|拍照片",
    "做饭":r"做饭|做菜|下厨",
}
TOPIC={name:re.compile(pat) for name,pat in ACTIVITIES.items()}
INDIRECT=re.compile(r'…|["「」『』“”‘’]|转告|转述|听说|据说|假如|如果|要是|比如|[他她]说|你说过|上次|昨天|以前|曾经|当时|那天|[他她]想|和[他她]|跟[他她]|[他她]们')
JOINT=re.compile(r"一起|一块儿?|陪(?:我|你)|咱(?:俩|们)|我们俩|要不要|想不想|来不来|去不去|约你|跟我去|和我去")
ASK=re.compile(r"要不要|想不想|来不来|一起吗|一起吧|去不去|能不能|好不好|怎么样|要不|不如|[?？吗吧]")
CHANGE=re.compile(r"改成|改去|换成|换个|改到|推迟|改约|改天再约|要不改")
WITHDRAW=re.compile(r"不去了|去不了|不去啦|不来了|来不了|来不及|不方便|不想去|先不去|算了|别等我|不用等我|取消(?:了|吧|约定|见面)|没空|去不成")
DEFER=re.compile(r"再说吧|再看看|看情况|不一定|到时再说|改天吧|还没定|先不约")
ACCEPT=re.compile(r"^(?:好[呀啊哇嘞的]?|行[啊呀]?|没问题|可以[呀啊]?|成[呀啊]?|走吧|算我一个|我也想去|我愿意|一言为定|就这么定)(?:[，,。！!～~\s]|$)")
NEGATED=re.compile(r"没(?:有)?取消|不(?:想|用|要)?取消|并非|不是不|别取消|不算了")
AUTHOR=("对方","听澜")
PREVIOUS_CANCEL=re.compile(r"(?:昨天|昨晚)(?:约好?|说好|说定)的(?:一起)?(.+?)取消了[。！!]*")
ANOTHER=re.compile(r"再(?:来|玩|下)(?:一|两)?(?:局|盘)(?:吗|吧|不|好不好|[?？])")
WILLING=re.compile(r"走吧|算我一个|一起|我也想去|我愿意|我[去来][吧呀啊啦]?[。！!～~\s]*$|就这么定|没问题|一言为定")


def tags(text):
    """One speaker's side only. A question or plan does not prove an outing."""
    # "Yesterday" can date the proposal itself. Only retain a named activity,
    # never promote general recollections or a cancellation of yesterday's trip.
    previous=PREVIOUS_CANCEL.fullmatch(text)
    if previous:
        return ["撤回昨日邀约/"+k for k,p in TOPIC.items() if p.fullmatch(previous[1])]
    if INDIRECT.search(text) or NEGATED.search(text):return []
    # A counterproposal replaces the suggested activity, not the addressee.
    changed=CHANGE.search(text)
    part=text[changed.end():] if changed else text
    topics=[k for k,p in TOPIC.items() if p.search(part)]
    cues=["闲谈/"+topic for topic in topics]
    topic=topics[0] if len(topics)==1 else ""
    # Leave dated negotiations to meeting_memory, including cancellations of
    # a different day's plan. An incidental clock is not an invitation.
    if TIME.search(text) or DATED.search(re.sub("今[天日早晚]","",text)):return cues
    if re.search(r"一个人|独自|自己去|帮我|替我|问问|叫[他她]|带[他她]|让[他她]|邀请[他她]",part):return cues
    if WITHDRAW.search(part) and not re.search(r"[?？吗]|取消订单|取消订阅",part):
        return cues+["撤回邀约"]
    if DEFER.search(part):return cues+["邀约暂缓"]
    if changed:
        return cues+["另提活动/"+topic] if topic and (JOINT.search(part) or ASK.search(part)) else cues+["邀约改动"]
    if (answer:=ACCEPT.match(text)) and not re.search(r"[?？吗]|但是|不过|未必|不去|不太|不了|先忙|再说",text):
        if WILLING.search(text) or not text[answer.end():].strip("～~。！! "):
            return cues+["邀约应声"]
    if not topics and ANOTHER.search(text) and not re.search(r"别|不想|不如算了|不再",text):
        return ["续局提议"]
    if topic and JOINT.search(part) and ASK.search(part) and not re.search(r"不想|已经|去过|怎么|在哪|谁|觉得|上回|有空再|是不是|一起过|一起去过",part):
        cues.append("邀约提议/"+topic)
    return cues


def clock(at):
    return datetime.fromtimestamp(at,SHANGHAI).strftime("%m-%d %H:%M")


def previous_day(at,now):
    return (datetime.fromtimestamp(now,SHANGHAI).date()-datetime.fromtimestamp(at,SHANGHAI).date()).days==1


def continuity(events,now):
    """Fold events in the caller's per-ID, privacy-filtered native order."""
    shared={}
    seen=[{},{}]
    current=None
    index=last_change=-1
    for i,(at,own,cues) in enumerate(events):
        topics={tag[3:] for tag in cues if tag.startswith("闲谈/") and tag[3:] in TOPIC}
        for topic in topics:
            if topic in seen[1-own] and at-seen[1-own][topic]<=3*3600:
                shared[topic]=at
            seen[own][topic]=at
        # Use the same short window as dialogue progress, not a contact limit.
        if now-at>3*3600:continue
        offer=next((tag.split("/",1)[1] for tag in cues if tag.startswith(("邀约提议/","另提活动/"))
                    and tag.split("/",1)[1] in TOPIC),None)
        if "续局提议" in cues and i:
            # Do not turn a previous unilateral interest into a shared game.
            games=[t for t in ("下棋","桌游") if t in shared and 0<=at-shared[t]<=3*3600]
            if len(games)==1 and "闲谈/"+games[0] in events[i-1][2]:
                offer=games[0]
        if offer:
            current={"活动":offer,"提出者":AUTHOR[own],"提出时间":clock(at),
                     "进展":"另有提议，回应待核" if "另提活动/"+offer in cues else "仅见提议"}
            index=last_change=i
            continue
        if not current or (topics and current["活动"] not in topics):continue
        previous="撤回昨日邀约/"+current["活动"] in cues
        if previous and not previous_day(events[index][0],at):continue
        if not topics and not previous and i!=last_change+1:continue
        if "撤回邀约" in cues or previous:
            state="撤回提议" if AUTHOR[own]==current["提出者"] else "婉拒或撤回"
        elif "邀约暂缓" in cues or "邀约改动" in cues:
            state="改口，原提议待核"
        elif ("邀约应声" in cues and i==index+1 and AUTHOR[own]!=current["提出者"]):
            state="表示愿意"
        else:continue
        current.update(进展=AUTHOR[own]+state,回应时间=clock(at))
        last_change=i
    info={}
    if shared:info["一起聊过的活动"]=sorted(shared,key=lambda k:(-shared[k],k))
    if current:info["随口邀约"]=current
    return info


def face_exchange(recent,witness=None):
    """The native channel plus a reply proves conversation, not completion."""
    for left,right in reversed(list(zip(recent,recent[1:]))):
        if left["own"]==right["own"] or left["channel"]!="当面" or right["channel"]!="当面":continue
        if not 0<=right["at"]-left["at"]<=600:continue
        if left["place"] and right["place"] and left["place"]!=right["place"]:continue
        if witness is not None and not any(
                all(r[k]==witness[k] for k in ("peer","at","own","words")) for r in (left,right)):continue
        return clock(right["at"])


def meeting(items,peer,now,since,recent,usable):
    """Read the existing meeting projection, without changing any plan or due time."""
    candidates=[]
    for item in items:
        if item["peer"]!=peer:continue
        first,second,update=item["first"],item["second"],item.get("update")
        latest=update if update is not None else second
        if not all(since<=row["at"]<=now and usable(row["words"]) for row in (first,second,latest)):continue
        if first["own"]==second["own"] or now-latest["at"]>3*3600:continue
        status=item["status"]
        if status=="已约好":
            status="约定时间已过，见面待核" if item["due"] and item["due"]<now else "双方约好"
        elif status=="已有当面见面的记录":
            if latest["channel"]!="当面" or not face_exchange(recent,latest):continue
            status="有当面交谈记录"
        elif status not in ("已取消","提出改约，待另一方确认","已改约"):continue
        candidates.append((latest["at"],status,item,latest))
    if not candidates:return None
    at,status,item,last=max(candidates,key=lambda x:x[0])
    result={"依据":status,"记录时间":clock(at),"记录中的发言者":AUTHOR[last["own"]]}
    if item["due"]:result["涉及的约见时间"]=clock(item["due"])
    return result


def crew(path,ctx,peers,since):
    """Only verified native companionship records, not an invitation or a roster of bystanders."""
    if not peers or not ctx.get("auto") or not ctx.get("binding") or type(ctx.get("epoch")) is not int:return {}
    targets={peer_key(p):p for p in peers}
    try:
        if not path.is_file() or path.resolve()!=path:return {}
        with closing(_connect_db(path.as_uri()+"?mode=ro",uri=True,timeout=.05)) as book:
            rows=book.execute(
                "SELECT r.peer,MAX(r.at) FROM peer_receipts r JOIN moments m "
                "ON m.source=r.source AND m.kind=r.kind AND m.place=r.peer AND m.at=r.at "
                "WHERE r.scope=? AND m.origin=? AND r.kind='peer_crew' AND r.channel='同行' "
                "AND r.own=1 AND r.recorded_at BETWEEN ? AND ? AND r.at BETWEEN ? AND ? "
                "AND NOT EXISTS (SELECT 1 FROM peer_receipts i WHERE i.scope=r.scope AND i.source=r.source "
                "AND i.peer=r.peer AND i.kind='peer_invite') GROUP BY r.peer",
                (ctx["scope"],ctx["origin"],since,ctx["now"],since,ctx["now"]))
            return {targets[p]:clock(at) for p,at in rows if p in targets}
    except (OSError,sqlite3.Error):
        return {}
