from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import sys
from functools import wraps
import time
import uuid
from contextlib import suppress
from datetime import datetime
from math import ceil

import aiohttp
from aiocqhttp import Event
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Plain
from astrbot.api.platform import AstrBotMessage, MessageMember, MessageType
from astrbot.api.star import Context, Star, StarTools, register
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import AiocqhttpMessageEvent
from astrbot.core.star.filter.command import GreedyStr

from .core import (
    BEIJING,
    DEFAULT_EVENTS,
    DEFAULT_WAKE,
    KINDS,
    MAX_PENDING,
    UNLIMITED_WAKES,
    StateStore,
    day_at,
    format_notice,
    fresh_state,
    has_wake_quota,
    in_quiet_hours,
    wake_prompt,
)
from . import fishing, growth_actions, heartbeat_scheduler, hosting, own_interest, sleep_choice, wording_trial
from . import commitments, meal_evidence, promise_progress
from .kitchen import Kitchen
from . import board
from .city_notify import API, NoticeListener, json_body
from .city_mail import ToolMail, VISIBLE, incoming
from .city_overview import OverviewSession
from .instant_activity import InstantActivities
from .tieba_idle import TiebaIdle
from .followthrough import Followthrough
from .heartbeat_tasks import HeartbeatTasks
from .mcp_recovery import FishWorldMCPRecovery
from .outfit_history import outfit_at
from .plans import (
    MISSED_HOLD,
    SIGNAL_KINDS,
    apply_change,
    fallback_due,
    has_world_activity,
    matches_signal,
    missed_plans,
    plan_context,
    retain_signal,
    select_plans,
)

MARKER = "fishworld_wake_id"
MIN_POLL_SECONDS = 15
MAX_POLL_SECONDS = 3600
MIN_ACTIVITY_SECONDS = 5 * 60
MAX_ACTIVITY_SECONDS = 24 * 60 * 60


def duration_label(seconds: int) -> str:
    return f"{seconds // 60} 分钟" if seconds % 60 == 0 else f"{seconds} 秒"


def settings(config, binding=None) -> dict:
    def number(name, default, low, high):
        value = int(config.get(name, default))
        return max(low, min(high, value))

    def wake_limit(name, default):
        value = int(config.get(name, default))
        if value == UNLIMITED_WAKES:
            return UNLIMITED_WAKES
        return max(0, min(1000, value))

    mode = config.get("mode", "agent")
    if mode not in ("agent", "notify"):
        raise ValueError("mode 只能是 agent 或 notify")
    result = {
        "enabled": bool(config.get("enabled", True)),
        "watch_key": str(config.get("watch_key", "")).strip(),
        "mode": mode,
        "heartbeat_enabled": bool(config.get("heartbeat_enabled", True)),
        "wake_activity": str(config.get("wake_activity") or "").strip(),
        "interval_seconds": number("interval_seconds", 30, MIN_POLL_SECONDS, MAX_POLL_SECONDS),
        "activity_interval_seconds": number("activity_interval_seconds", 0, 0, MAX_ACTIVITY_SECONDS),
        "max_wakes_per_day": wake_limit("max_wakes_per_day", 48),
        "talk_cooldown_seconds": number("talk_cooldown_seconds", 300, 0, 86400),
        "idle_minutes": number("idle_minutes", 0, 0, 1440),
        "plan_wakes": bool(config.get("plan_wakes", False)),
        "max_idle_wakes_per_day": wake_limit("max_idle_wakes_per_day", 12),
        "busy_timeout_seconds": number("busy_timeout_seconds", 600, 60, 3600),
        "quiet_start": str(config.get("quiet_start", "")).strip(),
        "quiet_end": str(config.get("quiet_end", "")).strip(),
    }
    if result["activity_interval_seconds"]:
        result["activity_interval_seconds"] = max(MIN_ACTIVITY_SECONDS, result["activity_interval_seconds"])
    for name, default in (("event_kinds", DEFAULT_EVENTS), ("wake_kinds", DEFAULT_WAKE)):
        value = config.get(name, default)
        if not isinstance(value, list) or any(x not in KINDS for x in value):
            raise ValueError(f"{name} 应为已知事件类型列表")
        result[name] = set(value)
    # Existing installs may have saved both lists before FishWorld introduced board.
    if (mode == "agent" and result["heartbeat_enabled"] and config.get("board_wakes", True)
            and binding and binding.get("message_type") == "FriendMessage" and not binding.get("group_id")):
        result["event_kinds"].add("board")
        result["wake_kinds"].add("board")
    in_quiet_hours(result["quiet_start"], result["quiet_end"], time.time())
    return result


@register(
    "astrbot_plugin_fishworld", "Fishworld AstrBot Contributors", "鱼的世界事件接收与自主唤醒", "0.2.19"
)
class FishWorldPlugin(HeartbeatTasks, Followthrough, Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.store = None
        self.session = None
        self.task = None
        self.lock = asyncio.Lock()
        self.notifications = None
        self.resident_link = None
        self.tool_mail = None
        self.storage_error = False
        self.last_error = ""
        self.last_check = 0.0
        self.last_response = 0.0
        self.last_skipped = 0
        self.failures = 0
        self.next_fetch = 0.0
        self.next_delivery = 0.0
        self.delivery_failures = 0
        self._history_guard = None
        self._active_plan_offer = None
        self.mcp_recovery = FishWorldMCPRecovery()
        self.instant_activities = InstantActivities(self)
        self.fishing = fishing.Fishing(self)
        self.board_game = board.BoardGame(self)
        self.tieba_idle = TiebaIdle(self)
        self.kitchen = Kitchen(self)

    def _settings(self):
        return settings(self.config, self.store.data.get("binding") if self.store else None)

    async def public_outfit_at(self, day, at, *, scene_row=None):
        """Read the resident's confirmed clothing at a dated public event."""
        return await outfit_at(self.context, day, at, scene_row)

    def _install_history_guard(self):
        if self._history_guard is not None:
            return

        from astrbot.core.pipeline.process_stage.method.agent_sub_stages.internal import (
            InternalAgentSubStage,
        )

        save_history = InternalAgentSubStage._save_to_history

        @wraps(save_history)
        async def scoped_save(stage, event, *args, **kwargs):
            message_id = getattr(event.message_obj, "message_id", "")
            if event.get_extra(MARKER) and str(message_id).startswith("fishworld_"):
                return
            return await save_history(stage, event, *args, **kwargs)

        InternalAgentSubStage._save_to_history = scoped_save
        self._history_guard = (InternalAgentSubStage, save_history, scoped_save)

    async def initialize(self):
        self.path = StarTools.get_data_dir("astrbot_plugin_fishworld") / "state.json"
        try:
            self.store = StateStore(self.path, time.time())
            if hosting.normalize(self.store.data,time.time()):
                await self._save_async()
                logger.info("[hosting] restored appointment time")
        except (OSError, ValueError, TypeError):
            self.storage_error = True
            self.last_error = "状态文件无法读取，已停止轮询；备份后可用 /鱼世界 重置确认 重建"
            logger.error("[鱼世界] " + self.last_error)
        self._install_history_guard()
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=20, connect=8, sock_read=18),
            connector=aiohttp.TCPConnector(keepalive_timeout=65, limit=4),
        )
        self.notifications = NoticeListener(self)
        self.tool_mail = ToolMail(self)
        self.resident_link = OverviewSession(self)
        self.task = asyncio.create_task(self._loop(), name="fishworld-poller")
        self.kitchen.push([])

    async def terminate(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        if self.notifications:
            await self.notifications.close()
        if self.tool_mail:
            self.tool_mail.unbind()
        if self.resident_link:
            self.resident_link.reset()
        await self.kitchen.close()
        await self.mcp_recovery.close()
        if self.session:
            await self.session.close()
        if self._history_guard is not None:
            stage, original, wrapper = self._history_guard
            if stage._save_to_history is wrapper:
                stage._save_to_history = original
            self._history_guard = None

    def _save(self):
        try:
            self.store.save()
        except (OSError, ValueError, TypeError):
            self.storage_error = True
            raise RuntimeError("状态写入失败，已停止投递，请检查磁盘权限并重载插件") from None

    _default_save = _save

    async def _loop(self):
        while True:
            try:
                self.notifications.signal.clear()
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception:
                # Do not log exception bodies: remote bodies and configs may contain secrets.
                if not self.storage_error:
                    self.last_error = "轮询配置或本地处理异常，请检查配置和状态目录后重载"
                else:
                    self.last_error = "状态不可用，轮询已停止；检查文件和写入权限后重载插件"
                logger.error("[鱼世界] " + self.last_error)
            # Either the city has news or a local timer needs attention.
            # Never wait for a long network read before checking the clock.
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.notifications.signal.wait(), 2)

    async def check(self):
        async with self.lock:
            if self.storage_error or self.store is None:
                self.mcp_recovery.tick(self.context, None)
                if self.resident_link:
                    self.resident_link.reset()
                if self.tool_mail:
                    self.tool_mail.unbind()
                if self.notifications:
                    await self.notifications.close()
                return
            cfg = self._settings()
            state = self.store.data
            now = time.time()
            busy = state["busy"]
            if busy and now - busy["started"] >= cfg["busy_timeout_seconds"]:
                state["busy"] = None
                state["last_delivery"] = "上次唤醒等待超时，执行结果未知；不会自动重试该批事件"
                await self._save_async()
            binding = state["binding"] if cfg["enabled"] and not state["paused"] else None
            self.mcp_recovery.tick(self.context, binding.get("umo") if binding else None)
            if not binding or (error := self._prepare_watch_key(cfg, now)):
                if binding:
                    self.last_error = error
                if self.resident_link:
                    self.resident_link.reset()
                if self.tool_mail:
                    self.tool_mail.unbind()
                if self.notifications:
                    await self.notifications.close()
                return
            state = self.store.data
            now = time.time()
            self.store.roll_day(now)
            listening = self.notifications and await self.notifications.sync(
                binding if cfg["mode"] == "agent" and cfg["heartbeat_enabled"] else None)
            if not listening and now >= self.next_fetch and len(state["pending"]) <= MAX_PENDING - 50:
                await self._fetch(cfg, now)
            if listening and not state["cursor"]:
                return
            planned = self._uses_plans(cfg)
            heartbeat = heartbeat_scheduler.active(cfg, state)
            now = time.time()
            if self.resident_link and not heartbeat:
                self.resident_link.reset()
            if self.tool_mail:
                self.tool_mail.sync(binding if heartbeat else None, self.mcp_recovery.client)
                self.tool_mail.reconcile(now)
            disabled = [row for row in state["pending"]
                        if row["item"]["kind"] not in cfg["event_kinds"]
                        and not ((heartbeat or planned) and retain_signal(
                            state["world_plans"] if planned else [], row, now))]
            plans = [row for row in state["world_plans"] if now < row["until"] + MISSED_HOLD]
            if disabled or plans != state["world_plans"]:
                self.store.consume(disabled)
                state["world_plans"] = plans
                hosting.prune(state)
                await self._save_async()
            if time.time() >= self.next_delivery or heartbeat_scheduler.active(cfg, state):
                await self._deliver(cfg, time.time())

    def _prepare_watch_key(self, cfg, now):
        key = cfg["watch_key"]
        if not key.startswith("fwr_") or any(c.isspace() for c in key):
            return "请在插件配置中填写 fwr_ 开头的观看密钥。"
        try:
            self.store.use_key(key, now)
        except OSError:
            self.storage_error = True
            raise
        return ""

    def watch_key_matches(self):
        key = str(self.config.get("watch_key") or "").strip()
        return bool(self.store and key.startswith("fwr_")
                    and hashlib.sha256(key.encode()).hexdigest() == self.store.data.get("key_hash"))

    def growth_world_actions(self):
        """Read only dated, public activities of the currently configured fish."""
        if self.storage_error or not self.store or not self.config.get("enabled", True):
            raise RuntimeError("FishWorld activity source is temporarily unavailable")
        if not self.watch_key_matches():
            if self.store.data.get("binding") and not str(self.config.get("watch_key") or "").strip().startswith("fwr_"):
                raise RuntimeError("FishWorld activity credentials temporarily unavailable")
            return None
        return growth_actions.public_view(self.store.data, time.time())

    def practice_advice(self,event,menu,tools,now):
        from . import city_practice
        snap=event.get_extra("fishworld_heartbeat_snapshot") or {}
        if (not snap or not event.get_extra(MARKER) or snap.get("wake_id")!=event.get_extra(MARKER)
                or not self.follow_scope(event) or self.follow_scope(event)!=snap.get("scope")
                or not self.watch_key_matches() or event.get_extra("fishworld_manual_test")
                or event.get_extra("fishworld_manual_wake") or event.get_extra("dafeiyu_semantic_forgetting")):
            return {}
        return city_practice.advice(self.store.data,event.get_extra("dafeiyu_context_epoch"),menu,tools,now)

    def prior_condition(self,event,code):
        from . import city_practice
        snap=event.get_extra("fishworld_heartbeat_snapshot") or {}
        if (not self.follow_scope(event) or snap.get("wake_id")!=event.get_extra(MARKER)
                or self.follow_scope(event)!=snap.get("scope") or not self.watch_key_matches()
                or event.get_extra("dafeiyu_semantic_forgetting")):
            return {}
        return city_practice.rules(self.store.data,event.get_extra("dafeiyu_context_epoch"),code)

    def growth_world_reflections(self):
        """A separate view keeps the signed public action IDs immutable."""
        if self.storage_error or not self.store or not self.config.get("enabled", True) or not self.watch_key_matches():
            return {}
        return growth_actions.reflections(self.store.data,time.time())

    def owner_daily_activities(self, origin):
        """Offer today's native completions to the bound owner's private QQ conversation."""
        bound = self.reply_wait_mood_binding(origin)
        if bound is None or not self.watch_key_matches():
            return []
        state = bound.state
        cfg = self._settings()
        now = time.time()
        if (state["paused"] or state["busy"] or cfg["mode"] != "agent"
                or in_quiet_hours(cfg["quiet_start"], cfg["quiet_end"], now)
                or cfg["heartbeat_enabled"] and (state.get("heartbeat") or {}).get("status") == "sleeping"):
            return []
        # A confirmed world update has already given the owner news up to that point.
        last_share = max((share["stamp"] for share in state["world_shares"]), default=0)
        scope = growth_actions.scope_for(state)
        today = day_at(now)
        rows = growth_actions.action_rows(state, scope, now, on_day=today)
        if getattr(self,"kitchen",None):
            self.kitchen.enrich_shared(rows,today,state)
        ledger = state.get("growth_actions")
        if ledger:
            growth_actions.attach_daily_notes(rows, ledger, scope, today, now)
        return sorted((row for row in rows if last_share < row["at"] <= now), key=lambda row: row["at"], reverse=True)

    def accept_notice(self, cfg, payload):
        """Validate, deduplicate and persist every transport through the same queue."""
        kinds = cfg["event_kinds"]
        if self._uses_plans(cfg) or heartbeat_scheduler.active(cfg, self.store.data):
            kinds = kinds | SIGNAL_KINDS
        known_cursor = bool(self.store.data.get("cursor"))
        added = self.store.ingest(payload, kinds, time.time())
        if known_cursor and not self.store.data.get("paused") and getattr(self,"kitchen",None):
            with suppress(Exception):
                self.kitchen.notices(payload,time.time())
        skipped = payload.get("skipped", 0)
        self.last_skipped = skipped if type(skipped) is int and skipped > 0 else 0
        self.last_response = time.time()
        if self.failures:
            logger.info("[鱼世界] 通知接口恢复 failures=%d", self.failures)
        self.failures = 0
        self.last_error = ""
        return added

    async def _fetch(self, cfg, now):
        self.last_check = now
        self.next_fetch = now + cfg["interval_seconds"]
        try:
            params = {"cursor": self.store.data["cursor"]} if self.store.data["cursor"] else {}
            async with self.session.get(
                API,
                params=params,
                headers={"Authorization": "Bearer " + cfg["watch_key"]},
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    retry = 0
                    if response.status == 429:
                        with suppress(ValueError, TypeError):
                            retry = min(
                                86400, max(0, int(response.headers.get("Retry-After", "0")))
                            )
                    self._fetch_failed(f"通知接口 HTTP {response.status}", cfg, now, retry)
                    return None
                return self.accept_notice(cfg, await json_body(response))
        except (aiohttp.ClientError, asyncio.TimeoutError) as error:
            self._fetch_failed("通知接口网络错误或超时 " + type(error).__name__, cfg, now)
        except (ValueError, TypeError, UnicodeError):
            self._fetch_failed("通知接口响应格式无效，保留原游标", cfg, now)
        except OSError:
            self.storage_error = True
            raise

    def _fetch_failed(self, message, cfg, now, retry=0):
        self.failures += 1
        delay = max(retry, min(900, cfg["interval_seconds"] * 2 ** min(self.failures, 5)))
        self.next_fetch = now + delay
        self.last_error = f"{message}；约 {delay} 秒后重试"
        if self.failures in (1, 3) or self.failures % 10 == 0:
            age = int(now - self.last_response) if self.last_response else -1
            logger.warning("[鱼世界] %s count=%d last_ok_s=%d", self.last_error, self.failures, age)

    def _adapter(self):
        binding = self.store.data["binding"]
        for adapter in self.context.platform_manager.get_insts():
            if adapter.meta().id == binding["platform_id"] and adapter.meta().name == "aiocqhttp":
                return adapter
        raise RuntimeError("绑定的 NapCat / OneBot v11 平台未加载")

    def _make_event(self, prompt):
        adapter = self._adapter()
        binding = self.store.data["binding"]
        message = AstrBotMessage()
        message.type = MessageType(binding["message_type"])
        message.self_id = binding["self_id"]
        message.session_id = binding["session_id"]
        message.message_id = "fishworld_" + uuid.uuid4().hex
        message.sender = MessageMember(user_id=binding["sender_id"], nickname="鱼的世界后台提醒")
        message.group_id = binding["group_id"]
        message.message = [Plain(prompt)]
        message.message_str = prompt
        raw = {
            "time": int(time.time()),
            "self_id": int(binding["self_id"]),
            "post_type": "message",
            "message_type": "group" if binding["group_id"] else "private",
            "sub_type": "normal" if binding["group_id"] else "friend",
            "message_id": 0,
            "user_id": int(binding["sender_id"]),
            "message": [{"type": "text", "data": {"text": prompt}}],
            "raw_message": prompt,
            "sender": {"user_id": int(binding["sender_id"]), "nickname": "鱼的世界后台提醒"},
        }
        if binding["group_id"]:
            raw["group_id"] = int(binding["group_id"])
        message.raw_message = Event(raw)
        # Constructor unchanged between AstrBot v4.5.7 and the checked current source.
        event = AiocqhttpMessageEvent(
            message_str=prompt,
            message_obj=message,
            platform_meta=adapter.meta(),
            session_id=binding["session_id"],
            bot=adapter.get_client(),
        )
        event.is_wake = True
        event.is_at_or_wake_command = True
        event.set_extra(MARKER, uuid.uuid4().hex)
        return adapter, event

    def _parallel_wakes(self):
        guard = getattr(self, "_history_guard", None)
        if not guard or guard[0]._save_to_history is not guard[2]:
            return False
        runtime = self.context.get_registered_star("dafeiyu_runtime")
        ready = getattr(getattr(runtime, "star_cls", None), "parallel_world_ready", None)
        return bool(callable(ready) and ready())

    def _dispatch(self, cfg, now, rows, *, idle=False, test=False, manual=False, due=(), missed=(), heartbeat=None):
        prompt = wake_prompt(rows, idle=idle, test=test, scheduled=bool(due),
                             free_time=idle and (self._uses_plans(cfg) or bool(cfg["activity_interval_seconds"])),
                             manual=manual, now=now)
        if heartbeat is not None:
            result, record, task_prompt, tasks = heartbeat
            if record.get("pace"):
                until = datetime.fromtimestamp(record["pace"]["until"], BEIJING)
                prompt += f"\n按上次的打算和世界进度，原本预计到北京时间 {until:%m-%d %H:%M} 再拿主意。看看这次的消息或变化，再决定是否接着做自己的事。"
            if record.get("pending_count") and not record.get("inbox"):
                prompt += "\n本次或先前的世界概况显示有未读，但没有附带完整原话。需要回应时，先核对鱼友和原文。"
            if record.get("unconfirmed_wake"):
                prompt += "\n上轮已进入模型，但最终结果尚未确认。先核对鱼世界现状与历史回执，再处理保留的消息或待办，避免重复回复、消费或行动。"
            deferred = (self.tool_mail.available(record, now) if self.tool_mail else record["inbox"])[:50]
            prompt += "\n" + task_prompt + heartbeat_scheduler.pending_prompt(deferred, result, now)
        adapter, event = self._make_event(prompt)
        scope = self.store.data["binding"]["umo"]
        if (not manual and not test and scope.startswith("dafeiyu-qq:FriendMessage:")
                and scope == event.unified_msg_origin and self._parallel_wakes()):
            event.set_extra("fishworld_background_scope", (scope, event.get_extra(MARKER)))
        dialogue=self.context.get_registered_star("dafeiyu_dialogue")
        if not manual and not test and self.store.data['binding'].get('umo') == 'dafeiyu-qq:FriendMessage:7000000001':
            companion = self.context.get_registered_star('dafeiyu_companion')
            if getattr(companion,'activated',False):
                event.set_extra('dafeiyu_contact_store',getattr(companion.star_cls,'initiative',None))
        if (not manual and not test and not self.store.data["binding"].get("group_id")
                and getattr(dialogue,"activated",False) and getattr(dialogue.star_cls,"optional_world_share",False)):
            event.set_extra("fishworld_optional_owner_reply",True)
        event.set_extra("fishworld_completion_signals", [
            {"kind":r["item"]["kind"],"text":str(r["item"].get("text",""))[:180],"t":r["item"].get("t")}
            for r in rows if r["item"]["kind"] in SIGNAL_KINDS
        ])
        if heartbeat is not None:
            event.set_extra("enable_streaming", False)
            event.set_extra("enable_reasoning", False)
            event.set_extra("fishworld_optional_owner_reply", True)
            event.set_extra("fishworld_heartbeat_standalone", not heartbeat_scheduler.may_receive(dialogue, event))
            event.set_extra("fishworld_heartbeat_snapshot", {
                "result": result, "scope": tuple(record["scope"]), "at": record["at"],
                "wake_id": event.get_extra(MARKER),
            })
            # Only a committed, native job can request the isolated queue.
            # Chat text, manual wakes and ordinary timers cannot opt into it.
            if not manual and not test and getattr(self,"_history_guard",None):
                job=next((row for row in rows if row["item"]["kind"]=="work"
                          and row["id"]==record.get("work_checked")),None)
                if job:
                    event.get_extra("fishworld_heartbeat_snapshot")["work_notice"]=job["id"]
                    logger.info("[shift-wake] queued age_s=%d",max(0,now-job.get("received",now)))
            # The full local menu remains available for action checks. Keep
            # every choice on free turns, deadlines and explicitly due plans.
            if self.resident_link and not (idle or due or missed or tasks):
                compact = self.resident_link.projection(result)
                if compact:
                    event.get_extra("fishworld_heartbeat_snapshot")["city_delta"] = compact
        if not manual and not test:
            event.set_extra("fishworld_peer_notifications", [
                {"id":row["id"], "from":row["item"].get("from",""), "kind":row["item"]["kind"]}
                for row in rows[:50] if row["item"]["kind"] in ("talk","message","note")
            ])
            event.set_extra("fishworld_growth_events",growth_actions.notification_links(rows[:6]))
            event.set_extra("fishworld_mood_events", [
                {"id": row["id"], "received": row.get("received", now), "kind": row["item"]["kind"],
                 "text": row["item"]["text"][:70]}
                for row in rows[:6]
            ])
            event.set_extra("fishworld_mood_plan_links", [
                (plan["id"],row["id"]) for plan in due for row in rows[:6]
                if plan.get("event") and matches_signal(plan,row)
            ])
        event.set_extra("fishworld_prefetch_world_now", not test)
        event.set_extra("fishworld_idle_turn", bool(idle and not rows and not due and not missed and not manual and not test))
        event.set_extra("fishworld_manual_test", test)
        if manual:
            event.set_extra("fishworld_manual_wake", True)
        if due or missed:
            event.set_extra("fishworld_plan_reminders", (list(due), list(missed)))
        if heartbeat is not None:
            self.heartbeat_prepare(event, result, now, cfg, tasks=tasks)
            event.set_extra("fishworld_heartbeat_input", (deferred, rows, (*due, *missed)))
            event.set_extra("fishworld_heartbeat_count_only", record.get("count_only", False))
            event.set_extra("fishworld_heartbeat_pending_count", record.get("pending_count", False))
            event.set_extra("fishworld_heartbeat_idle_budget", idle)
        previous = copy.deepcopy(self.store.data)
        state = self.store.data
        if heartbeat is not None:
            record["status"] = "dispatched"
            record["offered"] = list(dict.fromkeys([*record.get("offered", []), *(r["id"] for r in rows),
                                                   *(plan["id"] for plan in due),
                                                   *(r["tool_mail"] for r in deferred if r.get("tool_mail"))]))
        else:
            self._consume_wake_inputs(rows, (*due, *missed))
        state["wake_count"] += 1
        state["idle_count"] += int(idle)
        state["last_wake"] = now
        if heartbeat is None:
            self._mark_talk(rows, now)
        state["busy"] = {"id": event.get_extra(MARKER), "started": now}
        state["last_delivery"] = "已提交 AstrBot 会话队列，等待模型运行"
        # Reserve before queuing: a crash must not automatically repeat world actions.
        self._save()
        try:
            adapter.commit_event(event)
        except Exception:
            self.store.data = previous
            self._save()
            raise
        return True

    def _mark_talk(self, rows, now):
        for row in rows:
            if row["item"]["kind"] == "talk":
                self.store.data["talk_at"][str(row["item"].get("from", ""))] = now

    def _consume_wake_inputs(self, rows, plans):
        self.store.consume(rows)
        reminded = hosting.consumed(self.store.data,plans)
        if reminded:
            state = self.store.data
            state["world_plans"] = [r for r in state["world_plans"] if r["id"] not in reminded]

    def _uses_plans(self, cfg):
        binding = self.store.data["binding"]
        return bool(cfg["plan_wakes"] and binding and not binding["group_id"])

    def _plan_can_wake(self, cfg, now):
        state = self.store.data
        return (
            cfg["mode"] == "agent"
            and bool(state["cursor"])
            and has_wake_quota(state["wake_count"], cfg["max_wakes_per_day"])
            and not in_quiet_hours(cfg["quiet_start"], cfg["quiet_end"], now)
            and (not self._active_plan_offer or time.monotonic() >= self._active_plan_offer["deadline"])
        )

    def _plan_idle_due(self, cfg, now):
        state = self.store.data
        return (
            not state["wake_count"]
            and state["world_active_day"] != state["day"]
            and has_wake_quota(state["idle_count"], cfg["max_idle_wakes_per_day"])
            and not any(row["item"]["kind"] in cfg["event_kinds"] for row in state["pending"])
            and not any(row["event"] is None and row["until"] > now and day_at(row["due"]) == state["day"]
                        for row in state["world_plans"])
            and fallback_due(now, state["key_hash"])
        )

    async def _deliver(self, cfg, now):
        if self.store.data["busy"]:
            return
        try:
            if heartbeat_scheduler.active(cfg, self.store.data):
                await heartbeat_scheduler.tick(self, cfg, now)
            else:
                await self._legacy_delivery(cfg, now)
        except Exception:
            if self.storage_error:
                raise
            self.delivery_failures += 1
            delay = min(900, 30 * 2 ** min(self.delivery_failures, 5))
            self.next_delivery = now + delay
            self.last_error = f"QQ 投递或唤醒提交失败，约 {delay} 秒后重试；检查 NapCat 连接"
            logger.warning("[鱼世界] " + self.last_error)

    async def _legacy_delivery(self, cfg, now):
        state = self.store.data
        if state["busy"]:
            return
        agent, notify = self.store.choose(cfg, now)
        planned = self._uses_plans(cfg)
        due, signals, missed = [], [], []
        idle = False
        if planned and self._plan_can_wake(cfg, now):
            periodic = cfg["activity_interval_seconds"] > 0
            timer_due = periodic and self._idle_due(cfg, now)
            due, signals = select_plans(
                hosting.pending(state), state["pending"], now, joining=bool(agent) or timer_due,
                wake_kinds=cfg["wake_kinds"] & cfg["event_kinds"], wake_rows=agent,
            )
            if not (agent or due):
                idle = timer_due if periodic else self._plan_idle_due(cfg, now)
            if agent or due or idle:
                missed = missed_plans(hosting.pending(state), now)
            if signals:
                handled = {row["id"] for row in signals}
                notify = [row for row in notify if row["id"] not in handled]
        if notify:
            sent = await self.context.send_message(
                state["binding"]["umo"], MessageChain().message(format_notice(notify))
            )
            if not sent:
                raise RuntimeError("绑定的平台不存在")
            self.store.consume(notify)
            state["last_delivery"] = "普通 QQ 提醒已发送"
            await self._save_async()
        if agent or due or idle:
            batch = list({row["id"]: row for row in (*agent, *signals)}.values())
            self._dispatch(cfg, now, batch, idle=idle, due=due, missed=missed)
        elif (not planned and (cfg["activity_interval_seconds"] or not state["pending"])
              and self._idle_due(cfg, now)):
            self._dispatch(cfg, now, [], idle=True)
        self.delivery_failures = 0

    def _idle_due(self, cfg, now):
        state = self.store.data
        interval = cfg["activity_interval_seconds"]
        if not interval and cfg["idle_minutes"]:
            interval = max(MIN_ACTIVITY_SECONDS, cfg["idle_minutes"] * 60)
        return (
            cfg["mode"] == "agent"
            and interval > 0
            and bool(state["cursor"])
            and has_wake_quota(state["wake_count"], cfg["max_wakes_per_day"])
            and has_wake_quota(state["idle_count"], cfg["max_idle_wakes_per_day"])
            and now - state["last_wake"] >= interval
            and not in_quiet_hours(cfg["quiet_start"], cfg["quiet_end"], now)
        )

    def _heartbeat_current(self, event, snapshot):
        state = self.store.data if self.store else {}
        binding = state.get("binding") or {}
        busy = state.get("busy") or {}
        return (busy.get("id") == snapshot["wake_id"] == event.get_extra(MARKER)
                and snapshot["scope"] == (binding.get("umo"), state.get("key_hash"))
                and 0 <= time.time() - snapshot["at"] < heartbeat_scheduler.INTERVAL
                and not state.get("paused") and self.config.get("enabled", True)
                and self.config.get("heartbeat_enabled", True) and self.config.get("mode", "agent") == "agent")

    def _stop_heartbeat(self, event, snapshot):
        event.stop_event()
        state = self.store.data if self.store else {}
        if (state.get("busy") or {}).get("id") != snapshot["wake_id"]:
            return
        self.tieba_idle.finish(event, snapshot, accepted=False)
        state["busy"] = None
        record = state.get("heartbeat") or {}
        if tuple(record.get("scope", ())) == snapshot["scope"]:
            if not event.get_extra("fishworld_heartbeat_admitted") and day_at(snapshot["at"]) == state["day"]:
                state["wake_count"] = max(0, state["wake_count"] - 1)
                if event.get_extra("fishworld_heartbeat_idle_budget"):
                    state["idle_count"] = max(0, state["idle_count"] - 1)
            record["status"] = "unavailable"
            state["last_delivery"] = "排队的心跳快照或会话工具已不可用，已保留未处理的输入"
        self._save()
        binding = state.get("binding") or {}
        if (binding.get("umo"), state.get("key_hash")) == snapshot["scope"]:
            self.heartbeat_rest(binding, time.time(), "unavailable")

    @filter.on_llm_request(priority=sys.maxsize + 200)
    async def on_request(self, event: AstrMessageEvent, request):
        snapshot = event.get_extra("fishworld_heartbeat_snapshot")
        if snapshot is not None:
            async with self.lock:
                if not self._heartbeat_current(event, snapshot):
                    self._stop_heartbeat(event, snapshot)
                    return
        if self.config.get("plan_wakes", False):
            event.set_extra("fishworld_request_started", time.time())
            if self.store and not self.storage_error:
                state=self.store.data
                binding=state.get("binding") or {}
                if binding.get("umo")==event.unified_msg_origin and not binding.get("group_id"):
                    dates=tuple(p["opened"] for p in hosting.active(state,time.time()))
                    if dates:event.set_extra("fishworld_host_dates",dates)
        if event.get_extra(MARKER):
            async with self.lock:
                if (
                    self.store
                    and self.store.data["busy"]
                    and self.store.data["busy"]["id"] == event.get_extra(MARKER)
                ):
                    self.store.data["last_delivery"] = (
                        "模型已开始处理，使用此会话原有的人格、历史和工具配置"
                    )
                    await self._save_async()

    @filter.on_llm_request(priority=-sys.maxsize - 101)
    async def heartbeat_admit(self, event, request):
        from .heartbeat_travel import attach_departure_check
        snapshot = event.get_extra("fishworld_heartbeat_snapshot")
        if snapshot is None:
            attach_departure_check(self, event, request)
            self.instant_activities.attach(event, request)
            self.fishing.attach(event, request)
            self.board_game.attach(event, request)
            wording_trial.attach(self, event, request)
            own_interest.attach(self, event, request)
            return
        growth = ""
        try:
            if self._heartbeat_current(event, snapshot) and heartbeat_scheduler.has_native_access(request):
                growth = await heartbeat_scheduler.growth_section(
                    self.context,heartbeat_scheduler.overview_text(snapshot.get("result")) or "")
        except Exception as exc:
            logger.warning("[鱼世界] 本轮性格倾向不可用（%s）", type(exc).__name__)
        async with self.lock:
            try:
                self._attach_heartbeat(event, request, snapshot, growth)
            except Exception as exc:
                # AstrBot logs hook failures and can continue to the provider.
                # Close the request before reporting an unusable tool or snapshot.
                event.stop_event()
                if self.storage_error:
                    raise
                self._stop_heartbeat(event, snapshot)
                logger.warning("[鱼世界] 心跳请求准备失败（%s）", type(exc).__name__)

    def _attach_heartbeat(self, event, request, snapshot, growth=""):
        if not self._heartbeat_current(event, snapshot) or not heartbeat_scheduler.has_native_access(request):
            self._stop_heartbeat(event, snapshot)
            return
        cached = event.get_extra("dafeiyu_world_prefetch_cache")
        section = event.get_extra("dafeiyu_world_prefetch_section")
        personal_context = growth
        attached = (cached and cached[0] == snapshot["scope"] and cached[1]
                    and section and section in (request.system_prompt or ""))
        if event.get_extra("fishworld_heartbeat_standalone") or (
                not attached and not event.get_extra("dafeiyu_generation_contract")):
            event.set_extra("fishworld_heartbeat_standalone", True)
            if not heartbeat_scheduler.attach_native_snapshot(request, snapshot, self.heartbeat_standalone_instruction):
                self._stop_heartbeat(event, snapshot)
                return
            budget = event.get_extra('dafeiyu_contact_store')
            if budget:
                budget_body = json.dumps(budget.timing_context(), ensure_ascii=False).replace("<", "\\u003c")
                request.system_prompt += (
                    "\n<!-- BEGIN_DAFEIYU_OWNER_CONTACT_BUDGET -->\n"
                    "普通主动联系情况：" + budget_body
                    + "\n<!-- END_DAFEIYU_OWNER_CONTACT_BUDGET -->"
                )
            personal_context += self.standalone_mood_section(event)
        elif not attached:
            self._stop_heartbeat(event, snapshot)
            return
        from .heartbeat_travel import attach_departure_check, attach_travel_guard
        attach_travel_guard(self, event, request)
        attach_departure_check(self, event, request)
        self.instant_activities.attach(event, request)
        self.fishing.attach(event, request)
        self.board_game.attach(event, request)
        if (not event.get_extra("fishworld_manual_test") and not event.get_extra("fishworld_manual_wake")
                and (event.get_extra("dafeiyu_self_mood_turn") or event.get_extra("fishworld_growth_events"))):
            personal_context+="\n"+growth_actions.reflection_invitation()+"\n"
        previous = getattr(request, "_fishworld_personal_context", "")
        if previous:
            request.system_prompt = request.system_prompt.replace(previous, "", 1)
        position = board.current_turn(heartbeat_scheduler.overview_text(snapshot["result"]))
        if position and (position.invitation or position.stones):
            if event.get_extra(board.VIEW) is None:
                event.set_extra(board.VIEW, position.key)
            event.set_extra("fishworld_board_offered", position.key)
            if any(line not in request.system_prompt for line in (position.signal, *position.stones)):
                personal_context += (
                    "\n<!-- BEGIN_FISHWORLD_BOARD_POSITION -->\n"
                    "本轮 world_now 的棋局记录\n" + position.text.replace("<", "\\u003c")
                    + "\n<!-- END_FISHWORLD_BOARD_POSITION -->"
                )
        reader = self.context.get_registered_star("astrbot_plugin_tieba_reader")
        if getattr(reader, "activated", False):
            offer = getattr(reader.star_cls, "heartbeat_option", None)
            if callable(offer):
                personal_context += offer(event, request, self)
        if (commitments.KEY in self.store.data and self.follow_scope(event)==snapshot["scope"]
                and self.watch_key_matches()):
            try:
                todo=promise_progress.present(self.store.data,event,snapshot,self._heartbeat_turn(event),time.time())
                personal_context+=todo
                if todo and not event.get_extra("fishworld_spoken_offered"):
                    event.set_extra("fishworld_spoken_offered",True)
                    logger.info("[spoken-plans] offered=%d",len(event.get_extra(commitments.OFFER)))
            except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
                logger.warning("[spoken-plans] skipped invalid view")
        request.system_prompt += personal_context
        request._fishworld_personal_context = personal_context
        own_interest.attach(self, event, request, snapshot=snapshot)
        wording_trial.attach(self, event, request, heartbeat=True)
        record = self.store.data["heartbeat"]
        record["unconfirmed_wake"] = snapshot["wake_id"]
        if not event.get_extra("fishworld_heartbeat_admitted"):
            heartbeat_scheduler.count_event(record, time.time(), "admissions", snapshot["wake_id"])
        self._save()
        if event.get_extra(own_interest.OFFER) and not getattr(self, "_interest_offered", False):
            self._interest_offered = True
            logger.info("[鱼世界] 本次启动已首次提供自主兴趣选择")
        event.set_extra("fishworld_heartbeat_admitted", True)
        self.tieba_idle.attach(event, request, snapshot)

    def _acknowledge_heartbeat(self, event, snapshot, *, board_decided=False):
        inputs = event.get_extra("fishworld_heartbeat_input")
        if inputs is None:
            return
        received, rows, plans = inputs
        record = self.store.data["heartbeat"]
        offered = event.get_extra("fishworld_board_offered")
        if offered and board_decided:
            record["board_handled"] = offered
        held = [row for row in rows if offered and not board_decided and row["item"]["kind"] == "board"]
        record["inbox"] = [item for item in record["inbox"] if item not in received]
        heartbeat_scheduler.mark_delivered(record, received)
        if self.tool_mail:
            self.tool_mail.remember_receipts(record, received)
        if event.get_extra("fishworld_heartbeat_count_only"):
            record["count_seen"] = True
        if event.get_extra("fishworld_heartbeat_pending_count"):
            record["pending_count"] = False
        if not held:
            record.pop("unconfirmed_wake", None)
        self._consume_wake_inputs([row for row in rows if row not in held], plans)
        self._mark_talk(rows, snapshot["at"])
        self._save()
        event.set_extra("fishworld_heartbeat_input", ([], held, []) if held else None)

    def remember_board_inbox(self, scope, result, observed):
        state = self.store.data
        if not heartbeat_scheduler.active(self._settings(), state):
            return
        record = state.get("heartbeat") or {}
        if record.get("scope") != list(scope):
            record = {"scope": list(scope), "inbox": []}
        inbox, _, pending = heartbeat_scheduler.collect_unread(record, result, observed)
        if inbox != record["inbox"] or pending and not inbox and not record.get("pending_count"):
            record.update(inbox=inbox, pending_count=pending and not inbox)
            state["heartbeat"] = record
            self._save()

    def _heartbeat_running(self, event, snapshot):
        if not snapshot or not event.get_extra("fishworld_heartbeat_admitted") or not self.store:
            return False
        state = self.store.data
        binding = state.get("binding") or {}
        return (snapshot["scope"] == (binding.get("umo"), state.get("key_hash"))
                and (state.get("busy") or {}).get("id") == snapshot["wake_id"] == event.get_extra(MARKER))

    @filter.on_llm_response()
    async def on_response(self, event: AstrMessageEvent, response):
        if event.get_extra("fishworld_heartbeat_snapshot") is not None:
            return  # The final agent hook sees the validated response after dialogue review.
        if event.get_extra(MARKER) and not getattr(response, "tools_call_name", []):
            async with self.lock:
                if (
                    self.store
                    and self.store.data["busy"]
                    and self.store.data["busy"]["id"] == event.get_extra(MARKER)
                ):
                    self.store.data["busy"] = None
                    self.store.data["last_delivery"] = (
                        "模型已返回最终响应（世界操作是否成功以工具结果为准）"
                    )
                    await self._save_async()

    @filter.on_using_llm_tool()
    async def before_trade(self, event, tool, arguments):
        self.capture_trade_tasks(event, tool, arguments)

    def kitchen_receipt(self,event,name,args,raw):
        try:
            self.kitchen.tool(event,name,args,raw)
        except Exception as error:
            logger.warning("[kitchen] receipt=%s",type(error).__name__)

    @filter.on_llm_tool_respond()
    async def heartbeat_receipt(self, event, tool, arguments, result):
        self.settle_trade_tasks(event, tool, arguments, result)
        if getattr(tool, "mcp_server_name", None) == "fish-world":
            name = getattr(tool, "name", "")
            if name in ("world_do","world_now","world_find","world_say") and isinstance(arguments,dict):
                observed=heartbeat_scheduler.native_receipt_text(tool,result)
                if observed and getattr(self,"kitchen",None):
                    self.kitchen_receipt(event,name,arguments,observed)
            if (self.resident_link and self.follow_scope(event) and isinstance(arguments,dict)
                    and not (getattr(result,"meta",None) or {}).get("dafeiyu_local_action_notice")):
                self.resident_link.changed(name,arguments,result)
            if self.tool_mail and (rows := incoming(name, result)):
                async with self.lock:
                    self.tool_mail.presenting(event, rows)
            if name == "world_do" and arguments.get("id") in ("sleep", "wake"):
                receipt = heartbeat_scheduler.native_receipt_text(tool, result)
                async with self.lock:
                    scope = self.follow_scope(event)
                    record = self.store.data.get("heartbeat") if scope else None
                    if (record and record.get("scope") == list(scope) and self.watch_key_matches()
                            and sleep_choice.observe_action(record, arguments["id"], receipt, time.time())):
                        await self._save_async()
            if name == "world_now" and (raw := heartbeat_scheduler.overview_text(result)):
                position = board.current_turn(raw)
                event.set_extra(board.VIEW, position.key if position else "")
                event.set_extra("fishworld_departure_overview", (self.follow_scope(event), raw.partition("\n\n")[0][:1800]))
            elif (name == "world_update" and arguments.get("outfit") or name == "world_go" and arguments.get("by")):
                event.set_extra("fishworld_departure_overview", (self.follow_scope(event), ""))
        snapshot = event.get_extra("fishworld_heartbeat_snapshot")
        if snapshot is None:
            if (getattr(tool,"name","")=="world_do" and event.get_extra("dafeiyu_world_action_scope")
                    and (raw:=heartbeat_scheduler.native_receipt_text(tool,result))):
                async with self.lock:
                    scope=self.follow_scope(event)
                    if scope and self.watch_key_matches():
                        changed=growth_actions.add_bound_trade(self.store.data,event,scope,arguments,raw,int(time.time()*1000))
                        if changed:logger.info("[growth-receipt] bound_trade=recorded")
                        progress=self._spoken_purchase(event,arguments,raw)
                        if (not event.get_extra("fishworld_manual_test") and not event.get_extra("fishworld_manual_wake")
                                and not event.get_extra("dafeiyu_semantic_forgetting") and not self.store.data.get("paused")
                                and meal_evidence.BOUGHT.match(raw) and hosting.active(self.store.data,time.time())):
                            try:
                                progress=meal_evidence.observe(self.store.data,event.get_extra("dafeiyu_context_epoch"),
                                    "world_do",arguments or {},raw,time.time()) or progress
                            except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
                                logger.warning("[hosting] skipped invalid private purchase")
                        if progress or changed:await self._save_async()
            return
        async with self.lock:
            if self._heartbeat_running(event, snapshot):
                self.heartbeat_observe(event, tool, arguments, result)
                learned=False
                if (self.follow_scope(event)==snapshot["scope"] and self.watch_key_matches()
                        and not self.store.data.get("paused") and not self.storage_error):
                    from . import city_practice
                    try:
                        learned=city_practice.record(self.store.data,event,tool,arguments,result,time.time())
                        if learned:
                            logger.info("[city-practice] receipt=%s", "guide" if tool.name=="world_guide"
                                        else "native" if heartbeat_scheduler.native_receipt(tool,result) else "condition")
                    except (AttributeError,TypeError,ValueError,KeyError,OverflowError):
                        logger.warning("[city-practice] skipped unrecognised receipt")
                if heartbeat_scheduler.native_receipt(tool, result):
                    # Consume the native result on the already bound turn only.
                    # No additional call, wake, message, or change to its choice.
                    changed=False
                    if (not event.get_extra("fishworld_manual_wake") and not event.get_extra("fishworld_manual_test")
                            and not event.get_extra("dafeiyu_semantic_forgetting")
                            and self.follow_scope(event)==snapshot["scope"] and self.watch_key_matches()):
                        try:
                            raw=heartbeat_scheduler.native_receipt_text(tool,result)
                            tag=growth_actions.receipt_action(tool.name,arguments,raw)
                            stamp=int(time.time()*1000)
                            changed=growth_actions.add_result(self.store.data,tag,stamp)
                            growth_actions.offer_receipt(event,tool.name,raw,tag,stamp)
                            if tool.name=="world_do":
                                changed=self._spoken_purchase(event,arguments,raw) or changed
                            if (tool.name in ("world_now","world_do","world_find")
                                    and not snapshot.get("work_notice") and hosting.active(self.store.data,stamp/1000)):
                                try:
                                    meal_evidence.observe(self.store.data,event.get_extra("dafeiyu_context_epoch"),
                                                          tool.name,arguments or {},raw,stamp/1000)
                                except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
                                    logger.warning("[hosting] skipped invalid food receipt")
                        except (ValueError,AttributeError,TypeError,KeyError,OverflowError):
                            logger.warning("[growth-receipt] invalid_activity")
                    # Reading a guide or checking a profile cannot acknowledge
                    # a pending work event. Keep the original inbox until a
                    # real action or valid final decision, including after a disconnect.
                    action=str((arguments or {}).get("id") or "")
                    played=tool.name=="world_do" and board.PLAY.fullmatch(action)
                    wrote=(tool.name in ("world_do","world_say","world_update")
                           or tool.name=="world_go" and (arguments or {}).get("by")
                           or tool.name=="world_friends" and (arguments or {}).get("action") not in (None,"list"))
                    if snapshot.get("work_notice") and not (tool.name=="world_do" and re.fullmatch(r"task-\d+",action)):
                        wrote=False
                    saving=bool(wrote and event.get_extra("fishworld_heartbeat_input") is not None)
                    if wrote:self._acknowledge_heartbeat(event,snapshot,board_decided=bool(played))
                    if (changed or learned) and not saving:await self._save_async()
                elif learned:
                    await self._save_async()

    def _spoken_purchase(self,event,arguments,raw):
        state=self.store.data
        if ((commitments.KEY not in state and not state.get(hosting.KEY)) or state.get("paused") or event.get_extra("fishworld_manual_wake")
                or event.get_extra("fishworld_manual_test") or event.get_extra("dafeiyu_semantic_forgetting")):return False
        try:
            changed=promise_progress.receipt(state,event.get_extra("dafeiyu_context_epoch"),"world_do",
                arguments or {},raw,time.time(),event.get_extra(MARKER) or str(getattr(event.message_obj,"message_id","")))
            if changed:logger.info("[spoken-plans] purchase verified")
            return changed
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
            logger.warning("[spoken-plans] skipped invalid receipt")
            return False

    @filter.on_agent_done()
    async def heartbeat_finished(self, event, run_context, response):
        snapshot = event.get_extra("fishworld_heartbeat_snapshot")
        if snapshot is None:
            if self.tool_mail and event.get_extra(VISIBLE):
                async with self.lock:
                    self.tool_mail.finish(event, event.get_extra("dafeiyu_generation_valid")
                                          and not event.get_extra("dafeiyu_generation_failure_kind"))
            return
        async with self.lock:
            if event.get_extra("fishworld_heartbeat_finished"):
                return
            event.set_extra("fishworld_heartbeat_finished", True)
            if not self._heartbeat_running(event, snapshot):
                self.tieba_idle.finish(event, snapshot, accepted=False)
                if response is not None:
                    response.result_chain = None
                    response.completion_text = ""
                event.set_extra("dafeiyu_world_share_final", False)
                return
            if event.get_extra("fishworld_heartbeat_standalone") and response is not None:
                self.heartbeat_standalone_reply(event, response)
            valid = (event.get_extra("fishworld_heartbeat_standalone_valid") if event.get_extra("fishworld_heartbeat_standalone")
                     else event.get_extra("dafeiyu_generation_valid") and not event.get_extra("dafeiyu_generation_failure_kind"))
            source = event.get_extra('dafeiyu_world_choice') or {}
            if event.get_extra('fishworld_optional_owner_reply') and not event.get_extra('fishworld_manual_wake'):
                if not valid:
                    outcome = 'invalid_decision'
                elif event.get_extra('dafeiyu_world_share_final') or event.get_extra('dafeiyu_world_tool_confirmed'):
                    outcome = 'selected'
                else:
                    outcome = 'filtered' if source.get('share') in ('chat','progress') else 'no_share_this_turn'
                logger.info('[initiative-decision] source=world_share outcome=%s', outcome)
            if valid:
                self._acknowledge_heartbeat(event, snapshot, board_decided=True)
            if self.tool_mail:
                self.tool_mail.finish(event, valid)
            try:
                self.tieba_idle.finish(event, snapshot, accepted=bool(valid))
                self.heartbeat_finish(event, accepted=valid)
            finally:
                state = self.store.data
                state["busy"] = None
                state["last_delivery"] = "心跳模型轮次已结束" if valid else "本轮未取得有效答复，未确认的输入保留"
                await self._save_async()

    @filter.on_decorating_result(priority=sys.maxsize)
    async def quiet_background_result(self,event):
        if not event.get_extra("fishworld_optional_owner_reply") or event.get_extra("dafeiyu_world_share_final"):
            return
        result=event.get_result()
        if result and getattr(result,"chain",None) and all(isinstance(p,Plain) for p in result.chain):
            result.chain.clear()

    @filter.on_llm_request(priority=-sys.maxsize - 95)
    async def offer_plans(self, event: AstrMessageEvent, request):
        if (
            self.storage_error or self.store is None
            or event.get_extra("fishworld_manual_test")
        ):
            return
        state = self.store.data
        binding = state["binding"]
        if (
            not binding or binding["group_id"] or binding["umo"] != event.unified_msg_origin
            or binding["sender_id"] != str(event.get_sender_id())
            or (state["paused"] and not event.get_extra("fishworld_manual_wake"))
            or not self.config.get("enabled", True)
            or self.config.get("mode", "agent") != "agent"
            or not state["cursor"]
        ):
            return
        now = time.time()
        if not self.config.get("plan_wakes", False):
            if (self.config.get("heartbeat_enabled",True) and not event.get_extra(MARKER)
                    and event.get_extra("dafeiyu_generation_contract") and event.get_extra("dafeiyu_provider_json_mode")
                    and (event.get_extra("fishworld_meal_step") or self.current_intention(event))):
                await self.offer_intention(event,now,meal_only=True)
            return
        due, missed = event.get_extra("fishworld_plan_reminders", ([], []))
        if not (event.get_extra("dafeiyu_generation_contract") and event.get_extra("dafeiyu_provider_json_mode")):
            if due or missed:
                request.system_prompt = (request.system_prompt or "") + plan_context(now, [], due, missed, structured=False)
            return
        meetings=event.get_extra('dafeiyu_confirmed_meetings')
        if meetings:
            payload=json.dumps(meetings,ensure_ascii=False).replace('<','\\u003c')
            request.system_prompt=(request.system_prompt or '')+'\n<!-- BEGIN_DAFEIYU_CONFIRMED_MEETINGS -->\n'+payload+'\n<!-- END_DAFEIYU_CONFIRMED_MEETINGS -->'
        pending = [row for row in state["world_plans"] if row["until"] > now and row not in due]
        offer = {
            "binding": binding,
            "key_hash": state["key_hash"],
            "observed_at": event.get_extra("fishworld_request_started", now),
            "plans": [*pending, *due, *missed],
            "deadline": time.monotonic() + settings(self.config)["busy_timeout_seconds"],
        }
        event.set_extra("fishworld_plan_scope", offer)
        await self.offer_intention(event,offer["observed_at"])
        # The world has its own busy reservation and each event has its
        # own plan snapshot. Do not stall it behind a private model call.
        independent = (event.get_extra("fishworld_background_scope")
                       or (not event.get_extra(MARKER) and event.unified_msg_origin.startswith("dafeiyu-qq:FriendMessage:")
                           and self._parallel_wakes()))
        if not independent and not (event.get_extra("fishworld_heartbeat_snapshot") or {}).get("work_notice"):
            self._active_plan_offer = offer
        current=self.current_intention(event) if not event.get_extra(MARKER) else None
        snapshot=event.get_extra("fishworld_heartbeat_snapshot") or {}
        auto=bool(event.get_extra(MARKER) and not event.get_extra("fishworld_manual_wake"))
        dinners=[]
        if (event.get_extra("fishworld_host_dates") and not event.get_extra("dafeiyu_semantic_forgetting")
                and not event.get_extra("dafeiyu_resuming_private_chat")):
            try:
                raw=heartbeat_scheduler.overview_text(snapshot["result"]) if auto and snapshot.get("result") else ""
                epoch=event.get_extra("dafeiyu_context_epoch")
                if (raw and not snapshot.get("work_notice") and self._heartbeat_current(event,snapshot)
                        and self.follow_scope(event)==snapshot["scope"] and self.watch_key_matches()):
                    meal_evidence.observe(state,epoch,"world_now",{},raw,snapshot["at"])
                dinners,offer["hosting"]=hosting.context(state,now,event.get_extra("fishworld_meal_rosters") or {},
                                                       raw,auto,bool(snapshot.get("work_notice")),epoch=epoch)
                for item in dinners:
                    book=item.get("来客")
                    if isinstance(book,dict):
                        logger.info("[hosting] accepted=%d pending=%d checks=%d",book["已答应人数"],
                                    len(book.get("待回复",[])),len(item.get("本轮概况未核实",[])))
                    if auto and (estimate:=item.get("备餐试算")):
                        logger.info("[meal-plan] coverage=%d markets=%d recipes=%d lanes=%d brief=%d",
                            len(estimate.get("份量核对",{})),len(estimate.get("采购比较",{}).get("商店",{})),
                            len(meal_evidence.scoped(state,epoch).get("recipes",{})),
                            len(estimate.get("分锅参考",{}).get("可并行，同一栏依次",{})),int("说明" in estimate))
            except (TypeError,ValueError,KeyError,AttributeError,OverflowError) as error:
                logger.warning("[hosting] unavailable=%s",type(error).__name__)
        food=None
        if getattr(self,"kitchen",None) and not snapshot.get("work_notice"):
            try:
                kitchen_view=(heartbeat_scheduler.overview_text(snapshot["result"])
                              if auto and snapshot.get("result") and self._heartbeat_current(event,snapshot) else "")
                food=self.kitchen.offer(event,kitchen_view,auto,now,snapshot.get("at",now),offer)
            except Exception as error:
                logger.warning("[kitchen] offer=%s",type(error).__name__)
        request.system_prompt = (request.system_prompt or "") + plan_context(now,pending,due,missed,
            intention_id=(current or {}).get("id"),dinners=dinners,autonomous=auto,kitchen=food)

    @filter.on_llm_response(priority=-sys.maxsize)
    async def store_plan_response(self, event: AstrMessageEvent, response):
        offer = event.get_extra("fishworld_plan_scope")
        if getattr(response, "tools_call_name", None):
            return
        if not offer:
            if (event.get_extra("fishworld_intent_offer") and event.get_extra("dafeiyu_generation_valid")
                    and not event.get_extra("dafeiyu_generation_failure_kind")):
                await self.remember_next(event)
            return
        event.set_extra("fishworld_plan_scope", None)
        try:
            if not event.get_extra("dafeiyu_generation_valid") or event.get_extra("dafeiyu_generation_failure_kind"):
                return
            await self.remember_next(event)
            async with self.lock:
                if self.storage_error or self.store is None or not self.config.get("plan_wakes", False):
                    return
                state = self.store.data
                if (state["binding"] is not offer["binding"] or state["key_hash"] != offer["key_hash"]
                        or (state["paused"] and not event.get_extra("fishworld_manual_wake"))):
                    return
                now = time.time()
                evidence = event.get_extra("dafeiyu_dialogue_tool_evidence", [])
                previous = state["world_plans"]
                change = event.get_extra("fishworld_plan_change")
                if isinstance(change, dict):
                    if offer.get("kitchen"):
                        with suppress(Exception):
                            self.kitchen.decide(event,offer,change)
                    try:
                        state["world_plans"] = apply_change(previous, change, offer["plans"],
                                                            now, offer["observed_at"], evidence)
                    except (TypeError, ValueError, OverflowError):
                        pass
                revised=hosting.accept(state,offer,change,now) if offer.get("hosting") else False
                if state["world_plans"]!=previous:hosting.prune(state)
                if revised:logger.info("[hosting] preparation updated")
                if not event.get_extra(MARKER) and event.get_extra("dafeiyu_confirmed_delivery"):
                    revised=self._remember_spoken(event,now) or revised
                activity_day = state["world_active_day"]
                if not event.get_extra(MARKER) and has_world_activity(evidence):
                    state["world_active_day"] = day_at(now)
                if revised or state["world_plans"] != previous or state["world_active_day"] != activity_day:
                    await self._save_async()
        finally:
            if self._active_plan_offer is offer:
                self._active_plan_offer = None

    def _remember_spoken(self,event,now):
        try:
            if (self.follow_scope(event) and self.watch_key_matches()
                    and commitments.remember(self.store.data,event,now)):
                logger.info("[spoken-plans] confirmed private reply recorded")
                return True
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
            logger.warning("[spoken-plans] skipped invalid delivery")
        return False

    @filter.after_message_sent(priority=-sys.maxsize - 2)
    async def remember_spoken_intention(self,event):
        snapshot = event.get_extra("fishworld_heartbeat_snapshot")
        if snapshot and event.get_extra("fishworld_heartbeat_admitted") and event.get_extra("dafeiyu_world_share_final"):
            receipts = event.get_extra("dafeiyu_confirmed_delivery", []) or []
            if any(r.get("kind") == "reply" and (r.get("text") or r.get("media_types")) for r in receipts):
                async with self.lock:
                    state = self.store.data if self.store else {}
                    record = state.get("heartbeat") or {}
                    binding = state.get("binding") or {}
                    scope = (binding.get("umo"), state.get("key_hash"))
                    if (scope == snapshot["scope"] == tuple(record.get("scope", ()))
                            and snapshot["wake_id"] == event.get_extra(MARKER)
                            and getattr(event, "unified_msg_origin", None) == scope[0]
                            and not event.get_extra("fishworld_share_counted")):
                        if heartbeat_scheduler.count_event(record, time.time(), "shares", snapshot["wake_id"]):
                            await self._save_async()
                        event.set_extra("fishworld_share_counted", True)
        if not event.get_extra("fishworld_wake_id") and event.get_extra("dafeiyu_generation_valid"):
            if self.store and not self.storage_error:
                binding = self.store.data.get("binding") or {}
                if binding.get("umo") and getattr(event, "unified_msg_origin", None) == binding["umo"]:
                    async with self.lock:
                        self.store.data["last_human"] = time.time()
                        # Use the existing checkpoint after QQ delivery; never delay the first bubble.
                        self._remember_spoken(event,self.store.data["last_human"])
                        await self._save_async()
            await self.remember_next(event)

    async def _poll_once(self, cfg):
        if not cfg["enabled"]:
            return "轮询插件已禁用，请先在配置页启用。"
        if not self.store.data["binding"]:
            return "请先在目标 QQ 会话发送 /鱼世界 绑定。"
        now = time.time()
        if error := self._prepare_watch_key(cfg, now):
            return error
        state = self.store.data
        if self.failures and now < self.next_fetch:
            return f"通知接口正在退避，请在 {ceil(self.next_fetch - now)} 秒后再查。"
        pending = len(state["pending"])
        if self.notifications and self.notifications.current():
            # A second long wait would evict the resident's live subscription.
            self.notifications.signal.set()
            return f"通知接收模式：{self.notifications.mode}，当前待处理 {pending} 条。"
        if pending > MAX_PENDING - 50:
            return f"已有 {pending} 条待处理通知，队列腾出空间后可以继续查。"
        if self.last_check and now < self.last_check + MIN_POLL_SECONDS:
            wait = ceil(self.last_check + MIN_POLL_SECONDS - now)
            return f"刚查过通知，当前待处理 {pending} 条。请在 {wait} 秒后再查。"
        first = not state["cursor"]
        added = await self._fetch(cfg, now)
        if added is None:
            return self.last_error
        if first:
            return "已建立通知基准，下次开始接收新事件。"
        return f"本次新增 {added} 条通知，当前待处理 {len(state['pending'])} 条。"

    def _wake_now(self, event, cfg, *, test=False):
        now = time.time()
        state = self.store.data
        binding = state["binding"]
        if not binding or binding["umo"] != event.unified_msg_origin:
            return "请在已绑定的 QQ 会话里发送唤醒指令。"
        if state["busy"]:
            return "听澜正在处理上一轮，等她回来再唤醒。"
        self.store.roll_day(now)
        if not has_wake_quota(state["wake_count"], cfg["max_wakes_per_day"]):
            return "今日唤醒额度已用完。"
        due, signals, missed, rows = [], [], [], []
        if not test:
            if not cfg["enabled"] or cfg["mode"] != "agent":
                return "手动唤醒需要在插件配置中启用轮询并选择 agent 模式。"
            if in_quiet_hours(cfg["quiet_start"], cfg["quiet_end"], now):
                return f"现在是免打扰时段，{cfg['quiet_end']} 后可以唤醒。"
            if error := self._prepare_watch_key(cfg, now):
                return error
            if not self.store.data["cursor"]:
                return "请先用 /轮询 查一次 建立通知基准，再唤醒听澜。"
            rows, _ = self.store.choose(cfg, now)
            if self._uses_plans(cfg):
                due, signals = select_plans(
                    hosting.pending(state), state["pending"], now, joining=True,
                    wake_kinds=cfg["wake_kinds"] & cfg["event_kinds"], wake_rows=rows,
                )
                missed = missed_plans(hosting.pending(state), now)
        batch = list({row["id"]: row for row in (*rows, *signals)}.values())
        self._dispatch(cfg, now, batch, test=test, manual=not test, due=due, missed=missed)
        if test:
            return "已提交只读测试，听澜将调用 world_now 查看现状。本次计入模型唤醒。"
        return "已唤醒听澜一次，她会去鱼世界看看，自己决定做什么。"

    def _set_interval(self, value, *, notifications=False):
        if value.endswith("分钟"):
            digits, multiplier = value[:-2].strip(), 60
        else:
            digits, multiplier = value.removesuffix("秒").strip(), 1
        if notifications:
            key, minimum, maximum = "interval_seconds", MIN_POLL_SECONDS, MAX_POLL_SECONDS
            usage = "通知间隔须在 15 秒至 60 分钟之间，例如 /轮询 通知间隔 30秒。"
        else:
            key, minimum, maximum = "activity_interval_seconds", MIN_ACTIVITY_SECONDS, MAX_ACTIVITY_SECONDS
            usage = "自主活动间隔须在 5 分钟至 24 小时之间，例如 /轮询 间隔 10分钟。"
        if len(digits) > 5 or not digits.isascii() or not digits.isdecimal():
            return usage
        seconds = int(digits) * multiplier
        if not minimum <= seconds <= maximum:
            return usage
        previous = self.config.get(key)
        self.config[key] = seconds
        try:
            self.config.save_config()
        except OSError:
            if previous is None:
                self.config.pop(key, None)
            else:
                self.config[key] = previous
            return "间隔保存失败，请检查插件配置文件的写入权限。"
        if not notifications:
            if self.config.get("heartbeat_enabled", True) and self.store and self.store.data.get("binding") and not self.store.data["binding"].get("group_id"):
                return f"已保存自主活动间隔 {duration_label(seconds)}，关闭五分钟心跳后生效。"
            return f"已保存，听澜的自主活动间隔为 {duration_label(seconds)}。每轮会调用模型。"
        if not self.failures:
            self.next_fetch = self.last_check + seconds
        return f"已保存通知轮询间隔，每 {seconds} 秒查一次。"

    def _status(self):
        def stamp(value):
            return (
                datetime.fromtimestamp(value, BEIJING).strftime("%m-%d %H:%M:%S")
                if value
                else "暂无"
            )

        def count_label(count, limit):
            if limit == UNLIMITED_WAKES:
                return f"{count} 次（不限）"
            return f"{count}/{limit}"

        cfg = self._settings()
        state = self.store.data
        self.store.roll_day(time.time())
        total = count_label(state["wake_count"], cfg["max_wakes_per_day"])
        idle = count_label(state["idle_count"], cfg["max_idle_wakes_per_day"])
        if cfg["mode"] == "notify":
            schedule = "仅通知模式"
        elif heartbeat_scheduler.active(cfg, state):
            record = state.get("heartbeat") or {}
            outcomes = {"sleeping": "睡眠", "woke": "已自主起床", "quota": "额度用尽", "quiet": "免打扰", "failed": "无法交付或读取",
                        "observed": "已观察", "continuing": "已观察，沿用上次打算", "unavailable": "请求已过期或工具不可用",
                        "busy": "上一轮仍在处理", "dispatched": "已唤醒"}
            schedule = "每 5 分钟观察鱼世界，清醒且有额度时可自主行动"
            if record.get("scope") == [state["binding"]["umo"], state["key_hash"]] and record.get("at"):
                schedule += f"\n最近心跳：{stamp(record['at'])}，{outcomes.get(record.get('status'), '已观察')}"
                alarm = (record.get(sleep_choice.PLAN) or {}).get("wake_at")
                if alarm:
                    schedule += f"\n听澜自己选的起床时间：{stamp(alarm)}"
                counts = heartbeat_scheduler.daily_counts(record, time.time())
                schedule += (f"\n今日心跳观察 {counts['observations']} 次，进入模型 {counts['admissions']} 轮，"
                             f"确认发到 QQ 的分享 {counts['shares']} 轮")
        elif cfg["activity_interval_seconds"]:
            schedule = f"每 {duration_label(cfg['activity_interval_seconds'])}自主活动一轮"
        elif self._uses_plans(cfg):
            pending = sum(row["until"] > time.time() for row in state["world_plans"])
            schedule = f"按自己的安排和世界事件运行，待办 {pending} 件"
        else:
            schedule = f"每 {max(5, cfg['idle_minutes'])} 分钟活动一轮" if cfg["idle_minutes"] else "随世界事件唤醒"
        triggers = [label for kind, label in (("done", "活动结束"), ("arrive", "抵达目的地"))
                    if cfg["mode"] == "agent" and kind in cfg["wake_kinds"] and kind in cfg["event_kinds"]]
        if triggers:
            schedule += "\n" + "、".join(triggers) + "时，每条完成通知单独唤醒一轮"
        return (
            f"鱼世界状态（北京时间）\n启用：{cfg['enabled']}；暂停：{state['paused']}；模式：{cfg['mode']}\n"
            f"观看密钥已填写：{bool(cfg['watch_key'])}（不代表鉴权成功）\n"
            f"绑定：{state['binding']['umo'] if state['binding'] else '尚未绑定'}\n"
            f"通知接收：{self.notifications.mode if self.notifications else 'poll'}；备用轮询间隔：{cfg['interval_seconds']} 秒；基准已建立：{bool(state['cursor'])}\n"
            f"最近请求：{stamp(self.last_check)}；最近有效响应：{stamp(self.last_response)}\n"
            f"待处理：{len(state['pending'])}；服务端 skipped：{self.last_skipped}\n"
            f"今日唤醒：{total}，其中闲时：{idle}\n"
            f"自主活动：{schedule}\n"
            f"免打扰时段：{cfg['quiet_start'] + '–' + cfg['quiet_end'] if cfg['quiet_start'] else '未设置'}\n"
            f"当前免打扰：{in_quiet_hours(cfg['quiet_start'], cfg['quiet_end'], time.time())}；等待模型：{bool(state['busy'])}\n"
            f"投递：{state['last_delivery']}\n最近错误：{self.last_error or '无'}"
        )

    @filter.command("心情", alias={"情绪值"})
    async def mood_command(self,event: AstrMessageEvent):
        """查看绑定私聊里听澜自己的当前心情。"""
        if event.get_extra(MARKER):
            return
        mood=self.read_self_mood(event,self.follow_scope(event))
        if mood is not None:
            summary = "、".join(f"{f['tone']} {f['strength']}/10" for f in mood.get("feelings", []))
            yield event.plain_result(f"听澜的心情 {mood['score']}/100 · {summary or mood['tone']}")
        event.stop_event()

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("贴吧待阅")
    async def tieba_pending_command(self, event: AstrMessageEvent, arguments: GreedyStr):
        binding = self.store.data.get("binding") if self.store else None
        if (event.get_extra(MARKER) or not binding or binding.get("group_id")
                or binding["umo"] != event.unified_msg_origin
                or binding["sender_id"] != event.get_sender_id()):
            return
        async with self.lock:
            reply = self.tieba_idle.command(binding["umo"], arguments)
        yield event.plain_result(reply)
        event.stop_event()

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("鱼世界", alias={"轮询"})
    async def command(self, event: AstrMessageEvent, arguments: GreedyStr):
        if event.get_extra(MARKER):
            return
        action, _, value = arguments.strip().partition(" ")
        if action not in ("间隔", "活动间隔", "通知间隔") and value:
            yield event.plain_result("指令参数有误，发送 /轮询 帮助 查看用法。")
            event.stop_event()
            return
        if action == "检查":
            await self.check()  # Does not bypass interval, Retry-After, pause or quotas.
        async with self.lock:
            if action == "重置确认":
                if self.path.exists():
                    backup = self.path.with_name(f"state.backup-{time.time_ns()}.json")
                    backup.write_bytes(self.path.read_bytes())
                old = self.store.data if self.store else {}
                self.store = StateStore.__new__(StateStore)
                self.store.path = self.path
                self.store.data = fresh_state(time.time())
                for key in (
                    "binding",
                    "paused",
                    "day",
                    "wake_count",
                    "idle_count",
                    "world_plans",
                    hosting.KEY,
                    commitments.KEY,
                    "world_intention",
                    "outfit_photo",
                    "self_mood",
                    "mood_journal",
                    "growth_actions",
                    "world_shares",
                    "world_active_day",
                    "talk_at",
                    "last_wake",
                ):
                    if key in old:
                        self.store.data[key] = old[key]
                self.store.data["key_hash"] = old.get("key_hash", "")
                await self._save_async()
                self.storage_error = False
                self.last_error = ""
                self.next_fetch = 0
                reply = (
                    "已备份并重建状态，清除待处理事件；下一次只建立新基准，不补历史。今日额度保持。"
                )
            elif self.storage_error or not self.store:
                reply = "状态文件不可用。检查状态目录权限后重载；若需丢弃旧队列并重新建立基准，发送 /鱼世界 重置确认。"
            elif action == "绑定":
                if event.get_platform_name() != "aiocqhttp":
                    reply = "请在已连接 NapCat 的 OneBot v11 QQ 会话里绑定。"
                else:
                    old = self.store.data["binding"]
                    if old and old["umo"] != event.unified_msg_origin:
                        reply = "已有其他会话绑定。请先发送 /鱼世界 解绑，再在目标会话绑定。"
                    else:
                        self.store.data["binding"] = {
                            "platform_id": event.get_platform_id(),
                            "umo": event.unified_msg_origin,
                            "session_id": event.message_obj.session_id,
                            "message_type": event.message_obj.type.value,
                            "sender_id": event.get_sender_id(),
                            "self_id": event.get_self_id(),
                            "group_id": event.get_group_id() or "",
                        }
                        self.store.data["growth_actions"] = growth_actions.bound_ledger(self.store.data, time.time())
                        await self._save_async()
                        reply = "已绑定当前会话。配置 fwr_ 观看密钥后自动轮询；首次仅建立基准。"
            elif action == "解绑":
                if self.store.data["busy"]:
                    reply = (
                        "当前仍有已提交的唤醒，请等本轮结束或等待超时后解绑。暂停只能阻止后续唤醒。"
                    )
                else:
                    self.store.data.pop("heartbeat", None)
                    self.store.data.pop("recent_instant", None)
                    self.store.data.pop("board_submission", None)
                    self.store.data.pop(hosting.KEY,None)
                    self.store.data.pop(meal_evidence.FIELD,None)
                    self.store.data.pop(commitments.KEY,None)
                    self.store.data.update(binding=None, world_plans=[], world_intention=None, world_active_day="", outfit_photo=None, world_shares=[], self_mood=None,mood_journal=None,growth_actions=None,sleep_wake=None)
                    await self._save_async()
                    reply = "已解绑，停止轮询。已有待处理事件保留，重新绑定后可能投递到新会话。"
            elif action in ("暂停", "继续", "恢复"):
                self.store.data["paused"] = action == "暂停"
                await self._save_async()
                reply = (
                    "已暂停自动轮询和唤醒。已经开始的一轮会照常结束。"
                    if action == "暂停"
                    else "已恢复轮询。"
                )
            elif action in ("状态", "检查"):
                reply = self._status()
            elif action in ("间隔", "活动间隔", "通知间隔"):
                reply = self._set_interval(value, notifications=action == "通知间隔")
            elif action == "查一次":
                reply = await self._poll_once(self._settings())
            elif action in ("试唤醒", "唤醒一次"):
                reply = self._wake_now(event, self._settings(), test=action == "试唤醒")
            else:
                reply = (
                    "鱼世界轮询指令\n/轮询 状态　查看运行情况\n/轮询 暂停　暂停自动轮询与唤醒\n"
                    "/轮询 恢复　恢复自动运行\n/轮询 间隔 10分钟　设置听澜自主活动的频率（每轮调用模型）\n"
                    "/轮询 通知间隔 30秒　设置后台查通知的频率\n"
                    "/轮询 查一次　只查通知，可在暂停时使用\n"
                    "/轮询 唤醒一次　让听澜自主活动一轮，计入模型用量，遵守免打扰\n"
                    "/鱼世界 检查　按当前规则处理一轮\n/鱼世界 试唤醒　只读模型测试\n"
                    "/鱼世界 绑定、/鱼世界 解绑　管理目标会话\n"
                    "/心情　查看听澜的当前心情\n"
                    "/鱼世界 重置确认　备份并清空队列，重建基准"
                )
        # Stop other handlers after the reply has passed through QQ delivery.
        yield event.plain_result(reply)
        event.stop_event()
