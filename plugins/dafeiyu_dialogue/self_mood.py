"""Ground the character's feelings in the original QQ exchange or FishWorld receipt."""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import sqlite3
import time

from astrbot.api import logger
from dafeiyu.dialogue.bubbles import reply_text
from dafeiyu.dialogue.catalog import MemoryCatalog
from dafeiyu.dialogue.privacy_cache import privacy_cutoff
from dafeiyu.memory.interaction import SENSITIVE

TURN = "dafeiyu_self_mood_turn"
PROPOSAL = "dafeiyu_self_mood_proposal"
WORLD_KINDS = {"event": "鱼世界记录", "world_go": "出行回执", "world_do": "行动回执", "world_say": "发言回执", "world_update": "状态回执"}
BEIJING = timezone(timedelta(hours=8))
POSITIVE = "开心 愉快 轻快 安心 放松 感动 惊喜 满足 得意".split()
NEGATIVE = "紧张 低落 失落 委屈 烦躁 生气 扫兴".split()
SELF_REPORT = re.compile(r"(?:^|[，,])\s*我(?:现在|这会儿|其实|心里)?(?:有一点|有点儿?|有些|挺|好|真(?:的)?|很|特别)?("
                         + "|".join(POSITIVE + NEGATIVE + ["害羞", "别扭", "期待"]) + r")(?:了|的|呀|啊|呢)?\s*$")
NON_CURRENT = re.compile(r"[？?]|如果|要是|假如|假设|比如|举例|刚才|先前|以前|本来|那时候|当时|昨天|"
                         r"你(?:让我说|教我说)|(?:会|可以|试着|假装|跟着|重复)(?:这样|这么)?说|换句话说")


def mark(kind, value):
    return hashlib.sha256((kind + "\0" + value).encode()).hexdigest()[:24]


def fish_instance(plugin):
    meta = plugin.context.get_registered_star("astrbot_plugin_fishworld")
    return getattr(meta,"star_cls",None) if getattr(meta,"activated",False) else None


def chat_source(origin, actor, mid):
    return mark("chat", "\0".join((origin, str(actor), str(mid))))


def excerpt_digest(source, human, excerpt):
    # Editing the surrounding sentence can reverse the meaning of an unchanged excerpt.
    return mark("excerpt/" + source, human + "\0" + excerpt)


def read_chat_sources(root, origin, actor, private, message_ids):
    """Read only still-visible human messages, following the same privacy cutoff as the catalogue."""
    data = root / "plugin_data"
    cutoff = privacy_cutoff(data / "dafeiyu_dialogue/learning.db", origin)
    now = time.time()
    params = [origin, max(cutoff, now - 30*86400), now, *message_ids]
    placeholders = ",".join("?" for _ in message_ids)
    sql = f"SELECT qq,message_id,human FROM exchanges WHERE origin=? AND at BETWEEN ? AND ? AND message_id IN ({placeholders})"
    if private:
        sql += " AND qq=?"
        params.append(actor)
    rows = MemoryCatalog._read(data / "dafeiyu_natural_chat/interaction.db", sql, params)
    return {chat_source(origin, r["qq"], r["message_id"]): r["human"] for r in rows
            if isinstance(r["human"], str) and not SENSITIVE.search(r["human"])}


async def describe(plugin, event, view):
    feelings = view.get("feelings", [])
    ids = {f["cause"]["mid"] for f in feelings if f.get("cause", {}).get("kind") == "chat"}
    messages = {}
    if ids and not event.get_extra("fishworld_wake_id") and getattr(plugin, "root", None):
        try:
            messages = await asyncio.to_thread(read_chat_sources, plugin.root, event.unified_msg_origin,
                                               str(event.get_sender_id()), event.is_private_chat(), sorted(ids))
        except (OSError, sqlite3.Error, ValueError):
            pass
    details, available, evidence = [], {}, {}
    for f in feelings:
        info = {"感受": f["tone"], "强度": f["strength"]}
        cause = f.get("cause", {})
        kind = cause.get("kind")
        excerpt = ""
        label = ""
        if kind == "chat":
            human = messages.get(f["source"], "")
            excerpt = human[cause["start"]:cause["start"] + cause["size"]]
            if excerpt and excerpt_digest(f["source"], human, excerpt) == cause["digest"]:
                label = "本会话当时的原话"
        elif kind in WORLD_KINDS:
            label, excerpt = WORLD_KINDS[kind], cause["text"]
        # A confirmed private utterance can leave a feeling without storing its text.
        unquoted = ("source" in f and not cause and event.is_private_chat() and not event.get_extra("fishworld_wake_id"))
        if label or unquoted:
            key = f"f{len(details)+1}"
            available[key] = (f["source"], f["tone"])
            info["编号"] = key
            info["记录时间"] = datetime.fromtimestamp(f["at"], BEIJING).strftime("%m-%d %H:%M")
        if label:
            info[label] = excerpt
            evidence_id = "mood:" + key
            info["evidence_id"] = evidence_id
            evidence[evidence_id] = {"kind": "memory", "data": {
                "source": label, "excerpt": excerpt, "recorded_at": f["at"], "current_turn": False}}
        details.append(info)
    return details, available, evidence


async def validated_evidence(plugin, event, audience=""):
    """Re-open offered excerpts only for the original audience and still-bound character."""
    context = event.get_extra(TURN) or {}
    offered = context.get("evidence", {})
    if not offered or (audience and audience != event.unified_msg_origin):
        return {}
    fish = fish_instance(plugin)
    if (event.unified_msg_origin != context["origin"] or not fish
            or fish.mood_scope(event) != context["scope"]):
        raise ValueError("Mood evidence binding changed")
    _, _, current = await describe(plugin, event, context["offered_view"])
    if current != offered or fish_instance(plugin) is not fish or fish.mood_scope(event) != context["scope"]:
        raise ValueError("Mood evidence was withdrawn or corrected")
    # Keep the original f1/f2 keys even if the order of live strengths changed.
    # Omit already faded causes before review, and invalidate an in-flight
    # review if a cause it actually received subsequently disappeared.
    live=fish.read_self_mood(event,context["scope"])
    active={(f.get("source"),f.get("tone"),f.get("at")) for f in (live or {}).get("feelings",())}
    for i,f in enumerate(context["offered_view"].get("feelings",()),1):
        if (f.get("source"),f.get("tone"),f.get("at")) not in active:
            current.pop("mood:f"+str(i),None)
    if context.setdefault("reviewed_feelings",frozenset(current))!=frozenset(current):
        raise ValueError("Mood evidence changed during review")
    return current


async def prepare(plugin, event, human):
    fish = fish_instance(plugin)
    scope = fish.mood_scope(event) if hasattr(fish,"mood_scope") else None
    view = fish.read_self_mood(event,scope) if scope else None
    if view is None:
        return None
    message = event.message_obj
    message_id = str(getattr(message, "message_id", "") or "")
    sources, offered = {}, {}
    raw = getattr(message, "raw_message", None)
    stamp = raw.get("time") if isinstance(raw, dict) else getattr(raw, "time", None)
    if type(stamp) not in (int, float):
        stamp = getattr(message, "timestamp", None)
    human = "" if event.get_extra("fishworld_wake_id") else human.strip()
    identity = "\0".join((event.unified_msg_origin, str(event.get_sender_id()), message_id))
    if message_id and human and not human.startswith("/") and type(stamp) in (int, float):
        sources["chat"] = (chat_source(event.unified_msg_origin, event.get_sender_id(), message_id), stamp, human)
        offered["chat"] = "当前说话人的原话"
    verified_wake = (event.get_extra("fishworld_wake_id") and message_id.startswith("fishworld_")
                     and fish.follow_scope(event) and not event.get_extra("fishworld_manual_wake"))
    events = (event.get_extra("fishworld_mood_events", []) or []) if verified_wake else []
    for index, row in enumerate(events[:6], 1):
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", row["id"]) or type(row.get("received")) not in (int, float)
                or not isinstance(row.get("text"), str) or not row["text"].strip()):
            continue
        key = f"event{index}"
        sources[key] = (mark("world event", row["id"]), row["received"], row["text"])
        offered[key] = row["text"][:70]
    details, available, evidence = await describe(plugin, event, view) if message_id else ([], {}, {})
    if message_id:
        # Replayed notifications retain their own source ID even when a new
        # wake handles a different action alongside them.
        turn = mark("turn",identity)
        event.set_extra(TURN, {"scope": scope, "turn": turn, "sources": sources, "receipts": {}, "mid": message_id,
                               "available": available, "tone": view["tone"], "evidence": evidence,
                               "origin": event.unified_msg_origin, "offered_view": view})
    if verified_wake and events and message_id:
        from . import mood_links
        await mood_links.prepare_history(plugin,event)
    packet = {"听澜自己的心情": view["score"], "感受": details or view["tone"], "本轮来源": offered}
    if offered:
        packet["本轮选择"] = "这件事让你有了什么感受？在 self_mood.feelings 写下你的选择，心情如常填空数组。"
    if evidence:
        packet["往事引用类型"] = "memory"
    return packet


def record_action(event, name, args, text):
    context = event.get_extra(TURN)
    if (not context or not text or text.lstrip().lower().startswith(("[e_", "error:"))
            or re.search(r"没有执行|未执行|未发送|没有这个地点", text[:120]) or SENSITIVE.search(text)):
        return
    from .current_activity import FOOTER, clock_at
    now = time.time()
    lines = text.strip().splitlines()
    if not lines:
        return
    if name in ("world_go","world_do","world_update") and not lines[0].startswith(
            ("好的，","好的。","你买了","你付了","你花了","你打包了","你把",
             "你换","换上","开始","你吃","你喝","你洗","你睡","你穿","你做","已换","已完成","已更新","已经换")):
        return
    if name == "world_update":
        from dafeiyu.world.wardrobe import ACK, worn_item
        # Check the unabridged receipt before a quote can omit the actor or a failure.
        head = lines[0].strip()
        if (not isinstance(args.get("outfit"), str) or not args["outfit"].strip() or not worn_item(head)
                or re.search(r"失败|没成功|未成功|未完成|未生效|还没换好|分钟后换好", text)):
            return
        end = ACK.match(head).end()
        text = head[:end + 1] if head[end:].startswith(("。", "！", "!")) else head[:end]
        if len(text) > 64 or not text.isprintable():
            return
    if name=="world_say":
        from .handovers import SAY_RECEIPT
        if not SAY_RECEIPT.match(lines[0]) and not lines[0].startswith(("已说出","已发送","留言已送达")):
            return
    footer = FOOTER.fullmatch(lines[-1])
    stamp = clock_at(footer[1], now) if footer else None
    request_id = args.get("request_id") or args.get("requestId")
    if request_id:
        identity = str(request_id)
    else:
        # Identical acknowledgements with a native clock survive a redelivery.
        # Without one the evidence only identifies an operation within this turn.
        identity = json.dumps([stamp.isoformat() if stamp else context["turn"], args,
                               lines[:-1] if footer else lines], sort_keys=True, ensure_ascii=False)
    key = mark("action/" + name, identity)
    receipts = context["receipts"]
    if key in receipts:
        return
    slot = name + ":" + str(1 + sum(label.startswith(name + ":") for label in receipts.values()))
    receipts[key] = slot
    context["sources"][slot] = (key, min(now,stamp.timestamp()) if stamp else now, text[:1500])


def project_receipts(messages, request, marker):
    context = getattr(request, "_dafeiyu_mood_turn", None)
    if not context or not context.get("receipts"):
        return messages
    rows = [[slot, context["sources"][slot][2].splitlines()[0][:64]] for slot in context["receipts"].values()]
    body = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    note = "\n<!-- BEGIN_DAFEIYU_MOOD_RECEIPTS -->\n" + body + "\n<!-- END_DAFEIYU_MOOD_RECEIPTS -->"
    for i, msg in enumerate(messages):
        role = msg.get("role") if isinstance(msg, dict) else getattr(msg, "role", None)
        content = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", None)
        if role == "system" and isinstance(content, str) and marker in content:
            result = list(messages)
            result[i] = dict(msg, content=content+note) if isinstance(msg,dict) else msg.model_copy(update={"content":content+note})
            return result
    return messages


def _locate_excerpt(text, quote, max_len):
    if not isinstance(quote, str):
        return None
    cleaned = re.sub(r"(?:…+|\.{3,})$", "", quote.strip()).strip()
    if not 2 <= len(cleaned) <= max(max_len, 120):
        return None
    if not cleaned.isprintable():
        return None
    start = text.find(cleaned)
    if start >= 0:
        return start, text[start:start + min(len(cleaned), 64)]
    # FishWorld receipts often space numbers/units ("8 贝", "22 °C"); match ignoring whitespace
    # and recover the exact verbatim slice from the source receipt.
    compact = re.sub(r"\s+", "", cleaned)
    if len(compact) < 2:
        return None
    pattern = r"\s*".join(re.escape(ch) for ch in compact)
    match = re.search(pattern, text)
    if not match:
        return None
    verbatim = text[match.start():match.end()]
    return match.start(), verbatim[:64]


def grounded_change(context, choice, legacy):
    if not isinstance(choice, dict):
        return None
    key, quote = choice.get("source"), choice.get("quote")
    if isinstance(key, str) and key.startswith("tool:"):
        key = key[5:]
    source = context["sources"].get(key) if isinstance(key,str) else None
    if not source and isinstance(key, str) and key in ("event", "encounter", "world_do", "world_go", "world_say", "world_update"):
        prefix = key + (":" if key.startswith("world_") else "")
        matches = [(slot, s) for slot, s in context["sources"].items()
                   if slot.startswith(prefix) and slot[len(prefix):].isdigit()
                   and (quote is None or _locate_excerpt(s[2], quote, 100 if legacy else 64) is not None)]
        if len(matches) == 1:
            key, source = matches[0]
    if source and quote is None and not legacy:
        # A short private line can identify itself. Never guess a passage from a long message.
        if key == "chat" and len(source[2].strip()) > 64:
            return None
        quote = source[2] if key == "chat" else source[2].splitlines()[0][:64]
    if not source or SENSITIVE.search(source[2]):
        return None
    located = _locate_excerpt(source[2], quote, 100 if legacy else 64)
    if located is None:
        return None
    start, quote = located
    if not 2 <= len(quote.strip()) <= 64:
        return None
    delta = choice.get("delta")
    if type(delta) is not int or (legacy and delta == 0 and choice.get("tone") == context["tone"]):
        return None
    if key == "chat":
        cause = {"kind": "chat", "mid": context["mid"], "start": start, "size": len(quote),
                 "digest": excerpt_digest(source[0], source[2], quote)}
    elif key.startswith("world_update:"):
        # Keep the verified action even if the selected excerpt names only the garment.
        cause = {"kind": "world_update", "text": source[2]}
    else:
        cause = {"kind": "event" if key.startswith(("event","encounter")) else key.partition(":")[0], "text": quote}
    change = {"source": source[0], "at": source[1], "tone": choice.get("tone"), "delta": delta,
              "strength": choice.get("strength", max(1, abs(delta))), "cause": cause}
    settles, eases = choice.get("settles"), choice.get("eases")
    if isinstance(settles, str) and eases is None:
        change["settles"] = context["available"].get(settles)
    elif isinstance(eases, str) and settles is None:
        change["eases"] = context["available"].get(eases)
        change["remaining"] = choice.get("remaining")
    if "span" in choice:
        change["span"] = choice["span"]
    if key!="chat":
        # The city independently matches this source to the exact action
        # and admits only known non-text labels, after normal mood validation.
        for k in ("motive","outlook"):
            if isinstance(choice.get(k),str) and len(choice[k])<=12:change[k]=choice[k]
    return change


def outcome(plugin, event, status):
    if event.get_extra("dafeiyu_mood_outcome"):
        return
    event.set_extra("dafeiyu_mood_outcome", status)
    plugin.review_stats["mood_"+status] += 1
    logger.info("[self-mood] channel=%s result=%s", "world" if event.get_extra("fishworld_wake_id") else "qq", status)


def reported_feeling(plugin, event, context, spoken):
    """A direct first-person statement can attest to one feeling, without assigning a cause."""
    chat = context["sources"].get("chat")
    if (not spoken or not chat or event.get_extra("fishworld_wake_id") or not event.is_private_chat()
            or "我" not in spoken or SENSITIVE.search(chat[2]) or SENSITIVE.search(spoken)
            or re.search(r"[「」“”『』\"‘’]", spoken)
            or re.search(r"复述|照着说|重复|扮演|假装|跟我(?:说|念|读)|(?:请|只|就)回(?:答|复)?[：:「“]", chat[2])):
        return None
    fish = fish_instance(plugin)
    if not callable(getattr(fish, "follow_scope", None)) or fish.follow_scope(event) != context["scope"]:
        return None
    from dafeiyu.dialogue.qq_bonds import direct_evidence
    statements = set()
    for sentence in re.split(r"[。！!；;\n]",spoken):
        sentence=sentence.strip()
        if (not sentence or NON_CURRENT.search(sentence) or
                re.search(r"前几天|前两天|那天|上周|上次|一开始|过去|曾经|当初|之前|方才",sentence)):
            continue
        report=SELF_REPORT.search(sentence)
        if not direct_evidence(sentence,report[0] if report else sentence):continue
        if re.search(r"(?:我|现在|这会儿)(?:已经|早就|完全|真的|一点也)*"
                     r"(?:不(?:再)?(?:气|生气|难过|委屈|失落|开心|紧张|烦躁|低落)|没事|缓过来|平静下来)了",sentence):
            statements.clear()
        if report:
            if re.search(r"现在|这会儿",report[0]):statements.clear()
            statements.add(report[1])
    if len(statements) != 1:
        return None
    tone = statements.pop()
    return dict(source=mark("self report", chat[0]), at=chat[1], tone=tone, strength=2, span="短",
                delta=1 if tone in POSITIVE else -1 if tone in NEGATIVE else 0)


async def delivered(plugin, event):
    pending = event.get_extra("dafeiyu_pending_spoken_mood")
    if not pending or event.get_extra("dafeiyu_mood_outcome"):
        return
    context = event.get_extra(TURN)
    receipts = event.get_extra("dafeiyu_confirmed_delivery", []) or []
    actual = reply_text(receipts, event)
    if not actual:
        return
    # QQ may deliver the same words in several bubbles.
    if ("".join(actual.split()) != "".join(pending[0].split())
            or not event.get_extra("dafeiyu_generation_valid")
            or event.get_extra("dafeiyu_semantic_forgetting") or event.get_extra("dafeiyu_public_privacy")
            or event.unified_msg_origin != context["origin"]):
        return outcome(plugin, event, "withheld")
    epoch = event.get_extra("dafeiyu_context_epoch")
    if epoch is not None and plugin.feature("learning_v2"):
        try:
            current = await asyncio.to_thread(plugin.learning_store().context_epoch)
        except (OSError, sqlite3.Error):
            return outcome(plugin, event, "unavailable")
        if epoch != current:
            return outcome(plugin, event, "withheld")
    await write_changes(plugin, event, context, [pending[1]], 1)


async def commit(plugin, event, *, withheld=False, spoken=""):
    context = event.get_extra(TURN)
    proposal = event.get_extra(PROPOSAL)
    if not context or event.get_extra("dafeiyu_mood_outcome"):
        return
    if withheld:
        return outcome(plugin,event,"withheld")
    if proposal is None and not event.get_extra("dafeiyu_mood_field_present"):
        feeling = reported_feeling(plugin, event, context, spoken)
        if feeling:
            event.set_extra("dafeiyu_pending_spoken_mood", (spoken, feeling))
            return await delivered(plugin, event)
        return outcome(plugin,event,"omitted" if context["sources"] else "no_source")
    if not isinstance(proposal,dict):
        return outcome(plugin,event,"invalid")
    legacy = "feelings" not in proposal
    choices = [proposal] if legacy else proposal["feelings"]
    if not legacy and choices == []:
        return outcome(plugin,event,"unchanged")
    if not isinstance(choices, list) or not 1 <= len(choices) <= 3:
        return outcome(plugin,event,"invalid")
    changes = [change for item in choices if (change := grounded_change(context, item, legacy)) is not None]
    await write_changes(plugin, event, context, changes, len(choices))


async def write_changes(plugin, event, context, changes, proposed):
    try:
        write = getattr(fish_instance(plugin), "update_feelings", None)
        if not changes:
            return outcome(plugin,event,"unmatched")
        if not write:
            return outcome(plugin,event,"unavailable")
        saved = await write(event, context["scope"], context["turn"], changes)
        if saved:
            count=event.get_extra("dafeiyu_mood_accepted",len(changes))
            outcome(plugin,event,"partial" if count<proposed else "updated")
        else:
            outcome(plugin,event,event.get_extra("dafeiyu_mood_write_result","rejected"))
    except Exception as error:
        # Optional state should never replace an already valid QQ reply on write failure.
        logger.warning("Self mood update unavailable (%s)", type(error).__name__)
        outcome(plugin,event,"unavailable")
