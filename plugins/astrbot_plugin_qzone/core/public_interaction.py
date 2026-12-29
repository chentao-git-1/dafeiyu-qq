"""Public Qzone inputs and model decisions. No access to private conversations."""
from dataclasses import dataclass
from datetime import datetime
import re

from dafeiyu.dialogue.retrieval import json_object
from .diary import TZ

_MENTION = re.compile(r"@\{\s*uin\s*:\s*([0-9]{1,16})\s*(?:,[^{}]*)?\}")
_ADDRESSEE = re.compile(r"^\s*(?:回复\s*[:：]?\s*)?(@\{[^{}]*\})")


def _public_text(text, limit=1500):
    return _MENTION.sub("（提及）", text or "")[:limit]


def _beijing_time(stamp):
    if not stamp or stamp <= 0:
        return None
    try:
        return datetime.fromtimestamp(stamp, TZ).isoformat(timespec="minutes")
    except (ValueError, OverflowError, OSError):
        return None


def public_post(post):
    return {"post": _public_text(post.text), "forwarded": _public_text(post.rt_con),
            "posted_at": _beijing_time(post.create_time),
            "now": datetime.now(TZ).isoformat(timespec="minutes"),
            "image_count": len(post.images), "video_count": len(post.videos)}


def parent_of(post, comment):
    parents = [c for c in post.comments if c.parent_tid is None and c.tid == comment.parent_tid]
    return parents[0] if len(parents) == 1 and parents[0].uin else None


def _recipient(comment):
    """Return a verified ID, None for no explicit target, or 0 for a conflict."""
    target = getattr(comment, "reply_uin", None)
    prefix = _ADDRESSEE.match(comment.content)
    if prefix:
        marker = _MENTION.fullmatch(prefix[1])
        if not marker or (target is not None and target != int(marker[1])):
            return 0
        target = int(marker[1])
    elif re.match(r"^\s*(?:回复\s*[:：]?\s*)?@\{", comment.content):
        return 0
    return target


def addressed_to_self(post, comment):
    """Use the actual recipient, never a display name or an unrelated sibling."""
    target = _recipient(comment)
    if target is not None and target != post.uin:
        return False
    if comment.parent_tid is None:
        return True
    parent = parent_of(post, comment)
    if not comment.parent_tid or parent is None:
        return False
    if target is not None:
        return True
    # Unmarked subthreads can address a different participant. Only assume
    # a reply to our own root where there is no competing addressee.
    if parent.uin != post.uin or re.match(r"^\s*(?:回复\s*[:：]?\s*)?@", comment.content):
        return False
    return not any(c.parent_tid == parent.tid and c.uin not in (post.uin, comment.uin)
                   for c in post.comments)


def public_thread(post, comment):
    packet = public_post(post)
    packet["comment"] = _public_text(comment.content)
    packet["commented_at"] = _beijing_time(comment.create_time)
    recipient = _recipient(comment)
    if recipient and recipient == post.uin:
        packet["reply_to"] = "动态作者"
    if comment.parent_tid is not None:
        parent = parent_of(post, comment)
        if parent:
            packet["root_comment"] = {
                "by": "动态作者" if parent.uin == post.uin else
                      "留言者" if parent.uin == comment.uin else "另一位朋友",
                "text": _public_text(parent.content, 500),
            }
            earlier = [c for c in post.comments if c.parent_tid == parent.tid and
                       c.uin == post.uin and 0 < c.create_time < comment.create_time and
                       _recipient(c) == comment.uin]
            if earlier:
                latest = max(earlier, key=lambda c: c.create_time)
                packet["post_author_previous_reply"] = _public_text(latest.content, 500)
    return packet


def public_body(value):
    if not isinstance(value, str) or len(value.strip()) > 140 or "@{" in value:
        raise ValueError("Invalid public comment")
    return value.strip()


@dataclass(frozen=True)
class Reaction:
    action: str
    comment: str

    @classmethod
    def parse(cls, raw, allow_like):
        value = json_object(raw)
        if set(value) != {"action", "comment"}:
            raise ValueError("Invalid reaction fields")
        action = value["action"]
        allowed = ("skip", "comment", "like", "both") if allow_like else ("skip", "comment")
        body = public_body(value["comment"])
        if action not in allowed or bool(body) != (action in ("comment", "both")):
            raise ValueError("Invalid reaction")
        return cls(action, body)


@dataclass(frozen=True)
class ReplyChoice:
    public_reply: str
    consider_private: bool

    @classmethod
    def parse(cls, raw):
        value = json_object(raw)
        if set(value) != {"public_reply", "consider_private"} or type(value["consider_private"]) is not bool:
            raise ValueError("Invalid public reply decision")
        return cls(public_body(value["public_reply"]), value["consider_private"])
