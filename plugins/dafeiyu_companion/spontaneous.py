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
from dafeiyu.runtime.provider_health import routes
from dafeiyu.runtime import model_routes
from dafeiyu.initiative import activity_progress, continuity
from dafeiyu.dialogue.growth import WORLD_ACTIONS
from dafeiyu.initiative.spontaneous_store import InitiativeStore, SELF_SHARE_KINDS, TZ, initiative_signals
from dafeiyu.runtime.outbound import message_id
from dafeiyu.initiative import stickers
from dafeiyu.runtime.share_receipts import capture, rejected
from .conversation_evidence import interaction_view, recent_interactions, review_initiative
from .initiative_progress import ConversationProgress, claims
from .reply_expectation import expects_reply
from .qq_delivery import send_body

OWNER='7000000001';SESSION='dafeiyu-qq:FriendMessage:'+OWNER

def _provider_unavailable(error):
    """Distinguish a transport/account failure from a decision not to speak."""
    for _ in range(4):
        code=getattr(error,'status_code',None) or getattr(getattr(error,'response',None),'status_code',None)
        words=str(error).lower()
        if any(k in words for k in ("content_filter","content_policy","moderation","data_inspection","内容安全")):
            return False
        if isinstance(error,(TimeoutError,ConnectionError)) or type(error).__name__ in ("APIConnectionError","APITimeoutError"):
            return True
        if code in (401,402,403,408,429) or isinstance(code,int) and 500<=code<600:return True
        if code==400 and any(v in words for v in ('access denied','arrearage')):return True
        attempt=getattr(error,"last_attempt",None)
        inner=attempt.exception() if attempt and attempt.done() and not attempt.cancelled() else error.__cause__
        if not isinstance(inner,Exception) or inner is error:return False
        error=inner
    return False


class _InitiativeText:
    """Session fallback for one evaluation, never for a send or a game action."""
    def __init__(self,context,controller,provider):
        self.context=context
        self.controller=controller
        self.provider=provider
        self.primary=provider
        self.remaining=None
        self.open_design=(getattr(provider,'provider_config',None) or {}).get('id') == model_routes.PRIMARY
        if not self.open_design and routes.avoid(provider):
            try:
                options=routes.order(provider,self._configured())
                self.provider=options[0]
                self.remaining=options[1:]
            except (AttributeError,KeyError,TypeError):pass
        self.writer=controller.metered_provider(self.provider,'initiative')

    def _configured(self):
        ids=self.context.get_config(SESSION)['agent_runner']['config']['model'].get('fallback_provider_ids',[])
        if not ids:return []
        from astrbot.core.astr_main_agent import _get_fallback_chat_providers
        return _get_fallback_chat_providers(self.primary,self.context,ids)

    def _alternates(self):
        if self.remaining is None:
            try:
                self.remaining=sorted(self._configured(),key=routes.avoid)
            except (AttributeError,KeyError,TypeError):
                self.remaining=[]
        return self.remaining

    def decision_timeout(self):
        # Only the background choice can borrow extra time. No model is run
        # in parallel and no new conversation or action is generated on retry.
        return 38 if self._alternates() else 30

    async def text_chat(self,**kwargs):
        pure=kwargs.get('func_tool') is None and not kwargs.get('contexts')
        if pure and kwargs.get('request_max_retries')==0:
            self._alternates()
        started=time.monotonic()
        attempt=0
        while True:
            attempt+=1
            handoff=pure and bool(self.remaining)
            primary=self.provider is self.primary
            begin=time.monotonic()
            outcome='cancelled'
            try:
                with model_routes.managed_fallback():
                    call=self.writer.text_chat(**kwargs)
                    timeout=18 if self.open_design or not primary else 12
                    result=await asyncio.wait_for(call,timeout) if handoff else await call
                outcome='model_error'
                if result is not None and getattr(result,"role","")!="err":
                    routes.success(self.provider,"initiative",switched=self.primary is not self.provider)
                    outcome='ok'
                return result
            except Exception as error:
                outcome=type(error).__name__
                if not pure or not _provider_unavailable(error):raise
                routes.failure(self.provider,error,"initiative")
                if not self._alternates():raise
                alternate=self.remaining.pop(0)
                self.writer=self.controller.metered_provider(alternate,'initiative')
                self.provider=alternate
                outcome+=':handoff'
            finally:
                end=time.monotonic()
                logger.info('[initiative-route] lane=%s attempt=%d result=%s elapsed_ms=%d total_ms=%d',
                            'primary' if primary else 'fallback',attempt,outcome,
                            round((end-begin)*1000),round((end-started)*1000))


def _failure_kind(error):
    """Only fixed categories may reach logs. Parser messages can include private source IDs."""
    if isinstance(error,json.JSONDecodeError):return 'json'
    if not isinstance(error,ValueError):return 'runtime'
    reason=error.args[0] if error.args and isinstance(error.args[0],str) else ''
    if reason=='Unavailable reaction':return 'proposal'
    if reason.startswith('Initiative lacks a current source'):return 'source'
    if reason.startswith('Invented recent interaction'):return 'interaction'
    if reason.startswith(('Invalid initiative comparison','Missing compared source','Invalid compared source')):
        return 'comparison'
    if reason.startswith(('Missing conversation speaker','Invalid conversation speaker')):return 'attribution'
    if reason.startswith(('Unexpected initiative','Invalid initiative','No-action decision','Expected JSON object')):
        return 'schema'
    return 'other'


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
        if model_routes.paired(self.context.get_config(SESSION)):
            # Reuse the evaluation's session pair for review. No private MiMo client.
            return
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
        if social and social.lock.locked():return False
        if social and not self.store.independent_topics and (
                social.store.peer(OWNER)['pending_since'] or social.store.active_for(OWNER)):
            return False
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
        fresh_world = (row for row in self.world_candidates()
                       if not self.store.used(row['id'], *row.get('also_recorded_as', ())))
        for source in islice(fresh_world, 2):
            yield source
        life=self.active('dafeiyu_life')
        if life:
            direction=await asyncio.to_thread(getattr(getattr(life,'engine',None),'direction_profile',lambda:None))
            if direction and direction['status']=='intent':
                source={'id':direction['id'],'kind':'intention','day':dt.datetime.fromtimestamp(direction['updated'],TZ).date().isoformat(),
                    'note':direction['question']+'\n'+direction['next_step'],'version':direction['version'],
                    'status':'intent','activity':direction['kind'],'updated':direction['updated']}
                if not self.store.used(source['id']):yield source
            for source in await asyncio.to_thread(self.life_candidates, life):
                if not self.store.used(source['id']):yield source
        natural=self.active('dafeiyu_natural_chat')
        if not natural:return
        for source in await asyncio.to_thread(self.conversation_candidates, include_memories=True):
            if not self.store.used(source['id']):yield source
        controller=self.semantic_controller()
        if controller and controller.feature('learning_v2'):
            for row in controller.learning_store().current(OWNER,SESSION):
                if row['kind']!='event' or row['status'] not in ('planned','ongoing') or not row['event_day']:continue
                try:day=dt.date.fromisoformat(row['event_day'])
                except ValueError:continue
                if day>=today or not 0<=now-row['updated']<=48*3600:continue
                source={'id':row['id'],'kind':'care','learned_id':row['id'],'version':row['version'],
                    'topic':row['summary'],'day':row['event_day'],'evidence':row['evidence'],'updated':row['updated']}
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
                               occurred_at=when.isoformat(timespec='minutes'), recorded_at=row['at'], note=note))
            if row.get('also_recorded_as'):
                result[-1]['also_recorded_as'] = ['world_activity:' + key for key in row['also_recorded_as']]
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

    def conversation_candidates(self, *, before=None, include_message_id=None, include_memories=False):
        natural=self.active('dafeiyu_natural_chat')
        if not natural or not callable(getattr(natural,'exchange_store',None)):return []
        from dafeiyu.dialogue.catalog import MemoryCatalog
        from dafeiyu.memory.interaction import privacy_time
        path=natural.exchange_store().path
        rows=MemoryCatalog._read(path,"SELECT id,human,reply,at FROM exchanges WHERE qq=? AND origin=? AND confirmed=1 AND at>=? "
            "AND message_id NOT GLOB 'fishworld_*' AND human NOT LIKE '【鱼的世界后台唤醒；%' "
            "AND (? IS NULL OR at<=? OR message_id=?) ORDER BY at DESC,id DESC LIMIT 6",
            (OWNER,SESSION,max(self.clock()-7*86400,privacy_time(path,SESSION)),before,before,include_message_id))
        from dafeiyu.dialogue.owner_recall import reminiscences
        from dafeiyu.memory.owner_days import safe, FICTION
        result=[]
        for row in rows:
            if not (safe(row['human']) and safe(row['reply'])) or FICTION.search(row['human']):continue
            if not 0<=self.clock()-row['at']<(1 if include_memories else 7)*86400:continue
            result.append(self.conversation_source(row))
        if (include_memories and before is None and path.name=='interaction.db'
                and path.parent.name=='dafeiyu_natural_chat' and path.parent.parent.name=='plugin_data'):
            # Exclude used sources before choosing the shortlist. Otherwise three
            # previously sent memories can hide all the remaining older days.
            attempted = MemoryCatalog._read(path.parent.parent/'dafeiyu_companion/proactive.db',
                "SELECT source FROM attempts WHERE kind='conversation'", ())
            used = {r['source'] for r in attempted}
            archive = reminiscences(path.parents[2],self.clock(),result,
                                     used=lambda row:self.conversation_source(row)['id'] in used)
            old = [dict(self.conversation_source(row),recollection=True) for row in archive]
            if old:
                # Keep the latest turn in view, then offer other dates before
                # less recent turns from the very same conversation.
                result = old[:1] + result[:1] + old[1:] + result[1:]
        return result

    @staticmethod
    def conversation_source(row):
        key=hashlib.sha256(json.dumps([OWNER,SESSION,row['id'],row['human'],row['at']],ensure_ascii=False).encode()).hexdigest()[:24]
        return dict(id='conversation:'+key,kind='conversation',day=dt.datetime.fromtimestamp(row['at'],TZ).date().isoformat(),
            evidence=row['human'],evidence_speaker='主人，对听澜说',tinglan_reply=row['reply'],
            recorded_at=row['at'],recorded_beijing=dt.datetime.fromtimestamp(row['at'],TZ).isoformat(timespec='seconds'),
            exchange_id=row['id'])
    async def source_valid(self,source):
        if source['kind']=='album':
            album=getattr(self.semantic_controller(),'memory_album',None)
            return bool(album and await album.valid_source(source))
        if source['kind']=='world_activity':
            return source in self.world_candidates()
        if source['kind']=='conversation':
            return source in await asyncio.to_thread(self.conversation_candidates, include_memories=bool(source.get('recollection')))
        if source['kind']=='intention':
            if source.get('id','').startswith("living:"):
                book=getattr(self.semantic_controller(),"personal_book",None)
                return bool(book and book.ready and book.data["epoch"]==await asyncio.to_thread(book.epoch)
                            and source in book.sources(self.clock()))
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
        controller=self.semantic_controller()
        if controller:
            try:return await self.tick_semantic()
            finally:
                probe=getattr(controller,"personal_health",None)
                if callable(probe):probe()
        await self.reconcile()
        await asyncio.to_thread(self.store.diagnose,'skip','semantic_controller_unavailable')

    async def review(self, provider, source, body, recent, previous, controller, progress=None):
        if self.review_provider is not None and time.monotonic() >= self.review_retry_after:
            try:
                reviewer = controller.metered_provider(self.review_provider, 'initiative_review')
                verdict = await review_initiative(reviewer, source, body, recent, previous, progress)
            except ValueError as error:
                # The structured reviewer has already retried its schema once for this candidate.
                self.review_format_failures += 1
                if self.review_format_failures >= 2:
                    self.review_retry_after = time.monotonic() + 600
                logger.warning('[initiative-review] MiMo returned no usable verdict (%s); using the session model', _failure_kind(error))
            except Exception as error:
                logger.warning('[initiative-review] MiMo failed (%s), using the session model', type(error).__name__)
            else:
                self.review_format_failures = 0
                self.review_retry_after = 0.0
                return verdict
        return await review_initiative(provider, source, body, recent, previous, progress)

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

    async def filtered(self, day, slot, minutes, reason):
        await asyncio.to_thread(self.store.finish_evaluation,day,slot,'filtered',minutes)
        await self.skipped(reason)

    async def reconcile(self):
        plugin = getattr(self, 'plugin', None)
        path = getattr(plugin, 'path', None)
        if path is not None:
            confirmed = await asyncio.to_thread(self.store.reconcile_shares,
                path.parent.parent/'dafeiyu_runtime/outgoing.db', OWNER,
                allow_followup=OWNER not in plugin.state.get('care_disabled', []))
            for source in confirmed:
                logger.info('[owner-delivery] source=%s reconciled=true %s', source, build())

    async def send_tracked(self, key, body, stamp='', meal=None, gift=None, *, photo=None, contact=None):
        async def current():
            def pending():
                with self.store.connect() as db:
                    row=db.execute("SELECT epoch FROM share_dispatches WHERE key=? AND mid IS NULL "
                                   "AND outcome='pending'",(key,)).fetchone()
                    return bool(row and row[0]==self.store.get(db,'epoch'))
            return self.allowed() and await asyncio.to_thread(pending)
        # AstrBot returns True when it finds the platform, even if there is no QQ message ID.
        with capture(OWNER, key) as attempt:
            attempt.verify_after_reconnect=current
            try:
                result = await asyncio.wait_for(send_body(self.context, SESSION, body, 'initiative'), 40)
            except Exception as error:
                result = error  # Timeouts have an unknown outcome. A negative OneBot response is definite.
        mid = attempt.message_id or message_id(result)
        if mid:
            sent_at = self.clock()
            source = await asyncio.to_thread(self.store.confirm_dispatch, key, mid, sent_at,
                allow_followup=OWNER not in self.plugin.state.get('care_disabled', []))
            if source:
                continuity.initiative_confirmed(contact,body,sent_at)
                logger.info('[owner-delivery] source=%s %s', source, build())
                if photo:
                    album=getattr(self.semantic_controller(),'memory_album',None)
                    if album:album.initiative_sent(photo,key,body)
                stickers.enqueue(self.context, SESSION, stamp, body, 'initiative')
                if gift:
                    sender=getattr(self.semantic_controller(),"personal_gift",None)
                    if callable(sender):sender(key,gift,body)
                if meal and getattr(self.plugin,'meals',None):
                    self.plugin.meals.enqueue(key,meal)
            else:
                # A conflicting ID cannot confirm this draft. Settled rows are left alone.
                await asyncio.to_thread(self.store.unconfirmed_share, key)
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
            only_self_share = sharing_again and not self.store.independent_topics
            candidates=[]
            other_candidates = 0
            async for candidate in self.candidates():
                if only_self_share and candidate['kind'] not in SELF_SHARE_KINDS:
                    continue
                candidates.append(candidate)
                if candidate['kind'] != 'world_activity':
                    other_candidates += 1
                    if other_candidates >= 12:break
            book=getattr(controller,'personal_book',None)
            if book and book.ready:
                def personal_candidates():
                    snapshot=book.data
                    if snapshot["epoch"] is None or snapshot["epoch"]!=book.epoch():return []
                    items=book.sources(self.clock())
                    if not items:return []
                    with self.store.connect() as db:
                        used={r[0] for r in db.execute("SELECT source FROM attempts WHERE source LIKE 'living:%'")}
                    if snapshot is not book.data:return []
                    fresh=[x for x in items if x["id"] not in used]
                    # Calendar material is an extra choice. It cannot displace
                    # a current topic or force contact or a reminder.
                    daily=[x for x in fresh if not x["id"].startswith("living:memory-")]
                    dates=[x for x in fresh if x["id"].startswith("living:memory-")]
                    return daily[:4]+dates[:4]
                candidates.extend(await asyncio.to_thread(personal_candidates))
            album=getattr(controller,'memory_album',None)
            if not candidates and not (album and album.store.cache):
                await self.skipped('no_candidates')
                return
            contact=None
            stage='prepare'
            try:
                from dafeiyu.initiative.spontaneous_policy import choose_initiative
                from dafeiyu.dialogue.contracts import TurnContext
                turn=TurnContext(OWNER,SESSION,'dafeiyu-qq','initiative:'+day+':'+str(slot),self.clock())
                snapshot=await asyncio.to_thread(controller.catalog().read,turn,self.clock())
                cutoff=getattr(snapshot,'privacy_cutoff',0)
                recent=recent_interactions(snapshot.items,OWNER,SESSION,cutoff=cutoff,now=self.clock())
                growth=await controller.growth_profile(turn) if callable(getattr(controller,'growth_profile',None)) else {}
                # Keep the epoch for racing drafts. Sending a message advances
                # it, but that must never wake the next ordinary decision.
                journal=book.data if book and book.ready else {}
                signals=initiative_signals(candidates,recent,journal,growth,day)
                if not await asyncio.to_thread(self.store.claim_evaluation,day,slot,epoch,
                                               sharing_again=sharing_again,signals=signals):return
                self.current=(day,slot)
                provider=await self.context.get_using_provider_async(SESSION)
                if provider is None:raise RuntimeError('Text provider unavailable')
                provider=_InitiativeText(self.context,controller,provider)
                previous=[row for row in await asyncio.to_thread(self.store.recent_sent) if row['at']>cutoff]
                relationships=await controller.relationship_profile(turn) if callable(getattr(controller,'relationship_profile',None)) else []
                timing=await asyncio.to_thread(self.store.timing_context, after=cutoff, sharing_again=sharing_again)
                activity = ConversationProgress(self, controller, SESSION, cutoff)
                progress = None
                if any(c['kind'] == 'conversation' for c in candidates):
                    progress = activity
                    progress.view = await progress.read(draft=True)
                    timing['world'] = progress.packet()
                    timing['beijing_now'] = timing['world']['beijing_now']
                elif (world := activity.packet()).get("verified"):
                    # The same already-verified receipts can inform a life or
                    # world candidate. Choosing one never forces a network call.
                    timing['world'] = world
                    timing['beijing_now'] = world['beijing_now']
                # Candidate words can select a topic. They are never events.
                subject = "\n".join(str(c.get(k) or "") for c in candidates
                                    for k in ("note", "topic", "evidence", "tinglan_reply"))
                if lived := await activity.experience(subject):
                    timing["我的近况"] = lived
                reaction = {} if stickers.service(self.context) else None
                if book and book.ready and reaction is not None:
                    reaction['allow_gift']=True
                    reaction['epoch']=book.data["epoch"]
                    recent_look=next((r for r in book.data["moments"] if r["kind"]=="wear" and
                                      r["detail"] in ("换上","穿上") and 0<=self.clock()-r["at"]<3600),None)
                    if recent_look and (choices:=stickers.wardrobe_options(self.context,recent_look["label"])):
                        timing["最近穿搭可选表情"]=choices
                available = getattr(getattr(self.plugin,'meals',None),'available',())
                wallet = getattr(getattr(self.plugin,'meals',None),'wallet',None)
                meal = {'available':available,'wallet':wallet} if available or wallet else None
                if reaction is not None and (note := stickers.last_note(self.context, SESSION)):
                    timing['本会话上一张Q版表情回执'] = note
                # Read the existing delivery record last, after any slow scene lookup.
                root=continuity.root_for(self.store)
                read_epoch=getattr(controller,"learning_store",None)
                if root and callable(read_epoch):
                    context_epoch=await asyncio.to_thread(lambda:read_epoch().context_epoch())
                    contact=continuity.open_draft(root,context_epoch,"主动联系",(),self.clock())
                    if book and book.ready and context_epoch is not None:
                        private_book=book.data
                        if private_book.get('epoch')==context_epoch and private_book.get('direction'):
                            timing['惦记与打算（自选是否提，计划不代表完成）']=private_book['direction']
                    if growth.get('with_current_person') and getattr(controller,'_growth_views',None):
                        from dafeiyu.dialogue.growth_archive import private_signals
                        from dafeiyu.dialogue.memory_weave import conversation_voice
                        history=private_signals(controller,turn,context_epoch)
                        if style:=conversation_voice(history,recent):
                            growth['with_current_person']['own_rhythm']=style
                shared=await asyncio.to_thread(continuity.recent,root,self.clock())
                if contact:
                    # A delivery can finish while the read-only snapshot is loading.
                    additions=tuple(r for r in contact.history if r not in shared)
                    shared=contact.history=tuple(sorted((*additions,*shared),key=lambda r:r.at,reverse=True))
                    if cues:=continuity.sharing_cues(shared,self.clock(),contact):
                        timing["分享前的近况"]=cues
                delivered=((r.at,r.text) for r in shared if r.source in ('reply','fishworld','private_api','voice'))
                if interaction:=interaction_view(recent,delivered,self.clock(),cutoff):
                    links={'exchange:'+str(c['exchange_id']):c['id'] for c in candidates
                           if c['kind']=='conversation' and 'exchange_id' in c and not c.get('recollection')}
                    for row in interaction['最近来回']:
                        if row['记录'] in links:row['对应候选']=links[row['记录']]
                    timing['对话脉络']=interaction
                if epoch!=await asyncio.to_thread(self.store.epoch):
                    await asyncio.to_thread(self.store.finish_evaluation,day,slot,'cancelled')
                    return
                # The existing clock, independent topics, conversation, notes and growth stay intact.
                # Rotation of album suggestions cannot itself advance the model's next decision.
                album_context=None
                if album:
                    try:
                        additions,album_context=await album.suggestions(day,slot,self.current_mood(),timing,recent)
                        candidates.extend(additions)
                    except Exception as exc:
                        logger.warning('[memory-album] suggestions=%s',type(exc).__name__)
                if not candidates:
                    await asyncio.to_thread(self.store.finish_evaluation,day,slot,'no_action')
                    return
                stage='decision'
                source,body,minutes,await_reply=await choose_initiative(provider,candidates,recent,previous,day,growth=growth,timing=timing,
                    reaction=reaction,meal=meal,
                    shared_history=shared,live=activity.activities(),
                    relationships=relationships,include_schedule=True,include_reply_intent=True,mood=self.current_mood(),
                    **({'album':album_context} if album_context else {}))
                stage='selection'
                await asyncio.to_thread(self.store.finish_evaluation,day,slot,'selected' if source else 'no_action',minutes)
                self.eval_failures = 0
                photo=None
                if album_context and epoch==await asyncio.to_thread(self.store.epoch):
                    stage='album'
                    photo=album.initiative_choice(album_context,source,f'ordinary:{day}:{slot}')
                if not source:
                    await self.skipped('model_no_action')
                    return
                stage='draft'
                continuity.drafting(contact,body)
                from dafeiyu.dialogue.free_expression import compose
                from dafeiyu.dialogue.self_context import default_character
                character=default_character({"growth":growth,"心情":self.current_mood()},
                                            channel='initiative',topic=body)
                body=await compose(controller,None,body,provider=provider.provider,
                                   character=character)
                looks_like_question = expects_reply(body)
                wants_answer = await_reply if await_reply is not None else looks_like_question
                casual_share = (source['kind'] in SELF_SHARE_KINDS
                                and await_reply is False and not looks_like_question)
                if only_self_share and not casual_share:
                    await asyncio.to_thread(self.store.diagnose,'skip','waiting_for_owner_reply')
                    return
                if epoch!=await asyncio.to_thread(self.store.epoch) or not await self.source_valid(source):return
                if source['kind'] != 'conversation':
                    progress = None
                reported = list(claims(body)) if progress else []
                if reported and not progress.supports(source, body, reported, recent):
                    await self.filtered(day,slot,minutes,'unverified_world_progress')
                    return
                review_source=source
                if photo and source['kind']!='album':
                    linked=next((c['photo'] for c in candidates if c.get('kind')=='album'
                                 and c['photo']['image_id']==photo[0]['id']),None)
                    if linked:review_source=dict(source,photo=linked)
                if contact:
                    latest=continuity.contact_flow(contact.history,self.clock())
                    other=continuity.alongside(contact,self.clock())
                    if latest or other:
                        review_source=dict(review_source,联系进展=latest,尚未发送的话题=other,
                            说明="联系近况只作参考，同一话题、时间相近或尚未发送都不能单独作为拒绝理由。")
                stage='review'
                if not await self.review(provider, review_source, body, recent, previous, controller, progress):
                    await self.filtered(day,slot,minutes,'semantic_review_declined')
                    return
                stage='recheck'
                if reported and not await progress.unchanged():
                    await self.filtered(day,slot,minutes,'world_progress_changed')
                    return
                # During review another turn may have finished the action, or
                # sent just one of the clauses. Keep the remaining thought.
                if not reported and activity_progress.has_report(body):
                    activity = ConversationProgress(self, controller, SESSION, cutoff)
                    activity.view = await activity.read()
                async with continuity.dispatch(root,body,now=self.clock(),as_text=True,live=activity.activities()) as novel:
                    if (timing.get("_yield_if_covered") and not (photo or (reaction or {}).get("choice")
                            or (reaction or {}).get("gift") or (meal or {}).get("choice"))
                            and continuity.covered(contact,body)):
                        await self.filtered(day,slot,minutes,'selected_quiet_after_receipt')
                        return
                    if not novel:
                        await self.filtered(day,slot,minutes,'already_said_at_send')
                        return
                    if novel != body:
                        body = novel
                        reported = list(claims(body)) if progress else []
                        looks_like_question = expects_reply(body)
                        wants_answer = await_reply if await_reply is not None else looks_like_question
                        casual_share = (source['kind'] in SELF_SHARE_KINDS
                                        and await_reply is False and not looks_like_question)
                        if only_self_share and not casual_share:
                            return
                        logger.info('[owner-repeat] source=initiative outcome=trimmed_at_send')
                    mode = 'question' if wants_answer else 'share' if casual_share else 'none'
                    async with self.plugin.lock:
                        if not self.allowed() or not await self.source_valid(source):return
                        if reported and not progress.supports(source, body, reported, recent):
                            await self.filtered(day,slot,minutes,'world_progress_changed')
                            return
                        # A future decision may intentionally revisit the same old photograph.
                        reservation=source['id']+f':{day}:{slot}' if source['kind']=='album' else source['id']
                        if not await asyncio.to_thread(self.store.reserve,day,slot,reservation,source['kind'],epoch,
                                                       sharing_again=sharing_again):return
                        if not await asyncio.to_thread(self.store.begin_send,day,slot,epoch,body,sharing_again=sharing_again,
                                                      reply_mode=mode,minutes=minutes):
                            await asyncio.to_thread(self.store.finish,day,slot,'cancelled','eligibility_changed');return
                        if source['kind']=='care':
                            self.plugin.state.setdefault('care_attempt_days',{})[OWNER]=day;self.plugin.save()
                    self.last_decision_log = 'selected'
                    stage='delivery'
                    await self.send_tracked(f'ordinary:{day}:{slot}', body, (reaction or {}).get('choice',''),
                                            (meal or {}).get('choice'),(reaction or {}).get('gift'),
                                            **({'photo':photo} if photo else {}),**({'contact':contact} if contact else {}))
            except asyncio.CancelledError:
                await asyncio.to_thread(self.store.finish_evaluation,day,slot,'unknown')
                await asyncio.to_thread(self.store.finish,day,slot,'unknown','interrupted');raise
            except Exception as error:
                self.eval_failures += 1
                backoff = min(60, 15 * (2 ** min(self.eval_failures - 1, 2)))
                logger.warning('[initiative] Evaluation failed (%s); retry_in=%sm stage=%s kind=%s',
                               type(error).__name__,backoff,stage,_failure_kind(error))
                await asyncio.to_thread(self.store.finish_evaluation,day,slot,'failed',backoff)
                await asyncio.to_thread(self.store.finish,day,slot,'failed',type(error).__name__)
                await asyncio.to_thread(self.store.diagnose,'error',type(error).__name__)
            finally:
                continuity.finish_draft(contact)
                self.current=None
