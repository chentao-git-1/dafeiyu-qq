"""Retrieve actual, dated messages for a private follow-up using the existing local archive."""
from contextlib import closing
import re
import sqlite3

from dafeiyu.memory.exchanges import SPECIAL, terms
from dafeiyu.memory.interaction import SENSITIVE, privacy_time
from dafeiyu.memory.retrieval import FILLER, TZ, rank
from datetime import datetime


LOOK_BACK = re.compile(r"(?:上|那)次|(?<![路车马晚])上回(?:去|来|到)|(?:(?<![路车马晚])上|那)回(?!家(?!里)|消息|[去来到头程复答信收])|"
                       r"(?:上|那)回家前.{0,8}(?:说|聊|提)|那回(?:去|来|到).{0,12}(?:说过|说的|聊过|提过)|"
                       r"之前.{0,12}(?:说|提|答应|聊)|当时.{0,12}(?:说|答应)|"
                       r"你答应我的|还记得|记不记得|(?:昨天|前天|上周|那天).{0,18}(?:说|聊|提|答应)|我(?:说过|提过)")
PROMISE = re.compile(r"我(?:答应|会给你|给你留|带给你)|我俩说好|咱们说好|就这么定|我们约好")
EMPTY = re.compile(r"那个|这个|你答应我的|你答应我|答应我的|你|我|还|之前|呢|还算数|到底|的|了|个|后来|怎么样|记不记得|答应过")
NO_RECALL = re.compile(r"别(?:翻|提)|不用(?:查|翻)|忘(?:掉|记我的)|删(?:除|掉)|如果|假设|比如|编(?:一段|个故事)")


def private_rows(root, actor, origin, now, cutoff=0):
    path = root / "plugin_data/dafeiyu_natural_chat/interaction.db"
    if not path.is_file():
        return []
    cutoff = max(now - 30*86400, cutoff, privacy_time(path, origin))
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT message_id,human,reply,at FROM exchanges WHERE qq=? AND origin=? "
                          "AND at BETWEEN ? AND ? ORDER BY at DESC,id DESC LIMIT 500",
                          (actor, origin, cutoff, now)).fetchall()
    return [dict(r) for r in rows if re.fullmatch(r"-?\d+",str(r["message_id"]))
            and not SENSITIVE.search(r["human"]+"\n"+r["reply"])]


def recall(query, previous, rows, now):
    if not LOOK_BACK.search(query) or NO_RECALL.search(query):
        return {}
    rows = [r for r in rows if r["human"]!=query and "鱼的世界后台唤醒" not in r["human"]]
    subject=EMPTY.sub("",FILLER.sub("",query)).strip(" ，,。？?")
    substantive=terms(subject)
    if re.search(r"答应我|答应过|你答应",query):
        rows=[r for r in rows if PROMISE.search(r["reply"]) and not re.search(r"没(?:有)?答应|不能答应",r["reply"])]
    if not substantive and previous and not LOOK_BACK.search(previous):
        if not re.search(r"^(?:嗯+|哦+|好[吧的]?|知道了|行|然后呢|那件事)[，,。！？!?]*$",previous):
            substantive = terms(previous)
            if substantive:query=query+" "+previous[:100]
    hits = rank(rows,query,now,terms,SPECIAL) if substantive or re.search(r"昨天|前天|上周",query) else []
    if not hits and len(substantive)==1 and subject and not re.search(r"昨天|前天|上周",query):
        hits=[r for r in rows if subject in r["human"] or subject in r["reply"]][:3]
    if not hits and not substantive and "答应" in query:
        hits = [r for r in rows if PROMISE.search(r["reply"])][:3]
    if not hits:
        return {"待澄清":"指的是哪件事？给我一个人名或话题，我好翻到那段原话。"}
    topics = list(dict.fromkeys(r["human"][:38] for r in hits))
    if len(topics)>1 and (not substantive and not re.search(r"(?:聊|说)(?:过|了)?(?:什么|啥)",query) or
            (re.search(r"那(?:个|件|次)|答应我的",query) and
             not ((terms(hits[0]["human"]) & terms(hits[1]["human"])) - substantive))):
        return {"可能的话题":topics[:2]}
    def excerpt(s,limit):
        return s if len(s)<=limit else s[:limit-1]+"…"
    return {"以前的原话":[{"时间":datetime.fromtimestamp(r["at"],TZ).strftime("%m月%d日 %H:%M"),
                          "你说":excerpt(r["human"],58),"听澜当时回":excerpt(r["reply"],70)} for r in hits[:3]]}
