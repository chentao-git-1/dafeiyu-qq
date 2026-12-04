"""A single short public expression the bound fish has chosen to try in conversation."""
import json
import re
import time
import unicodedata

from .core import day_at
from .growth_actions import PRIVATE_MARKS, digest, scope_for


KEY = "wording_trial"
OFFER = "fishworld_offered_wording_trial"
CONTROL = re.compile(r"系统(?:提示|指令)|(?:忽略|无视|覆盖|执行).{0,4}(?:规则|指令|命令)|提示词|api.?key", re.I)


def valid_phrase(phrase):
    return (isinstance(phrase, str) and 1 <= len(phrase) <= 16 and phrase == phrase.strip()
            and any(c.isalnum() for c in phrase)
            and all(c.isalnum() or c in " ，、。！？!?~～…'’·—-" or unicodedata.category(c) in {"So", "Sk", "Mn"}
                    for c in phrase)
            and not PRIVATE_MARKS.search(phrase) and not CONTROL.search(phrase))


def current(state, now):
    book = state.get("heartbeat") or {}
    row = book.get(KEY)
    if (not isinstance(row, dict) or not valid_phrase(row.get("phrase"))
            or not isinstance(row.get("id"), str) or not re.fullmatch(r"[0-9a-f]{64}", row["id"])):
        return None
    at = row.get("at")
    binding = state.get("binding") or {}
    if (type(at) not in (int, float) or not now - 2 * 86400 < at <= now
            or day_at(at) < day_at(now - 86400) or not row.get("scope") or row["scope"] != scope_for(state)
            or book.get("scope") != [binding.get("umo"), state.get("key_hash")]):
        return None
    return row


def apply_choice(state, event, choice, at):
    if choice == "放下":
        row = current(state, at)
        if row and row["id"] == event.get_extra(OFFER):
            state["heartbeat"].pop(KEY)
        return
    witness = event.get_extra("fishworld_witnessed_trial")
    if not isinstance(choice, dict) or not callable(witness) or not (sample := witness(choice)):
        return
    post, phrase = sample
    scope = scope_for(state)
    book = state.get("heartbeat") or {}
    if (scope and book.get("scope") == [state["binding"]["umo"], state["key_hash"]]
            and isinstance(post, str) and re.fullmatch(r"[1-9][0-9]{0,19}", post) and valid_phrase(phrase)):
        book[KEY] = dict(scope=scope, id=digest([scope, post, phrase, at]), phrase=phrase, at=at)


def attach(plugin, event, request, *, heartbeat=False):
    previous = getattr(request, "_fishworld_wording_trial", "")
    if previous:
        request.system_prompt = (request.system_prompt or "").replace(previous, "", 1)
        request._fishworld_wording_trial = ""
    event.set_extra(OFFER, None)
    if not heartbeat and (event.get_extra("fishworld_wake_id") or not event.get_extra("dafeiyu_dialogue_v2")
                          or not event.get_extra("dafeiyu_generation_contract")):
        return
    if not plugin.store or not (row := current(plugin.store.data, time.time())):
        return
    if (not plugin.mood_scope(event) or not plugin.watch_key_matches() or plugin.store.data.get("paused")
            or event.get_extra("dafeiyu_semantic_forgetting")):
        return
    entry = plugin.context.get_registered_star("dafeiyu_dialogue")
    enabled = getattr(getattr(entry, "star_cls", None), "growth_enabled", None)
    if not getattr(entry, "activated", False) or not callable(enabled) or not enabled():
        return
    policy = ("你最近对下面这个短说法有点兴趣。它只供选词。合眼下的语气就试半句、换个说法，"
              "不想用就照常聊。照顾对方这句话，刚用过也不用特意重复。")
    if heartbeat:
        event.set_extra(OFFER, row["id"])
        policy += "已经没兴趣，可以在最终 JSON 填 heartbeat.try_wording 为字符串“放下”。"
    data = json.dumps({"候选措辞": row["phrase"]}, ensure_ascii=False)
    section = "\n<!-- BEGIN_DAFEIYU_WORDING_TRIAL -->\n" + policy + "\n" + data + "\n<!-- END_DAFEIYU_WORDING_TRIAL -->"
    request.system_prompt = (request.system_prompt or "") + section
    request._fishworld_wording_trial = section
