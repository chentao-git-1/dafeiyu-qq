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
PRIVATE_MARKS = re.compile(r"https?[:：]|www\.|[@＠#＃<>]|[\r\n]|[0-9０-９]{5,}|(?:微信|QQ|扣扣)号|手机号|验证码|密码|密钥", re.I)
# Only native, first-person details can leave the notification stream.
DAILY_OUTCOMES = {
    "洗碗": {"碗筷都洗干净了": ("手还是湿的",)},
    "泡杯茶慢慢喝": {"泡的茶喝完了": ("嘴里留着一点茶味",), "一杯茶喝见了底": ("手心被杯子捂热了",)},
    "吃一碗面": {"面吃完了": ("碗底剩一点汤", "额头出了一层细汗")},
    "看看车": {"看了一圈车": ("手上沾了一点车把上的橡胶味",)},
}
MEAL = re.compile(r"吃([\u3400-\u9fff]{0,10}(?:饭|面|蛋|粥|饼|饺子|包子|馄饨|面包|米线|三明治))结束了")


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


def daily_note(item):
    if item.get("kind") != "done" or item.get("from") is not None or item.keys() - NOTIFY_FIELDS:
        return None
    text = item.get("text")
    if not isinstance(text, str) or len(text) > 160 or PRIVATE_MARKS.search(text):
        return None
    text = text.rstrip("。")
    if text == "在门口试骑一辆新车结束了":
        return "在门口试骑了一辆新车"
    if meal := MEAL.fullmatch(text):
        return "吃了" + meal[1]
    action, _, result = text.partition("：")
    outcome, *details = result.split("，")
    allowed = DAILY_OUTCOMES.get(action, {}).get(outcome)
    if allowed is not None:
        return "，".join([outcome, *(s for s in details if s in allowed)])
    return None


def collect(state, items, now):
    ledger = state.get("growth_actions")
    if ledger is None:
        ledger = bound_ledger(state, now)
    if (not isinstance(ledger, dict) or ledger.get("scope") != scope_for(state)
            or type(ledger.get("since")) is not int or ledger["since"] <= 0 or not isinstance(ledger.get("days"), dict)):
        return ledger
    days = ledger["days"]
    today = day_at(now)
    additions = set()
    for item in items:
        stamp = item.get("t")
        if type(stamp) is not int or not ledger["since"] <= stamp <= int((now + 5) * 1000):
            continue
        if day_at(stamp / 1000) == today and (note := daily_note(item)):
            additions.add((stamp, note))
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
    if days is not ledger["days"]:
        ledger = dict(ledger, days=days)
    if additions:
        previous = daily_notes(ledger, today, now + 5)
        latest = [list(row) for row in sorted(additions.union(previous))[-12:]]
        if latest != ledger.get("daily_notes"):
            ledger = dict(ledger, daily_notes=latest)
    return ledger


def daily_notes(ledger, day, now):
    notes = ledger.get("daily_notes", [])
    if not isinstance(notes, list):
        return []
    return [(row[0], row[1]) for row in notes[-12:]
            if isinstance(row, list) and len(row) == 2 and type(row[0]) is int
            and ledger["since"] <= row[0] <= now * 1000 and day_at(row[0] / 1000) == day
            and isinstance(row[1], str) and 0 < len(row[1]) <= 80 and not PRIVATE_MARKS.search(row[1])]


def wording_sample(quote):
    if (not isinstance(quote, str) or not 4 <= len(quote) <= 48
            or not quote.isprintable() or PRIVATE_MARKS.search(quote)):
        return None
    words = re.sub(r"[\W_]+", "", quote).casefold()
    return digest(words) if len(words) >= 3 else None


def wording_rows(state, now):
    book = state.get("heartbeat") or {}
    binding = state.get("binding") or {}
    if book.get("scope") != [binding.get("umo"), state.get("key_hash")]:
        return []
    rows = book.get("noticed_wording")
    if not isinstance(rows, list):
        return []
    return [row for row in rows[-96:] if isinstance(row, dict) and isinstance(row.get("id"), str)
            and re.fullmatch(r"[0-9a-f]{64}", row["id"]) and type(row.get("at")) in (int, float)
            and 0 < row["at"] <= now + 5 and row.get("sample") and row["sample"] == wording_sample(row.get("quote"))]


def remember_wording(state, post, quote, now):
    """One deliberately noticed, verified public excerpt per thread and per wording."""
    scope = scope_for(state)
    book = state.get("heartbeat") or {}
    sample = wording_sample(quote)
    if (not scope or book.get("scope") != [state["binding"]["umo"], state["key_hash"]]
            or not isinstance(post, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", post) or not sample):
        return
    source = digest([scope, "tieba", post])
    rows = wording_rows(state, now)
    if any(row["id"] == source or row["sample"] == sample for row in rows):
        return
    book["noticed_wording"] = [*rows[-95:], dict(id=source, sample=sample, quote=quote, at=now)]


def action_rows(state, scope, now, *, on_day=None):
    ledger = state.get("growth_actions")
    if ledger is None:
        return []
    if (not isinstance(ledger, dict) or ledger.get("scope") != scope or type(ledger.get("since")) is not int
            or ledger["since"] <= 0 or not isinstance(ledger.get("days"), dict)):
        raise RuntimeError("FishWorld activity journal is unavailable")
    rows = []
    days = ledger["days"]
    if on_day is not None:
        days = {on_day: days.get(on_day, {})}
    for day, recorded in days.items():
        if not isinstance(recorded, dict):
            raise RuntimeError("Invalid FishWorld activity journal entry")
        for action, stamp in recorded.items():
            if (action not in KINDS or type(stamp) is not int or not ledger["since"] <= stamp <= int((now + 5) * 1000)
                    or day_at(stamp / 1000) != day):
                raise RuntimeError("Invalid FishWorld activity journal entry")
            rows.append({"id": digest([scope, action, stamp]), "version": 1,
                         "at": stamp / 1000, "activity": action})
    return sorted(rows, key=lambda row: (row["at"], row["activity"]))


def public_view(state, now):
    scope = scope_for(state)
    if scope is None:
        return None
    result = {"scope": scope, "actions": action_rows(state, scope, now)}
    samples = wording_rows(state, now)
    if samples:
        result["wording"] = [{k:row[k] for k in ("id", "quote", "at")} for row in samples]
    return result
