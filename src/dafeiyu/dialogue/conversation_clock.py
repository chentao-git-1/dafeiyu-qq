"""Attribute times to real QQ messages in the current private conversation."""
from collections import Counter
from datetime import datetime, timedelta
import re

from dafeiyu.memory.continuity import TZ
from dafeiyu.memory.content import content_text
from dafeiyu.memory.exchanges import forget_spec, terms
from dafeiyu.dialogue.bubbles import plan_bubbles
from dafeiyu.dialogue.prompt_cache import REMINDER, dialogue_tail, spoken_reply


CALENDAR = re.compile(r'前天|昨[天晚夜早儿]|今[天早晚夜儿]|明[天早晚儿]|后天')
DAY_OFFSET = {'前': -2, '昨': -1, '今': 0, '明': 1, '后': 2}
RELATIVE = re.compile(CALENDAR.pattern + r'|[待等]会|一会儿|刚才|刚刚|分钟后|小时后|[上下这本]周|上午|中午|下午|晚上')
REVISION = re.compile(r'改(?:到|在|成|为|明[早晚天]|今天|后天|下午|上午|晚上|周[一二三四五六日天])|改期|取消|不去了')
SPEAKERS = {'本人': '对方', '听澜': '听澜'}


def displayed_lines(contexts):
    """Only attach quotes that the normal, privacy-filtered history still contains."""
    lines = []
    for msg in (contexts or [])[-60:]:
        if not isinstance(msg, dict):
            continue
        if msg.get('role') == 'user':
            words = REMINDER.sub('', content_text(msg.get('content'))).strip()
            speaker = '本人'
        elif msg.get('role') == 'assistant':
            words = spoken_reply(msg)
            speaker = '听澜'
        else:
            continue
        if words and len(words) <= 700:
            lines.append((speaker, words))
    return Counter(lines)


def _sent_forms(words):
    """Only exact boundaries the normal QQ sender can produce."""
    yield (words,)
    if '\n' in words:
        yield plan_bubbles(words, True, casual=False)
    else:
        yield plan_bubbles(words, None, casual=True)
    yield plan_bubbles(words, True, casual=True)


def _confirmed_tail(sent, ordered, tail):
    """Walk back from the latest QQ row. Never skip a gap to find a match."""
    end = len(ordered)
    ids = Counter(str(row['id']) for row in ordered)
    for i, words in enumerate(tail):
        if not words or len(words) > 700:
            return tail[:i]
        speaker = '本人' if i % 2 else '听澜'
        forms = ((words,),) if i % 2 else _sent_forms(words)
        for parts in forms:
            if not parts or len(parts) > end:
                continue
            start = end - len(parts)
            block = ordered[start:end]
            if sent - block[0]['timestamp'] >= 300:
                continue
            if start and ordered[start-1]['timestamp'] == block[0]['timestamp']:
                # Never guess the order across a speaker or turn boundary.
                continue
            if all(row['speaker'] == speaker and ids[str(row['id'])] == 1
                   and row['text'] == part for row, part in zip(block, parts)):
                end = start
                break
        else:
            return tail[:i]
    return tail


def _clock_projection(sent, rows, visible, cutoff, current_id, tail, query):
    current = datetime.fromtimestamp(sent, TZ)
    packet = {'本条发于': current.strftime('%Y-%m-%d %H:%M')}
    previous = []
    same_second = set()
    counts = Counter()
    barrier = cutoff
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get('speaker') == '鲸鲸':
            row = dict(row, speaker='听澜')
        stamp, speaker = row.get('timestamp'), row.get('speaker')
        if (speaker not in SPEAKERS or type(stamp) not in (int, float) or not cutoff < stamp <= sent
                or str(row.get('id') or '') == current_id):
            continue
        if not row.get('id') or not isinstance(row.get('text'), str):
            # Never match a turn across an unidentifiable in-scope message.
            barrier = max(barrier, stamp)
            continue
        counts[speaker, row['text']] += 1
        if stamp == sent:
            # QQ timestamps may have only second precision. Their order is unknown.
            same_second.add(speaker)
        else:
            previous.append(row)
    anchors = []
    dated = []
    revisions = []
    ordered = sorted(previous, key=lambda row: row['timestamp'])
    for row in ordered:
        speaker, words = row['speaker'], row['text']
        when = datetime.fromtimestamp(row['timestamp'], TZ)
        date_time = when.strftime('%Y-%m-%d %H:%M')
        packet[SPEAKERS[speaker] + '上条消息'] = {
            '发于': date_time, '距本条分钟': int((sent - row['timestamp']) // 60),
            '相隔自然日': (current.date() - when.date()).days,
        }
        if visible[speaker, words] == counts[speaker, words] == 1:
            revision = REVISION.search(words)
            match = revision or RELATIVE.search(words)
            start = max(0, match.start() - 16) if match else 0
            anchor = {'说话人': SPEAKERS[speaker], '发于': date_time, '原话片段': words[start:start+48]}
            dates = {word: (when.date() + timedelta(days=DAY_OFFSET[word[0]])).isoformat()
                     for word in CALENDAR.findall(anchor['原话片段'])}
            if dates:
                anchor['日历词对应日期'] = dates
            if re.search('明[天早晚儿]', words):
                anchor['说话当天的次日'] = (when.date() + timedelta(days=1)).isoformat()
            if revision:
                revisions.append(len(anchors))
            if match:
                dated.append(len(anchors))
            anchors.append(anchor)
    for speaker in same_second:
        packet.pop(SPEAKERS[speaker] + '上条消息', None)
    if same_second:
        packet['同秒另有消息，先后未知'] = sorted(SPEAKERS[speaker] for speaker in same_second)
    if anchors:
        # Use the same four-quote budget for the topic, a later revision and immediate context.
        recent = range(max(0, len(anchors)-2), len(anchors))
        earlier = [index for index in dated if index < recent.start]
        keywords = terms(query)
        related = [i for i in earlier if keywords & terms(anchors[i]['原话片段'])]
        corrections = [i for i in revisions if i < recent.start]
        choices = dict.fromkeys([*related[-1:], *corrections[-1:], *reversed(earlier)])
        packet['近期原话时间'] = [anchors[i] for i in [*sorted(list(choices)[:2]), *recent]]
    eligible = [row for row in ordered if row['timestamp'] > barrier]
    return packet, _confirmed_tail(sent, eligible, tail) if tail and not same_second else ()


def time_packet(sent, rows, visible, cutoff, current_id, prior_reply, query=''):
    packet, confirmed = _clock_projection(sent, rows, visible, cutoff, current_id, (prior_reply,), query)
    return packet, bool(confirmed)


async def read_private_clock(natural, event, turn, human, contexts, cutoff):
    """Read the clock without publishing a partial result on the event or request."""
    sent = event.message_obj.raw_message.get('time')
    if (turn.is_group or event.get_extra('fishworld_wake_id') or event.get_extra('dafeiyu_semantic_forgetting')
            or forget_spec(human) or type(sent) not in (int, float) or not cutoff < sent <= turn.observed_at):
        return None
    visible = displayed_lines(contexts)
    tail = dialogue_tail(contexts or [])
    key = (turn.origin, turn.message_id, sent, cutoff, visible, tail, human)
    saved = event.get_extra('dafeiyu_clock_snapshot')
    if not saved or saved[0] != key:
        reader = getattr(natural, 'read_chat_history', None)
        rows = await reader(event, timeout=1, limit=30, include_nontext=True) if reader and turn.message_id else []
        packet, confirmed = _clock_projection(sent, rows, visible, max(cutoff, turn.observed_at - 30*86400),
                                              turn.message_id, tail, human)
        # Remember only a length in addition to the visible context, never raw QQ rows.
        saved = (key, (packet, bool(confirmed)), len(confirmed))
    return saved, tail[:saved[2]]


def apply_private_clock(event, request, result):
    if result is None or event.get_extra('dafeiyu_semantic_forgetting'):
        if request is not None:
            request._dafeiyu_recent_dialogue = ()
        return {}, False
    saved, tail = result
    event.set_extra('dafeiyu_clock_snapshot', saved)
    if request is not None:
        request._dafeiyu_recent_dialogue = tail
    return saved[1]


async def private_clock(natural, event, turn, human, contexts, cutoff, *, request=None):
    result = await read_private_clock(natural, event, turn, human, contexts, cutoff)
    return apply_private_clock(event, request, result)
