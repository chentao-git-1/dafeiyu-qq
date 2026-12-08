"""Attribute a private exchange before choosing or reviewing a spontaneous follow-up."""
import json
import re
import sqlite3

from dafeiyu.dialogue.catalog import MemoryCatalog
from dafeiyu.dialogue.retrieval import json_object
from dafeiyu.dialogue.review import structured_result
from dafeiyu.initiative.spontaneous_policy import (
    INITIATIVE_REVIEW_POLICY, comparison_sources_hint, parse_initiative_review, review_initiative as review_other,
)
from dafeiyu.memory.interaction import SENSITIVE, privacy_time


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
            sql = ("SELECT reply AS body FROM exchanges WHERE qq=? AND origin=? AND message_id=? "
                   "AND at BETWEEN ? AND ?")
            params = (OWNER, SESSION, mid)
        elif source == "qq":
            path = plugin.path.parent.parent / "dafeiyu_runtime/outgoing.db"
            sql = "SELECT body FROM outgoing WHERE qq=? AND message_id=? AND sent_at BETWEEN ? AND ?"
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


def recent_interactions(items, owner, origin):
    result=[]
    for item in items:
        if item.owner!=owner or item.origin!=origin or item.kind!="exchange":continue
        try:pair=json.loads(item.text)
        except (TypeError,ValueError):continue
        if not isinstance(pair,dict):continue
        human,reply=pair.get("human"),pair.get("reply")
        if not isinstance(human,str) or not isinstance(reply,str) or not human.strip():continue
        if human.startswith("【鱼的世界后台唤醒；"):continue
        result.append({"id":item.id,"recorded_at":item.recorded_at,"主人原话":human,"听澜当时的回复":reply})
        if len(result)==6:break
    return result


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


async def review_initiative(provider,source,body,recent,previous):
    if source.get("kind")!="conversation":
        return await review_other(provider,source,body,recent,previous)
    # A question can assume that the recipient carried out an action even with
    # an implicit subject. Reject an unambiguous reversal before calling either reviewer.
    if listener_request(source["evidence"]) and chasing_owner(body):return False
    policy=INITIATIVE_REVIEW_POLICY.replace('{"facts_supported":true',
        '{"attribution":{"subject":"discussion","owner_quote":""},"facts_supported":true')
    policy+=("\n核对选中这对原话的说话人。主人说的“你”指听澜，听澜回复里的“我”也是听澜。"
             "用attribution.subject标明草稿在追问主人的实际行动(owner_action)、谈听澜(tinglan)、"
             "一般讨论(discussion)或第三方(other)。追问主人做了没或让他做完回报，即使省略“你”，也属于owner_action。"
             "此时owner_quote必须逐字摘取主人说自己要做或正在做这件事的原话，确保是同一件事。"
             "其他情况owner_quote留空。转述、猜测、建议听澜做、听澜自己说要做都不能给主人的行动作证。"
             "听澜的打算也不能证明她已经做了。资料不够或角色对调时facts_supported=false。")
    policy += comparison_sources_hint(previous)
    async def call(prompt,system):
        answer=await provider.text_chat(prompt=prompt,system_prompt=system,contexts=[],func_tool=None,request_max_retries=0)
        return answer.completion_text
    packet=dict(draft=body,history=recent,materials=dict(initiative_source=source,recent_own_shares=previous,
                initiative_without_direct_request=True))
    return await structured_result(call,packet,policy,lambda raw:verdict(raw,source,body,previous),25)
