"""Retrieve actual, dated messages for a private follow-up using the existing local archive."""
from contextlib import closing
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db

from dafeiyu.memory.exchanges import SPECIAL, terms
from dafeiyu.memory.interaction import SENSITIVE, privacy_time
from dafeiyu.memory.quote_evidence import checked_quotes
from dafeiyu.memory.retrieval import FILLER, TZ, rank
from datetime import datetime


LOOK_BACK = re.compile(r"(?:上|那)次|(?<![路车马晚])上回(?:去|来|到)|(?:(?<![路车马晚])上|那)回(?!家(?!里)|消息|[去来到头程复答信收])|"
                       r"(?:上|那)回家前.{0,8}(?:说|聊|提)|那回(?:去|来|到).{0,12}(?:说过|说的|聊过|提过)|"
                       r"之前.{0,12}(?:说|提|答应|聊)|当时.{0,12}(?:说|答应)|"
                       r"你答应我的|还记得|记不记得|(?:昨天|前天|上周|那天).{0,18}(?:说|聊|提|答应)|我(?:说过|提过)")
PROMISE = re.compile(r"我(?:答应|会给你|给你留|带给你)|我俩说好|咱们说好|就这么定|我们约好")
EMPTY = re.compile(r"那个|这个|你答应我的|你答应我|答应我的|你|我|还|之前|呢|还算数|到底|的|了|个|后来|怎么样|记不记得|答应过")
NO_RECALL = re.compile(r"(?:别|不用|不要)(?:再)?(?:查|翻|提|找记录)|忘(?:掉|记我的)|删(?:除|掉)|如果|假设|比如|编(?:一段|个故事)")
QUOTED = re.compile(r"“[^”]*”|「[^」]*」|\"[^\"]*\"|\x60[^\x60]*\x60")
HISTORY = re.compile(r"原话|原文|聊天记录|(?:说|聊|提|问|教|答应|约好)(?:过|好|了|的)|"
                     r"(?:昨天|前天|上周|上次|那次|上回|那回|当时|之前|那天)[^，。！？,!?]{0,16}(?:说|聊|提|问|答应|教)|"
                     r"(?:你|我|咱们)(?:当时|那时)?(?:是)?怎么.{1,12}的(?:吗|来着|呀|呢|$)")
METHOD = re.compile(r"怎么(?!样了)|如何|怎样|方法|步骤|玩法|规则|教程|操作流程|要等多久|要等几分钟|需要什么|能放几")
REMINDER = re.compile(r"^(?:这[个事]|那[个事])?(?:我|你)?(?:早就?|都|也|不是|明明|已经)*"
                      r"(?:之前|以前|上次|上回|刚才|那次)?(?:我|你)?(?:都|也|不是|明明|已经|就)*"
                      r"(?:(?:跟|和|对)(?:你|我))?(?:说|提|聊|讲|告诉)(?:过|了)(?:你|我|这件事)?[了呀啊哦嘛吗吧呢啦的]*$")


def intent(query):
    """A conversational reminder, a how-to and an archive request need different evidence."""
    text=QUOTED.sub("",query).strip(" ，,。！？!?～~")
    if NO_RECALL.search(text) or not LOOK_BACK.search(text):return ""
    first=re.split(r"[，,。！？!?]",text,1)[0]
    if (REMINDER.fullmatch(text) or re.fullmatch(r"(?:你)?(?:还记得|记不记得)(?:我|我是谁|我的名字|我叫什么名字?)?(?:吗|么|嘛|呀|啊)?",text)
            or REMINDER.fullmatch(first) and not re.search(r"哪|什么|啥|原话|原文|还记得|记不记得",text)
            or re.match(r"^我(?:之前|上次)?(?:跟你|和你)?(?:说|提)过(?:别|不要|不许|不用|不能)",text)):
        return "context"
    # Explicit attribution wins even when the past conversation was about a skill.
    if HISTORY.search(text) or "你答应我" in text:return "quotes"
    if METHOD.search(text):return ""
    if re.search(r"还记得|记不记得",text) and not re.search(
            r"我|咱们|以前|之前|昨天|前天|那[次回天件个张条段句本首]|上[次回周]|当时|刚才|约定",text):
        return ""
    return "quotes"


def context_first(query):
    """Keep the general memory prompt from undoing the private-turn decision."""
    return bool(LOOK_BACK.search(query) and intent(query)!="quotes")


def usable_reply(reply):
    # A retired lookup failure is not evidence about the topic that prompted it.
    return not (reply.strip().startswith("指的是哪件事？") and "我好翻到那段原话" in reply)


def private_rows(root, actor, origin, now, cutoff=0, *, verified_history=False):
    path = root / "plugin_data/dafeiyu_natural_chat/interaction.db"
    if not path.is_file():
        return []
    cutoff = max(cutoff, privacy_time(path, origin))
    if not verified_history:cutoff=max(now-30*86400,cutoff)
    with closing(_connect_db(path.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT id,message_id,human,reply,at FROM exchanges WHERE qq=? AND origin=? "
                          "AND confirmed=1 AND message_id NOT GLOB 'fishworld_*' "
                          "AND at>? AND at<=? ORDER BY at DESC,id DESC LIMIT 500",
                          (actor, origin, cutoff, now)).fetchall()
    rows = checked_quotes(path, rows, origin, actor=actor)
    if verified_history:
        from dafeiyu.memory.qq_transcript import archive_rows
        rows=archive_rows(path,actor,origin,rows)
    return [{k:v for k,v in dict(r).items() if k!='id'} for r in rows if re.fullmatch(r"-?\d+",str(r["message_id"]))
            and not SENSITIVE.search(r["human"]+"\n"+r["reply"])]


def recall(query, previous, rows, now):
    mode=intent(query)
    if not mode:return {}
    if mode=="context":return {"待澄清":True,"接续当前话题":True}
    rows = [r for r in rows if r["human"]!=query and "鱼的世界后台唤醒" not in r["human"]
            and usable_reply(r["reply"])]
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
        return {"待澄清":True,"已找到原话":False}
    topics = list(dict.fromkeys(r["human"][:38] for r in hits))
    if len(topics)>1 and (not substantive and not re.search(r"(?:聊|说)(?:过|了)?(?:什么|啥)",query) or
            (re.search(r"那(?:个|件|次)|答应我的",query) and
             not ((terms(hits[0]["human"]) & terms(hits[1]["human"])) - substantive))):
        return {"可能的话题":topics[:2]}
    def excerpt(s,limit):
        return s if len(s)<=limit else s[:limit-1]+"…"
    return {"以前的原话":[{"时间":datetime.fromtimestamp(r["at"],TZ).strftime("%m月%d日 %H:%M"),
                          "你说":excerpt(r.get("observed",r["human"]),58),"听澜当时回":excerpt(r["reply"],70),
                          **({"后来核实的完整消息，后半段当时未必看到，仅作历史资料":r["human"]} if r.get("observed") else {})} for r in hits[:3]]}
