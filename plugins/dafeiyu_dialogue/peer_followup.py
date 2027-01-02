"""Conditional FishWorld conversations. No outbound actions, model calls or timers."""
from collections import defaultdict
from datetime import date, datetime
from hashlib import sha256
import re

from dafeiyu.world.current_activity import FOOTER, HEADER, clock_at
from dafeiyu.world.journey import location
from .meeting_terms import DATED, date_for
from .recent_activity import genuine_signals
from .world_observation import SHANGHAI


# Keep typed facts independently of the three quotes and the 48 ordinary cues.
# The binding/epoch, forget cascade and retention interval are shared with peer_cues.
SCHEMA="""CREATE TABLE IF NOT EXISTS peer_callbacks(
 id INTEGER PRIMARY KEY, scope TEXT REFERENCES scopes ON DELETE CASCADE,
 peer TEXT NOT NULL, at REAL NOT NULL, own INTEGER NOT NULL, source BLOB NOT NULL,
 native_order INTEGER, kind TEXT NOT NULL, act TEXT NOT NULL, topic TEXT NOT NULL,
 book BLOB NOT NULL, day TEXT NOT NULL, arrival REAL, evidence REAL,
 UNIQUE(scope,peer,at,own,source,kind,day,book,act))"""

TITLE=re.compile(r"《([^《》\n]{1,64})》")
INDIRECT=re.compile(r"听说|据说|[他她你]说过|[他她]说|[他她]让|转告|转述|昨天|上次|以前|假如|如果|要是|比如|可能|不一定|没说|本来|原来|说不定|我说过|(?<![跟对给和])你说|你让|让他|让她|打比方|说[：:]")
CONDITIONS={
    "下班":re.compile(r"下班|收工|打完(?:这份|这班)?工|忙完这班"),
    "到家":re.compile(r"到家|回到家|回家后"),
    "读书":re.compile(r"(?:读|看)(?:完|下去|到结尾|到最后)|翻完|人物?认全|把人认全"),
}
CALL=re.compile(r"(?:喊|叫|找|通知|告诉|联系|提醒|招呼|陪|带|和|跟|给|约|接)([我你])")
ACTION=re.compile(r"喊|叫|找|通知|告诉|联系|招呼|提醒|碰头|发(?:个|条)?消息|报(?:个)?平安|说一声|吱一声|报(?:个)?信|陪|一起|一块|再聊|聊聊|再讲|讲给|跟[我你](?:说|讲|聊)|分享|再说|捎个信|说给")
CANCEL=re.compile(r"不用(?:再)?(?:来|去|专门|特意)?(?:喊|叫|等|陪|通知|联系|找|说|讲|报|提醒)|"
                  r"别(?:再)?(?:来|去)?(?:喊|等|找|联系|叫)|不必(?:再)?(?:喊|报|联系|找|陪)|"
                  r"不(?:再|来|去|用去|用来)?(?:喊|联系|约|找|陪|叫)(?:我|你)了|取消(?:约定|赴约|见面)|不约了|不去了|不逛了|不等了|不方便聊|别打扰|不想聊|先别联系")
BAD_RESULT=re.compile(r"未到|未完|没到|没读完|没下班|还没|不算|取消|中断|失败|提前结束|要是|如果|[？?]")
SHIFT=re.compile(r"下班了[：:]在[^：:\n]{1,35}(?:打零工|上了一班)(?:[（(，,。 ].*)?|(?:打零工|工作|本班)结束了|下班了")
HOME=re.compile(r"(?:到达[：:]\s*|回到|到了?)?家(?: · (?:客厅|卧室|厨房|书房|阳台))?")
READ=re.compile(r"(?:读|阅读)《([^《》\n]{1,64})》(结束了|完成了|[：:].*)")
FINISHED=re.compile(r"(?:读完了|看完了|已读完)《([^《》\n]{1,64})》")


def book_key(title):
    return sha256(title.strip().encode()).digest() if title else b""


def spoken_day(text,at):
    """Keep an unqualified event distinct from explicitly naming a different date."""
    iso=re.findall(r"(?<!\d)\d{4}-\d\d-\d\d(?!\d)",text)
    if len(iso)+len(DATED.findall(text))>1:return None
    if iso:
        try:return date.fromisoformat(iso[0]).isoformat()
        except ValueError:return None
    if re.search(r"下个月|下星期|下周|改天|过几天|月底",text):return None
    if not DATED.search(text):return ""
    day=date_for(text,at)
    return day.isoformat() if day else None


def cues(words,own,at):
    """Parse only the current speaker's side. A request cannot commit its recipient."""
    if re.search(r'[「」“”『』‘’"]',words):return
    for text in re.split(r"[。；;！!\n]|(?<=[?？])",words):
        if not text or INDIRECT.search(text):continue
        raw=text
        titles=TITLE.findall(text)
        if len(set(titles))>1:continue
        book=book_key(titles[0]) if titles else b""
        text=TITLE.sub("书",text).strip()
        kinds=[k for k,p in CONDITIONS.items() if p.search(text)]
        if len(kinds)>1:
            parts=re.split(r"[，,]|——",raw)
            if len(parts)>1:
                for part in parts:yield from cues(part,own,at)
            continue
        kind=kinds[0] if kinds else ""
        if kind=="读书" and re.search(r"看下去|读下去|认全|读完这段|读完一段",text):kind="阅读进展"
        day=spoken_day(text,at)
        if day is None:continue
        if CANCEL.search(text) or day and re.search(r"取消|作废",text):
            if not re.search(r"[?？]|吗|不用急|不用担心|不用客气|别等我下班",text):
                yield kind,"撤回","",book,day
            continue
        if own and not BAD_RESULT.search(text) and "等我" not in text and (not day or day==local_day(at)):
            if re.search(r"^(?:我|我刚|我已经|刚|已经)?(?:下班|收工)[了啦咯](?!我|就|再|以后|之后|才能|才|喊|叫|跟|给|去|要)",text):
                yield "下班","提过结果","",b"",local_day(at)
                continue
            if re.search(r"^(?:我|我刚|我已经|刚|已经)?(?:到家|回到家)[了啦咯](?!我|就|再|以后|之后|才能|才|喊|叫|跟|给|去|要)",text):
                yield "到家","提过结果","",b"",local_day(at)
                continue
            if re.search(r"(?:我|我已经|我刚|终于)(?:看完|读完)(?:了书|书了|了)",text) and not re.search("再|就|等我",text):
                yield "读书","提过结果","",book,local_day(at)
                continue
        if not kind or not ACTION.search(text):continue
        if kind=="读书" and not (book or re.search(r"书|章节|故事|小说|结尾|读",text)):continue
        if re.search(r"别(?!忘)|不用|不会|没法|不能|没空|没去|还没|没来|不想|不打算|先不|不是|算了|不一定|下周|下个月|不(?:去|来|再|联系|陪|喊|找|给|约)",text):continue
        # Only a condition on Tinglan's activity belongs here. Keep the
        # direction of the callback separate from the person finishing work.
        target="你" if own else "我"
        if re.search(target+r"(?:也|一|先|刚|再|已经)?"+r"(?:下班|收工|到家|回到家|读完|看完)",text):continue
        if re.search(r"(?:他|她|别人)(?:一|也)?(?:下班|到家|读完|看完)",text):continue
        if own and re.search(r"[?？]|吗|行不行|要不要|要不|可不可以|能不能",text):continue
        directed=any(p[1]==target for p in CALL.finditer(text))
        if not directed:
            if CALL.search(text):continue
            if not (re.search(r"报个?平安|说一声|吱一声|报个?信|捎个信|一起|一块儿?|再聊|再讲",text)
                    and (not own or re.search(r"我|^好|^行|^成|^嗯",text))):continue
        if own and re.search(r"你(?:记得|再|就|来|要)?(?:喊|叫|找|陪|通知|告诉|给|联系)我",text):continue
        if not own and re.search(r"我(?:再|就|来|会)?(?:喊|叫|找|陪|通知|告诉|给|联系)你",text):continue
        topic="联系"
        if kind in ("读书","阅读进展"):topic="聊书"
        elif re.search(r"陪|一起|一块|碰头|逛|去找|来找",text):topic="碰面或一起活动"
        elif kind=="到家":topic="报平安"
        yield kind,("自己提过" if own else "对方希望"),topic,book,day


def remember(db,key,details,order):
    for kind,act,topic,book,day in details:
        db.execute("INSERT OR IGNORE INTO peer_callbacks(scope,peer,at,own,source,native_order,kind,act,topic,book,day)"
                   " VALUES(?,?,?,?,?,?,?,?,?,?,?)",(*key,order,kind,act,topic,book,day))
    if order is not None:
        db.execute("UPDATE peer_callbacks SET native_order=? WHERE scope=? AND peer=? AND at=? AND own=? AND source=?",
                   (order,*key))


def local_day(at):
    return datetime.fromtimestamp(at,SHANGHAI).date().isoformat()


def immediate_home(args,raw,now):
    """An actual lobby-to-home move has neither a route choice nor a later arrival notice."""
    if args.get("by") or args.get("place")!="home":return None
    if raw.partition("\n")[0].strip()!="好的，你上楼回到了家。":return None
    if location("world_go",raw,now)!="在家":return None
    footer=FOOTER.fullmatch(raw.strip().splitlines()[-1])
    return clock_at(footer[1],now).timestamp()


def record_home(db,ctx,at):
    # The tool runs after prompt construction. Preserve the fact for the next
    # autonomous decision, including when it is made after a restart.
    db.execute("UPDATE peer_callbacks SET arrival=? WHERE scope=? AND kind='到家' AND at BETWEEN ? AND ? "
               "AND (day='' OR day=?) AND arrival IS NULL AND evidence IS NULL",
               (at,ctx["scope"],ctx["cutoff"],at,local_day(at)))


def timeline(event,now):
    """Only the typed overview's dated change section, never message quotations."""
    raw=event.get_extra("dafeiyu_prefetched_world_now")
    if not isinstance(raw,str):return
    lines=raw.splitlines()
    head=HEADER.match(lines[0]) if lines else None
    stamp=clock_at(head[2],now) if head else None
    if not stamp or stamp.strftime("%m-%d")!=head[1] or not -5<=now-stamp.timestamp()<=95:return
    if "上次看过之后：" not in lines:return
    for line in lines[lines.index("上次看过之后：")+1:]:
        entry=re.fullmatch(r"(\d\d:\d\d) +(.+)",line)
        if not entry:break
        at=clock_at(entry[1],now)
        if at and at<=stamp:
            yield dict(t=int(at.timestamp()*1000),kind="arrive" if entry[2].startswith("到达：") else "done",text=entry[2])


def evidence(event,ctx,memory):
    """A due time, another fish's words or an unfinished page are not a completion."""
    now=ctx["now"]
    facts=set()
    bound=getattr(memory,"identity",None)==(ctx["binding"],ctx["epoch"])
    view=getattr(memory,"view",None) if bound else None
    finished=set()
    if view and view.fresh(now):
        finished={book_key(m[1]) for k in view.finished_books
                  if (m:=TITLE.search(view.menu.get(k,"")))}
    changes=timeline(event,now) if bound else ()
    for row in (*genuine_signals(event),*changes):
        if not isinstance(row,dict) or type(row.get("t")) is not int or not isinstance(row.get("text"),str):continue
        at=row["t"]/1000
        text=row["text"].strip().rstrip("。！")
        if not ctx["cutoff"]<=at<=now or BAD_RESULT.search(text):continue
        if row.get("kind")=="arrive" and HOME.fullmatch(text):
            facts.add((at,"到家",b""))
        if row.get("kind")!="done":continue
        if SHIFT.fullmatch(text):
            facts.add((at,"下班",b""))
        elif m:=FINISHED.fullmatch(text):
            facts.add((at,"读书",book_key(m[1])))
        elif m:=READ.fullmatch(text):
            key=book_key(m[1])
            facts.add((at,"阅读进展",key))
            if key in finished or re.search(r"全书读完|整本读完|读完了全书",m[2]):
                facts.add((at,"读书",key))
    facts.update([(at,"阅读进展",book) for at,kind,book in facts if kind=="读书"])
    return sorted(facts)


def stamp(at):
    return datetime.fromtimestamp(at,SHANGHAI).strftime("%m-%d %H:%M")


def project(db,ctx,since,present):
    """Fold utterances in native order, then match the first qualifying later event."""
    scope,now=ctx["scope"],ctx["now"]
    db.execute("DELETE FROM peer_callbacks WHERE scope=? AND at<?",(scope,since))
    if "callback_facts" not in ctx:return []
    pending=defaultdict(dict)
    for row in db.execute("SELECT * FROM peer_callbacks WHERE scope=? AND at BETWEEN ? AND ? "
                          "ORDER BY at,native_order IS NULL,native_order,id",(scope,since,now)):
        peer,kind=row["peer"],row["kind"]
        if not re.fullmatch(r"\d{1,12}",peer):continue
        day=row["day"] or local_day(row["at"])
        if row["act"] in ("撤回","提过结果"):
            matches=[key for key in pending if key[0]==peer and (not kind or kind==key[1])
                     and (not row["book"] or not key[3] or key[3]==row["book"])
                     and (not row["day"] or key[2]==day or
                          (row["act"]=="提过结果" and not any(r["day"] for r in pending[key].values())))]
            if len(matches)==1:del pending[matches[0]]
            continue
        key=peer,kind,day,row["book"]
        if not row["book"]:
            named=[k for k in pending if k[:3]==key[:3]]
            if len(named)==1:key=named[0]
        elif (peer,kind,day,b"") in pending:
            pending[key]=pending.pop((peer,kind,day,b""))
        pending[key][row["act"]]=row
    result=[]
    for (peer,kind,day,subject),parts in pending.items():
        start=max(r["at"] for r in parts.values())
        dated=any(r["day"] for r in parts.values())
        if dated and day<local_day(now):continue
        involved=peer in ctx.get("speakers",()) or peer in present
        times=[r["evidence"] for r in parts.values() if r["evidence"] and start<=r["evidence"]<=now]
        remembered=bool(times)
        times.extend(r["arrival"] for r in parts.values() if r["arrival"] and start<=r["arrival"]<=now
                     and (not dated or local_day(r["arrival"])==day))
        for at,k,book in ctx["callback_facts"]:
            if dated and local_day(at)!=day:continue
            if k!=kind or at<start or (kind in ("读书","阅读进展") and subject and book!=subject):continue
            times.append(at)
        ready=min(times,default=None)
        if ready:
            for r in parts.values():
                if r["evidence"]!=ready:
                    db.execute("UPDATE peer_callbacks SET evidence=? WHERE scope=? AND id=?",(ready,scope,r["id"]))
        if not involved and (not ready or remembered):continue
        item={"鱼友":"#"+peer,"条件":kind,"各自说过":[{"谁":k,"内容":r["topic"],"发言时间":stamp(r["at"])}
                                                      for k,r in parts.items()]}
        if dated:item["所说日期"]=day[5:]
        if "自己提过" not in parts:item["意愿"]="只见对方提议，未见自己答应"
        elif "对方希望" not in parts:item["意愿"]="自己提过，不据此判断对方答应或正在等候"
        if peer in present:item["当前同场"]=True
        if ready:
            item["活动回执"]=stamp(ready)
            if kind=="阅读进展":item["程度"]="有阅读进展，是否看懂或读完整本另行判断"
            if kind in ("读书","阅读进展"):
                item["书目"]="回执与谈到的书名相符" if subject else "约定未指明书名，先辨认是否同一本"
            later=db.execute("SELECT max(at) FROM peer_cues WHERE scope=? AND peer=? AND own=1 AND at BETWEEN ? AND ?",
                             (scope,peer,ready,now)).fetchone()[0]
            if later:
                item["此后已发过话"]=stamp(later)
        else:
            item["进展"]="尚未见对应回执，先前说的时间只是预计"
        result.append(item)
    return result
