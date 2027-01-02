"""Plan hooks, status formatting, and admin command handlers for FishWorldPlugin."""
from contextlib import suppress
from datetime import datetime
import json
from math import ceil
import time

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.core.star.filter.command import GreedyStr

from . import (
    commitments,
    growth_actions,
    heartbeat_scheduler,
    hosting,
    meal_evidence,
    sleep_choice,
)
from .core import (
    BEIJING,
    MAX_PENDING,
    StateStore,
    UNLIMITED_WAKES,
    day_at,
    fresh_state,
    has_wake_quota,
    in_quiet_hours,
)
from .plans import (
    apply_change,
    has_world_activity,
    missed_plans,
    plan_context,
    select_plans,
)


def _fw():
    from . import main
    return main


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
    now = _fw().time.time()
    if not self.config.get("plan_wakes", False):
        if (self.config.get("heartbeat_enabled",True) and not event.get_extra(_fw().MARKER)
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
        "deadline": _fw().time.monotonic() + _fw().settings(self.config)["busy_timeout_seconds"],
    }
    event.set_extra("fishworld_plan_scope", offer)
    await self.offer_intention(event,offer["observed_at"])
    # The world has its own busy reservation and each event has its
    # own plan snapshot. Do not stall it behind a private model call.
    independent = (event.get_extra("fishworld_background_scope")
                   or (not event.get_extra(_fw().MARKER) and event.unified_msg_origin.startswith("dafeiyu-qq:FriendMessage:")
                       and self._parallel_wakes()))
    if not independent and not (event.get_extra("fishworld_heartbeat_snapshot") or {}).get("work_notice"):
        self._active_plan_offer = offer
    current=self.current_intention(event) if not event.get_extra(_fw().MARKER) else None
    snapshot=event.get_extra("fishworld_heartbeat_snapshot") or {}
    auto=bool(event.get_extra(_fw().MARKER) and not event.get_extra("fishworld_manual_wake"))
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
            now = _fw().time.time()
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
            if not event.get_extra(_fw().MARKER) and event.get_extra("dafeiyu_confirmed_delivery"):
                revised=self._remember_spoken(event,now) or revised
            activity_day = state["world_active_day"]
            if not event.get_extra(_fw().MARKER) and has_world_activity(evidence):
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
                        and snapshot["wake_id"] == event.get_extra(_fw().MARKER)
                        and getattr(event, "unified_msg_origin", None) == scope[0]
                        and not event.get_extra("fishworld_share_counted")):
                    if heartbeat_scheduler.count_event(record, _fw().time.time(), "shares", snapshot["wake_id"]):
                        await self._save_async()
                    event.set_extra("fishworld_share_counted", True)
    if not event.get_extra("fishworld_wake_id") and event.get_extra("dafeiyu_generation_valid"):
        if self.store and not self.storage_error:
            binding = self.store.data.get("binding") or {}
            if binding.get("umo") and getattr(event, "unified_msg_origin", None) == binding["umo"]:
                async with self.lock:
                    self.store.data["last_human"] = _fw().time.time()
                    # Use the existing checkpoint after QQ delivery; never delay the first bubble.
                    self._remember_spoken(event,self.store.data["last_human"])
                    await self._save_async()
        await self.remember_next(event)


async def _poll_once(self, cfg):
    if not cfg["enabled"]:
        return "轮询插件已禁用，请先在配置页启用。"
    if not self.store.data["binding"]:
        return "请先在目标 QQ 会话发送 /鱼世界 绑定。"
    now = _fw().time.time()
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
    if self.last_check and now < self.last_check + _fw().MIN_POLL_SECONDS:
        wait = ceil(self.last_check + _fw().MIN_POLL_SECONDS - now)
        return f"刚查过通知，当前待处理 {pending} 条。请在 {wait} 秒后再查。"
    first = not state["cursor"]
    added = await self._fetch(cfg, now)
    if added is None:
        return self.last_error
    if first:
        return "已建立通知基准，下次开始接收新事件。"
    return f"本次新增 {added} 条通知，当前待处理 {len(state['pending'])} 条。"


def _wake_now(self, event, cfg, *, test=False):
    now = _fw().time.time()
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
        key, minimum, maximum = "interval_seconds", _fw().MIN_POLL_SECONDS, _fw().MAX_POLL_SECONDS
        usage = "通知间隔须在 15 秒至 60 分钟之间，例如 /轮询 通知间隔 30秒。"
    else:
        key, minimum, maximum = "activity_interval_seconds", _fw().MIN_ACTIVITY_SECONDS, _fw().MAX_ACTIVITY_SECONDS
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
            return f"已保存自主活动间隔 {_fw().duration_label(seconds)}，关闭五分钟心跳后生效。"
        return f"已保存，听澜的自主活动间隔为 {_fw().duration_label(seconds)}。每轮会调用模型。"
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
    self.store.roll_day(_fw().time.time())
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
            counts = heartbeat_scheduler.daily_counts(record, _fw().time.time())
            schedule += (f"\n今日心跳观察 {counts['observations']} 次，进入模型 {counts['admissions']} 轮，"
                         f"确认发到 QQ 的分享 {counts['shares']} 轮")
    elif cfg["activity_interval_seconds"]:
        schedule = f"每 {_fw().duration_label(cfg['activity_interval_seconds'])}自主活动一轮"
    elif self._uses_plans(cfg):
        pending = sum(row["until"] > _fw().time.time() for row in state["world_plans"])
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
        f"当前免打扰：{in_quiet_hours(cfg['quiet_start'], cfg['quiet_end'], _fw().time.time())}；等待模型：{bool(state['busy'])}\n"
        f"投递：{state['last_delivery']}\n最近错误：{self.last_error or '无'}"
    )


async def mood_command(self,event: AstrMessageEvent):
    """查看绑定私聊里听澜自己的当前心情。"""
    if event.get_extra(_fw().MARKER):
        return
    mood=self.read_self_mood(event,self.follow_scope(event))
    if mood is not None:
        summary = "、".join(f"{f['tone']} {f['strength']}/10" for f in mood.get("feelings", []))
        yield event.plain_result(f"听澜的心情 {mood['score']}/100 · {summary or mood['tone']}")
    event.stop_event()


async def tieba_pending_command(self, event: AstrMessageEvent, arguments: GreedyStr):
    binding = self.store.data.get("binding") if self.store else None
    if (event.get_extra(_fw().MARKER) or not binding or binding.get("group_id")
            or binding["umo"] != event.unified_msg_origin
            or binding["sender_id"] != event.get_sender_id()):
        return
    async with self.lock:
        reply = self.tieba_idle.command(binding["umo"], arguments)
    yield event.plain_result(reply)
    event.stop_event()


async def command(self, event: AstrMessageEvent, arguments: GreedyStr):
    if event.get_extra(_fw().MARKER):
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
                backup = self.path.with_name(f"state.backup-{_fw().time.time_ns()}.json")
                backup.write_bytes(self.path.read_bytes())
            old = self.store.data if self.store else {}
            self.store = StateStore.__new__(StateStore)
            self.store.path = self.path
            self.store.data = fresh_state(_fw().time.time())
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
                    self.store.data["growth_actions"] = growth_actions.bound_ledger(self.store.data, _fw().time.time())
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
