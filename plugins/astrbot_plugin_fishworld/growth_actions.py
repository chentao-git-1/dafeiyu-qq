"""Public facts about the bound fish from its authenticated system completion stream."""
import hashlib
import json
import re

from .core import day_at


ACTIVITIES = {"看书": "reading", "自习": "study", "洗碗": "housework", "做运动": "exercise"}
PLACES = {"图书馆": "visit_library", "书店": "visit_bookstore"}
KINDS = frozenset((*ACTIVITIES.values(), *PLACES.values()))
DONE = re.compile(r"(看书|读《[^《》#\r\n]{1,64}》|自习|洗碗|做运动)(?:结束了|完成了)[。]?")
ARRIVED = re.compile(r"(?:到达[：:][ \t]*|(?:你)?(?:已经|已)?(?:到达了?|到了))(图书馆|书店)[。]?")
NOTIFY_FIELDS = {"kind", "text", "t", "time", "from"}


def digest(parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def scope_for(state):
    bound = state.get("binding")
    key = state.get("key_hash")
    if (not isinstance(bound, dict) or not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key)
            or bound.get("group_id") != "" or bound.get("message_type") != "FriendMessage"
            or bound.get("umo") != f"{bound.get('platform_id')}:FriendMessage:{bound.get('sender_id')}"
            or bound.get("session_id") != bound.get("sender_id") or not bound.get("self_id")):
        return None
    return digest([bound, key])


def bound_ledger(state, now):
    scope = scope_for(state)
    if not scope:
        return None
    ledger = state.get("growth_actions")
    if isinstance(ledger, dict) and ledger.get("scope") == scope:
        return ledger
    return {"scope": scope, "since": int(now * 1000), "days": {}}


def activity(item):
    # Only system messages for this watch key count. Neither a user-supplied
    # action ID nor the text of a chat, a plan or a model-written diary is evidence.
    if item.get("from") is not None or item.keys() - NOTIFY_FIELDS:
        return None
    text = item.get("text")
    if not isinstance(text, str) or len(text) > 96:
        return None
    if item.get("kind") == "done" and (match := DONE.fullmatch(text)):
        return ACTIVITIES.get(match[1], "reading")
    if item.get("kind") == "arrive" and (match := ARRIVED.fullmatch(text)):
        return PLACES[match[1]]
    return None


def collect(state, items, now):
    ledger = state.get("growth_actions")
    if ledger is None:
        ledger = bound_ledger(state, now)
    if (not isinstance(ledger, dict) or ledger.get("scope") != scope_for(state)
            or type(ledger.get("since")) is not int or ledger["since"] <= 0 or not isinstance(ledger.get("days"), dict)):
        return ledger
    days = ledger["days"]
    for item in items:
        stamp = item.get("t")
        if type(stamp) is not int or not ledger["since"] <= stamp <= int((now + 5) * 1000):
            continue
        action = activity(item)
        if action is None:
            continue
        day = day_at(stamp / 1000)
        previous = days.get(day, {})
        if not isinstance(previous, dict) or action in previous:
            continue
        if days is ledger["days"]:
            days = dict(days)
        # One witnessed occurrence per activity per local day. A second poll,
        # receipt, or real repetition cannot inflate the same day's experience.
        days[day] = {**previous, action: stamp}
    return ledger if days is ledger["days"] else dict(ledger, days=days)


def public_view(state, now):
    scope = scope_for(state)
    if scope is None:
        return None
    ledger = state.get("growth_actions")
    if ledger is None:
        return {"scope": scope, "actions": []}
    if (not isinstance(ledger, dict) or ledger.get("scope") != scope or type(ledger.get("since")) is not int
            or ledger["since"] <= 0 or not isinstance(ledger.get("days"), dict)):
        raise RuntimeError("FishWorld activity journal is unavailable")
    rows = []
    for day, recorded in ledger["days"].items():
        if not isinstance(recorded, dict):
            raise RuntimeError("Invalid FishWorld activity journal entry")
        for action, stamp in recorded.items():
            if (action not in KINDS or type(stamp) is not int or not ledger["since"] <= stamp <= int((now + 5) * 1000)
                    or day_at(stamp / 1000) != day):
                raise RuntimeError("Invalid FishWorld activity journal entry")
            rows.append({"id": digest([scope, action, stamp]), "version": 1,
                         "at": stamp / 1000, "activity": action})
    return {"scope": scope, "actions": sorted(rows, key=lambda row: (row["at"], row["activity"]))}
