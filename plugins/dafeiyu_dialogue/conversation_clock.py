"""Attribute times to real QQ messages in the current private conversation."""
from collections import Counter
from datetime import datetime, timedelta
import re

from dafeiyu.memory.continuity import TZ
from dafeiyu.memory.content import content_text
from dafeiyu.memory.exchanges import forget_spec
from .prompt_cache import previous_reply


RELATIVE = re.compile(r'前天|昨[天晚夜儿]|今[天早晚儿]|明[天早晚儿]|后天|[待等]会|一会儿|刚才|刚刚|分钟后|小时后|[上下这本]周')
REMINDER = re.compile(r'\s*<system_reminder>(?:User ID:|Current datetime:)[^<>]*</system_reminder>\s*$')
SPEAKERS = {'本人': '对方', '鲸鲸': '听澜'}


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
            words = previous_reply(msg)
            speaker = '鲸鲸'
        else:
            continue
        if words and len(words) <= 700:
            lines.append((speaker, words))
    return Counter(lines)


def time_packet(sent, rows, visible, cutoff, current_id, prior_reply):
    current = datetime.fromtimestamp(sent, TZ)
    packet = {'本条发于': current.strftime('%Y-%m-%d %H:%M')}
    previous = []
    same_second = set()
    counts = Counter()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('text'), str):
            continue
        stamp, speaker = row.get('timestamp'), row.get('speaker')
        if (speaker not in SPEAKERS or type(stamp) not in (int, float) or not cutoff < stamp <= sent
                or not row.get('id') or str(row['id']) == current_id):
            continue
        counts[speaker, row['text']] += 1
        if stamp == sent:
            # QQ timestamps may have only second precision. Their order is unknown.
            same_second.add(speaker)
        else:
            previous.append(row)
    anchors = []
    dated = []
    recent_reply = False
    for row in sorted(previous, key=lambda row: row['timestamp']):
        speaker, words = row['speaker'], row['text']
        when = datetime.fromtimestamp(row['timestamp'], TZ)
        date_time = when.strftime('%Y-%m-%d %H:%M')
        packet[SPEAKERS[speaker] + '上条消息'] = {
            '发于': date_time, '距本条分钟': int((sent - row['timestamp']) // 60),
            '相隔自然日': (current.date() - when.date()).days,
        }
        if speaker == '鲸鲸':
            recent_reply = bool(prior_reply and words == prior_reply and sent - row['timestamp'] < 300)
        if visible[speaker, words] == counts[speaker, words] == 1:
            match = RELATIVE.search(words)
            start = max(0, match.start() - 16) if match else 0
            anchor = {'说话人': SPEAKERS[speaker], '发于': date_time, '原话片段': words[start:start+48]}
            if re.search('明[天早晚儿]', words):
                anchor['说话当天的次日'] = (when.date() + timedelta(days=1)).isoformat()
            if match:
                dated.append(len(anchors))
            anchors.append(anchor)
    for speaker in same_second:
        packet.pop(SPEAKERS[speaker] + '上条消息', None)
    if same_second:
        packet['同秒另有消息，先后未知'] = sorted(SPEAKERS[speaker] for speaker in same_second)
    if anchors:
        # Keep the last two visible lines and up to two older calendar references.
        recent = range(max(0, len(anchors)-2), len(anchors))
        earlier = [index for index in dated if index < recent.start]
        packet['近期原话时间'] = [anchors[index] for index in [*earlier[-2:], *recent]]
    return packet, recent_reply and '鲸鲸' not in same_second


async def private_clock(natural, event, turn, human, contexts, cutoff):
    sent = event.message_obj.raw_message.get('time')
    if (turn.is_group or event.get_extra('fishworld_wake_id') or event.get_extra('dafeiyu_semantic_forgetting')
            or forget_spec(human) or type(sent) not in (int, float) or not cutoff < sent <= turn.observed_at):
        return {}, False
    visible = displayed_lines(contexts)
    prior_reply = previous_reply(contexts[-1]) if contexts and isinstance(contexts[-1], dict) else ''
    key = (turn.origin, turn.message_id, sent, cutoff, visible, prior_reply)
    saved = event.get_extra('dafeiyu_clock_snapshot')
    if saved and saved[0] == key:
        return saved[1]
    reader = getattr(natural, 'read_chat_history', None)
    rows = await reader(event, timeout=1, limit=30, include_nontext=True) if reader and turn.message_id else []
    packet = time_packet(sent, rows, visible, max(cutoff, turn.observed_at - 30*86400), turn.message_id, prior_reply)
    # Keep only projected evidence and the native context it was matched against.
    event.set_extra('dafeiyu_clock_snapshot', (key, packet))
    return packet
