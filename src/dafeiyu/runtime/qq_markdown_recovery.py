"""Recheck streamed QQ Markdown after a confirmed reply, outside the turn.

No event, message history or reply body is kept in the queue. The writer must
recheck the current privacy barrier and update only the exact confirmed pair
whose stored input still equals `before`. Never insert or replay a missing turn.
"""
import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
import contextvars
from dataclasses import dataclass, replace
import re
import time

from dafeiyu.memory.exchanges import explicit_all, forget_request
from dafeiyu.memory.interaction import SENSITIVE
from dafeiyu.memory.state import forbidden
from .flow import private_message
from .outbound import BOT, PREFIX
from .qq_markdown import extract_markdown


@dataclass(frozen=True, slots=True, repr=False)
class Recovery:
    owner: str
    origin: str
    mid: str
    at: int | float
    before: str
    after: str


def _allowed(text):
    # Reuse the exchange storage boundary. Prose, punctuation and command-like
    # text stay inert: this module never re-enters the message dispatcher.
    return (isinstance(text, str) and 0 < len(text) <= 1200 and text.strip()
            and not SENSITIVE.search(text) and '\x60\x60\x60' not in text and not forbidden(text)
            and all(forget_request(line) is None and not explicit_all(line) for line in text.splitlines()))


def _first_mirrored(parsed):
    # Legacy representation appends the non-empty mirror to the first segment.
    # Subsequent stream chunks frequently arrive as standalone Markdown.
    return parsed.confirmed and parsed.first_legacy != parsed.first.strip()


def _matches(row, item):
    if not isinstance(row, Mapping):
        return False
    sender = row.get('sender')
    return (isinstance(sender, Mapping)
            and row.get('post_type', 'message') == 'message'
            and row.get('message_type') == 'private' and not row.get('group_id')
            and str(row.get('self_id')) == BOT
            and str(row.get('user_id')) == str(sender.get('user_id')) == item.owner
            and str(row.get('peer_id', item.owner)) == item.owner
            and str(row.get('target_id', BOT)) == BOT
            and str(row.get('message_id')) == item.mid
            and type(row.get('time')) in (int, float) and row['time'] == item.at)


def _snapshot(event, stored):
    if (event.get_platform_id() != 'dafeiyu-qq' or event.get_platform_name() != 'aiocqhttp'
            or not event.is_private_chat() or event.get_group_id() or not private_message(event)
            or event.get_extra('dafeiyu_semantic_forgetting') or event.get_extra('handlers_parsed_params')
            or event.get_extra('dafeiyu_privacy_action') not in (None, 'none')
            or event.get_extra('dafeiyu_native_followups')
            or event.get_extra('dafeiyu_generation_contract') and not event.get_extra('dafeiyu_generation_valid')):
        return None
    receipts = event.get_extra('dafeiyu_confirmed_delivery') or ()
    if not any(isinstance(r, dict) and r.get('kind') == 'reply'
               and isinstance(r.get('text'), str) and r['text'].strip() for r in receipts):
        return None
    raw = event.message_obj.raw_message
    owner, mid, at = str(event.get_sender_id()), str(event.message_obj.message_id), raw.get('time')
    if (not re.fullmatch(r'[1-9][0-9]{4,11}', owner) or owner == BOT
            or event.unified_msg_origin != PREFIX + owner
            or not re.fullmatch(r'-?[1-9][0-9]{0,23}', mid)
            or type(at) not in (int, float) or not 1e9 < at <= time.time() + 5):
        return None
    parsed = extract_markdown(raw.get('message'))
    if not parsed or not _first_mirrored(parsed):
        return None
    # The incoming message may be a prefix, but the stored value must account
    # for the whole incoming packet. A coalesced burst belongs to several IDs.
    prefix = parsed.text.strip()
    if stored not in (prefix, parsed.legacy) or not _allowed(stored) or not _allowed(prefix):
        return None
    item = Recovery(owner, event.unified_msg_origin, mid, at, stored, prefix)
    return item if _matches(raw, item) else None


class MarkdownRecovery:
    """Bounded per-message jobs. No live turn context or background workers at idle."""

    def __init__(self, write: Callable[[Recovery], Awaitable[bool]]):
        self._write = write
        self._tasks = {}
        self._recent = deque(maxlen=128)
        self._slots = asyncio.Semaphore(2)
        self._closed = False

    def submit(self, event, stored_human: str) -> bool:
        """Call only after the normal confirmed exchange was saved."""
        if self._closed or len(self._tasks) >= 12:
            return False
        try:
            item = _snapshot(event, stored_human)
            if not item or not callable(getattr(event.bot, 'call_action', None)):
                return False
            key = (item.origin, item.mid, item.at)
            if key in self._tasks or key in self._recent:
                return False
            loop = asyncio.get_running_loop()
            task = loop.create_task(self._run(event.bot, item), context=contextvars.Context())
            self._tasks[key] = task
            self._recent.append(key)
            task.add_done_callback(lambda _: self._tasks.pop(key, None), context=contextvars.Context())
            return True
        except (AttributeError, KeyError, TypeError, ValueError, RuntimeError):
            return False

    async def _read(self, bot, item, *, history=False):
        try:
            async with asyncio.timeout(2), self._slots:
                if history:
                    result = await bot.call_action('get_friend_msg_history', user_id=int(item.owner),
                                                   self_id=int(BOT), count=10)
                else:
                    result = await bot.call_action('get_msg', message_id=int(item.mid), self_id=int(BOT))
        except Exception:
            # Adapter errors can include private request/response text.
            return None
        if (not isinstance(result, Mapping) or result.get('retcode', 0) != 0
                or result.get('status', 'ok') != 'ok'):
            return None
        row = result.get('data', result)
        if not isinstance(row, Mapping) or not row:
            return None
        if history:
            rows = row.get('messages')
            if not isinstance(rows, list) or len(rows) > 10:
                return None
            matches = [r for r in rows if isinstance(r, Mapping) and str(r.get('message_id')) == item.mid]
            if len(matches) != 1:
                return None
            row = matches[0]
        if not _matches(row, item):
            raise ValueError('Unverified private message')
        parsed = extract_markdown(row.get('message') or row.get('raw_message'))
        if not parsed or (parsed.confirmed and not _first_mirrored(parsed)):
            raise ValueError('Ambiguous message')
        text = parsed.text.strip()
        if not text.startswith(item.after) or not _allowed(text):
            raise ValueError('Changed or excluded message')
        return text

    async def _run(self, bot, item):
        try:
            async with asyncio.timeout(14):
                await asyncio.sleep(3)
                first = await self._read(bot, item)
                if first is None or first == item.after:
                    # One peer-scoped history read can refresh NapCat's ID cache.
                    await asyncio.sleep(1)
                    first = await self._read(bot, item, history=True)
                if not first or first in (item.after, item.before):
                    return
                await asyncio.sleep(1)
                final = await self._read(bot, item)
                if not self._closed and final == first:
                    await self._write(replace(item, after=final))
        except Exception:
            # Recovery is optional. Cancellation still propagates to close().
            return

    async def close(self):
        self._closed = True
        tasks = tuple(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._recent.clear()
