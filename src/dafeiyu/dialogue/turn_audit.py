"""Content-free first-request checks for genuine autonomous FishWorld turns."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import re
from weakref import WeakValueDictionary

import logging
logger = logging.getLogger(__name__)
from dafeiyu.dialogue.generation import BEGIN, END, POLICY


EVENT_KEY = "dafeiyu_world_turn_audit"
_turns = WeakValueDictionary()
_attempt = ContextVar("dafeiyu_world_wire_attempt", default=None)
_contract = BEGIN + "\n" + POLICY + "\n" + END
_turn_data = "\n\n【大肥鱼本轮资料】\n"
_end_data = "\n【资料结束】"


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).digest()


@dataclass
class Turn:
    tag: str
    expected: dict = field(default_factory=dict)
    mood_mode: str = "missing"
    payloads: int = 0
    first_confirmed: bool = False
    repairs: int = 0
    shape: str = "none"
    finished: bool = False
    idle: bool = False
    continuity_on_wire: bool = False
    completed_action: str = ""
    completed_label: str = ""
    intention: bool = False
    native_ids: set = field(default_factory=set)
    local_places: set = field(default_factory=set)
    first_choice: str = ""
    choice_id: str = ""
    read: bool = False
    model_answered: bool = False


def arm(event, nonce):
    wake = event.get_extra("fishworld_wake_id")
    if (not isinstance(wake, str) or not re.fullmatch("[a-f0-9]{32}", wake)
            or not re.fullmatch("fishworld_[a-f0-9]{32}", str(getattr(getattr(event, "message_obj", None), "message_id", "")))
            or any(event.get_extra(flag) for flag in ("fishworld_manual_test", "fishworld_manual_wake", "cron_job", "cron_payload"))):
        return
    turn = event.get_extra(EVENT_KEY)
    if turn is None:
        turn = Turn(_digest(wake).hex()[:12])
        event.set_extra(EVENT_KEY, turn)
        logger.info("[world-turn] turn=%s phase=start bound=%d", turn.tag, bool(nonce))
    if nonce and not turn.finished:
        _turns[nonce] = turn


def expect(event, name, data):
    turn = event.get_extra(EVENT_KEY)
    if turn and not turn.finished:
        body = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        turn.expected[name] = _digest(body.replace("<", "\\u003c"))
        if name == "SELF_MOOD" and isinstance(data, dict):
            tone = data.get("感受")
            if isinstance(tone, list) and tone:
                turn.mood_mode = "layered"
            elif tone == "平静" and data.get("听澜自己的心情") == 50:
                turn.mood_mode = "baseline"
            else:
                turn.mood_mode = "scalar"


def active_turn(nonce):
    """Resolve an armed automatic wake without starting a provider attempt."""
    turn = _turns.get(nonce) if isinstance(nonce, str) else None
    return turn if turn and not turn.finished else None


@contextmanager
def provider_attempt(nonce):
    """A nested auxiliary request must never inherit its parent's primary-turn audit."""
    turn = active_turn(nonce)
    first = turn is not None and turn.payloads == 0
    token = _attempt.set(turn)
    try:
        yield
        # If the adapter retried internally we cannot attribute success to attempt one.
        if first and turn.payloads == 1:
            turn.first_confirmed = True
    finally:
        _attempt.reset(token)


def _text_parts(content):
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                yield part["text"]


def is_world_attempt():
    turn = _attempt.get()
    return turn is not None and not turn.finished


def prepare_choice(event,packet,menu,local_places=()):
    turn=event.get_extra(EVENT_KEY)
    if not turn or turn.finished or turn.payloads:return
    expect(event,"WORLD_CONTINUITY",packet)
    turn.idle=bool(event.get_extra("fishworld_idle_turn"))
    done=packet.get("上一步已完成") or {}
    turn.completed_action=done.get("动作","")
    turn.completed_label=done.get("刚办完","")
    turn.native_ids=set(menu)
    turn.local_places=set(local_places)
    turn.intention=bool(packet.get("自己的下一步"))


def observe_choice(nonce,response,tools):
    """Observe the primary model's choice, in model order, before the executor can reject it."""
    turn=_turns.get(nonce) if nonce else None
    if not turn or turn.finished or not turn.idle or turn.first_choice:return
    turn.model_answered=True
    names=getattr(response,"tools_call_name",None) or []
    args=getattr(response,"tools_call_args",None) or []
    lookup=getattr(tools,"get_tool",None)
    for i,name in enumerate(names):
        native=lookup(name) if callable(lookup) and isinstance(name,str) else None
        fields=args[i] if i<len(args) and isinstance(args[i],dict) else {}
        if getattr(native,"mcp_server_name","")!="fish-world":
            turn.first_choice="other_tool"
        elif name in ("world_now","world_guide","world_history","world_find","world_profile") or (
                name=="world_go" and not fields.get("by") and fields.get("place") not in turn.local_places):
            turn.read=True
            continue
        elif name=="world_do":
            value=fields.get("id")
            if isinstance(value,str) and value and value in (turn.completed_action,turn.completed_label):
                turn.first_choice="new_reason" if fields.get("repeat_for") else "repeat"
                turn.choice_id=turn.completed_action
            else:
                turn.first_choice="different"
                if isinstance(value,str) and value in turn.native_ids:turn.choice_id=value
        elif name in ("world_go","world_update","world_say"):
            turn.first_choice="different"
            turn.choice_id=name
        else:
            turn.first_choice="other_tool"
        break


def _matches(tail, name, expected):
    if expected is None:
        return False
    begin = f"<!-- BEGIN_DAFEIYU_{name} -->\n"
    end = f"\n<!-- END_DAFEIYU_{name} -->"
    if tail.count(begin) != 1:
        return False
    body, separator, _ = tail.partition(begin)[2].partition(end)
    return bool(separator) and _digest(body) == expected


def observe_payload(payload, extra):
    """Sample the adapter's SDK-bound body after provider-specific overrides."""
    turn = _attempt.get()
    if turn is None or turn.finished:
        return
    turn.payloads += 1
    if turn.payloads != 1:
        return
    messages = extra.get("messages", payload.get("messages"))
    rows = messages if isinstance(messages, list) else []
    contract = any(_contract in part for row in rows if isinstance(row, dict) and row.get("role") == "system"
                   for part in _text_parts(row.get("content")))
    last_user = next((row for row in reversed(rows) if isinstance(row, dict) and row.get("role") == "user"), {})
    tail = ""
    for part in _text_parts(last_user.get("content")):
        _, start, remainder = part.rpartition(_turn_data)
        sections, end, _ = remainder.partition(_end_data)
        if start and end:
            tail = sections
    fmt = extra.get("response_format", payload.get("response_format"))
    json_mode = isinstance(fmt, dict) and fmt.get("type") in ("json_object", "json_schema")
    mood = _matches(tail, "SELF_MOOD", turn.expected.get("SELF_MOOD"))
    world = _matches(tail, "WORLD_PREFETCH", turn.expected.get("WORLD_PREFETCH"))
    turn.continuity_on_wire=_matches(tail,"WORLD_CONTINUITY",turn.expected.get("WORLD_CONTINUITY"))
    ref = '"current_event_source": {"kind": "fishworld_wake", "text_ref": "current_user_message"}' in tail
    logger.info("[world-turn] turn=%s phase=wire contract=%d json=%d mood=%d world=%d prepared_mood=%d prepared_world=%d mood_mode=%s wake_ref=%d",
                turn.tag, contract, json_mode, mood, world, "SELF_MOOD" in turn.expected, "WORLD_PREFETCH" in turn.expected,
                turn.mood_mode if mood else "missing", ref)


def format_recovery(event):
    turn = event.get_extra(EVENT_KEY)
    if turn and not turn.finished:
        turn.repairs += 1


def failed_shape(event, text, error):
    turn = event.get_extra(EVENT_KEY)
    if not turn or turn.finished or turn.shape != "none":
        return
    value = text.lstrip() if isinstance(text, str) else ""
    if not value:
        turn.shape = "empty"
    elif isinstance(error, json.JSONDecodeError):
        turn.shape = "invalid_json" if value.startswith(("{", "[", "```")) else "plain_text"
    else:
        turn.shape = "schema"


def finish(event,stats=None):
    turn = event.get_extra(EVENT_KEY)
    if turn and not turn.finished:
        turn.finished = True
        valid=bool(event.get_extra("dafeiyu_generation_valid"))
        quiet=bool(event.get_extra("dafeiyu_world_quiet"))
        sampled=turn.idle and valid and turn.first_confirmed and turn.continuity_on_wire and turn.model_answered
        decision=(turn.first_choice or ("read_only" if turn.read else "rest" if quiet else "other_tool")) if sampled else "unsampled"
        if sampled and stats is not None:
            stats["world_idle_choice_observed"]+=1
            if turn.completed_action:
                stats["world_idle_choice_after_completion"]+=1
                stats["world_idle_choice_"+decision]+=1
        logger.info("[world-turn] turn=%s phase=end payloads=%d first_confirmed=%d format_calls=%d shape=%s valid=%d quiet=%d idle=%d continuity=%d completed=%d intent=%d choice=%s action=%s",
                    turn.tag, turn.payloads, turn.first_confirmed, turn.repairs, turn.shape,
                    valid,quiet,turn.idle,turn.continuity_on_wire,bool(turn.completed_action),turn.intention,decision,
                    turn.choice_id if re.fullmatch(r"[a-z][a-z0-9_-]{0,55}",turn.choice_id) else "-")
