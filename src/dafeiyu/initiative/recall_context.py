"""Presentation of private history while composing an initiative. No delivery decisions."""
from datetime import date, datetime
import re

from dafeiyu.dialogue import owner_recall as archive
from dafeiyu.memory.owner_days import TZ, safe


# Count a manner of speaking, not the age of the underlying event. For example,
# someone can say "想起明天的约定" without drawing on the long-term archive.
_LOOK_BACK = re.compile(
    r"想起(?!床)|回想|回忆起|还记不记得|还记得.{0,8}(?:那|以前|当时|上回|上次|说过)|"
    r"(?:你|咱俩|我们)(?:之前|那天|上次|上回|以前|当时|曾经|那时候).{0,6}(?:说|提|问|聊|讲)|"
    r"(?:你|咱俩|我们)(?:说过|提过|聊过)的那")
_ASSOCIATION = re.compile(r"(?<!没)(?:想到|联想到|忽然觉得|突然觉得|忽然想|突然想|脑子里(?:冒出|闪过))")
_CONCRETE = {"照片", "读书", "奶茶", "咖啡", "猫咪", "狗狗", "听歌", "末班船", "画画", "酒店"}
_GENERAL = {"一起", "那个", "时候", "那天", "好像", "真的", "想起", "一下", "知道", "喜欢",
            "这样", "什么", "刚才", "开心", "觉得", "好看", "今天", "明天", "下次", "哈哈"}


def recent_style(history):
    """Only delivered initiatives count. A direct response may have been solicited."""
    count = mentions = transitions = 0
    latest = False
    for row in history:
        if row.source not in ("private_api", "fishworld", "voice") or not safe(row.text):
            continue
        count += 1
        if _LOOK_BACK.search(row.text):
            mentions += 1
            latest |= count == 1
        elif _ASSOCIATION.search(row.text):
            transitions += 1
        if count == 8:
            break
    if not mentions and transitions < 2:
        return {}
    style = {"最近主动分享次数":count, "其中用过回想语气":mentions, "最近一次也用过":latest}
    if transitions >= 2:
        style["另有几次用联想过渡"] = transitions
    return style


def _clock(timing, day):
    try:
        now = datetime.fromisoformat(timing.get("beijing_now", ""))
        if now.tzinfo is not None:
            return now.astimezone(TZ)
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        return datetime.combine(date.fromisoformat(day), datetime.min.time(), TZ)
    except (TypeError, ValueError):
        return None


def _date(row):
    stamp = row.get("recorded_at")
    try:
        if type(stamp) in (int, float) and stamp > 0:
            return archive.local(stamp).date()
        return date.fromisoformat(row.get("day", ""))
    except (OSError, TypeError, ValueError, OverflowError):
        return None


def _cues(text):
    # Respond to a concrete shared detail. Neither a generic feeling nor
    # the assistant's own previous recollection can supply the connection.
    words = archive.topics(text) - _GENERAL
    if "日记" in text:
        words.add("日记")
    for index in archive.token_groups(text):
        name = archive.CUES[index][0]
        if name in _CONCRETE:
            words.add(name)
    return words


def _anchors(candidates, recent, timing, now):
    current = (timing.get("world") or {}).get("current") or {}
    scene = ((timing.get("我的近况") or {}).get("此刻") or {})
    if not isinstance(current, dict):
        current = {}
    parts = [current.get("text"), scene.get("位置")]
    parts.extend(r.get("name") for r in current.get("activities") or () if isinstance(r, dict))
    parts.extend(r.get("活动") for r in scene.get("正在做") or () if isinstance(r, dict))
    if now:
        parts.extend(r.get("note") for r in candidates
                     if r.get("kind") == "world_activity" and _date(r) == now.date())
    world = _cues(" ".join(s for s in parts if isinstance(s, str)))
    # Use the latest actual input. A proposed topic is not a new event, and
    # previously sent prose is not evidence of what the owner just asked.
    latest = max((r for r in recent if type(r.get("recorded_at")) in (int,float)),
                 key=lambda r:r["recorded_at"], default={})
    words = latest.get("主人原话")
    # A question from 23:59 can still be the subject at 00:01.
    current_chat = now and latest and (_date(latest) == now.date()
                                       or 0 <= now.timestamp()-latest["recorded_at"] < archive.DAY)
    human = _cues(words) if current_chat and safe(words) else set()
    return human, world


def recent_cues(spoken):
    """Compare topic suggestions with both sides of a previously shared idea."""
    return _cues(" ".join(r[2] for r in spoken.get("最近说过", ())[:2]
                          if isinstance(r,(list,tuple)) and len(r)==3 and isinstance(r[2],str)))


def familiar_detail(candidate, words, cues):
    # An acknowledgement can identify a different exchange about the same
    # scene. Its old reply is a clue to familiarity, not a fact or a new event.
    reply = str(candidate.get("tinglan_reply") or "")
    shared = cues & _cues(words + " " + reply)
    return bool(archive.MINIMAL.fullmatch(words.strip()) or len(shared)>=2
                or any(len(k)>=3 for k in shared))


def for_author(candidates, recent, timing, day):
    """Return a full, stable partition of the model's choices. Preserve source records."""
    now = _clock(timing, day)
    human, world = _anchors(candidates, recent, timing, now)
    present, linked, background = [], [], []
    for original in candidates:
        if original.get("kind") != "conversation":
            present.append(original)
            continue
        row = dict(original)
        recorded = _date(original)
        if recorded and now and (when := archive.relative_day(recorded, now.date())):
            row["记录日"] = when
        if not original.get("recollection"):
            present.append(row)
            continue
        topic = _cues(str(original.get("evidence") or ""))
        if topic & human:
            row["话题交集"] = "爸爸刚聊的内容"
        elif topic & world:
            row["话题交集"] = "眼下的场景"
        (linked if "话题交集" in row else background).append(row)
    return present + linked + background
