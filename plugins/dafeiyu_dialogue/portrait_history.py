"""Private artist notes from attributed FishWorld history and same-scope receipts.

No chat bodies, names or pagination tokens are copied into diagnostics or the saved summary.
"""
from collections import Counter
from datetime import date,datetime
import re
import time

from dafeiyu.life import friends,friend_verify as guard,portrait_book as book
from . import peer_history,friend_recovery

REVISION=3
HEADER=re.compile(
    r"^(你|[^\s#（）()：:<>＞]{0,20}#\d{1,12})\s*[（(]\s*"
    r"([^，,：:（）()\s>＞]{1,10})\s*[，,]\s*"
    r"(?:(?P<party>和[^，,：:\n>＞]{1,500}一起)[，,]\s*)?"
    r"(?P<day>今天|昨天|前天|(?:\d{4}-)?\d\d-\d\d|\d{1,2}月\d{1,2}日)\s+"
    r"(?P<clock>\d{1,2}:\d{2})(?::\d{2})?"
    r"(?:[，,]\s*[^\n>＞]{1,500})?[）)]\s*[：:]$")
DIRECT={"消息","当面","留言","私信","私聊"}
SHARED={"群聊","多人","群发","现场","旁听","在场","聊天","围聊","聚会","喊话"}
CURSOR=re.compile(r"^(?:——|—)\s*更早的[：:]\s*before=([\w.-]{1,24})\s*$")
EMPTY=re.compile(r"暂无(?:往来|记录|消息)|还没(?:有|和|跟|聊)|没有(?:更多|找到|往来|记录|聊过)|查无|没有.*记录|没说过话")
MAIL=re.compile(r"^(?:——\s*)?(?:【|\[)?(?:新消息|收到新消息|刚收到|新收到|新的话|鱼友新消息|未读消息|有人对你说)(?:】|\])?(?:[：:]|[（(].*|[ ，,·].*)?$")


def text(reply):
    try:return friend_recovery.text_page(reply)
    except ValueError:
        field=lambda obj,key:obj.get(key) if isinstance(obj,dict) else getattr(obj,key,None)
        first=next((field(p,"text") for p in field(reply,"content") or () if field(p,"type")=="text"),"")
        code=re.match(r"\[(E_[A-Z_]{1,26})\]",str(first).lstrip())
        return code[0] if code else "[E_RESPONSE]"


def due(p,now):
    if p.get("history_problem")=="unrecognized_header" and p.get("history_parser",0)<REVISION:return True
    if p.get("history_retry_at"):return p["history_retry_at"]<=now
    return not p.get("history_at")


def stamp(label,clock,today):
    if "月" in label:
        month,day=map(int,label[:-1].split("月"))
        label=f"{month:02d}-{day:02d}"
    if "-" in label:
        day=date.fromisoformat(label if len(label)==10 else f"{today.year}-{label}")
        if len(label)==5 and day>today:day=day.replace(year=day.year-1)
    else:day=peer_history.relative_day(label,today)
    hour,minute=map(int,clock.split(":"))
    return datetime(day.year,day.month,day.day,hour,minute,tzinfo=friends.BEIJING).timestamp()


def structure(line,number):
    # Report only a fixed vocabulary and punctuation. Never emit identifiers or free text.
    if not line:return "blank"
    if line.startswith((">","＞")):return "continuation"
    if "before=" in line:return "cursor"
    if len(line)>520:return "long"
    line=re.sub(r"[#＃](\d{1,12})(?!\d)",lambda m:"#P" if m[1]==number else "#X",line)
    known=sorted(DIRECT|SHARED|{"你","向","对","和","说","给","今天","昨天","前天","你们","收到","发给","说话","发言","频道","房间","转述","送出","送给","新消息","一起","邀请"},key=lambda t:(-len(t),t))
    pattern="|".join(known)+r"|#[PX]|\d+|[，,。、：:（）()\[\]【】·/— \-]"
    return re.sub(r"x+","x","".join("N" if m[0].isdigit() else m[0] if m[1] else "x"
                                   for m in re.finditer("("+pattern+r")|.",line)))[:80]


class Archive:
    def __init__(self,number,cutoff):
        self.number=number
        self.cutoff=cutoff
        self.until=time.time()
        self.cursor=""
        self.cursors=set()
        self.entries=set()
        self.native=self.local=self.other=self.unknown=self.pages=0
        self.own=0
        self.first=self.last=0
        self.draft=book.empty()
        self.issue=""
        self.shapes=Counter()
        self.shared=0
        self.party_own=self.party_peer=0

    def accept(self,at,own,words,*,city,party=False):
        if not self.cutoff<=at<=self.until+60 or not isinstance(words,str) or not words.strip():return
        # Keep private prose in its original store. The in-memory identity collapses overlapping pages.
        key=book.signature("own" if own else "peer",self.number,int(at//60),words.strip())
        if key in self.entries:return
        self.entries.add(key)
        if city:self.native+=1
        else:self.local+=1
        if party:
            if own:self.party_own+=1
            else:self.party_peer+=1
        self.first=min(self.first or at,at)
        self.last=max(self.last,at)
        self.own+=int(own)
        if len(words)<=750:
            book.absorb(self.draft,self.number,"history",at,words,direct=not own)

    def page(self,raw):
        self.pages+=1
        if not raw or raw.lstrip().startswith("[E_"):
            matched=re.match(r"\[(E_[A-Z_]{1,26})\]",raw.lstrip() if raw else "")
            self.issue=matched[1] if matched else "empty_response"
            return False
        today=datetime.now(friends.BEIJING).date()
        author=None
        cursor=""
        recognized=unmatched=other=shared=0
        entries=[]
        previous=""
        for source in raw.splitlines():
            line=source.strip()
            if MAIL.fullmatch(line):break
            if line.startswith((">","＞")):
                if author and author[0]!="other":
                    entries.append((author[1],author[0]=="own",line[1:].strip(),author[2]))
                elif not author:
                    unmatched+=1
                    self.shapes[structure(previous,self.number)]+=1
                previous=line
                continue
            previous=line
            author=None
            if m:=CURSOR.fullmatch(line):
                cursor=m[1]
                continue
            if not line:continue
            if not (h:=HEADER.fullmatch(line)) or h[2] not in DIRECT|SHARED:
                if "before=" in line or re.search(r"[（(](?:当面|消息|留言)[，,]",line):
                    unmatched+=1
                    self.shapes[structure(line,self.number)]+=1
                continue
            try:at=stamp(h["day"],h["clock"],today)
            except (ValueError,OverflowError):
                unmatched+=1
                self.shapes["invalid_date"]+=1
                continue
            kind="own" if h[1]=="你" else "peer" if h[1].rpartition("#")[2]==self.number else "other"
            if h[2] in SHARED and kind!="peer":
                shared+=1
                author=("other",at,True)
                continue
            if kind=="other":other+=1
            else:recognized+=1
            # In a numbered thread "和…一起" is attendance, never speaker identity.
            # The resident's lines contribute context only. No affection or DM receipts.
            author=(kind,at,bool(h["party"]) or h[2] in SHARED)
        for at,own,text,party in entries:
            if not own or not other:self.accept(at,own,text,city=True,party=party)
        self.unknown+=unmatched
        self.other+=other
        self.shared+=shared
        if unmatched:self.issue="unrecognized_header"
        elif other and not recognized:self.issue="different_author"
        elif not entries and not cursor and not shared and not EMPTY.search(raw):self.issue="no_verified_entries"
        if not cursor:return False
        if cursor in self.cursors:
            self.issue="repeated_cursor"
            return False
        if not recognized and not shared and (unmatched or other):return False
        self.cursors.add(cursor)
        self.cursor=cursor
        return True

    def merge(self,personal,ctx,old):
        guard.check(personal,ctx)
        path=guard.store(personal)
        for table in ("meeting_lines","peer_recent"):
            for at,own,words in book.read(path,
                    "SELECT at,own,words FROM "+table+" WHERE scope=? AND peer=? AND at BETWEEN ? AND ?",
                    (ctx[0],self.number,self.cutoff,self.until+60)):
                self.accept(at,bool(own),words,city=False)
        guard.check(personal,ctx)
        p=dict(old)
        history=dict(old.get("history_told",{}))
        for k,v in self.draft["told"].items():
            if k not in history or history[k]["at"]<=v["at"]:history[k]=v
        themes=sorted(set(old.get("history_themes",()))|set(self.draft["themes"]))
        # Distinguish a receipt-only reconstruction from a complete city response, including after restart.
        count=max(int(old.get("history_count")or 0),len(self.entries))
        p.update(history_count=count,history_themes=themes,history_told=history,
                 history_checked=self.until,history_parser=REVISION,history_remote_complete=not self.issue,
                 history_evidence=dict(native=self.native,local=self.local,own=self.own,
                     peer=len(self.entries)-self.own,first=self.first,last=self.last,pages=self.pages,
                     other=self.other,shared_excluded=self.shared,unparsed=self.unknown,
                     party_own=self.party_own,party_peer=self.party_peer,
                     layouts=dict(self.shapes.most_common(4))))
        if not self.issue or self.entries:p["history_at"]=self.until
        if self.issue:
            attempt=int(old.get("history_failures",0))+1
            delay=(900,3600,21600,86400)[min(attempt-1,3)]
            p.update(history_problem=self.issue,history_failures=attempt,history_retry_at=time.time()+delay)
        else:
            for k in ("history_problem","history_failures","history_retry_at"):p.pop(k,None)
        p["themes"]=sorted(set(p["themes"]+themes))
        p["counts"]=dict(p["counts"],history=count)
        p["told"]=p["told"].copy()
        for k,v in history.items():
            if k not in p["told"] or v["at"]>p["told"][k]["at"]:p["told"][k]=v
        return p
