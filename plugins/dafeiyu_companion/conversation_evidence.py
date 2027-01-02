"""Attribute a private exchange before choosing or reviewing a spontaneous follow-up."""
import asyncio
from datetime import datetime
import json
from pathlib import Path
import time
import re
import sqlite3

from dafeiyu.dialogue.catalog import MemoryCatalog
from dafeiyu.dialogue.retrieval import json_object
from dafeiyu.dialogue.review import structured_result
from dafeiyu.initiative.spontaneous_policy import (
    INITIATIVE_REVIEW_POLICY, comparison_sources_hint, parse_initiative_review, repeats_share, review_declined,
    review_initiative as review_other,
)
from dafeiyu.memory.interaction import SENSITIVE, privacy_time
from dafeiyu.memory.owner_days import CHANGE, FEELING, FICTION, PLAN, TZ, safe
from dafeiyu.world.verified_context import GUIDANCE


OWNER_REPORT = re.compile(r"(?:了[吗没嘛吧？?]|了没有|了吗|了没|好[了没]|完[了没]|怎么样了|还顺利吗|"
                         r"进展如何|有没有.{1,10}[好到完]|(?:再|记得|别忘了|之后|好了|完了).{0,6}(?:告诉我|跟我说|跟我讲)|"
                         r"(?:好了|完了|到了|完|好).{0,8}(?:跟我|告诉我|说一声)|别光看)")
DIRECT_TO_TINGLAN = re.compile(r"^(?:(?:听澜|那你|要不|不如|麻烦|记得|请|建议|我(?:想让|希望|建议|想请|让|叫)|嗯+|好[的吧]?)[，, ]*)*你")
OWNER_STATEMENT = re.compile(r"(?:^|[，,。；;！!\n])\s*(?:我(?!想让你|希望你|觉得你|建议你|请你|叫你|让你|听说)|咱俩|我们俩)")
QUOTED = re.compile(r"“[^”]*”|「[^」]*」|『[^』]*』|\"[^\"]*\"")
IMPERATIVE = re.compile(r"^(?:记得|记住要|别忘了|赶紧|快去|先去|麻烦|别光|去.{1,20}[吧呀]|多(?:吃|穿|休息))")
NON_EVENT = re.compile(r"假如|假设|如果|比如|假装|举个例|编个故事|听说|她说|他说")


def waiting_message(plugin, key, sent_at=None):
    """Read what was sent to the owner from its original, still-visible source."""
    from .spontaneous import OWNER, SESSION

    engine = plugin.initiative_engine
    source, _, mid = key.partition(":")
    now = engine.clock()
    if not mid:
        return ""
    try:
        if source == "chat":
            natural = engine.active("dafeiyu_natural_chat")
            if not callable(getattr(natural, "exchange_store", None)):
                return ""
            path = natural.exchange_store().path
            sql = ("SELECT reply AS body FROM exchanges WHERE qq=? AND origin=? AND message_id=? AND confirmed=1 "
                   "AND at>? AND at<=?")
            params = (OWNER, SESSION, mid)
        elif source == "qq":
            path = plugin.path.parent.parent / "dafeiyu_runtime/outgoing.db"
            sql = ("SELECT o.body FROM outgoing o WHERE o.qq=? AND o.message_id=? AND o.sent_at>? AND o.sent_at<=? "
                   "AND NOT EXISTS(SELECT 1 FROM forgotten_outgoing f WHERE f.qq=o.qq AND f.message_id=o.message_id)")
            params = (OWNER, mid)
        else:
            # Internal world wakes do not have a saved private chat exchange.
            return ""
        cutoff = max(now - 30 * 86400, privacy_time(path, SESSION))
        if sent_at is not None and sent_at < cutoff:
            return ""
        rows = MemoryCatalog._read(path, sql, (*params, cutoff, now))
    except (OSError, sqlite3.Error):
        return ""
    body = rows[0]["body"] if rows else ""
    return body.strip() if isinstance(body, str) and not SENSITIVE.search(body) else ""


def recent_interactions(items, owner, origin, *, cutoff=0, now=float('inf')):
    result=[]
    visible=(item for item in items if item.owner==owner and item.origin==origin and item.kind=="exchange"
             and cutoff<item.recorded_at<=now)
    for item in sorted(visible,key=lambda r:r.recorded_at,reverse=True):
        try:pair=json.loads(item.text)
        except (TypeError,ValueError):continue
        if not isinstance(pair,dict):continue
        human,reply=pair.get("human"),pair.get("reply")
        if not safe(human) or not safe(reply):continue
        result.append({"id":item.id,"recorded_at":item.recorded_at,"主人原话":human,"听澜当时的回复":reply})
        if len(result)==6:break
    return result


def interaction_view(recent, delivered, now, cutoff):
    """Short, transient pointers into this recipient's existing private packet."""
    def clock(stamp):
        return datetime.fromtimestamp(stamp,TZ).isoformat(timespec='seconds')

    turns=[]
    sent=[]
    for row in recent:
        at=row['recorded_at']
        if not max(cutoff,now-86400)<at<=now:continue
        words=row['主人原话']
        hints=[]
        if not FICTION.search(words) and not listener_request(words):
            if FEELING.search(words):hints.append('感受')
            if PLAN.search(words):hints.append('打算')
            if CHANGE.search(words):hints.append('后续或更正')
        item=dict(记录=row['id'],往来时间=clock(at))
        if hints:item['可能涉及']=hints
        turns.append(item)
        sent.append((at,row['听澜当时的回复'],'回复'))
    for at,body in delivered:
        if max(cutoff,now-18*3600)<at<=now and safe(body):
            sent.append((at,body,'发送回执'))
    messages=[]
    for at,body,kind in sorted(sent,key=lambda row:row[0],reverse=True):
        excerpt=' '.join(body.split())[:96]
        if any(row['节选']==excerpt for row in messages):continue
        messages.append(dict(时间=clock(at),距今秒=int(now-at),来源=kind,节选=excerpt))
        if len(messages)==3:break
    if not turns and not messages:return {}
    return dict(最近来回=turns,最近已发=messages)


def listener_request(words):
    direct=QUOTED.sub("",words).strip()
    return bool((DIRECT_TO_TINGLAN.search(direct) or IMPERATIVE.search(direct)) and not OWNER_STATEMENT.search(direct))


def chasing_owner(body):
    for clause in re.findall(r"[^。！？!?；;\n]+[。！？!?；;]*",body):
        clause=re.sub(r"^(?:爸[爸]?|听澜)[，,\s]+","",clause.strip())
        if re.match(r"^(?:我|这次我|刚才我|那我|[她他]们?|你是(?:想|要)让我|你觉得[她他我])",clause):continue
        question=re.search(r"[？?]|吗|了没|了嘛|怎么样|如何|有没有",clause)
        report=re.search(r"告诉我|跟我说|跟我讲|说一声|别光看",clause)
        if (question or report) and OWNER_REPORT.search(clause):return True
    return False


def verdict(raw, source, body, previous):
    obj=json_object(raw)
    if review_declined(obj):return False
    link=obj.pop("attribution",None)
    if not isinstance(link,dict) or set(link)!={"subject","owner_quote"}:
        raise ValueError("Missing conversation speaker attribution")
    who,quote=link["subject"],link["owner_quote"]
    if who not in ("owner_action","tinglan","discussion","other") or not isinstance(quote,str):
        raise ValueError("Invalid conversation speaker attribution")
    if who=="owner_action":
        owner_words=QUOTED.sub("",source["evidence"])
        contexts=[s for s in re.split(r"[。！？!?；;\n]",owner_words) if quote in s]
        if (len(quote.strip())<2 or not contexts or listener_request(source["evidence"]) or listener_request(quote)
                or not any(not NON_EVENT.search(s) for s in contexts)):
            return False
    elif quote or (chasing_owner(body) and (who!="other" or listener_request(source["evidence"]))):
        return False
    return parse_initiative_review(json.dumps(obj,ensure_ascii=False),body,previous)


def repeats_delivered_conversation(root,owner,origin,body,previous,now):
    """Compare locally. Never copy old private bodies into a prompt or the initiative store."""
    if origin!="dafeiyu-qq:FriendMessage:"+owner:return False
    path=Path(root)/"plugin_data"
    wire=path/"dafeiyu_runtime/outgoing.db"
    indexes=path/"dafeiyu_companion/proactive.db"
    candidates=[r.get("source") for r in previous[:12] if r.get("kind")=="conversation" and r.get("source")]
    if not candidates or not wire.is_file() or not indexes.is_file():return False
    try:
        cutoff=max(now-18*3600,privacy_time(wire,origin))
        marks=",".join("?" for _ in candidates)
        confirmed=MemoryCatalog._read(indexes,
            "SELECT d.key,d.mid FROM share_dispatches d JOIN attempts a ON a.day=d.day AND a.slot=d.slot "
            "WHERE d.outcome='delivered' AND d.started BETWEEN ? AND ? AND d.mid IS NOT NULL "
            "AND a.kind='conversation' AND a.status='sent' AND a.source IN ("+marks+")",
            (cutoff,now,*candidates))
        keys={r["key"]:str(r["mid"]) for r in confirmed}
        if not keys:return False
        marks=",".join("?" for _ in keys)
        rows=MemoryCatalog._read(wire,
            "SELECT o.body,w.tag,o.message_id FROM outgoing o JOIN wire_share_receipts w "
            "ON o.qq=w.qq AND o.message_id=w.message_id WHERE o.qq=? AND w.tag IN ("+marks+") "
            "AND o.sent_at BETWEEN ? AND ? AND w.at BETWEEN ? AND ? AND NOT EXISTS "
            "(SELECT 1 FROM forgotten_outgoing f WHERE f.qq=o.qq AND f.message_id=o.message_id)",
            (owner,*keys,cutoff,now,cutoff,now))
        prior=[r["body"] for r in rows if keys.get(r["tag"])==str(r["message_id"])
               and isinstance(r["body"],str) and 0<len(r["body"])<=120 and not SENSITIVE.search(r["body"])]
        if not repeats_share(body,prior):
            return False
        from dafeiyu.initiative import continuity
        return not continuity.changed(body,continuity.recent(root,now))
    except (OSError,sqlite3.Error):
        return False


async def review_initiative(provider,source,body,recent,previous,progress=None):
    if source.get("kind")!="conversation":
        return await review_other(provider,source,body,recent,previous)
    # A question can assume that the recipient carried out an action even with
    # an implicit subject. Reject an unambiguous reversal before calling either reviewer.
    if listener_request(source["evidence"]) and chasing_owner(body):return False
    if source.get("recollection") and (chasing_owner(body) or re.search(
            r"刚刚|刚才|我现在|我这会儿|我正在|我已经|刚到|刚做完|你还没回|你怎么没", body)):
        return False
    policy=INITIATIVE_REVIEW_POLICY.replace('{"facts_supported":true',
        '{"attribution":{"subject":"discussion","owner_quote":""},"facts_supported":true')
    policy+=("\n核对选中这对原话的说话人。主人说的“你”指听澜，听澜回复里的“我”也是听澜。"
             "用attribution.subject标明草稿在追问主人的实际行动(owner_action)、谈听澜(tinglan)、"
             "一般讨论(discussion)或第三方(other)。追问主人做了没或让他做完回报，即使省略“你”，也属于owner_action。"
             "此时owner_quote必须逐字摘取主人说自己要做或正在做这件事的原话，确保是同一件事。"
             "其他情况owner_quote留空。转述、猜测、建议听澜做、听澜自己说要做都不能给主人的行动作证。"
             "听澜的打算也不能证明她已经做了。资料不够或角色对调时facts_supported=false。")
    policy += comparison_sources_hint(previous)
    if source.get('photo'):
        policy += "\n附图是以前发过的私聊作品。核实登记时间与画面证据，过去和现在不能混淆。创作要求不是画面事实，发送版、预览版不能当原图。"
    if source.get("recollection"):
        policy += "\n这是一段标了日期的旧话。只允许清楚地回忆或说新的感受。把旧状态当现在、假定旧计划已完成、催答、翻隐私、凭空添加共同经历，都应拒绝。"
    async def call(prompt,system):
        answer=await provider.text_chat(prompt=prompt,system_prompt=system,contexts=[],func_tool=None,request_max_retries=0)
        return answer.completion_text
    packet=dict(draft=body,history=recent,materials=dict(initiative_source=source,recent_own_shares=previous,
                initiative_without_direct_request=True))
    if progress is not None:
        packet["materials"]["world"] = progress.packet()
        policy += "\n" + GUIDANCE
        # Re-read after drafting. A FishWorld share can arrive between
        # selecting an older private turn and reviewing its proposed follow-up.
        from dafeiyu.initiative import continuity
        engine = getattr(progress, "engine", None)
        root = continuity.root_for(getattr(engine, "store", None))
        recorded = source.get("recorded_at")
        if root and type(recorded) in (int,float):
            shared = await asyncio.to_thread(continuity.recent,root,engine.clock())
            updates = continuity.review_context(shared,body,recorded)
            if updates:
                packet["materials"]["since_conversation"] = updates
                policy += ("\nsince_conversation 是选中那轮对话之后你已说过的进展标签，及本草稿中需比较的片段。"
                           "只作背景，不能证明现实。时间相近、话题相同或没有新进展都不能单独成为拒绝理由。"
                           "按事情进展比较，不把已知结果倒退成准备去做，不把换算剩余分钟当作新信息。"
                           "有新见闻、新感受、真正变动或新问题仍可分享。")
        policy += ("\n用 world.beijing_now 和 world.current 复核当下的地点、行程和活动。"
                   "后续行动（含失败和满房）优先于旧对话。预计到达或结束时间不证明已经完成。"
                   "当前进度缺少依据、与最新状态冲突或把旧计划当成新进展时，facts_supported=false。"
                   "明确回忆、提问或表达感受无需伪装成最新进展。")
    budget = getattr(type(provider), "decision_timeout", None)
    timeout = budget(provider) if callable(budget) else 25
    return await structured_result(call,packet,policy,lambda raw:verdict(raw,source,body,previous),timeout)
