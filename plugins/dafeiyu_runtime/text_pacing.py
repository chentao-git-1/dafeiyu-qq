"""Pace reviewed owner DMs inside the native QQ sender and yield unsent chat text."""
import asyncio
from copy import copy
from dataclasses import dataclass, field
from functools import wraps
import re
import time

from astrbot.core.message.components import At, Plain, Reply
from dafeiyu.dialogue.bubbles import INTERRUPTIBLE_TAIL, OWNER_BUBBLES, PACEABLE_TAIL, reviewed_parts
from dafeiyu.initiative.reply_expectation import expects_reply
from dafeiyu.runtime.diagnostics import active, phase
from dafeiyu.runtime.outbound import BOT, PREFIX


CONTINUATION = 'dafeiyu_pending_continuation'
QUEUED_GAP = .16
KEEP_TALKING = re.compile(
    r'(?:(?:嗯+|好(?:的)?)[，,、\s]*)?'
    r'(?:(?:你)?(?:接着|继续)(?:说|讲|聊)?[啊呀吧]?|你(?:说|讲)[呀吧]?|我(?:在听着?|听着)呢?|然后呢[？?]?)'
    r'[。！!～~\s]*'
)
BACKCHANNEL = re.compile(r'(?:嗯+|哦+|噢+|哈{2,})[。！!～~\s]*')


def human_dm(event):
    raw = getattr(event.message_obj, 'raw_message', None)
    sender = str(event.get_sender_id())
    return (event.get_platform_name() == 'aiocqhttp' and event.unified_msg_origin == PREFIX + sender
            and event.is_private_chat() and not event.get_group_id() and callable(getattr(raw, 'get', None))
            and raw.get('post_type') == 'message' and str(raw.get('self_id')) == BOT
            and str(raw.get('user_id')) == sender and not any(event.get_extra(key) for key in
                ('fishworld_wake_id', 'fishworld_manual_test', 'fishworld_manual_wake', 'cron_job', 'cron_payload')))


@dataclass(repr=False)
class PendingTail:
    event: object
    parts: list
    started_at: float = 0
    attempted: int = 0
    first_confirmed: bool = False
    last_confirmed: int = 0
    last_text: str = ''
    interrupted: asyncio.Event = field(default_factory=asyncio.Event)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    finished: asyncio.Event = field(default_factory=asyncio.Event)


class OwnerTextPacing:
    def __init__(self):
        self.active = {}
        self._captures = {}
        self._waiting = {}

    def captured(self, event, capture):
        # The native runner alone decides whether a tool consumed this message.
        parent = capture.target_run_id
        mid = str(getattr(event.message_obj, 'message_id', '') or '')
        if (not parent or not mid or mid == parent or capture.umo != event.unified_msg_origin
                or not human_dm(event) or event.get_extra('dafeiyu_semantic_forgetting')):
            return
        task = asyncio.current_task()
        self._captures[task] = (capture.umo, parent, id(capture))
        task.add_done_callback(lambda done: self._captures.pop(done, None))

    def activated(self, capture):
        task = asyncio.current_task()
        key = (capture.umo, capture.target_run_id)
        if (self._captures.get(task) == (*key, id(capture))
                and capture.ticket.resolved.is_set() and not capture.ticket.consumed):
            self._captures[task] = (*key, None)

    def entering_lock(self, origin):
        captured = self._captures.pop(asyncio.current_task(), None)
        if not captured:
            return None
        session, parent, unresolved = captured
        if origin != session or unresolved is not None:
            return None
        key = (origin, parent)
        self._waiting[key] = self._waiting.get(key, 0) + 1
        self._notify(key)
        return key

    def leaving_queue(self, key):
        self._waiting[key] -= 1
        if not self._waiting[key]:
            del self._waiting[key]
        self._notify(key)

    def _notify(self, key):
        tail = self.active.get(key[0])
        if tail and str(tail.event.message_obj.message_id) == key[1]:
            tail.changed.set()

    async def _gap(self, tail, seconds):
        event = tail.event
        key = (event.unified_msg_origin, str(event.message_obj.message_id))
        start = time.monotonic()
        fast = False
        while not tail.interrupted.is_set():
            tail.changed.clear()
            fast = tail.first_confirmed and key in self._waiting and seconds > QUEUED_GAP
            remaining = (QUEUED_GAP if fast else seconds) - (time.monotonic() - start)
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(tail.changed.wait(), remaining)
            except TimeoutError:
                break
        if not tail.interrupted.is_set() and fast and (turn := active(event)):
            turn.calls['bubble_accelerated'] = turn.calls.get('bubble_accelerated', 0) + 1

    def wrap_responder(self, process):
        @wraps(process)
        async def respond(stage, event):
            result = event.get_result()
            if (type(event.get_extra(OWNER_BUBBLES)) is not bool or not human_dm(event)
                    or not result or not result.is_llm_result() or not stage.is_seg_reply_required(event)
                    or any(not isinstance(part, (Plain, At, Reply)) for part in result.chain)):
                return await process(stage, event)
            parts = [part for part in result.chain if isinstance(part, Plain) and part.text.strip()]
            if not parts:
                return await process(stage, event)

            origin = event.unified_msg_origin
            tail = None
            if len(parts) > 1 and (event.get_extra(INTERRUPTIBLE_TAIL) or event.get_extra(PACEABLE_TAIL)):
                reviewed = reviewed_parts(event, event.get_extra('dafeiyu_generation_final_text') or '')
                if reviewed:
                    reviewed[0] = (stage.platform_settings.get('reply_prefix') or '') + reviewed[0]
                if [part.text for part in parts] == reviewed:
                    tail = PendingTail(event, parts)
                    self.active[origin] = tail

            async def interval(part):
                if part is parts[0] or (tail is not None and tail.interrupted.is_set() and tail.last_confirmed):
                    return 0
                seconds = await stage._calc_comp_interval(part)
                if seconds > 0:
                    # Keep the wait inside this request so the timer includes
                    # only actual sleep, never QQ delivery or model latency.
                    with phase('bubble_gap', event):
                        if tail is None:
                            await asyncio.sleep(seconds)
                        else:
                            await self._gap(tail, seconds)
                return 0

            # The stage instance is shared. Keep native formatting, sending,
            # exception handling and the single after-send hook for this event.
            scoped = copy(stage)
            scoped._calc_comp_interval = interval
            try:
                return await process(scoped, event)
            finally:
                if tail is not None:
                    tail.finished.set()
                    if self.active.get(origin) is tail:
                        del self.active[origin]
        return respond

    def segment(self, event, components):
        tail = self.active.get(event.unified_msg_origin)
        if (tail is not None and tail.event is event
                and any(components[-1] is part for part in tail.parts)):
            if not tail.started_at:
                tail.started_at = time.time()
            return tail
        return None

    def incoming(self, event):
        tail = self.active.get(event.unified_msg_origin)
        if (tail is None or not tail.event.get_extra(INTERRUPTIBLE_TAIL)
                or not tail.started_at or tail.interrupted.is_set()
                or tail.attempted == len(tail.parts) or not human_dm(event)):
            return
        stamp = event.message_obj.raw_message.get('time')
        if not isinstance(stamp, (int, float)) or stamp < int(tail.started_at):
            return  # A delayed OneBot event from before this reply.
        text = (event.message_str or '').strip()
        plain = all(isinstance(part, Plain) for part in event.get_messages())
        if plain:
            listening = tail.last_confirmed and BACKCHANNEL.fullmatch(text) and not expects_reply(tail.last_text)
            if listening or KEEP_TALKING.fullmatch(text):
                # A send already handed to QQ cannot answer a newer "keep going".
                event.set_extra(CONTINUATION, (tail, tail.attempted))
                return
        # This flag distinguishes a deliberate hand-off to a new human
        # message from a failed QQ send or a truncated provider answer.
        tail.event.set_extra("dafeiyu_tail_yielded_to_input", True)
        tail.interrupted.set()
        tail.changed.set()


async def continuation_handled(event):
    ticket = event.get_extra(CONTINUATION)
    if ticket is None:
        return False
    event.set_extra(CONTINUATION, None)
    tail, before = ticket
    await tail.finished.wait()
    # A newer substantive message also supersedes a bare "keep going".
    return tail.last_confirmed > before or tail.interrupted.is_set()
