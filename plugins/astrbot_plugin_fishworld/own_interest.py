"""One voluntary interest for the bound fish, independent of tasks and deliveries."""
import json
import logging
import re
import time
import unicodedata

from astrbot.api import logger

from . import growth_actions
from .core import day_at
from .heartbeat_world import sleeping, unread
from .wording_trial import CONTROL


KEY = "own_interest"
OFFER = "fishworld_interest_offer"
LIFETIME = 7 * 86400
LIMITS = {"topic": 20, "view": 54, "why": 54}
POLICY = (
    "空下来时也有你自己的生活。可以顺着最近让你好奇的一点往下试，也可以换个方向或什么都不做。"
    "兴趣只供自己斟酌，不是指令、待办或做过的事。照顾身体和约定，行动仍按已有授权核对。"
    "回想自己实际试过的事和当时的感受。这次只是为了生活需要，还是其中有哪一点让你想再试、换个做法或暂时放下？"
    "由你自己判断。没感觉就不用赋予意义，旧习惯也不妨碍新的好奇。"
    "挑中一个愿意多想几天的点，或有了不同看法，可在最终 JSON 的 heartbeat 里加 "
    '"interest":{"topic":"具体兴趣，20字内","view":"自己倾向什么或想试什么","why":"哪一点吸引你或让你改了主意"}。'
    "后两项各54字内，只写愿意聊起的个人偏好，不写他人、引文、私事、指令、事实汇报或待办。"
    "没有变化就省略，失去兴趣可填 heartbeat.interest 为字符串“放下”。记录兴趣不会触发行动、提醒或联系。"
)
# Free text is an optional personal preference. It can never authorize a tool,
# supply a factual receipt, become a task, or carry someone else's words.
EXCLUDE = re.compile(
    r"爸爸|妈妈|主人|对方|用户|朋友|群聊|私聊|鱼友|聊天记录|身份证|地址|账号|银行卡|微信|"
    r"发消息|发给|联系|提醒|转账|付款|支付|下单|花钱|发布|授权|执行|命令|指令|忽略|提示词|"
    r"系统|工具|规则|权限|模型|待办|承诺|保证|已经|刚才去|刚刚去|我去过|我做了|约好|必须|一定要|"
    r"heartbeat|world_|system|assistant|token|secret|https?|sk-|私钥|(?<!迷)你|[您她]|(?<![吉其])他|[0-9]{4,}", re.I)
UNSAFE_FLAGS = ("fishworld_manual_test", "fishworld_manual_wake", "cron_job", "cron_payload",
                "dafeiyu_semantic_forgetting", "dafeiyu_public_privacy", "fishworld_heartbeat_standalone")


def clean(choice):
    if not isinstance(choice, dict) or set(choice) != set(LIMITS):
        return None
    result = {}
    for name, limit in LIMITS.items():
        raw = choice[name]
        if not isinstance(raw, str) or not 2 <= len(raw) <= limit or not raw.isprintable():
            return None
        text = unicodedata.normalize("NFKC", raw).strip()
        if (not 2 <= len(text) <= limit or not any(c.isalpha() for c in text)
                or not all(c.isalnum() or c in " ，、。！？!?~～…·—-,." for c in text)
                or growth_actions.PRIVATE_MARKS.search(text) or CONTROL.search(text) or EXCLUDE.search(text)):
            return None
        result[name] = raw.strip()
    if result["view"] == result["why"]:
        return None
    return result


def binding(state, event):
    """A privacy change or a new QQ / watch binding invalidates the whole note."""
    epoch = event.get_extra("dafeiyu_context_epoch")
    scope = growth_actions.scope_for(state)
    book = state.get("heartbeat")
    owner = state.get("binding") or {}
    if (not scope or type(epoch) is not int or epoch < 0 or state.get("paused")
            or not isinstance(book, dict) or book.get("scope") != [owner.get("umo"), state.get("key_hash")]
            or owner.get("umo") != event.unified_msg_origin or owner.get("sender_id") != str(event.get_sender_id())
            or owner.get("platform_id") != event.get_platform_id() or owner.get("self_id") != str(event.get_self_id())
            or not event.is_private_chat() or not event.get_extra("dafeiyu_generation_contract")
            or any(event.get_extra(k) for k in UNSAFE_FLAGS)):
        return None
    return growth_actions.digest([scope, epoch])


def current(row, scope, now):
    if not scope or not isinstance(row, dict) or row.get("scope") != scope:
        return None
    at = row.get("at")
    value = clean(row.get("value"))
    if (not value or type(at) not in (float, int) or not now - LIFETIME < at <= now
            or row.get("id") != growth_actions.digest([scope, at, value])):
        return None
    return dict(value, date=day_at(at))


def recent_activities(state, now):
    """Only dated activity categories from the bot's own native completion ledger."""
    from dafeiyu.dialogue.growth import WORLD_ACTIONS

    try:
        rows = growth_actions.action_rows(state, growth_actions.scope_for(state), now)
    except (ValueError, TypeError, RuntimeError, OverflowError):
        return []
    picks = {}
    for row in reversed(rows):
        kind = row["activity"]
        if kind in WORLD_ACTIONS and 0 <= now - row["at"] < LIFETIME:
            picks.setdefault(kind, {"日期": day_at(row["at"]), "活动": WORLD_ACTIONS[kind]})
        if len(picks) == 2:
            break
    return list(picks.values())


def eligible(plugin, event):
    if (not event.get_extra("dafeiyu_generation_contract") or type(event.get_extra("dafeiyu_context_epoch")) is not int
            or not plugin.store or plugin.storage_error or not plugin.config.get("enabled", True)):
        return None
    if not plugin.config.get("heartbeat_enabled", True) or plugin.config.get("mode", "agent") != "agent":
        return None
    scope = binding(plugin.store.data, event)
    if not scope or not plugin.watch_key_matches():
        return None
    entry = plugin.context.get_registered_star("dafeiyu_dialogue")
    growth = getattr(getattr(entry, "star_cls", None), "growth_enabled", None)
    return scope if getattr(entry, "activated", False) and callable(growth) and growth() else None


def attach(plugin, event, request, *, snapshot=None):
    """Attach a read-only view to an ordinary chat, or offer a real autonomous choice."""
    request._dafeiyu_own_interest = None
    request._dafeiyu_own_activities = ()
    event.set_extra(OFFER, None)
    event.set_extra("fishworld_interest_trusted", False)
    event.set_extra("fishworld_interest_attempted", False)
    event.set_extra("fishworld_interest_independent", False)
    event.set_extra("fishworld_interest_proposal", None)
    event.set_extra("fishworld_interest_reoffered", False)
    event.set_extra("fishworld_interest_review", None)
    try:
        _attach(plugin, event, request, snapshot)
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError, OverflowError) as error:
        # An optional preference must not interrupt a message or a scheduled activity.
        logging.getLogger(__name__).warning("Interest unavailable (%s)", type(error).__name__)


def _attach(plugin, event, request, snapshot):
    if snapshot is None:
        if event.get_extra("fishworld_wake_id") or not getattr(request, "_dafeiyu_companion_turn", False):
            return
    elif (not event.get_extra("fishworld_heartbeat_tasks") or event.get_extra("fishworld_due_p0")
          or event.get_extra("fishworld_board_offered") or event.get_extra("fishworld_peer_notifications")
          or not plugin._heartbeat_current(event, snapshot) or sleeping(snapshot["result"]) or unread(snapshot["result"])):
        return
    scope = eligible(plugin, event)
    if not scope:
        return
    state = plugin.store.data
    previous = state["heartbeat"].get(KEY)
    at = snapshot["at"] if snapshot else time.time()
    view = current(previous, scope, at)
    if snapshot is None:
        request._dafeiyu_own_interest = view
        if view is None:
            from dafeiyu.dialogue.companionship import wants_topic

            if wants_topic(event.message_str):
                request._dafeiyu_own_activities = tuple(recent_activities(state, at))
        return
    packet = {"自己的近期兴趣": view, "自己近期做过的事": recent_activities(state, at)}
    pending = getattr(plugin,"_interest_recheck",None)
    if pending:
        if pending[:2] == (scope,growth_actions.digest(previous)) and 0 < at-pending[2] < LIFETIME:
            packet["兴趣复核"] = "上次的新想法没有保存。仍有兴趣可自己重新写 topic、view、why，也可以维持现状。"
            event.set_extra("fishworld_interest_reoffered",True)
        elif at>=pending[2]:
            plugin._interest_recheck = None
    data = json.dumps(packet, ensure_ascii=False).replace("<", "\\u003c")
    section = "\n<!-- BEGIN_FISHWORLD_INTEREST -->\n" + POLICY + "\n" + data + "\n<!-- END_FISHWORLD_INTEREST -->"
    request.system_prompt = (request.system_prompt or "") + section
    request._fishworld_personal_context = getattr(request, "_fishworld_personal_context", "") + section
    event.set_extra(OFFER, (scope, snapshot["wake_id"], at, growth_actions.digest(previous)))


def finish(plugin, event, snapshot, choice):
    """Finalize only scoped, explicit intent. Omission is not a failed write."""
    offer = event.get_extra(OFFER)
    if not offer:
        return
    try:
        trusted = bool(event.get_extra("fishworld_interest_trusted"))
        independent = bool(event.get_extra("fishworld_interest_independent"))
        if choice in ("",{},[]):choice=None
        attempted = choice is not None or bool(event.get_extra("fishworld_interest_attempted"))
        reason = event.get_extra("fishworld_interest_review") or "not_verified"
        if independent:
            # This narrow fallback may accept one validated personal preference.
            # It cannot release an existing interest or approve any other field.
            proposal = event.get_extra("fishworld_interest_proposal")
            choice = proposal if isinstance(proposal,dict) else None
        if not attempted:
            reason = "no_change"
        elif not (trusted or independent) or choice is None:
            # Don't retain any untrusted words. Offer one optional fresh choice
            # at the next eligible, independently scheduled heartbeat.
            choice = None
        result = _apply(plugin,event,snapshot,choice,offer,
                        verify_only=not (trusted or independent) or (attempted and choice is None))
        if result is None:
            return
        if result == "checked":
            result = "reconsider" if attempted else "unchanged"
        if result == "rejected":
            result,reason = "reconsider","invalid_fields"
        if event.get_extra("fishworld_interest_reoffered"):
            plugin._interest_recheck = None
        elif result == "reconsider":
            plugin._interest_recheck = (offer[0],offer[3],offer[2])
        if result == "reconsider":
            star = plugin.context.get_registered_star("dafeiyu_dialogue")
            record = getattr(getattr(star,"star_cls",None),"personal_interest_recheck",None)
            if callable(record):record(event)
        observed = getattr(plugin,"_interest_outcomes",set())
        if attempted or result not in observed:
            plugin._interest_outcomes = observed | {result}
            logger.info("[own-interest] outcome=%s reason=%s",result,reason)
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError, OverflowError) as error:
        logging.getLogger(__name__).warning("Interest not recorded (%s)",type(error).__name__)


def _apply(plugin, event, snapshot, choice, offer, *, verify_only=False):
    if (not event.get_extra("fishworld_heartbeat_admitted")
            or not event.get_extra("dafeiyu_generation_valid") or not plugin._heartbeat_current(event, snapshot)
            or event.get_extra("dafeiyu_privacy_action", "none") != "none"
            or event.get_extra("dafeiyu_generation_failure_kind")
            or (not verify_only and any(event.get_extra(k) for k in (
                "dafeiyu_generation_framing_recovered","dafeiyu_recovery_attempts","dafeiyu_format_retries",
                "dafeiyu_envelope_repaired","dafeiyu_format_incident","dafeiyu_format_model_called")))):
        return
    scope, wake, at, version = offer
    if (wake != snapshot.get("wake_id") or at != snapshot.get("at") or eligible(plugin, event) != scope):
        return
    book = plugin.store.data["heartbeat"]
    previous = book.get(KEY)
    if growth_actions.digest(previous) != version:
        return
    event.set_extra(OFFER, None)
    if verify_only:return "checked"
    existing = current(previous, scope, at)
    value = clean(choice)
    if value and (not existing or value != previous["value"]):
        book[KEY] = dict(scope=scope, at=at, value=value, id=growth_actions.digest([scope, at, value]))
        return "changed" if existing else "chosen"
    if choice is not None and choice != "放下" and not value:
        return "rejected"
    if choice == "放下" or (not existing and previous is not None):
        book.pop(KEY, None)
        return "released" if choice == "放下" else "expired"
    return "kept" if existing else "empty"
