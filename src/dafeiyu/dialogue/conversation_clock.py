"""Attribute times to real QQ messages in the current private conversation."""
from collections import Counter
from datetime import datetime, timedelta
import re

from dafeiyu.memory.continuity import TZ
from dafeiyu.memory.content import content_text
from dafeiyu.memory.exchanges import forget_spec, terms
from dafeiyu.dialogue.prompt_cache import previous_reply


CALENDAR = re.compile(r'前天|昨[天晚夜早儿]|今[天早晚夜儿]|明[天早晚儿]|后天')
DAY_OFFSET = {'前': -2, '昨': -1, '今': 0, '明': 1, '后': 2}
RELATIVE = re.compile(CALENDAR.pattern + r'|[待等]会|一会儿|刚才|刚刚|分钟后|小时后|[上下这本]周|上午|中午|下午|晚上')
REVISION = re.compile(r'改(?:到|在|成|为|明[早晚天]|今天|后天|下午|上午|晚上|周[一二三四五六日天])|改期|取消|不去了')
REMINDER = re.compile(r'\s*<system_reminder>(?:User ID:|Current datetime:)[^<>]*</system_reminder>\s*$')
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
            words = previous_reply(msg)
            speaker = '听澜'
        else:
            continue
        if words and len(words) <= 700:
            lines.append((speaker, words))
    return Counter(lines)


def time_packet(sent, rows, visible, cutoff, current_id, prior_reply, query=''):
    current = datetime.fromtimestamp(sent, TZ)
    packet = {'本条发于': current.strftime('%Y-%m-%d %H:%M')}
    previous = []
    same_second = set()
    counts = Counter()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('text'), str):
            continue
        if row.get('speaker') == '鲸鲸':
            row = dict(row, speaker='听澜')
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
    revisions = []
    recent_reply = False
    for row in sorted(previous, key=lambda row: row['timestamp']):
        speaker, words = row['speaker'], row['text']
        when = datetime.fromtimestamp(row['timestamp'], TZ)
        date_time = when.strftime('%Y-%m-%d %H:%M')
        packet[SPEAKERS[speaker] + '上条消息'] = {
            '发于': date_time, '距本条分钟': int((sent - row['timestamp']) // 60),
            '相隔自然日': (current.date() - when.date()).days,
        }
        if speaker == '听澜':
            recent_reply = bool(prior_reply and words == prior_reply and sent - row['timestamp'] < 300)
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
    return packet, recent_reply and '听澜' not in same_second


async def private_clock(natural, event, turn, human, contexts, cutoff):
    sent = event.message_obj.raw_message.get('time')
    if (turn.is_group or event.get_extra('fishworld_wake_id') or event.get_extra('dafeiyu_semantic_forgetting')
            or forget_spec(human) or type(sent) not in (int, float) or not cutoff < sent <= turn.observed_at):
        return {}, False
    visible = displayed_lines(contexts)
    prior_reply = previous_reply(contexts[-1]) if contexts and isinstance(contexts[-1], dict) else ''
    key = (turn.origin, turn.message_id, sent, cutoff, visible, prior_reply, human)
    saved = event.get_extra('dafeiyu_clock_snapshot')
    if saved and saved[0] == key:
        return saved[1]
    reader = getattr(natural, 'read_chat_history', None)
    rows = await reader(event, timeout=1, limit=30, include_nontext=True) if reader and turn.message_id else []
    packet = time_packet(sent, rows, visible, max(cutoff, turn.observed_at - 30*86400), turn.message_id, prior_reply, human)
    # Keep only projected evidence and the native context it was matched against.
    event.set_extra('dafeiyu_clock_snapshot', (key, packet))
    return packet
