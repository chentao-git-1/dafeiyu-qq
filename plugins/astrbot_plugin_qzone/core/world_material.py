"""Public, dated FishWorld activity for the bot's own Qzone posts."""
import asyncio
import json
import re
from datetime import datetime

from astrbot.api import logger
from astrbot.core.agent.run_context import ContextWrapper

from .diary import TZ
from .generation_error import PostGenerationError


TIMED_LINE = re.compile(r'^([01]\d|2[0-3]):([0-5]\d)\s+(.+)$')
NEXT_PAGE = re.compile(r'(?m)^——\s*更早的[：:]\s*before=([\w.-]{1,24})\s*$')
PUBLIC_PREFIXES = (
    '开始：', '开始做饭：', '做好了：', '完成：', '结束：', '换了衣服：', '换上了',
    '买了', '卖了', '洗碗：', '收获了', '种下了', '钓到了', '下班了：',
    '出发：', '改主意了，', '到达：', '下楼到了', '回到家', '拐进', '走在', '事件：',
)
PRIVATE_TEXT = re.compile(
    r'#\s*\d+|https?://|(?:sk-|fwr?_)[A-Za-z0-9_-]{8,}|'
    r'私信|私聊|留言|好友申请|好友消息|给你发|发给|说[：:]|对话[：:]|聊天[：:]|短信|邮箱|验证码|'
    r'(?<!\d)1[3-9]\d{9}(?!\d)|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|家做客|串门|家门口|按.{0,24}门铃'
)


def public_timeline(lines, cutoff):
    """Project server-written activities and their outcomes, retaining their times and order."""
    if not isinstance(lines, list):
        return []
    starts = set()
    entries = []
    for line in lines:
        match = TIMED_LINE.fullmatch(line.strip()) if isinstance(line, str) else None
        if not match:
            continue
        stamp = f'{match[1]}:{match[2]}'
        detail = match[3].strip()
        if stamp > cutoff or PRIVATE_TEXT.search(detail):
            continue
        head, _, value = detail.partition('：')
        transit = head.startswith('在 ') and ('路上，下一站' in head or head.endswith('路上'))
        if transit and '，下一站' in head:
            # The announced next stop is not the location of later passenger events.
            detail = head.partition('，下一站')[0] + ('：' + value if value else '')
        if detail.startswith('开始：'):
            starts.add(value.split('（', 1)[0].strip())
        if detail.startswith(PUBLIC_PREFIXES) or head in starts or transit:
            entries.append(f'{stamp}  {detail[:180]}')
    return list(dict.fromkeys(entries))[-36:]


async def world_material(context, snapshot_path, now):
    local = datetime.fromtimestamp(now, TZ)
    day, cutoff = local.date().isoformat(), local.strftime('%H:%M')
    pages = []
    try:
        manager = context.get_llm_tool_manager() if context is not None else None
        tool = manager.get_func('world_history') if manager is not None else None
        if tool is not None and tool.active and getattr(tool, 'mcp_server_name', None) == 'fish-world':
            args = {'date': day, 'limit': 30}
            cursors = set()
            for _ in range(3):
                result = await asyncio.wait_for(
                    tool.call(ContextWrapper(context=None, tool_call_timeout=5), **args),
                    timeout=6,
                )
                if result.isError:
                    break
                text = '\n'.join(part.text for part in result.content if part.type == 'text')
                pages.insert(0, text.splitlines())
                cursor = NEXT_PAGE.search(text)
                if not cursor or cursor[1] in cursors:
                    break
                args['before'] = cursor[1]
                cursors.add(cursor[1])
    except Exception as error:
        logger.warning('Qzone FishWorld history read failed (%s)', type(error).__name__)

    entries = public_timeline([line for page in pages for line in page], cutoff)
    if entries:
        return {'date': day, 'source': 'world_history', 'timeline': entries}

    # The mounted evening snapshot is written independently of AstrBot.
    try:
        snapshot = json.loads(snapshot_path.read_text(encoding='utf-8-sig'))
        if (isinstance(snapshot, dict) and snapshot.get('date') == day
                and snapshot.get('history_date') == day):
            lines = public_timeline(snapshot.get('timeline'), cutoff)
            if lines:
                return {'date': day, 'source': 'world_day', 'timeline': lines}
    except (OSError, ValueError):
        pass
    raise PostGenerationError('fishworld_history_unavailable')
