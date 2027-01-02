"""Observe successful private API sends without changing or repeating delivery."""
import asyncio
import hashlib
import json
import logging
import math
import re
import time

from astrbot.core.agent.message import TextPart
from dafeiyu.runtime.share_receipts import matching, rejected
from dafeiyu.initiative import continuity
from .delivery import INTERIM_SEND, WORLD_TURN, owner_delivery_source, append_receipt, send_world
from dafeiyu.runtime.diagnostics import active
from dafeiyu.runtime.qq_connection import ACTIVE_REPLY,ConnectionGate
from dafeiyu.runtime.outbound import BOT, PREFIX, MARKER, OutboundStore, outgoing_text, message_id, bridge, reply_note

LOG = logging.getLogger(__name__)


class PrivateOutbound:
    def __init__(self, context, root):
        self.context = context
        self.store = OutboundStore(root / 'plugin_data/dafeiyu_runtime/outgoing.db')
        self.wrappers = []
        self.gate=ConnectionGate(root/'plugin_data/dafeiyu_runtime/onebot-maintenance.lock')
        self.stats = {'recorded': 0, 'record_failures': 0, 'history_added': 0}

    def allowed(self, qq):
        if not re.fullmatch(r'[1-9]\d{4,11}', str(qq)) or str(qq) == BOT:
            return False
        cfg = self.context.get_config(PREFIX + str(qq)).get('platform_settings', {})
        allowed = {str(x) for x in cfg.get('id_whitelist', [])}
        return not cfg.get('enable_id_white_list', True) or str(qq) in allowed or PREFIX + str(qq) in allowed

    async def cid(self, qq):
        manager = getattr(self.context, 'conversation_manager', None)
        getter = getattr(manager, 'get_curr_conversation_id', None)
        if not callable(getter):
            return '?'
        try:
            return str(await asyncio.wait_for(getter(PREFIX + str(qq)), timeout=.5) or '')
        except Exception:
            return '?'

    async def observe_bot(self):
        getter = getattr(self.context, 'get_platform', None)
        platform = getter('aiocqhttp') if callable(getter) else None
        bot = getattr(platform, 'bot', None)
        original = getattr(bot, 'call_action', None)
        if (platform is None or platform.meta().id != 'dafeiyu-qq' or not callable(original)
                or getattr(original, '_dafeiyu_outbound_owner', None) is self):
            return

        async def deliver(action,**params):
            async def current():
                if self.context.get_platform('aiocqhttp') is not platform or platform.bot is not bot:return False
                if getattr(bot.call_action,'_dafeiyu_outbound_owner',None) is not self:return False
                from dafeiyu.initiative.stickers import TRANSPORT
                stamp=TRANSPORT.get() or {}
                if stamp.get('fresh_draw') and not stamp['allowed']():return False
                target=str(params.get('user_id',''))
                share=matching(target)
                verify=stamp.get('verify_after_reconnect') or getattr(share,'verify_after_reconnect',None)
                if verify and not await verify():return False
                ticket=ACTIVE_REPLY.get()
                event=ticket['event'] if ticket else WORLD_TURN.get()
                if target and not self.allowed(target):return False
                if event:
                    if (event.get_extra('dafeiyu_semantic_forgetting')
                            or (event.get_extra('dafeiyu_reply_delivery') or {}).get('expired')):return False
                    if target and event.unified_msg_origin!=PREFIX+target:return False
                    epoch=event.get_extra('dafeiyu_context_epoch')
                    if type(epoch) is int:
                        meta=self.context.get_registered_star('dafeiyu_dialogue')
                        if not getattr(meta,'activated',False):return False
                        if epoch!=await asyncio.to_thread(meta.star_cls.learning_store().context_epoch):return False
                return True
            return await self.gate.deliver(bot,original,action,params,still_current=current)

        async def observe_action(action, **params):
            target = str(params.get('user_id', ''))
            private = action == 'send_private_msg' or action == 'send_msg' and params.get('message_type') == 'private'
            # A confirmed QQ reaction is neither another initiative nor a
            # photograph. Never let it satisfy an outstanding text receipt.
            from dafeiyu.initiative.stickers import TRANSPORT, SPEECH, GROUP
            stamp = TRANSPORT.get()
            if (stamp is not None and private and stamp['target']==target
                    and str(params.get('self_id', BOT))==BOT):
                if stamp.get('fresh_draw') and not stamp['allowed']():
                    stamp['rejected']=True
                    return False
                if stamp.get('album') or stamp.get('fresh_draw'):
                    parts=params.get('message')
                    if not (isinstance(parts,list) and len(parts)==1 and parts[0].get('type')=='image'
                            and parts[0].get('data',{}).get('file')):
                        stamp['rejected']=True
                        return False
                    # Validate the original single-image payload first. Only this
                    # fixed caption can travel in the same owner photo message.
                    if (stamp.get('fresh_draw') is True and stamp.get('clothing_note') is True
                            and target==continuity.OWNER and not stamp.get('album') and not stamp.get('qq_sticker')):
                        params['message'] = [parts[0], {'type':'text','data':{'text':'衣服可能和实际穿着有出入。'}}]
                    started=time.monotonic()
                if stamp.get('qq_sticker'):
                    # AstrBot converts Image to file-only data. Restore the QQ
                    # sticker subtype here, exclusively for this one pack send.
                    parts = params.get('message')
                    if not (isinstance(parts,list) and len(parts)==1 and parts[0].get('type')=='image'
                            and parts[0].get('data',{}).get('file')):
                        stamp['rejected']=True
                        return False
                    params['message'] = [dict(type='image', data=dict(parts[0]['data'], sub_type=1,
                                                                        summary='[动画表情]'))]
                try:
                    result = await deliver(action, **params)
                except Exception as error:
                    stamp['rejected'] = rejected(error)
                    raise
                finally:
                    if stamp.get('album') or stamp.get('fresh_draw'):
                        stamp['onebot_ms']=round((time.monotonic()-started)*1000)
                stamp['rejected'] = rejected(result)
                stamp['mid'] = message_id(result)
                return result
            if private and target==continuity.OWNER and str(params.get('self_id', BOT))==BOT and params.get('message'):
                params['message']=continuity.clean_wire(params['message'])
                if not params['message']:
                    LOG.info('[owner-repeat] source=wire outcome=internal_only')
                    return False
            interim = INTERIM_SEND.get() == (PREFIX+target, outgoing_text(params.get('message')))
            capture = False
            share = None
            world = False
            try:
                turn = active()
                same_agent = (turn is not None and turn.calls.get('agent_runs')
                              and turn.session == hashlib.sha256((PREFIX + target).encode()).hexdigest()[:16])
                permitted = private and self.allowed(target) and str(params.get('self_id', BOT)) == BOT
                share = matching(target) if permitted else None
                # FishWorld deliberately skips the synthetic turn's native history.
                # Only send_world's peer-scoped QQ call represents a visible reply.
                world = share is not None and share.key.startswith('world:')
                capture = permitted and (world or interim or not same_agent)
            except Exception:
                self.stats['record_failures'] += 1
            conversation = await self.cid(target) if capture else ''
            # An exception or unknown result never becomes a confirmed entry.
            speech = SPEECH.get()
            group = action=='send_group_msg' or action=='send_msg' and params.get('message_type')=='group'
            origin = PREFIX+target if private else GROUP+str(params.get('group_id','')) if group else None
            if speech and speech[1]==origin and str(params.get('self_id', BOT))==BOT:
                sender, _, actor, body, lane, query = speech
                # Store readable speech for memory, delivery matching and
                # follow-ups. Convert only a copy passed to the QQ adapter.
                receipt = await sender.dispatch(deliver, action, params, origin, actor, body, lane, query)
            else:
                receipt = await deliver(action, **params)
            if share and (mid := message_id(receipt)):
                share.message_id = mid
            try:
                text = outgoing_text(params.get('message')) if capture else ''
                # Preserve the order summary in the same private conversation.
                # Single-use control codes are never part of the model history.
                if text and share and share.key.startswith('meal:'):
                    text = text.partition('\n确认外卖 ')[0]
                if text:
                    source = 'fishworld' if world else 'interim' if interim else 'private_api'
                    # record() commits the visible body and the share receipt together.
                    if await asyncio.to_thread(self.store.record, target, text, receipt, conversation, source):
                        self.stats['recorded'] += 1
                elif share:
                    await asyncio.to_thread(self.store.record_share, target, receipt)
            except Exception as error:
                self.stats['record_failures'] += 1
                LOG.warning('Confirmed private history not saved: %s', type(error).__name__)
            return receipt

        async def call_action(action, **params):
            event = WORLD_TURN.get()
            target = str(params.get('user_id', ''))
            private = action == 'send_private_msg' or action == 'send_msg' and params.get('message_type') == 'private'
            if (event is None or not private or matching(target) or str(params.get('self_id', BOT)) != BOT
                    or event.unified_msg_origin != PREFIX+target or not event.get_extra('dafeiyu_world_tool_inflight')):
                return await observe_action(action, **params)
            parts = params.get('message')
            media = [p.get('type') for p in parts if isinstance(p,dict)] if isinstance(parts,list) else []
            media = ['audio' if kind=='record' else kind for kind in media if kind in ('record','image')]
            source = owner_delivery_source(event,media)
            if source not in ('world_share','world_progress') or not self.allowed(target):
                return await observe_action(action, **params)
            result, mid = await send_world(event, source, lambda: observe_action(action, **params))
            if mid:
                text = outgoing_text([p for p in parts if isinstance(p,dict) and p.get('type') in ('plain','text')]
                                     if isinstance(parts,list) else parts)
                append_receipt(event,text,'reply',media,mid)
                event.set_extra('dafeiyu_world_tool_confirmed',True)
            return result

        call_action._dafeiyu_outbound_owner = self
        bot.call_action = call_action
        self.wrappers.append((bot, original, call_action))

    async def seed_balance(self, root):
        path = root / 'plugin_data/astrbot_plugin_dafeiyu_balance/state.json'
        if not path.exists():
            return
        try:
            from dafeiyu.balance.reply_context import notice_records, latest_notice
            state = json.loads(await asyncio.to_thread(path.read_text, encoding='utf-8-sig'))
            now = time.time()
            for qq in {r['qq'] for r in notice_records(state, None, now)}:
                if not self.allowed(qq):
                    continue
                row = latest_notice(state, qq, now)
                if row:
                    cid = await self.cid(qq)
                    await asyncio.to_thread(self.store.record, qq, row['text'], {'message_id': row['id']}, cid, 'balance_legacy', row['at'])
        except Exception as error:
            self.stats['record_failures'] += 1
            LOG.warning('Legacy private history not imported: %s', type(error).__name__)

    async def prepare(self, event, req):
        raw = getattr(getattr(event, 'message_obj', None), 'raw_message', None)
        uid = str(event.get_sender_id())
        if (event.get_platform_name() != 'aiocqhttp' or event.get_platform_id() != 'dafeiyu-qq'
                or not event.is_private_chat() or event.unified_msg_origin != PREFIX + uid
                or not isinstance(raw, dict) or raw.get('post_type') != 'message'
                or str(raw.get('self_id')) != BOT or str(raw.get('user_id')) != uid
                or event.get_extra('fishworld_wake_id')
                or event.get_extra('cron_job', None) or event.get_extra('cron_payload', None)
                or not self.allowed(uid)):
            return
        stamp = raw.get('time')
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp) or not 0 <= time.time() - stamp <= 300:
            return
        conversation = str(getattr(getattr(req, 'conversation', None), 'cid', '') or '')
        if not conversation:
            conversation = await self.cid(uid)
        if conversation == '?':
            return
        source = event.get_extra('jingjing_original_input', {}) or {}
        human = str(source.get('text', event.message_str) or '')
        parts = getattr(req, 'extra_user_content_parts', None)
        if parts is None:
            parts = [];req.extra_user_content_parts = parts
        # The old balance hook remains a fallback when this shared entry is unavailable.
        parts[:] = [p for p in parts if not isinstance(p, TextPart) or not p.text.startswith((MARKER, '【本会话已经发出的饭钱消息】'))]
        from dafeiyu.memory.exchanges import explicit_all, unresolved_forget
        # This hook prepares evidence, never deletes on a text match. Only
        # the verified privacy decision may commit a scoped deletion.
        if explicit_all(human):
            # Don't re-inject the very messages the speaker is asking to forget.
            # There is no need to select individual IDs for a full withdrawal.
            event.set_extra('dafeiyu_confirmed_outgoing', [])
            event.set_extra('jingjing_outbound_managed', True)
            return
        if unresolved_forget(human):
            req.system_prompt = (getattr(req,'system_prompt','') or '') + (
                '\n对方这次说的遗忘对象不明确。结合上下文判断是否只想放下话题；若确实想删记录而对象不清，'
                '自然地问清是哪件事。本轮没有删除旧记录，不要说已经删除。')
        rows = await asyncio.to_thread(self.store.recent, uid, conversation, stamp)
        event.set_extra('dafeiyu_confirmed_outgoing',rows)
        event.set_extra('jingjing_outbound_managed', await asyncio.to_thread(self.store.manages_peer, uid))
        history = event.get_extra('jingjing_actual_chat', []) or []
        if rows and not getattr(req, 'contexts', None):
            # With no native turns, keep the whole ordered batch, not just its first bubble.
            req.contexts = [{'role': 'assistant', 'content': row['anchor']} for row in rows]
            self.stats['history_added'] += len(rows)
        else:
            for row in rows:
                contexts, added = bridge(req.contexts, row, history)
                if added:
                    req.contexts = contexts
                    self.stats['history_added'] += 1
        for row in rows:
            if not row['cid']:
                await asyncio.to_thread(self.store.bind, uid, row['id'], conversation)
        if rows and not event.get_extra('dafeiyu_generation_contract',False):
            parts.append(TextPart(text=reply_note(rows, human, history)))

    def close(self):
        self.gate.closed=True
        for bot, original, wrapper in reversed(self.wrappers):
            if getattr(bot, 'call_action', None) is wrapper:
                bot.call_action = original
        self.wrappers.clear()

    def status(self):
        return dict(self.store.status(), **self.stats, observer_active=any(getattr(bot, 'call_action', None) is wrapper for bot, _, wrapper in self.wrappers),
                    connection_waiting=self.gate.waiting,connection_resumed=self.gate.resumed,
                    connection_expired=self.gate.expired,maintenance_lock_error=self.gate.lock_warning)
