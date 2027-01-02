import asyncio
import contextlib
import datetime
import hashlib
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import sys
import time
from pathlib import Path

from astrbot.api.event import filter
from astrbot.api import logger
from astrbot.api.star import Context, Star
from astrbot.api.web import json_response
from astrbot.core.message.components import (
    At,
    Face,
    File,
    Image,
    Plain,
    Record,
    Reply,
    Video,
)
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.pipeline.respond.stage import RespondStage
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.core.utils.session_lock import session_lock_manager

from dafeiyu.runtime.flow import ChatFlow, private_message, private_pause
from dafeiyu.runtime.load_control import PendingTurns, TurnWindow, write_signal
from dafeiyu.runtime.provenance import build
from .ops import load_state, problem, result
from .reliability import LoopWatchdog, ReplyReliability
from .text_pacing import continuation_handled, human_dm
from dafeiyu.media.voice.transcription import VOICE_TONES
from .qq_voice import finish_voice_text, merge_voice_tones, prepare_voice_event
from dafeiyu.runtime.diagnostics import CURRENT, KEY, Journal, Turn, active, phase, request_metrics
from .private_outbound import PrivateOutbound
from .inbox import Inbox, RECOVERY, UNSAFE
from .delivery import WORLD_TURN, owner_delivery_source
from dafeiyu.dialogue.action_facts import attach_action_facts, system_notice

WRITES = {
    "dafeiyu_cognition",
    "dafeiyu_draw",
    "dafeiyu_sing",
    "dafeiyu_qzone_publish",
    "dafeiyu_qzone_draft",
    "dafeiyu_tasks",
    "dafeiyu_friend_allowlist",
    "memorize_long_term_memory",
    "forget_long_term_memory",
    "send_message_to_user",
}


def work_session(event, session):
    """Isolate scheduling only. The original QQ identity and history stay intact."""
    if not event or getattr(event,'unified_msg_origin',None)!=session:
        return False
    snap=event.get_extra('fishworld_heartbeat_snapshot') or {}
    scope=snap.get('scope')
    return bool(snap.get('work_notice') and snap.get('wake_id') and scope and scope[0]==session
                and snap['wake_id']==event.get_extra('fishworld_wake_id')
                and str(getattr(getattr(event,'message_obj',None),'message_id','')).startswith('fishworld_')
                and not event.get_extra('fishworld_manual_test') and not event.get_extra('fishworld_manual_wake'))


def world_session(event, session):
    """Only the dispatcher may mark a guarded, native background wake."""
    if not event or getattr(event, 'unified_msg_origin', None) != session:
        return False
    if work_session(event, session):
        return True
    wake = event.get_extra('fishworld_wake_id')
    mid = getattr(getattr(event, 'message_obj', None), 'message_id', None)
    return bool(isinstance(session, str) and session.startswith('dafeiyu-qq:FriendMessage:')
                and isinstance(wake, str) and re.fullmatch(r'[0-9a-f]{32}', wake)
                and isinstance(mid, str) and re.fullmatch(r'fishworld_[0-9a-f]{32}', mid)
                and event.get_extra('fishworld_background_scope') == (session, wake)
                and not event.get_extra('fishworld_manual_test') and not event.get_extra('fishworld_manual_wake'))


class DafeiyuRuntime(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        self.flow = ChatFlow(on_merge=merge_voice_tones)
        self.pending_turns = PendingTurns()
        self.suppressed = TurnWindow()
        self.flow.stats["burst_suppressed"] = 0
        self.flow.stats["standalone_world_wakes"] = 0
        self.health_task = None
        self.pulse_task = None
        self.original_execute = PipelineScheduler.execute
        self.original_send = AiocqhttpMessageEvent.send
        self.replies = ReplyReliability(self.original_send)
        self.inbox = Inbox(Path(get_astrbot_data_path()),self.replies.timeout,context)
        self.loop_watchdog = LoopWatchdog()
        self.diagnostics = Journal(Path(get_astrbot_data_path()) / 'plugin_data/dafeiyu_runtime/diagnostics.json')
        self.tts_wrappers = []
        self.outbound = PrivateOutbound(context, Path(get_astrbot_data_path()))
        self.original_session_lock = session_lock_manager.acquire_lock
        self.work_hooks = []
        self.context.register_web_api(
            "/dafeiyu_runtime/status",
            self.status,
            ["GET"],
            "听澜运行状态（不含密钥及聊天正文）",
        )
        self.context.register_web_api('/dafeiyu_runtime/diagnostics', self.diagnostic_status, ['GET'], '回复耗时与服务商实际报告的用量（无正文）')

    def _install_world_queues(self):
        # Background turns may read the owner's conversation but must neither
        # consume follow-ups nor overwrite the active private runner.
        from astrbot.core.pipeline.process_stage.method.agent_sub_stages import internal
        pacing = getattr(getattr(self, 'replies', None), 'pacing', None)
        def hook(name, wrapper):
            self.work_hooks.append((internal,name,getattr(internal,name),wrapper))
            setattr(internal,name,wrapper)
        names=('try_capture_follow_up','register_active_runner','unregister_active_runner')
        if all(callable(getattr(internal,k,None)) for k in names):
            capture,register,unregister=(getattr(internal,k) for k in names)
            def capture_chat(event):
                if world_session(event,event.unified_msg_origin):
                    return None
                result = capture(event)
                if result and pacing:
                    pacing.captured(event, result)
                if result and getattr(result,'ticket',None) is not None:
                    try:
                        if getattr(self,'inbox',None):
                            self.inbox.captured(event,result)
                        if human_dm(event) and not result.ticket.resolved.is_set():
                            meta=self.context.get_registered_star('dafeiyu_dialogue')
                            warm=getattr(getattr(meta,'star_cls',None),'warm_private_followup',None)
                            if getattr(meta,'activated',False) and callable(warm):warm(event,result.ticket)
                    except Exception as exc:
                        logger.debug('Optional follow-up preparation skipped: %s',type(exc).__name__)
                return result
            def register_chat(umo,runner):
                if not world_session(WORLD_TURN.get(),umo):
                    return register(umo,runner)
            def unregister_chat(umo,runner):
                if not world_session(WORLD_TURN.get(),umo):
                    return unregister(umo,runner)
            hook(names[0],capture_chat)
            hook(names[1],register_chat)
            hook(names[2],unregister_chat)
            prepare = getattr(internal, 'prepare_follow_up_capture', None)
            if callable(prepare):
                async def measured_follow_up(capture):
                    start=time.monotonic()
                    with phase('follow_up_wait'):
                        # The native tool loop alone owns consumption. Distinguish time in
                        # that loop from waiting for earlier independent messages to finish.
                        ticket=getattr(capture,'ticket',None)
                        if ticket is not None and hasattr(ticket,'resolved'):
                            await ticket.resolved.wait()
                        resolved=time.monotonic()
                        consumed, activated = await prepare(capture)
                    logger.info('[private-followup] resolution_ms=%d order_ms=%d consumed=%s',
                                round((resolved-start)*1000),round((time.monotonic()-resolved)*1000),bool(consumed))
                    if pacing and activated and not consumed:
                        pacing.activated(capture)
                    return consumed, activated
                hook('prepare_follow_up_capture', measured_follow_up)

        @contextlib.asynccontextmanager
        async def measured_lock(session_id):
            started = time.monotonic()
            turn = active()
            matching = turn and turn.session == hashlib.sha256(str(session_id).encode()).hexdigest()[:16]
            entered = False
            waiting = None
            try:
                event = WORLD_TURN.get()
                isolated = self.work_hooks and world_session(event, session_id)
                priority = isolated and work_session(event, session_id)
                queue = session_id
                if isolated:
                    queue += '\x00fishworld-work' if priority else '\x00fishworld-life'
                elif pacing:
                    waiting = pacing.entering_lock(queue)
                async with self.original_session_lock(queue):
                    entered = True
                    if waiting:
                        pacing.leaving_queue(waiting)
                    if priority:
                        logger.info('[shift-wake] admitted wait_ms=%d',(time.monotonic()-started)*1000)
                    elif isolated:
                        logger.info('[world-queue] lane=life wait_ms=%d', (time.monotonic()-started)*1000)
                    if matching:
                        turn.phases['session_wait'] = turn.phases.get('session_wait', 0) + (time.monotonic() - started) * 1000
                    yield
            finally:
                if waiting and not entered:
                    pacing.leaving_queue(waiting)
                if matching and not entered:
                    turn.phases['session_wait'] = turn.phases.get('session_wait', 0) + (time.monotonic() - started) * 1000

        self.session_lock_wrapper = measured_lock
        session_lock_manager.acquire_lock = measured_lock

    async def initialize(self):
        logger.info("[tinglan-runtime] %s", build())
        original_execute = self.original_execute
        await self.outbound.observe_bot()
        await self.outbound.seed_balance(Path(get_astrbot_data_path()))
        try:
            await asyncio.to_thread(self.inbox.install)
            with self.outbound.gate.activity():
                pass  # Make the host's maintenance lock available before the first QQ send.
            self.inbox.attach(self.context.get_platform('aiocqhttp'),(load_state().get('qq')or{}).get('checked_at',0))
        except Exception as error:
            logger.warning('[inbox] startup=%s',type(error).__name__)
        self._install_world_queues()

        async def execute(scheduler, event):
            if event.get_platform_id() != "dafeiyu-qq":
                return await original_execute(scheduler, event)
            raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
            if callable(getattr(raw, "get", None)) and raw.get("post_type") not in (
                None,
                "message",
            ):
                if raw.get("notice_type") == "friend_recall":
                    self.inbox.withdrawn_message(raw)
                return await original_execute(scheduler, event)
            if not prepare_voice_event(self.context, event):
                event.cleanup_temporary_local_files()
                return
            turn = None
            token = None
            cancelled = False
            with contextlib.suppress(Exception):
                self.inbox.begin(event)
            try:
                turn = Turn(event)
                event.set_extra(KEY, turn)
                turn.attach_trace(event)
                token = CURRENT.set(turn)
            except Exception:
                pass
            try:
                with contextlib.suppress(Exception):
                    await self.outbound.observe_bot()
                    await self.observe_tts_provider(event)
                world = WORLD_TURN.set(event if event.get_extra('fishworld_wake_id') else None)
                try:
                    with self.outbound.gate.activity():
                        return await self.replies.execute(original_execute, scheduler, event)
                finally:
                    WORLD_TURN.reset(world)
            except asyncio.CancelledError:
                cancelled = True
                raise
            finally:
                with contextlib.suppress(Exception):
                    self.inbox.finish(event,cancelled,self.replies.state(event))
                try:
                    pending_key = event.get_extra("dafeiyu_pending_private")
                    if pending_key:
                        self.pending_turns.finish(pending_key)
                        event.set_extra("dafeiyu_pending_private", None)
                    if turn is not None:
                        self.diagnostics.append(turn.finish(event, cancelled))
                except Exception:
                    pass
                finally:
                    if token is not None:
                        CURRENT.reset(token)

        async def send(event, message):
            if event.get_platform_id() != "dafeiyu-qq":
                return await self.original_send(event, message)
            if not event.get_extra('fishworld_wake_id'):
                self.inbox.record(event,UNSAFE)
            return await self.replies.send(event, message)

        self.execute_wrapper = execute
        self.send_wrapper = send
        self.original_respond = RespondStage.process
        self.respond_wrapper = self.replies.pacing.wrap_responder(self.original_respond)
        RespondStage.process = self.respond_wrapper
        PipelineScheduler.execute = execute
        AiocqhttpMessageEvent.send = send
        self.loop_watchdog.thread.start()
        self.pulse_task = asyncio.create_task(self.loop_watchdog.pulse())
        self.health_task = asyncio.create_task(self.health_loop())

    def parallel_world_ready(self):
        return (len(self.work_hooks) >= 3 and
                session_lock_manager.acquire_lock is getattr(self, 'session_lock_wrapper', None) and
                all(getattr(m, k, None) is w for m, k, _, w in self.work_hooks))

    async def terminate(self):
        await self.replies.close()
        await self.inbox.close()
        self.outbound.close()
        if session_lock_manager.acquire_lock is getattr(self, 'session_lock_wrapper', None):
            session_lock_manager.acquire_lock = self.original_session_lock
        for module,name,original,wrapper in reversed(self.work_hooks):
            if getattr(module,name,None) is wrapper:
                setattr(module,name,original)
        self.work_hooks.clear()
        for provider, original, wrapper in self.tts_wrappers:
            if getattr(provider, 'get_audio', None) is wrapper:
                provider.get_audio = original
        self.tts_wrappers.clear()
        if PipelineScheduler.execute is getattr(self, "execute_wrapper", None):
            PipelineScheduler.execute = self.original_execute
        if AiocqhttpMessageEvent.send is getattr(self, "send_wrapper", None):
            AiocqhttpMessageEvent.send = self.original_send
        if RespondStage.process is getattr(self, "respond_wrapper", None):
            RespondStage.process = self.original_respond
        if self.pulse_task:
            self.pulse_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.pulse_task
        await self.loop_watchdog.close()
        if self.health_task:
            self.health_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.health_task
        await self.diagnostics.flush()

    async def diagnostic_status(self):
        return json_response(self.diagnostics.status())

    async def observe_tts_provider(self, event):
        """Cover already-instantiated providers too; plugin reload need not rebuild TTS."""
        getter = getattr(self.context, 'get_using_tts_provider_async', None)
        if not callable(getter):
            return
        provider = await asyncio.wait_for(getter(event.unified_msg_origin), timeout=.3)
        original = getattr(provider, 'get_audio', None)
        if not callable(original) or getattr(original, '_dafeiyu_diagnostic_owner', None) is self:
            return
        # Installed providers are few; bound references if configurations keep changing.
        if len(self.tts_wrappers) >= 16:
            return
        async def get_audio(*args, **kwargs):
            text = args[0] if args else kwargs.get('text', '')
            with phase('tts', characters=len(text) if isinstance(text, str) else 0):
                return await original(*args, **kwargs)
        get_audio._dafeiyu_diagnostic_owner = self
        provider.get_audio = get_audio
        self.tts_wrappers.append((provider, original, get_audio))

    def space_state(self):
        path = (
            Path(get_astrbot_data_path())
            / "plugin_data/astrbot_plugin_qzone/posts_5.db"
        )
        summary = {"unconfirmed_actions": 0, "next_runs": []}
        if not path.exists():
            return summary
        with contextlib.closing(_connect_db(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "social_actions" in tables:
                summary["unconfirmed_actions"] = connection.execute(
                    "SELECT count(*) FROM social_actions WHERE status IN ('started','unknown')"
                ).fetchone()[0]
            if "daily_publish_runs" in tables:
                rows = connection.execute(
                    "SELECT day,run_at,status FROM daily_publish_runs ORDER BY day DESC LIMIT 2"
                ).fetchall()
                summary["next_runs"] = [
                    {"day": day, "run_at": run_at, "status": status}
                    for day, run_at, status in rows
                ]
        return summary

    async def status(self):
        # Work and life share the same session isolation hooks. Optional
        # timing hooks can change their count without changing either queue.
        queues_ready = self.parallel_world_ready()
        return json_response(
            {
                "operations": load_state(),
                "inbox_recovery": dict(self.inbox.stats,enabled=self.inbox.enabled,active=len(self.inbox.live),
                                       pending_writes=len(self.inbox.writes)),
                "chat": self.flow.stats,
                "space": self.space_state(),
                "delivery": dict(self.replies.stats),
                "loop_watchdog": dict(self.loop_watchdog.stats),
                "pipeline_guard_active": PipelineScheduler.execute
                is getattr(self, "execute_wrapper", None),
                "send_guard_active": AiocqhttpMessageEvent.send
                is getattr(self, "send_wrapper", None),
                "loop_watchdog_active": self.loop_watchdog.thread.is_alive()
                and self.pulse_task is not None
                and not self.pulse_task.done(),
                "reply_timeout_seconds": self.replies.timeout,
                "progress_after_seconds": self.replies.progress_after,
                "send_timeout_seconds": self.replies.send_timeout,
                "progress_notice_cooldown_seconds": self.replies.progress_cooldown,
                "version": "0.4.23",
                "contract_outgoing_context": "chronological_history_only",
                "outbound_history": self.outbound.status(),
                "session_wait_diagnostics": session_lock_manager.acquire_lock is getattr(self, 'session_lock_wrapper', None),
                "isolated_work_queue": queues_ready,
                "isolated_world_queue": queues_ready,
                "reply_diagnostics": {'enabled': True, 'retained_turns': self.diagnostics.status()['retained_turns'], 'contains_chat_content': False},
                "confirmed_delivery_receipts": True,
                "group_reply_policy_active": callable(getattr(AiocqhttpMessageEvent, "_dafeiyu_group_reply_policy", None)),
            }
        )

    @filter.platform_adapter_type(filter.PlatformAdapterType.AIOCQHTTP)
    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("听澜状态", alias={"机器人状态","小鲸鱼状态"})
    async def status_command(self, event):
        if str(event.get_sender_id()) != "7000000001":
            return
        operations = load_state()
        space = self.space_state()
        qq = {
            "online": "在线",
            "checking_failed": "检查未通过",
            "error": "需要检查",
        }.get(operations.get("qq", {}).get("status"), "等待检查")
        interaction = operations.get("qzone_interactions", {})
        labels = {
            "completed": "已完成",
            "no_updates": "没有可互动的新动态",
            "error": "需要检查",
        }
        lines = [
            "QQ：" + qq,
            "空间互动：" + labels.get(interaction.get("status"), "等待本轮检查"),
        ]
        if interaction.get("status") == "completed":
            lines.append(
                "最近一轮：评论{}条、点赞{}条".format(
                    interaction.get("commented", 0), interaction.get("liked", 0)
                )
            )
        timezone = datetime.timezone(datetime.timedelta(hours=8))
        for plan in space["next_runs"][:1]:
            when = datetime.datetime.fromtimestamp(plan["run_at"], timezone).strftime(
                "%m-%d %H:%M"
            )
            lines.append(
                "空间发布："
                + (
                    "当日已发"
                    if plan["status"] == "published"
                    else "计划 " + when + "（北京时间）"
                )
            )
        if space["unconfirmed_actions"]:
            lines.append(
                "有{}项公开操作结果待核对，已避免自动重发。".format(
                    space["unconfirmed_actions"]
                )
            )
        yield event.plain_result("\n".join(lines))

    @filter.platform_adapter_type(filter.PlatformAdapterType.AIOCQHTTP)
    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command('回复诊断')
    async def diagnostic_command(self, event):
        if str(event.get_sender_id()) != '7000000001' or event.get_platform_id() != 'dafeiyu-qq':
            return
        rows = [row for row in self.diagnostics.status()['turns'] if any(row['calls'].get(key) for key in ('agent_runs','vision','tts'))]
        if not rows:
            yield event.plain_result('还没有回复诊断记录。')
            return
        row = rows[0]
        when = datetime.datetime.fromtimestamp(row['at'],datetime.timezone(datetime.timedelta(hours=8))).strftime('%m-%d %H:%M')
        lines = ['最近一轮（北京时间{}，{}）：{:.2f}秒，结果：{}'.format(when,'群聊' if row['scope']=='group' else '私聊',row['total_ms'] / 1000,row['outcome'])]
        content_labels={'accepted':'已通过内容检查','recovered':'经结构恢复后通过','unavailable':'生成或核对失败，已使用兜底','untracked':'旧记录未统计内容检查'}
        lines.append('内容：'+content_labels.get(row.get('content_status'),'未统计')+('；阶段：'+row['generation_failure'] if row.get('generation_failure') else ''))
        labels = {'first_reply':'首条回复送达', 'preparation':'准备总计', 'merge_wait':'连发合并',
                  'follow_up_wait':'追问归属等待', 'session_wait':'会话排队', 'history':'聊天记录',
                  'memory':'片段回忆', 'schedule':'日程', 'first_response':'首个完整响应（含工具往返）',
                  'history_bind':'历史校验', 'catalog':'记忆目录', 'index':'记忆索引',
                  'agent':'整轮处理', 'model':'模型调用', 'tools':'工具', 'vision':'图片识别',
                  'tts':'语音合成', 'send':'发送', 'bubble_gap':'文字分段等待',
                  'first_model':'首轮模型','next_model':'追加模型','http_headers':'等待响应头',
                  'model_primary':'主线路','model_backup':'备用线路','status_wait':'等候状态资料',
                  'review':'回复核验总计','grounding':'事实核对','expression':'措辞润色',
                  'first_interim':'自主接话送达','picture_handoff':'绘图交接'}
        times = row['phases_ms']
        lines.append('、'.join('{}{:.2f}秒'.format(label, times[k] / 1000) for k, label in labels.items() if k in times))
        if row['calls'].get('model'):
            lines.append('主模型调用{}次，文字分段加速{}次。'.format(row['calls']['model'], row['calls'].get('bubble_accelerated', 0)))
        for source, label in (('main','主模型'), ('vision','图片识别')):
            usage = row['reported_tokens'].get(source)
            lines.append(label + ('已报告 Token：输入{}（缓存命中{}），输出{}'.format(usage['input_other'] + usage['input_cached'], usage['input_cached'], usage['output']) if usage else '用量：未报告'))
        lines.append('部分耗时互相包含；Token只累计实际报告部分，未估算金额。')
        yield event.plain_result('\n'.join(lines))

    def allowed(self, event):
        if event.get_platform_name() != "aiocqhttp":
            return False
        config = self.context.get_config(event.unified_msg_origin)["platform_settings"]
        if not config.get("enable_id_white_list"):
            return True
        allowed = {str(value) for value in config.get("id_whitelist", [])}
        group = str(event.get_group_id() or "")
        return (
            (group in allowed)
            if group
            else (
                str(event.get_sender_id()) in allowed
                or event.unified_msg_origin in allowed
            )
        )

    @filter.event_message_type(filter.EventMessageType.ALL, priority=sys.maxsize - 50)
    async def incoming(self, event):
        if not self.allowed(event):
            return
        voice = bool(event.get_extra("dafeiyu_direct_voice_sources") or event.get_extra("dafeiyu_direct_voice_indices"))
        finish_voice_text(event)
        # OneBot notices/requests are also converted to private/group events.
        # They must not advance the chat epoch and invalidate a pending reply.
        raw = getattr(event.message_obj, "raw_message", None)
        if callable(getattr(raw, "get", None)) and raw.get("post_type") not in (
            None,
            "message",
        ):
            return
        parts = event.get_messages()
        if not str(event.message_str or "").strip():
            faces = [part for part in parts if isinstance(part, Face)]
            if faces:
                # Native QQ faces have no text prompt and are otherwise skipped
                # by the agent. Retain the original components for other plugins.
                face_names = {3: "发呆", 13: "呲牙", 14: "微笑"}
                face_text = " ".join(
                    "[QQ表情：{}]".format(
                        face_names.get(part.id, "编号{}".format(part.id))
                    )
                    for part in faces
                )
                event.message_str = face_text
                event.message_obj.message = parts + [Plain(face_text)]
            elif not any(
                isinstance(part, (File, Image, Record, Reply, Video)) for part in parts
            ):
                # Unsupported or empty input is a normal skip, not a failed reply.
                return
        key = event.unified_msg_origin + "|" + str(event.get_sender_id())
        # FishWorld deliberately reuses the owner's QQ session. Its event marker
        # comes from the dispatcher and cannot be set by quoting text in QQ.
        world_wake = bool(event.get_extra("fishworld_wake_id"))
        if world_wake:
            key += "|fishworld"
        text = str(event.message_str or "").strip()
        command = re.match(r"^[/!！]|^(?:查余额|查询余额|余额|记忆|发说说|写说说|过稿|拒稿)(?:\s|$)", text)
        private = not command and private_message(event)
        guarded = (private and getattr(self, "pending_turns", None) is not None
                   and str(event.get_sender_id()) not in {str(x) for x in self.context.get_config().get("admins_id") or ()})
        if guarded and self.pending_turns.busy(key, time.monotonic()):
            # Don't invalidate an in-flight answer by advancing its epoch.
            await self._suppress_private(event, key)
            return
        message_id = getattr(event.message_obj, "message_id", None)
        epoch = self.flow.observe(key, message_id)
        if epoch is None:
            event.stop_event()
            return
        self.replies.admit(event)
        if world_wake:
            self.flow.stats["standalone_world_wakes"] = self.flow.stats.get("standalone_world_wakes", 0) + 1
        event.set_extra("dafeiyu_flow_key", key)
        event.set_extra("dafeiyu_flow_epoch", epoch)
        # Explicit commands keep their current immediate handling.
        if command:
            return
        has_plain = any(
            isinstance(part, Plain) and part.text.strip()
            for part in event.get_messages()
        )
        if not has_plain and any(
            isinstance(part, Record) for part in event.get_messages()
        ):
            config = self.context.get_config(event.unified_msg_origin)
            # Successful native STT has already replaced each spoken Record with Plain.
            if config.get("provider_stt_settings", {}).get("enable") and not any(
                isinstance(part, (File, Image, Video)) for part in event.get_messages()
            ):
                await event.send(event.plain_result("这条语音没听清，可以再说一遍吗？"))
                self.replies.stats["audio_not_understood"] += 1
                event.stop_event()
                return
            model = (
                config.get("agent_runner", {})
                .get("config", {})
                .get("model", {})
                .get("provider_id")
            )
            provider = next(
                (row for row in config.get("provider", []) if row.get("id") == model),
                {},
            )
            modalities = provider.get("modalities")
            if (
                not config.get("provider_stt_settings", {}).get("enable")
                and modalities
                and "audio" not in modalities
            ):
                await event.send(
                    event.plain_result(system_notice('audio_input', dict(status='unsupported', text_input_available=True)))
                )
                self.replies.stats["audio_not_understood"] += 1
                event.stop_event()
                return
        if not text or any(
            not isinstance(part, (Plain, At)) for part in event.get_messages()
        ):
            if guarded:
                await self._claim_private(event, key)
            return
        # Each wake has its own completion callback. Keep it intact even if two
        # wakes arrive while the owner's consecutive messages are being combined.
        burst_key = (key, message_id) if world_wake else key
        # A trusted dispatch has its own bucket, callback and immutable ID.
        # There is no next fragment to collect. Retain observation/epoch and
        # continuation checks for this event, and ordinary QQ burst timing.
        pause = 0.0 if world_wake and world_session(event, event.unified_msg_origin) else None
        preview = None
        if (private and not voice and event.unified_msg_origin.startswith('dafeiyu-qq:FriendMessage:')
                and all(isinstance(part, Plain) for part in event.get_messages())):
            segments = raw.get("message")
            if not isinstance(segments, list) or all(isinstance(s, dict) and s.get("type") == "text" for s in segments):
                pause = private_pause(text)
                if pause is not None and pause>0:
                    # Preserve unfinished sentences and the full multi-message merge window.
                    pause=min(pause,.16 if pause<=.30 else .28)
                # Only use an existing long merge wait. The latest arrival owns
                # the burst. It still passes the normal conversation/ACL checks.
                try:
                    prior = self.flow.buckets.get(burst_key, {}).get('events', ())
                    if pause is None or prior:
                        meta = self.context.get_registered_star('dafeiyu_dialogue')
                        warm = getattr(getattr(meta, 'star_cls', None), 'warm_private_merge', None)
                        if getattr(meta, 'activated', False) and callable(warm):
                            query = '\n'.join([*(body for body, _ in prior), text])
                            preview = warm(event, query)
                except Exception as error:
                    logger.debug('Optional merge preview skipped: %s', type(error).__name__)
        combined = None
        try:
            with phase('merge_wait', event):
                combined = await self.flow.collect(burst_key, event, text, pause=pause)
        finally:
            if combined is None and isinstance(preview, asyncio.Task) and not preview.done():
                preview.cancel()
        if combined is None:
            event.stop_event()
            return
        if combined == text and await continuation_handled(event):
            event.stop_event()
            return
        if guarded and not await self._claim_private(event, key):
            return
        if combined != text:
            event.message_str = combined
            mentions = [part for part in event.get_messages() if isinstance(part, At)]
            event.message_obj.message = mentions + [Plain(combined)]

    async def _suppress_private(self, event, key):
        event.stop_event()
        self.flow.stats["burst_suppressed"] += 1
        now = time.monotonic()
        self.pending_turns.observe(key, now)
        if count := self.suppressed.add(now):
            try:
                directory = Path(get_astrbot_data_path()) / "plugin_data/dafeiyu_dialogue"
                await asyncio.to_thread(write_signal, directory, time.time(), count, suppressed=True)
            except OSError as error:
                logger.warning("Suppression counter unavailable: %s", type(error).__name__)

    async def _claim_private(self, event, key):
        if not self.pending_turns.claim(key, time.monotonic()):
            await self._suppress_private(event, key)
            return False
        event.set_extra("dafeiyu_pending_private", key)
        return True

    def fresh(self, event):
        key = event.get_extra("dafeiyu_flow_key")
        return (
            not key
            or event.get_extra("dafeiyu_flow_write", False)
            or self.flow.fresh(key, event.get_extra("dafeiyu_flow_epoch"))
        )

    @filter.on_llm_request(priority=-sys.maxsize - 100)
    async def reply_requested(self, event, request):
        if self.allowed(event) and not event.is_stopped():
            attach_action_facts(event, request)
            request._dafeiyu_voice_tones = event.get_extra(VOICE_TONES, ())
            self.replies.expect(event)
            if getattr(self,'inbox',None):
                self.inbox.prepare_followups(event,request)
            request_metrics(request, event)

    @filter.on_llm_request(priority=-1000035)
    async def outgoing_history(self, event, request):
        try:
            await self.outbound.prepare(event, request)
        except Exception as error:
            self.outbound.stats['record_failures'] += 1
            logger.warning('Private outgoing context unavailable: %s', type(error).__name__)

    @filter.on_llm_request(priority=-sys.maxsize - 400)
    async def resume_conversation(self,event,request):
        if not event.get_extra(RECOVERY):return
        request.func_tool=None
        request.system_prompt+=('\n这是一条刚在 QQ 重连后核实的来信。沿用原对话自然接话。'
                                '本次只聊天，不执行操作、不推断操作成败，也不补发旧消息。')

    @filter.on_llm_response(priority=sys.maxsize)
    async def first_model_response(self, event, response):
        turn = active(event)
        if turn and turn.agent_started is not None and 'first_response' not in turn.phases:
            turn.phases['first_response'] = max(0, time.monotonic() - turn.agent_started) * 1000

    @filter.on_llm_tool_respond()
    async def confirm_tool_delivery(self, event, tool, arguments, result):
        if (
            getattr(tool, "name", "") != "send_message_to_user"
            or not self.allowed(event)
            or result is None
            or getattr(result, "isError", False)
            or not getattr(event, "_has_send_oper", False)
            or not isinstance(arguments, dict)
        ):
            return
        messages=arguments.get('messages')
        if not isinstance(messages,list):return
        if not any(
            isinstance(message, dict)
            and (
                message.get("type") != "plain"
                or str(message.get("text", "")).strip()
            )
            for message in messages
        ):
            return
        confirmation = "Message sent to session " + event.unified_msg_origin
        if not any(
            str(getattr(part, "text", "")).strip() == confirmation
            for part in getattr(result, "content", [])
        ):
            return
        texts=[]
        for message in messages:
            # The native tool only renders text on plain components. A record's
            # optional text argument is ignored and is not a verified transcript.
            if isinstance(message,dict) and str(message.get('type','')).lower()=='plain' and str(message.get('text','')).strip():
                texts.append(Plain(str(message['text']).strip()))
        if owner_delivery_source(event) in ('world_share','world_progress'):
            # The tool's success text is a routing acknowledgement. Its wire observer
            # records actual components before this hook and never needs a second entry.
            if not event.get_extra('dafeiyu_world_tool_confirmed'):
                return
        else:
            self.replies.confirm_delivery(event,texts,'reply')
        state = self.replies.state(event)
        if state and not state["expired"]:
            state["sends"] += 1
            state["final_sends"] += 1
            state["send_started"] = True
            state["completed"] = True

    @filter.on_using_llm_tool(priority=sys.maxsize)
    async def protect_writes(self, event, tool, tool_args):
        turn = active(event)
        if turn:
            turn.tool_begin()
        name = getattr(tool, "name", "")
        if event.get_extra(RECOVERY):
            event.stop_event()
            raise RuntimeError("Recovered messages cannot execute tools")
        mutating = name in WRITES or (
            name == "jingjing_episodes"
            and (tool_args or {}).get("action") in ("save", "forget")
        )
        self.replies.tool_started(event, mutating)
        if mutating or name in ('world_do','world_go','world_friends','world_say','world_update'):
            self.inbox.record(event,UNSAFE)
        if name == "send_message_to_user":
            if owner_delivery_source(event) in ('world_share','world_progress'):
                event.set_extra('dafeiyu_world_tool_inflight', True)
                event.set_extra('dafeiyu_world_tool_confirmed', False)
            state = self.replies.state(event)
            if state:
                # The built-in tool bypasses event.send(). Finish any pending
                # progress notice before the tool can send its own message.
                async with state["send_lock"]:
                    state["send_started"] = True
        if mutating:
            event.set_extra("dafeiyu_flow_write", True)

    @filter.on_llm_tool_respond(priority=sys.maxsize)
    async def diagnostic_tool_done(self, event, tool, arguments, result):
        if getattr(tool,'name',None) == 'send_message_to_user':
            event.set_extra('dafeiyu_world_tool_inflight',False)
        turn = active(event)
        if turn:
            turn.tool_end()

    @filter.on_decorating_result(priority=sys.maxsize - 10)
    async def suppress_stale_reply(self, event):
        response = event.get_result()
        if (
            not response
            or not response.is_llm_result()
            or not event.get_extra("dafeiyu_flow_key")
        ):
            return
        if event.get_extra("dafeiyu_flow_write", False):
            return
        # Preserve the first answer. The QQ sender may yield its remaining chat
        # bubbles once a part has actually reached the owner.
        event.set_extra("dafeiyu_flow_ordinary", True)

    async def health_loop(self):
        await asyncio.sleep(8)
        failures = 0
        while True:
            client = None
            try:
                await self.outbound.observe_bot()
                platform = self.context.get_platform("aiocqhttp")
                client = getattr(platform, "bot", None)
                if client is None:
                    raise RuntimeError("QQ client unavailable")
                status = await asyncio.wait_for(client.get_status(), timeout=10)
                if status.get("online") is not True:
                    raise RuntimeError("QQ offline")
                self.inbox.online(platform,(load_state().get('qq')or{}).get('checked_at',0),check=bool(failures))
                failures = 0
                result("qq", "online", error_code=None, consecutive_failures=0)
            except asyncio.CancelledError:
                raise
            except Exception:
                failures += 1
                result("qq", "checking_failed", consecutive_failures=failures)
                if failures >= 2:
                    await problem(client, "qq", "QQ_OFFLINE")
            await self.diagnostics.flush()
            await asyncio.sleep(120)
