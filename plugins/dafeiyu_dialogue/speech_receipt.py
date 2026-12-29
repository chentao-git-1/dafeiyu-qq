"""Verify an owner's QQ account of a new FishWorld utterance against this turn's sends."""
from dataclasses import dataclass
from dafeiyu.dialogue.free_expression import fact
import re

from .handovers import SAY_RECEIPT
from .peer_language import render
from .world_activity import raw_text


PEER = re.compile(r"([^#\s]{0,30})#(\d{1,12})")
KNOWN_REFUSAL = re.compile(r"^\[E_(?:RULE|UNKNOWN|FORMAT|RATE|QUOTA|AUTH|SUSPENDED)\]")
LOCAL = "dafeiyu_local_action_notice"


@dataclass
class Attempt:
    peer: str
    name: str
    words: str
    outcome: str = "pending"
    # The framework ordinarily passes the same argument dictionary to both
    # hooks. Identity distinguishes concurrent identical sends if it does.
    call: object = None


def attempt(args):
    if not isinstance(args, dict):
        return None
    peer = PEER.fullmatch(str(args.get("fish") or ""))
    words = args.get("text")
    if peer and isinstance(words, str) and words.strip():
        return Attempt(peer[2], peer[1], render(words).strip(), call=args)
    return None


def begin(turn, args):
    if not turn.get("auto") and (row := attempt(args)):
        turn.setdefault("speech_receipts", []).append(row)


def finish(turn, args, result):
    row = attempt(args)
    if turn.get("auto") or not row:
        return
    rows = turn.setdefault("speech_receipts", [])
    pending = [a for a in rows if a.outcome == "pending" and (a.peer, a.words) == (row.peer, row.words)]
    if pending:
        row = next((a for a in pending if a.call is args), pending[0])
    else:
        rows.append(row)
    row.call = None
    text = raw_text(result).lstrip()
    first = text.splitlines()[0] if text else ""
    meta = (result.get("_meta", result.get("meta")) if isinstance(result, dict) else getattr(result, "meta", None)) or {}
    error = result.get("isError", False) if isinstance(result, dict) else getattr(result, "isError", False)
    if isinstance(meta, dict) and meta.get(LOCAL):
        row.outcome = "unknown" if "可能已送出" in first else "skipped"
    elif KNOWN_REFUSAL.match(first):
        row.outcome = "skipped"
    elif not error and (SAY_RECEIPT.match(first) or first.startswith("已说出。")):
        row.outcome = "sent"
    else:
        # Transport errors and unfamiliar replies do not establish delivery or non-delivery.
        row.outcome = "unknown"


# Split QQ prose on clause boundaries, retaining quoted speech and punctuation.
TOKEN = re.compile(r'(?:“[^”]*(?:”|$)|「[^」]*(?:」|$)|『[^』]*(?:』|$)|"[^"]*(?:"|$)|[^，,。！？!?；;\n“「『"])+[，,。！？!?；;\n]*|[，,。！？!?；;\n]+')
TAIL = "，,。！？!?；;\n"
PARTICLE = "了呢啦呀啊哦吧"
LEAD = r"(?P<time>刚才|刚刚|刚|已经|方才)?"
TO = r"(?P<target>[^#\s，,。！？!?；;：“”「」『』]{1,20}?(?:#\d{1,12})?|#\d{1,12})"
VERBS = r"(?:说(?:过|了)?(?:一声|一句|一遍|声)?|聊了|讲(?:过|了)?|提了(?:一句)?|发(?:过|了)?(?:一条|个|条)?(?:消息|留言)(?:说)?|回(?:了|复了)(?:一句|消息)?)"
CLAIM = re.compile(r"^(?:我)?" + LEAD + r"(?:(?:跟|和|给|对|向)" + TO + r"(?:刚刚?|已经)?" + VERBS
                   + r"|(?:告诉|通知|提醒|问(?:过|了)|发(?:了|过)?(?:消息|留言)给)(?:过|了)?(?P<after>.+?))(?P<rest>.*)$")
HEDGED = re.compile(r"昨天|前天|上次|先前|以前|之前|如果|假如|比如|要是|我想|我会|我得|我打算|准备|记不清|没说|没发")
SPOKEN_SUFFIX = re.compile(r"^(?:过)?(?:了)?(?:一声|一句)?(?:啦|了|呢|呀)?[：: ]*")
ASKED_TO_SPEAK = re.compile(r"转告|传话|带(?:句|个)?话|捎(?:个|句)?话|告诉|通知|留言|消息|回复|"
                            r"(?:跟|和|给|对|向).{1,22}?(?:说|问|讲|提|回|发|聊)|(?:说|问|发|回)(?:了吗|了没|过没)|说一声")
MOVEMENT = re.compile(r"^(?:\d{1,2}[:：]\d{2}\s*)?(?:我俩|我们|我|已经|刚刚?|正|人|现在|这会儿|早就)*"
                      r"(?:从.{1,25}?出发|出发了|上路了|动身了|在去.{1,24}?的路上|往.{1,20}走着|正往.{1,20}走)")


def form(words):
    words = re.sub(r'[\s，,。！？!?；;：:“”「」『』"‘’]+', "", words).rstrip(PARTICLE)
    words = re.sub(r"^(?:我们俩|我们|我俩|我)(?!不|没)", "", words)
    if re.fullmatch(r"(?:现在|这会儿|这)(?:就)?(?:走|出发)", words):
        return "现在就走"
    return words


def same_words(claim, actual):
    core = form(claim)
    return not core or any(core == form(part) for part in [actual, *re.split(r"[，,。！？!?；;\n]", actual)])


def target_ids(target, turn, labels, rows):
    if target in ("她", "他", "对方"):
        context = ((turn.get("companion") or {}).get("data") or {}).get("正在聊的鱼友", "")
        if peer := PEER.fullmatch(context):
            return {peer[2]}
        for source in (turn.get("human", ""), turn.get("previous", "")):
            numbers = set(re.findall(r"#(\d{1,12})(?!\d)", source))
            found = {ident for name, ident in labels if name and name in source} | numbers
            if found:
                return found
        return {r.peer for r in rows}
    if peer := PEER.fullmatch(target):
        return {peer[2]}
    return {ident for name, ident in labels if name and target == name}


def wording(turn, draft, contacts=()):
    rows = turn.get("speech_receipts", [])
    if not draft or turn.get("auto") or not (rows or turn.get("speech_check_movement")):
        return draft
    labels = {(m[1], m[2]) for label in contacts if isinstance(label, str) and (m := PEER.fullmatch(label))}
    labels.update((r.name, r.peer) for r in rows)
    chunks = TOKEN.findall(draft)
    changed = False
    # A verified move can carry the answer by itself when the owner asked her
    # to go. A request to relay words still deserves the actual delivery outcome.
    move_answers = (turn.get("speech_check_movement") and not ASKED_TO_SPEAK.search(turn.get("human", ""))
                    and any(MOVEMENT.search(c.strip()) for c in chunks))
    for index, original in enumerate(chunks):
        literal = original.strip().rstrip(TAIL).strip()
        if original.rstrip().endswith(("?", "？")) or literal.endswith(("吗", "没")):
            continue
        match = CLAIM.fullmatch(literal)
        if not match or not (match["time"] or rows):
            continue
        # A comma following a condition, a quotation attribution or an older
        # time can change the meaning of an otherwise affirmative clause.
        if index and chunks[index-1].rstrip().endswith(("，", ",")):
            prior = chunks[index-1].rstrip(TAIL).strip()
            if HEDGED.search(prior) or re.search(r"(?:[你他她]说|写道|有人问我)$", prior):
                continue
        target = match["target"] or match["after"]
        content = match["rest"]
        if match["after"]:
            tail = match["after"] + content
            choices = {"她", "他", "对方"}
            choices.update(name for name, ident in labels if name)
            choices.update("#"+ident for name, ident in labels)
            choices.update(name+"#"+ident for name, ident in labels if name)
            target = max((q for q in choices if tail.startswith(q)), key=len, default="")
            content = tail[len(target):]
        if target in ("你", "你们", "自己") or not target:
            continue
        ids = target_ids(target, turn, labels, rows)
        pronoun = target in ("她", "他", "对方")
        if not ids and not pronoun:
            continue  # e.g. “我刚跟我妈说” refers to a different conversation.
        rest = SPOKEN_SUFFIX.sub("", content, count=1)
        if rest.startswith(("的", "话", "的话", "不代表", "之前", "完再", "一下就", "一声再")):
            continue
        # Bare “我跟她说” may be an intention and “跟她说过” may refer to yesterday.
        if not match["time"] and not (literal.endswith("了") or re.search(r"说了|告诉了|通知了|发了|回了|讲了|提醒了|聊了|问了",literal)):
            continue
        if re.search(r"(?:说|告诉|发消息给|问)(?:之前|以后|的时候|了再)|还得说|还没说",literal):
            continue
        quoted_next = (not rest and index+1 < len(chunks) and chunks[index+1].lstrip().startswith(("“", "「", "『", '"')))
        if quoted_next:
            rest = chunks[index+1].strip().rstrip(TAIL)
        relevant = [r for r in rows if r.peer in ids]
        matched = [r for r in relevant if same_words(rest, r.words)]
        if len(ids) == 1 and any(r.outcome == "sent" for r in matched):
            continue
        changed = True
        unknown = any(r.outcome in ("pending", "unknown") for r in (matched or relevant))
        if move_answers:
            correction = ""
        elif len(ids) == 1 and not unknown and relevant and all(r.outcome == "skipped" for r in (matched or relevant)):
            correction = fact("消息发送","发送没有成功",mode="未完成")
        elif len(ids) == 1 and relevant and any(r.outcome == "sent" for r in relevant) and not matched:
            correction = fact("消息发送",target+" 已发送，未证明对方回复",target,mode="已确认")
        else:
            correction = fact("消息发送","送达情况不明",mode="未核实")
        if not correction and index and chunks[index-1].rstrip().endswith(("，", ",")) and "\n" in original:
            chunks[index-1] = chunks[index-1].rstrip().rstrip("，,") + "。"
        chunks[index] = original[:len(original)-len(original.lstrip())] + correction + ("\n" if original.endswith("\n") else "")
        if quoted_next:
            chunks[index+1] = ""
    return "".join(chunks).strip() if changed else draft
