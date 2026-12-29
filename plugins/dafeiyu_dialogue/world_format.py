"""Repair complete, inert reply envelopes. Keep every other decision with the model."""
from contextvars import ContextVar
import json
import logging

from dafeiyu.dialogue import turn_audit
from dafeiyu.dialogue.generation import _unique_fields, empty_learning, parse_generation
from .world_activity import FLOW, INTERNAL_REPLY, is_internal_reply

RETRY_NOTE = ContextVar("dafeiyu_retry_note", default="")


def error_kind(error):
    """Only fixed categories reach diagnostics and the provider. Never log draft values."""
    if isinstance(error, json.JSONDecodeError):
        return "json"
    return {
        "Unexpected generation fields": "fields", "Invalid learning proposal": "learning",
        "Duplicate generation field": "duplicate", "Invalid reply": "reply",
        "Conflicting generation objects": "conflict", "Unavailable reaction": "reaction",
    }.get(str(error), "schema")


REQUIRED = frozenset(("reply","learning"))
GENERATION = REQUIRED | {"focus","claims","expression","sharing","relationship","delivery",
                         "fishworld_plan","await_reply","reply_after_minutes","keep_wording","split_bubbles"}
SCOPED = {"fishworld","heartbeat","self_mood","meme","meme_backup","meal","life","gift","meme_motion"}
ALIASES = {"response":"reply","text":"reply","message":"reply","owner_reply":"reply","learn":"learning",
           "world":"fishworld","fish_world":"fishworld"}
FLAT = {"share","topic","alternate","photo"}
LOG = logging.getLogger(__name__)


def completed_work_closing(plugin, event, text):
    """Accept an inert end to an already acknowledged job, never a draft action or speech."""
    from . import action_continuity as actions
    audit = event.get_extra(turn_audit.EVENT_KEY)
    turn = event.get_extra(actions.KEY)
    if (not isinstance(audit,turn_audit.Turn) or audit.finished or not event.get_extra("fishworld_wake_id")
            or not turn or not turn.get("auto") or (event.get_extra(FLOW) or {}).get("auto") is not True
            or not turn.get("answered_work") or turn["answered_work"] is not turn["memory"].shift_work.last
            or not actions.still_bound(plugin,event,turn)
            or any(event.get_extra(k) for k in ("fishworld_manual_test","fishworld_manual_wake","cron_job",
                "cron_payload","fishworld_heartbeat_standalone","dafeiyu_confirmed_delivery"))
            or (event.get_extra("dafeiyu_reply_delivery") or {}).get("expired")
            or not isinstance(text,str) or len(text)>2048):
        return
    raw = text.strip()
    # Preserve the existing text-only repair for anything ambiguous, including
    # broken JSON, chat/progress choices, partial text and task proposals.
    if raw.strip(" 。！") not in INTERNAL_REPLY | {""}:
        try:
            obj, _ = _envelope(raw)
        except (TypeError, ValueError, RecursionError):
            return
        if (not isinstance(obj,dict) or set(obj)-{"reply","fishworld","learning","claims","focus","expression"}
                or obj.get("fishworld") not in (None,{},{"share":"quiet"})
                or obj.get("learning") not in (None,{},[],empty_learning())
                or obj.get("claims") not in (None,[]) or not isinstance(obj.get("reply",""),str)
                or obj.get("reply","").strip(" 。！") not in INTERNAL_REPLY | {""}
                or obj.get("expression") not in (None,"neutral") or obj.get("focus") not in (None,[],["action"],["self"])):
            return
    return json.dumps(dict(reply="",focus=["action"],expression="neutral",claims=[],learning={},
                           fishworld={"share":"quiet"}))


def field_repair(event, text):
    """Reconcile unambiguous world envelope variants before the existing retry.
    Never infer a share, execute a draft, or record proposed memories here.
    """
    turn=event.get_extra(turn_audit.EVENT_KEY)
    if (not isinstance(turn,turn_audit.Turn) or turn.finished or not event.get_extra("fishworld_wake_id")
            or (event.get_extra(FLOW) or {}).get("auto") is not True
            or any(event.get_extra(k) for k in ("fishworld_manual_wake","fishworld_manual_test",
                     "fishworld_heartbeat_standalone","dafeiyu_semantic_forgetting","cron_job","cron_payload"))
            or not isinstance(text,str) or len(text)>32768):
        return
    try:
        obj,wrapped=_envelope(text.strip())
    except (ValueError,TypeError,RecursionError):
        return
    if not isinstance(obj,dict):return
    missing=REQUIRED-set(obj)
    extra=set(obj)-GENERATION-SCOPED
    unsolicited="heartbeat" in obj and not event.get_extra("fishworld_heartbeat_tasks")
    # Only field classes and counts. No dynamic keys or draft text in logs.
    LOG.info("[world-fields] reply_missing=%d learning_missing=%d unknown=%d heartbeat_outside=%d flat=%d",
             "reply" in missing,"learning" in missing,len(extra),unsolicited,bool(FLAT & extra))
    event.set_extra("dafeiyu_last_field_gap",(bool(missing),unsolicited,bool(extra)))
    if "reply" in missing:
        event.set_extra("dafeiyu_missing_reply",True)
    if any(k in obj for k in ("tool_calls","tools","action","arguments","function","command","privacy",
                               "forget","forget_all","forget_selected","payment","order","recipient")):
        return
    for name,key in ALIASES.items():
        if name not in obj:continue
        if key in obj:return
        obj[key]=obj.pop(name)
    choice=obj.get("fishworld")
    if isinstance(choice,str):choice={"share":choice}
    if choice is None:choice={}
    if not isinstance(choice,dict):return
    for key in FLAT:
        for label in (key,"fishworld."+key):
            if label not in obj:continue
            val=obj.pop(label)
            if key in choice and choice[key]!=val:return
            choice[key]=val
    share=choice.get("share")
    if share not in ("chat","progress","quiet"):return
    if not isinstance(choice.get("topic",""),str):return
    # Only the primary, explicitly selected message can supply visible text.
    # Never treat a topic, explanation, backup idea or tool response as speech.
    event.set_extra("dafeiyu_repair_share",share)
    if "reply" in missing:
        for section,keys in ((choice,("reply","owner_reply")), (obj,("fishworld.reply",))):
            for name in keys:
                if name not in section:continue
                if "reply" in obj or not isinstance(section[name],str):return
                obj["reply"]=section.pop(name)
        if "reply" not in obj and share!="quiet":return
    if set(choice)-{"share","topic","alternate","photo"} or choice.get("photo"):return
    if choice.get("alternate"):return
    choice.pop("alternate",None)
    obj["fishworld"]=choice
    if unsolicited:
        # A wake without a task offer has no authority over task state.
        obj.pop("heartbeat",None)
    for k in tuple(obj):
        if k in GENERATION or k=="fishworld":continue
        if k=="heartbeat" and event.get_extra("fishworld_heartbeat_tasks") and type(obj[k]) is dict:
            beat=obj[k]
            if not beat:
                obj.pop(k)
                continue
            # A valid rest/timing choice does not require the text model to
            # re-decide the same quiet turn. Never replay a task mutation.
            if (wrapped or "reply" not in missing or set(beat)-{"summary","reconsider_after_minutes"}
                    or beat.get("summary") not in (None,"","不动")
                    or type(beat.get("reconsider_after_minutes",0)) is not int):return
            continue
        if k=="meme" and share!="quiet" and event.get_extra("dafeiyu_chibi_available"):
            # Only the existing sticker parser can validate the selection.
            # Never infer one from another field or from the text of a topic.
            continue
        if k in {"self_mood","meme","meme_motion","life","gift"}:
            obj.pop(k)
        elif k in {"reason","thinking","decision_reason","explanation","analysis","rationale","note","status"} and (
                isinstance(obj[k],str) or obj[k] is None):
            obj.pop(k)
        elif obj[k] in (None,"",[],{}):obj.pop(k)
        else:return
    reply=obj.get("reply")
    if isinstance(reply,list) and len(reply)==1 and isinstance(reply[0],str):reply=reply[0]
    if isinstance(reply,dict) and set(reply)=={"text"}:reply=reply["text"]
    if share=="quiet":
        if reply not in (None,"",[],{},[""]) and not (isinstance(reply,str)
                and reply.strip(" 。！") in INTERNAL_REPLY|{""}):return
        reply=""
    elif (not isinstance(reply,str) or is_internal_reply(reply)
          or reply.lstrip().startswith(("{","[CQ:","<tool","<think"))):return
    learning=obj.get("learning")
    if learning not in (None,{},[],{"items":[]},empty_learning()):
        if not isinstance(learning,dict) or set(learning)-{"privacy","items"} or learning.get("items")!=[]:return
        privacy=learning.get("privacy")
        blank=empty_learning()["privacy"]
        if not isinstance(privacy,dict) or set(privacy)-set(blank) or any(v!=blank[k]for k,v in privacy.items()):return
    if any(obj.get(k) for k in ("fishworld_plan","sharing","relationship","await_reply","reply_after_minutes")):return
    obj["reply"]=reply
    obj["learning"]={}
    if obj.get("claims") is None:
        if share!="quiet":return
        obj["claims"]=[]
    if not isinstance(obj["claims"],list) or share=="quiet" and obj["claims"]:return
    return json.dumps(obj,ensure_ascii=False,separators=(",",":"))


def retry_note(event, error):
    reason = {
        "reaction": "刚才只选了一张目录中没有的表情。可以从本轮目录重新选，也可以自己组织文字，勿重做工具操作。",
        "json": "JSON 语法有误，分隔用半角标点，换行用转义，引用用「」。",
        "fields": "有缺项或多余字段，不要外包 data、message、result 等对象。",
        "learning": "学习字段格式有误，没有学习内容时 learning 只写空对象。",
        "duplicate": "同一个键出现多次，每个字段只写一次。",
        "reply": "reply 的类型为字符串，不能提交列表、对象或 null。",
        "conflict": "有多个对象，合成一个。",
    }.get(error_kind(error), "上一次对象结构不完整。")
    world = bool((event.get_extra(FLOW) or {}).get("auto") and event.get_extra("fishworld_wake_id"))
    choice = ('fishworld.share 由你自己选，值为 chat、progress、quiet 之一。'
              '只有 quiet 可以留空 reply。' if world else
              '按当前私聊原话给出非空 reply。不要添加自主分享字段。')
    if world and error_kind(error)=="fields":
        if event.get_extra("dafeiyu_missing_reply"):
            reason='刚才缺少顶层 reply。请先写这个键，正文用你自己这一轮想说的话。'
            prior=event.get_extra("dafeiyu_repair_share")
            if prior in ("quiet","chat","progress"):
                reason+=f'上次明确选择了 fishworld.share={prior}，沿用你的选择。'
        reason += ('分享选择放进 fishworld 对象，不在顶层写 share、topic、reason、action 或工具参数。'
                   '明确选 quiet 时仍写 "reply":""，没有学习内容也要写 "learning":{}。')
    elif not world and event.get_extra("dafeiyu_missing_reply"):
        reason='上轮漏了顶层 reply，先写这个键，用你自己的话回答。不把正文放到其他字段里。'
    heartbeat = '待办只放在 heartbeat 内。' if event.get_extra("fishworld_heartbeat_tasks") else '省略 heartbeat。'
    return ('\n【本轮格式修复】' + reason + '只返回一个 JSON 对象，保留原意、事实来源和已经确认的操作结果。'
            '不要调用工具、重做动作或假定未确认的结果。必填 reply、focus（数组）、expression（字符串）、'
            'claims（无事实声明时为 []）、learning（无学习时为 {}）。不要新增记忆或隐私操作。'
            + choice + heartbeat)


def _punctuation(raw):
    """Preserve text, including literal line breaks. Never complete truncated JSON."""
    out = []
    quoted = escaped = False
    for char in raw:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            elif char in "\n\r\t":
                char = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}[char]
        elif char == '"':
            quoted = True
        elif char in "，：":
            char = "," if char == "，" else ":"
        elif char in "]}":
            pos = len(out) - 1
            while pos >= 0 and out[pos] in " \t\r\n":
                pos -= 1
            if pos >= 0 and out[pos] == ",":
                prev = pos - 1
                while prev >= 0 and out[prev] in " \t\r\n":
                    prev -= 1
                if prev < 0 or out[prev] in "[{,:":
                    return raw
                del out[pos]
        out.append(char)
    return "".join(out)


def _envelope(raw):
    """Unwrap only a single complete object. Do not discard sibling fields."""
    normalized = _punctuation(raw)
    obj = json.loads(normalized, object_pairs_hook=_unique_fields)
    if isinstance(obj, dict) and len(obj) == 1:
        name, value = next(iter(obj.items()))
        if name in ("data", "result", "message") and isinstance(value, dict):
            return value, True
    return obj, normalized != raw


def quiet_repair(event, text):
    """An invalid output must never become a public message, a plan or a memory write."""
    turn = event.get_extra(turn_audit.EVENT_KEY)
    flow = event.get_extra(FLOW) or {}
    if (not isinstance(turn, turn_audit.Turn) or turn.finished or not event.get_extra("fishworld_wake_id")
            or flow.get("auto") is not True or not isinstance(text, str) or len(text) > 8192
            or any(event.get_extra(k) for k in ("fishworld_manual_test", "fishworld_manual_wake",
                     "fishworld_heartbeat_standalone", "dafeiyu_semantic_forgetting", "cron_job", "cron_payload"))):
        return None
    raw = text.strip()
    if not raw.startswith("{") or not raw.endswith("}"):
        return None
    try:
        obj, changed = _envelope(raw)
    except (ValueError, RecursionError):
        return None
    # Empty optional sections carry no proposal. A real mood, action, plan
    # or task decision stays on the model path, even when reply is blank.
    if isinstance(obj, dict):
        for key in ("heartbeat", "self_mood"):
            if key in obj and obj[key] in (None, {}):
                del obj[key]
                changed = True
        if obj.get("fishworld") == {"share":"quiet","topic":""}:
            del obj["fishworld"]["topic"]
            changed = True
    if (not isinstance(obj, dict) or set(obj) - {"reply","learning","claims","focus","expression","fishworld"}
            or obj.get("fishworld") != {"share":"quiet"}
            or obj.get("learning") not in (None, {}, [], {"items": []}, empty_learning())
            or obj.get("claims", []) != []):
        return None
    reply = obj.get("reply")
    # Only an explicit, otherwise inert quiet decision may carry an empty
    # placeholder. A missing chat/progress reply still needs the model.
    if reply in (None, [], [""], {}) or (isinstance(reply, str) and reply and not reply.strip()):
        obj["reply"] = ""
    elif not isinstance(reply, str) or reply.strip(" 。！") not in INTERNAL_REPLY | {""}:
        return None
    elif not changed and obj.get("learning") not in (None, {"items": []}):
        return None
    obj["learning"] = {}
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def repair_envelope(event, text):
    """Only unambiguous text and syntax. No new claims, writes or actions."""
    if (not isinstance(text, str) or len(text) > 8192 or
            any(event.get_extra(k) for k in ("cron_job", "cron_payload", "fishworld_manual_test",
                "fishworld_manual_wake", "fishworld_heartbeat_standalone", "dafeiyu_semantic_forgetting"))):
        return None
    raw = text.strip()
    if not raw.startswith("{") or not raw.endswith("}"):
        return None
    try:
        obj, changed = _envelope(raw)
        if isinstance(obj,dict) and "reply" not in obj and not event.get_extra("fishworld_wake_id"):
            event.set_extra("dafeiyu_missing_reply",True)
            # Only an owner-scoped reply with one explicit body can be moved.
            # No conversion of explanations, topics, tool results or history.
            direct=event.get_extra("dafeiyu_living_turn")
            aliases=[k for k in ("message","response","text") if k in obj]
            if (not isinstance(direct,dict) or direct.get("auto") is not False or len(aliases)!=1
                    or not event.get_extra("dafeiyu_experience_id") or event.get_extra("dafeiyu_confirmed_delivery")
                    or event.get_extra("dafeiyu_dialogue_tool_evidence")):return None
            body=obj.pop(aliases[0])
            if not isinstance(body,str) or is_internal_reply(body) or body.lstrip().startswith(("{","[","<")):return None
            obj["reply"]=body
            changed=True
        if (not isinstance(obj, dict) or obj.get("claims") != [] or
                obj.get("learning") not in (None, {}, [], {"items": []}, empty_learning())):
            return None
        # A single quoted string is lossless. Never join alternatives,
        # convert arbitrary values to text or infer an intent to share.
        reply = obj.get("reply")
        if isinstance(reply, list) and len(reply) == 1 and isinstance(reply[0], str):
            obj["reply"] = reply[0]
        elif isinstance(reply, dict) and set(reply) == {"text"} and isinstance(reply["text"], str):
            obj["reply"] = reply["text"]
        elif not changed and obj.get("learning") not in (None, {"items": []}):
            return None
        if "fishworld" in obj and not isinstance(obj["fishworld"], dict):
            return None
        choice = obj.pop("fishworld", None)
        if event.get_extra("fishworld_wake_id"):
            turn = event.get_extra(turn_audit.EVENT_KEY)
            if (not isinstance(turn, turn_audit.Turn) or turn.finished or
                    (event.get_extra(FLOW) or {}).get("auto") is not True or
                    not isinstance(choice, dict) or set(choice) - {"share", "topic"} or
                    choice.get("share") not in ("chat", "progress") or
                    not isinstance(choice.get("topic", ""), str)):
                return None
        elif choice is not None or not event.get_extra("dafeiyu_experience_id"):
            return None
        obj["learning"] = {}
        # Re-parse with the strict contract first. Missing/unknown fields and
        # optional action metadata stay on the ordinary, tool-free retry path.
        if set(obj) != {"reply", "focus", "expression", "claims", "learning"}:
            return None
        parse_generation(json.dumps(obj, ensure_ascii=False))
        if choice is not None:
            obj["fishworld"] = choice
        return json.dumps(obj, ensure_ascii=False)
    except (ValueError, TypeError, RecursionError):
        return None
