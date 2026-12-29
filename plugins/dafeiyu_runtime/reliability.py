"""Bound QQ pipeline waits and retain text when optional media cannot be sent."""

import asyncio
import sys
import threading
import time
import traceback
from collections import OrderedDict

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.core.message.components import At, Image, Plain, Record
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)
from .delivery import INTERIM_SEND, RECEIPTS_KEY, append_receipt, owner_delivery_source, send_world
from dafeiyu.runtime.diagnostics import phase
from dafeiyu.runtime.qq_connection import receipt_for
from dafeiyu.initiative import stickers
from dafeiyu.dialogue.action_facts import system_notice
from .text_pacing import OwnerTextPacing

STATE_KEY = "dafeiyu_reply_delivery"


class MediaDeliveryFailed(RuntimeError):
    """A text fallback was sent, but media delivery was not confirmed."""


class ReplyReliability:
    """Observe a reply's outcome without replaying external operations."""

    def __init__(
        self,
        original_send,
        timeout=180,
        progress_after=25,
        send_timeout=40,
        progress_cooldown=60,
    ):
        self.original_send = original_send
        self.pacing = OwnerTextPacing()
        self.timeout = timeout
        self.progress_after = progress_after
        self.send_timeout = send_timeout
        self.progress_cooldown = progress_cooldown
        self.notice_times = OrderedDict()
        self.tasks = set()
        self.task_states = {}
        self.stats = {
            "started": 0,
            "completed": 0,
            "filtered": 0,
            "timeouts": 0,
            "empty_fallbacks": 0,
            "quiet_completions": 0,
            "background_no_reply": 0,
            "progress_notices": 0,
            "send_failures": 0,
            "media_text_fallbacks": 0,
            "fallback_failures": 0,
            "late_sends_blocked": 0,
            "active": 0,
            "audio_not_understood": 0,
            "progress_suppressed": 0,
            "quota_suppressed": 0,
            "partial_deliveries": 0,
        }

    @staticmethod
    def state(event):
        return event.get_extra(STATE_KEY, None)

    def admit(self, event):
        self.pacing.incoming(event)
        state = self.state(event)
        if state:
            state["admitted"] = True

    def expect(self, event):
        state = self.state(event)
        if state and not state["expired"]:
            state["admitted"] = True
            state["reply_expected"] = True
            state["processing_started"].set()

    def tool_started(self, event, mutating=False):
        self.expect(event)
        state = self.state(event)
        if state:
            state["completed"] = False
            state["write_started"] = state["write_started"] or mutating

    @staticmethod
    def confirm_delivery(event, components, purpose='reply', mid=None):
        text=' '.join(str(getattr(p,'text','') or '').strip() for p in components if isinstance(p,(Plain,Record))).strip()
        media=['image' if isinstance(p,Image) else 'audio' for p in components if isinstance(p,(Image,Record))]
        append_receipt(event,text,purpose,media,mid)

    async def _send_direct(self, event, message, purpose='reply'):
        policy=getattr(AiocqhttpMessageEvent,'_dafeiyu_group_reply_policy',None)
        if policy is not None and not policy(event,message):return False
        components=list(getattr(message,'chain',[]) or [])
        with phase('send', event):
            async def send():
                renderer = event.get_extra(stickers.RENDERER)
                if not (renderer and purpose == 'reply' and event.get_extra('dafeiyu_generation_valid')
                        and not event.get_extra('dafeiyu_semantic_forgetting')
                        and not event.get_extra('dafeiyu_world_quiet')
                        and not event.get_extra('dafeiyu_generation_failure_kind')
                        and any(isinstance(p, Plain) and '〔' in p.text for p in components)):
                    return await asyncio.wait_for(self.original_send(event, message), timeout=self.send_timeout)
                world = event.get_extra('fishworld_wake_id')
                lane = 'world' if world else 'group' if event.get_group_id() else 'private'
                with stickers.speech(renderer, event.unified_msg_origin, event.get_sender_id(),
                                     event.get_extra('dafeiyu_generation_final_text'), lane,
                                     '' if world else event.message_str):
                    return await asyncio.wait_for(self.original_send(event, message), timeout=self.send_timeout)
            source = owner_delivery_source(event, ['image'] if any(isinstance(p, Image) for p in components) else ())
            if purpose == 'reply' and source in ('world_share','world_progress'):
                result, mid = await send_world(event, source, send)
                if mid:
                    self.confirm_delivery(event, components, purpose, mid)
                    return True
                return False
            with receipt_for(event) as wire:
                result = await send()
        if result is not False:self.confirm_delivery(event,components,purpose,wire['mid'])
        return result

    async def send_interim(self, event, text):
        state = self.state(event)
        if not state or not state['admitted']:
            return False
        async with state['send_lock']:
            if state['expired']:
                return False
            token = INTERIM_SEND.set((event.unified_msg_origin, text))
            try:
                result = await self._send_direct(event, MessageChain(chain=[Plain(text)]), purpose='interim')
                return result is not False
            finally:
                INTERIM_SEND.reset(token)

    async def _notice(self, event, text, notify_quota=True):
        try:
            chain = []
            if event.get_group_id():
                chain.append(At(qq=str(event.get_sender_id())))
            chain.append(Plain(text))
            result=await self._send_direct(event, MessageChain(chain=chain),purpose='notice')
            return result is not False
        except Exception as error:
            if type(error).__name__ == "ReplyLimitExceeded":
                self.stats["quota_suppressed"] += 1
                event.stop_event()
                notify = getattr(AiocqhttpMessageEvent, "_dafeiyu_reply_notice", None)
                if notify_quota and notify is not None:
                    await notify(event)
                return False
            self.stats["fallback_failures"] += 1
            logger.warning("Reply notice delivery failed: %s", type(error).__name__)
            return False

    async def _progress(self, event, state):
        """Retired compatibility hook; do not replace or preface model speech."""
        return

    async def send(self, event, message):
        state = self.state(event)
        if state and state["expired"]:
            self.stats["late_sends_blocked"] += 1
            return
        components = list(getattr(message, "chain", []) or [])
        components = [
            part
            for part in components
            if not isinstance(part, Plain) or str(part.text or "").strip()
        ]
        if not components:
            return
        has_media = any(isinstance(part, (Record, Image)) for part in components)
        plain = " ".join(
            part.text for part in components if isinstance(part, Plain)
        ).strip()
        if state:
            state["send_started"] = True
        try:
            async with state["send_lock"] if state else asyncio.Lock():
                if state and state["expired"]:
                    self.stats["late_sends_blocked"] += 1
                    return
                tail = self.pacing.segment(event, components)
                if tail is not None:
                    if tail.last_confirmed and tail.interrupted.is_set():
                        return
                    tail.attempted += 1
                result = await self._send_direct(event, message,purpose='reply')
                if result is False:return
                if tail is not None:
                    if components[-1] is tail.parts[0]:
                        tail.first_confirmed = True
                    tail.last_confirmed = tail.attempted
                    tail.last_text = plain
                if state:
                    state["sends"] += 1
                    state["final_sends"] += 1
                    state["completed"] = True
        except Exception as error:
            if type(error).__name__ == "ReplyLimitExceeded":
                event.stop_event()
                notify = getattr(AiocqhttpMessageEvent, "_dafeiyu_reply_notice", None)
                if notify is not None:
                    await notify(event)
                raise
            self.stats["send_failures"] += 1
            logger.warning(
                "QQ delivery failed: type=%s media=%s", type(error).__name__, has_media
            )
            if owner_delivery_source(event) in ('world_share','world_progress'):
                # An ambiguous send may already have reached QQ. Never replay its media as text.
                return
            if not has_media:
                if state:
                    state["delivery_failed"] = True
                raise
            # Do not resend the media or repeat a generation. Voice text is retained
            # by both native and explicit TTS even when dual output is disabled.
            text = (
                plain
                or " ".join(
                    str(getattr(part, "text", "") or "")
                    for part in components
                    if isinstance(part, Record)
                ).strip()
            )
            fallback_purpose = 'reply' if text else 'notice'
            if not text:
                text = system_notice('media_delivery', dict(status='unconfirmed',
                    media='audio' if any(isinstance(part, Record) for part in components) else 'image', retry=False))
            fallback = [part for part in components if isinstance(part, At)][:1]
            fallback.append(Plain(text))
            try:
                result = await self._send_direct(event, MessageChain(chain=fallback), purpose=fallback_purpose)
                if result is False:return
            except Exception:
                self.stats["fallback_failures"] += 1
                raise
            self.stats["media_text_fallbacks"] += 1
            if state:
                state["sends"] += 1
                state["final_sends"] += 1
                state["completed"] = True
            # Tool callers must not mistake a fallback notice for an image/song
            # delivery and announce that the requested media was sent.
            raise MediaDeliveryFailed(
                "Media delivery unconfirmed; text fallback sent"
            ) from error
        return result

    async def execute(self, original, scheduler, event):
        # The dispatcher marks private autonomous wakes before they enter the
        # pipeline. A human request or manual wake still expects a QQ reply.
        optional_reply = bool(event.get_extra("fishworld_optional_owner_reply", False))
        state = {
            "deadline": time.monotonic() + self.timeout,
            "admitted": False,
            "completed": False,
            "expired": False,
            "write_started": False,
            "sends": 0,
            "final_sends": 0,
            "reply_expected": False,
            "processing_started": asyncio.Event(),
            "send_lock": asyncio.Lock(),
            "send_started": False,
            "delivery_failed": False,
        }
        drawing_deadline = None

        def reserve_drawing(seconds):
            """Allow one active generation to finish without extending unrelated turns."""
            nonlocal drawing_deadline
            now = time.monotonic()
            if drawing_deadline is not None or state["expired"] or now >= state["deadline"]:
                return
            # Include node sampling, image review, upload and the final reply.
            drawing_deadline = max(state["deadline"], now + min(300, max(0, int(seconds))) + 105)
            state["deadline"] = drawing_deadline

        state["reserve_drawing"] = reserve_drawing
        event.set_extra(STATE_KEY, state)
        self.stats["started"] += 1
        self.stats["active"] += 1
        task = asyncio.create_task(original(scheduler, event))
        self.tasks.add(task)
        self.task_states[task] = (event, state)

        def finished(completed):
            self.tasks.discard(completed)
            self.task_states.pop(completed, None)
            if not completed.cancelled():
                completed.exception()

        task.add_done_callback(finished)
        try:
            done, _ = await asyncio.wait({task}, timeout=self.timeout)
            if not done and drawing_deadline is not None:
                done, _ = await asyncio.wait({task}, timeout=max(0, drawing_deadline - time.monotonic()))
            if not done:
                state["expired"] = True
                event.stop_event()
                task.cancel()
                self.stats["timeouts"] += 1
                if state["admitted"] and not state["completed"] and not optional_reply:
                    text = system_notice('reply', dict(status='timeout', operation_unconfirmed=state['write_started'], retry=False))
                    await self._notice(event, text)
                await asyncio.wait({task}, timeout=2)
                return
            await task
            if (
                state["delivery_failed"]
                and state["final_sends"]
                and not event.is_stopped()
            ):
                self.stats["partial_deliveries"] += 1
                await self._notice(
                    event, system_notice('reply', dict(status='partial_delivery', retry=False))
                )
            elif state["completed"]:
                self.stats["completed"] += 1
            elif (
                event.is_stopped()
                or not state["admitted"]
                or not state["reply_expected"]
            ):
                self.stats["filtered"] += 1
            elif optional_reply:
                if (event.get_extra("dafeiyu_world_quiet", False)
                        and event.get_extra("dafeiyu_generation_valid", False)
                        and not event.get_extra("dafeiyu_world_share_final", False)):
                    self.stats["quiet_completions"] += 1
                else:
                    self.stats["background_no_reply"] += 1
                    logger.warning("Autonomous Fish World wake ended without a confirmed reply or quiet decision")
            else:
                self.stats["empty_fallbacks"] += 1
                await self._notice(event, system_notice('reply', dict(status='empty_result')))
        except asyncio.CancelledError:
            state["expired"] = True
            task.cancel()
            raise
        except Exception as error:
            logger.warning("QQ pipeline failed: %s", type(error).__name__)
            if (
                state["delivery_failed"]
                and state["final_sends"]
                and not event.is_stopped()
            ):
                self.stats["partial_deliveries"] += 1
                await self._notice(
                    event, system_notice('reply', dict(status='partial_delivery', retry=False))
                )
            elif state["admitted"] and not state["completed"] and not event.is_stopped() and not optional_reply:
                self.stats["empty_fallbacks"] += 1
                await self._notice(event, system_notice('reply', dict(status='failed', retry=False)))
        finally:
            state.pop("reserve_drawing", None)
            self.stats["active"] -= 1
            flush = event.get_extra('dafeiyu_flush_experience')
            if flush is not None:
                await flush()

    async def close(self):
        # Give active owner replies the remaining shutdown window before
        # retiring the transport. The rollout also waits before requesting stop.
        live=[task for task,(event,_) in self.task_states.items()
              if not task.done() and not event.get_extra("fishworld_wake_id") and event.is_private_chat()]
        if live:
            await asyncio.wait(live,timeout=min(self.send_timeout,25))
        tasks = list(self.tasks)
        for task in tasks:
            tracked = self.task_states.get(task)
            if tracked:
                event, state = tracked
                state["expired"] = True
                event.stop_event()
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=2)


class LoopWatchdog:
    """Sample only stack locations when the event loop stops making progress."""

    def __init__(self, threshold=8):
        self.threshold = threshold
        self.heartbeat = time.monotonic()
        self.thread_id = threading.get_ident()
        self.stop = threading.Event()
        self.stats = {"samples": 0, "last_lag_seconds": 0, "last_stack": []}
        self.thread = threading.Thread(
            target=self._watch, daemon=True, name="qq-loop-watchdog"
        )

    def _watch(self):
        last_sample = 0
        while not self.stop.wait(2):
            now = time.monotonic()
            lag = now - self.heartbeat
            if lag < self.threshold or now - last_sample < 30:
                continue
            frame = sys._current_frames().get(self.thread_id)
            stack = traceback.extract_stack(frame)[-24:] if frame else []
            del frame
            # No local values, message text, credentials, or source expressions.
            locations = [f"{row.filename}:{row.lineno}:{row.name}" for row in stack]
            self.stats.update(
                samples=self.stats["samples"] + 1,
                last_lag_seconds=round(lag, 2),
                last_stack=locations,
            )
            logger.warning(
                "QQ event loop blocked for %.1fs; locations=%s", lag, locations
            )
            last_sample = now

    async def pulse(self):
        while not self.stop.is_set():
            self.heartbeat = time.monotonic()
            await asyncio.sleep(1)

    async def close(self):
        self.stop.set()
        if self.thread.is_alive():
            await asyncio.to_thread(self.thread.join, 3)
