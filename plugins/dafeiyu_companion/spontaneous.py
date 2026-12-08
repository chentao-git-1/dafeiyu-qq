"""Grounded, model-led private initiative for the owner."""
import asyncio
from copy import deepcopy
import datetime as dt
from decimal import Decimal,InvalidOperation
import hashlib
from itertools import islice
import json
import time

from astrbot.api import logger
from dafeiyu.runtime.provenance import build
from astrbot.api.event import MessageChain
from astrbot.core.message.components import Plain
from dafeiyu.dialogue.growth import WORLD_ACTIONS
from dafeiyu.initiative.spontaneous_store import InitiativeStore, SELF_SHARE_KINDS, TZ
from dafeiyu.runtime.outbound import message_id
from dafeiyu.runtime.share_receipts import capture, rejected
from .conversation_evidence import recent_interactions, review_initiative
from .reply_expectation import expects_reply

OWNER='7000000001';SESSION='dafeiyu-qq:FriendMessage:'+OWNER

class InitiativeEngine:
    last_decision_log = None

    def __init__(self,plugin,store,clock=time.time):
        self.plugin=plugin;self.context=plugin.context;self.store=store;self.clock=clock
        self.lock=asyncio.Lock();self.current=None
        self.review_provider = None
        self.review_format_failures = 0
        self.review_retry_after = 0.0
        self.eval_failures = 0

    def load_review_provider(self):
        path = self.plugin.path.with_name('review_provider.json')
        try:
            config = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            logger.warning('[initiative-review] Could not read MiMo settings (%s)', type(error).__name__)
            return
        try:
            key, model = config['api_key'], config['model']
            if not all(isinstance(value, str) and value.strip() for value in (key, model)):
                raise ValueError('MiMo requires an API key and model')
            from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial

            self.review_provider = ProviderOpenAIOfficial({
                'id': 'mimo-initiative-review',
                'type': 'openai_chat_completion',
                'api_base': 'https://api.xiaomimimo.com/v1',
                'model': model.strip(),
                'key': [key.strip()],
                'timeout': 15,
                'custom_extra_body': {
                    'thinking': {'type': 'disabled'},
                    'max_tokens': 1024,
                    'temperature': 0.1,
                },
            }, self.context.provider_manager.provider_settings)
        except Exception as error:
            logger.warning('[initiative-review] Could not initialize MiMo (%s)', type(error).__name__)
        else:
            logger.info('[initiative-review] Loaded %s', self.review_provider.get_model())

    def active(self,name):
        meta=self.context.get_registered_star(name)
        return getattr(meta,'star_cls',None) if meta and meta.activated else None

    def current_mood(self):
        try:
            read = getattr(self.active("astrbot_plugin_fishworld"), "reply_wait_mood_view", None)
            return read(SESSION) if callable(read) else None
        except Exception as error:
            logger.warning("[initiative] Current mood unavailable (%s)", type(error).__name__)
            return None

    def semantic_controller(self):
        controller=self.active('dafeiyu_dialogue')
        return controller if controller and controller.owner_policy_enabled('initiative_policy_v2') else None
    def allowed(self):
        if OWNER in self.plugin.state.get('care_disabled', []):
            return False
        social=getattr(self.plugin,'social_engine',None)
        if social and (social.lock.locked() or social.store.peer(OWNER)['pending_since'] or social.store.active_for(OWNER)):return False
        cfg=self.context.get_config(SESSION)['platform_settings']
        if SESSION not in {str(x) for x in cfg.get('id_whitelist',[])}:return False
        from data.plugins.dafeiyu_social.access import can_notify
        if not can_notify(OWNER):return False
        balance=self.active('astrbot_plugin_dafeiyu_balance')
        if balance is None:return False
        status=balance.watch.status()
        try:
            value=Decimal(str(status.get('last_balance_cny')))
            return bool(value.is_finite() and value>=Decimal('0.70') and status.get('last_available') is True
                and 0<=self.clock()-float(status.get('last_checked_at') or 0)<=1800)
        except (InvalidOperation,ValueError,TypeError):return False
    async def care_allowed(self,topic):
        now=dt.datetime.fromtimestamp(self.clock(),TZ);state=self.plugin.state
        if OWNER in state.get('care_disabled',[]):return False
        if now.date().isoformat() in state.get('reserved_days',{}).get(OWNER,[]):return False
        for job in await self.context.cron_manager.list_jobs():
            p=job.payload or {}
            if p.get('dafeiyu_kind')=='followup' and p.get('dafeiyu_target')==OWNER and p.get('dafeiyu_topic')==topic:return False
        return True
    async def candidates(self):
        now=self.clock();today=dt.datetime.fromtimestamp(now,TZ).date()
        fresh_world = (row for row in self.world_candidates() if not self.store.used(row['id']))
        for source in islice(fresh_world, 2):
            yield source
        life=self.active('dafeiyu_life')
        if life:
            direction=await asyncio.to_thread(getattr(getattr(life,'engine',None),'direction_profile',lambda:None))
            if direction and direction['status']=='intent':
                source={'id':direction['id'],'kind':'intention','day':dt.datetime.fromtimestamp(direction['updated'],TZ).date().isoformat(),
                    'note':direction['question']+'\n'+direction['next_step'],'version':direction['version'],
                    'status':'intent','activity':direction['kind']}
                if not self.store.used(source['id']):yield source
            for source in await asyncio.to_thread(self.life_candidates, life):
                if not self.store.used(source['id']):yield source
        natural=self.active('dafeiyu_natural_chat')
        if not natural:return
        for source in await asyncio.to_thread(self.conversation_candidates):
            if not self.store.used(source['id']):yield source
        controller=self.semantic_controller()
        if controller and controller.feature('learning_v2'):
            for row in controller.learning_store().current(OWNER,SESSION):
                if row['kind']!='event' or row['status'] not in ('planned','ongoing') or not row['event_day']:continue
                try:day=dt.date.fromisoformat(row['event_day'])
                except ValueError:continue
                if day>=today or not 0<=now-row['updated']<=48*3600:continue
                source={'id':row['id'],'kind':'care','learned_id':row['id'],'version':row['version'],
                    'topic':row['summary'],'day':row['event_day'],'evidence':row['evidence']}
                if not self.store.used(source['id']) and await self.care_allowed(source['topic']):yield source
        for row in natural.store.search(owner=OWNER,limit=20):
            if row['kind']!='event' or row['phase'] not in ('planned','ongoing') or not row['event_day']:continue
            try:day=dt.date.fromisoformat(row['event_day'])
            except ValueError:continue
            if day>=today or not 0<=now-row['updated']<=48*3600:continue
            source={'id':'episode:'+str(row['id']),'kind':'care','episode_id':row['id'],
                'updated':row['updated'],'topic':row['topic'],'day':row['event_day'],'evidence':row['evidence'][:500]}
            if not self.store.used(source['id']) and await self.care_allowed(source['topic']):yield source

    def world_candidates(self):
        fish = self.active('astrbot_plugin_fishworld')
        read = getattr(fish, 'owner_daily_activities', None)
        if not callable(read):
            return []
        try:
            rows = read(SESSION)
        except (RuntimeError, ValueError) as error:
            logger.warning('[initiative] Daily FishWorld activities unavailable (%s)', type(error).__name__)
            return []
        result = []
        for row in rows:
            when = dt.datetime.fromtimestamp(row['at'], TZ)
            note = row['note'] if 'note' in row else WORLD_ACTIONS[row['activity']]
            result.append(dict(id='world_activity:' + row['id'], kind='world_activity', day=when.date().isoformat(),
                               occurred_at=when.isoformat(timespec='minutes'), note=note))
        return result

    def life_candidates(self, life, work_id=None):
        recent = getattr(life, 'recent_public_works', None)
        records = recent(work_id) if callable(recent) else [life.public_context()]
        now = self.clock()
        sources = []
        for record in records:
            if not record or not 0 <= now - record.get('completed_at', 0) <= 48 * 3600:
                continue
            candidate_id = str(record['id'])
            if work_id is None or candidate_id == work_id:
                sources.append({'id': candidate_id, 'kind': 'life', 'day': record['day'], 'activity': record['kind'],
                                'note': record['note'], 'thought': record['thought'], 'completed_at': record['completed_at'],
                                'source': deepcopy(record.get('source', {}))})
        return sources

    def conversation_candidates(self, *, before=None, include_message_id=None):
        natural=self.active('dafeiyu_natural_chat')
        if not natural or not callable(getattr(natural,'exchange_store',None)):return []
        from dafeiyu.dialogue.catalog import MemoryCatalog
        from dafeiyu.memory.interaction import privacy_time
        path=natural.exchange_store().path
        rows=MemoryCatalog._read(path,"SELECT id,human,reply,at FROM exchanges WHERE qq=? AND origin=? AND at>=? "
            "AND message_id NOT GLOB 'fishworld_*' AND human NOT LIKE '【鱼的世界后台唤醒；%' "
            "AND (? IS NULL OR at<=? OR message_id=?) ORDER BY at DESC,id DESC LIMIT 6",
            (OWNER,SESSION,max(self.clock()-7*86400,privacy_time(path,SESSION)),before,before,include_message_id))
        result=[]
        for row in rows:
            if not row['human'] or not 0<=self.clock()-row['at']<=7*86400:continue
            key=hashlib.sha256(json.dumps([OWNER,SESSION,row['id'],row['human'],row['at']],ensure_ascii=False).encode()).hexdigest()[:24]
            result.append(dict(id='conversation:'+key,kind='conversation',day=dt.datetime.fromtimestamp(row['at'],TZ).date().isoformat(),
                evidence=row['human'],evidence_speaker='主人，对听澜说',tinglan_reply=row['reply'],
                recorded_at=row['at'],exchange_id=row['id']))
        return result
    async def source_valid(self,source):
        if source['kind']=='world_activity':
            return source in self.world_candidates()
        if source['kind']=='conversation':
            return source in await asyncio.to_thread(self.conversation_candidates)
        if source['kind']=='intention':
            life=self.active('dafeiyu_life')
            current=await asyncio.to_thread(getattr(getattr(life,'engine',None),'direction_profile',lambda:None))
            return bool(current and current['status']=='intent' and current['id']==source['id']
                and current['version']==source['version'] and current['question']+'\n'+current['next_step']==source['note'])
        if source['kind']=='care':
            if source.get('learned_id'):
                controller=self.semantic_controller()
                rows=controller.learning_store().current(OWNER,SESSION) if controller else []
                row=next((r for r in rows if r['id']==source['learned_id']),None)
                return bool(row and row['version']==source['version'] and row['status'] in ('planned','ongoing')
                    and await self.care_allowed(source['topic']))
            natural=self.active('dafeiyu_natural_chat')
            row=natural.store.get(source['episode_id']) if natural else None
            return bool(row and row['owner']==OWNER and row['phase'] in ('planned','ongoing') and row['updated']==source['updated']
                and await self.care_allowed(source['topic']))
        life = self.active('dafeiyu_life')
        return bool(life and source in await asyncio.to_thread(self.life_candidates, life, source['id']))
    async def tick(self):
        if self.semantic_controller():return await self.tick_semantic()
        await self.reconcile()
        await asyncio.to_thread(self.store.diagnose,'skip','semantic_controller_unavailable')

    async def review(self, provider, source, body, recent, previous, controller):
        if self.review_provider is not None and time.monotonic() >= self.review_retry_after:
            try:
                reviewer = controller.metered_provider(self.review_provider, 'initiative_review')
                verdict = await review_initiative(reviewer, source, body, recent, previous)
            except ValueError as error:
                # The structured reviewer has already retried its schema once for this candidate.
                self.review_format_failures += 1
                if self.review_format_failures >= 2:
                    self.review_retry_after = time.monotonic() + 600
                logger.warning('[initiative-review] MiMo returned no usable verdict (%s); using the session model', str(error)[:120])
            except Exception as error:
                logger.warning('[initiative-review] MiMo failed (%s), using the session model', type(error).__name__)
            else:
                self.review_format_failures = 0
                self.review_retry_after = 0.0
                return verdict
        return await review_initiative(provider, source, body, recent, previous)

    async def question_receipt(self, body, since):
        social = getattr(self.plugin, 'social_engine', None)
        if social is None:
            return None
        try:
            return await asyncio.to_thread(social.receipt, OWNER, body, since)
        except Exception as error:
            logger.warning('[initiative] Could not verify private delivery (%s)', type(error).__name__)
            return None

    async def skipped(self, reason):
        if self.last_decision_log != reason:
            logger.info('[initiative-decision] outcome=%s', reason)
            await asyncio.to_thread(self.store.diagnose,'skip',reason)
        self.last_decision_log = reason

    async def reconcile(self):
        plugin = getattr(self, 'plugin', None)
        path = getattr(plugin, 'path', None)
        if path is not None:
            confirmed = await asyncio.to_thread(self.store.reconcile_shares,
                path.parent.parent/'dafeiyu_runtime/outgoing.db', OWNER,
                allow_followup=OWNER not in plugin.state.get('care_disabled', []))
            for source in confirmed:
                logger.info('[owner-delivery] source=%s reconciled=true %s', source, build())

    async def send_tracked(self, key, body):
        # AstrBot returns True when it finds the platform, even if there is no QQ message ID.
        with capture(OWNER, key) as attempt:
            try:
                result = await asyncio.wait_for(self.context.send_message(SESSION, MessageChain(chain=[Plain(body)])), 40)
            except Exception as error:
                result = error  # Timeouts have an unknown outcome. A negative OneBot response is definite.
        mid = attempt.message_id or message_id(result)
        if mid:
            source = await asyncio.to_thread(self.store.confirm_dispatch, key, mid, self.clock(),
                allow_followup=OWNER not in self.plugin.state.get('care_disabled', []))
            if source:
                logger.info('[owner-delivery] source=%s %s', source, build())
        else:
            failed = rejected(result)
            await asyncio.to_thread(self.store.unconfirmed_share, key, failed=failed)
            logger.info('[initiative-delivery] outcome=%s', 'failed' if failed else 'waiting_receipt')

    async def tick_semantic(self):
        if self.lock.locked():return
        async with self.lock:
            await self.reconcile()
            await asyncio.to_thread(self.store.diagnose,'check')
            due=await asyncio.to_thread(self.store.due)
            if not due or not await asyncio.to_thread(self.store.eligible):
                await self.skipped('not_due_or_waiting')
                return
            if not self.allowed():
                await self.skipped('notification_unavailable')
                return
            day,slot=due;epoch=await asyncio.to_thread(self.store.epoch);controller=self.semantic_controller()
            if OWNER in getattr(controller,'learning_state_inflight',()):return
            sharing_again = await asyncio.to_thread(self.store.sharing_again_without_reply)
            candidates=[]
            other_candidates = 0
            async for candidate in self.candidates():
                if sharing_again and candidate['kind'] not in SELF_SHARE_KINDS:
                    continue
                candidates.append(candidate)
                if candidate['kind'] != 'world_activity':
                    other_candidates += 1
                    if other_candidates >= 12:break
            if not candidates:
                await self.skipped('no_candidates')
                return
            try:
                from dafeiyu.initiative.spontaneous_policy import choose_initiative
                from dafeiyu.dialogue.contracts import TurnContext
                turn=TurnContext(OWNER,SESSION,'dafeiyu-qq','initiative:'+day+':'+str(slot),self.clock())
                snapshot=await asyncio.to_thread(controller.catalog().read,turn,self.clock())
                recent=recent_interactions(snapshot.items,OWNER,SESSION)
                provider=await self.context.get_using_provider_async(SESSION)
                if provider is None:raise RuntimeError('Text provider unavailable')
                provider=controller.metered_provider(provider,'initiative')
                previous=await asyncio.to_thread(self.store.recent_sent)
                growth=await controller.growth_profile(turn) if callable(getattr(controller,'growth_profile',None)) else {}
                relationships=await controller.relationship_profile(turn) if callable(getattr(controller,'relationship_profile',None)) else []
                context_key=hashlib.sha256(json.dumps({'candidates':candidates,'recent':recent,'previous':previous,
                    'growth':growth,'relationship_memory':relationships,'epoch':epoch,
                    'sharing_again_without_reply':sharing_again},ensure_ascii=False,sort_keys=True).encode()).hexdigest()
                if not await asyncio.to_thread(self.store.claim_evaluation,day,slot,epoch,context_key,
                                               sharing_again=sharing_again):return
                self.current=(day,slot)
                timing=await asyncio.to_thread(self.store.timing_context, after=getattr(snapshot,'privacy_cutoff',0))
                timing['sharing_again_without_reply'] = sharing_again
                source,body,minutes,await_reply=await choose_initiative(provider,candidates,recent,previous,day,growth=growth,timing=timing,
                    relationships=relationships,include_schedule=True,include_reply_intent=True,mood=self.current_mood())
                await asyncio.to_thread(self.store.finish_evaluation,day,slot,'selected' if source else 'no_action',minutes)
                self.eval_failures = 0
                if not source:
                    await self.skipped('model_no_action')
                    return
                looks_like_question = expects_reply(body)
                wants_answer = await_reply if await_reply is not None else looks_like_question
                casual_share = (source['kind'] in SELF_SHARE_KINDS
                                and await_reply is False and not looks_like_question)
                if sharing_again and not casual_share:
                    await asyncio.to_thread(self.store.diagnose,'skip','waiting_for_owner_reply')
                    return
                if epoch!=await asyncio.to_thread(self.store.epoch) or not await self.source_valid(source):return
                if not await self.review(provider, source, body, recent, previous, controller):
                    await asyncio.to_thread(self.store.finish_evaluation,day,slot,'filtered',minutes)
                    await self.skipped('semantic_review_declined');return
                mode = 'question' if wants_answer else 'share' if casual_share else 'none'
                async with self.plugin.lock:
                    if (not self.allowed() or not await self.source_valid(source)
                            or not await asyncio.to_thread(self.store.reserve,day,slot,source['id'],source['kind'],epoch,
                                                         sharing_again=sharing_again)):return
                    if not await asyncio.to_thread(self.store.begin_send,day,slot,epoch,body,sharing_again=sharing_again,
                                                  reply_mode=mode,minutes=minutes):
                        await asyncio.to_thread(self.store.finish,day,slot,'cancelled','eligibility_changed');return
                    if source['kind']=='care':
                        self.plugin.state.setdefault('care_attempt_days',{})[OWNER]=day;self.plugin.save()
                self.last_decision_log = 'selected'
                await self.send_tracked(f'ordinary:{day}:{slot}', body)
            except asyncio.CancelledError:
                await asyncio.to_thread(self.store.finish_evaluation,day,slot,'unknown')
                await asyncio.to_thread(self.store.finish,day,slot,'unknown','interrupted');raise
            except Exception as error:
                self.eval_failures += 1
                backoff = min(60, 15 * (2 ** min(self.eval_failures - 1, 2)))
                logger.warning('[initiative] Evaluation failed (%s: %s); retry_in=%sm', type(error).__name__, str(error)[:140], backoff)
                await asyncio.to_thread(self.store.finish_evaluation,day,slot,'failed',backoff)
                await asyncio.to_thread(self.store.finish,day,slot,'failed',type(error).__name__)
                await asyncio.to_thread(self.store.diagnose,'error',type(error).__name__)
            finally:self.current=None
