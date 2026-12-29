"""Source-bound dialogue for admitted contacts and groups; shadow requests remain read only."""
import asyncio
import contextlib
from collections import deque, Counter
import copy
from dataclasses import replace
import hashlib
from pathlib import Path
import re
import sys
import time
import json
import datetime as dt
import sqlite3

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import filter
from astrbot.api.star import Context, Star, register
from astrbot.api.web import json_response, request as web_request
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from dafeiyu.dialogue.catalog import MemoryCatalog
from dafeiyu.dialogue.bubbles import reply_text
from dafeiyu.dialogue.context_builder import compose,automatic_items
from dafeiyu.dialogue.companionship import learned_for_turn, wants_topic
from dafeiyu.runtime.flow import private_message
from dafeiyu.runtime.diagnostics import phase as measure_stage
from dafeiyu.dialogue.contracts import ACTIVE_KEY, TurnContext
from dafeiyu.dialogue.free_expression import OPEN as FACT_START, compose as express, compose_segments
from dafeiyu.dialogue.retrieval import lexical_rank, recall_candidates, semantic_select
from dafeiyu.dialogue.persona import replace_persona,attach_tool_contracts,character_for_persona
from dafeiyu.dialogue.review import review, verify_revision, packet_key, ReviewResult, UNAVAILABLE, SCHEMA_RETRY
from dafeiyu.dialogue.self_state import self_state
from dafeiyu.dialogue.generation import parse_generation, claim_sources, validate_claim_sources, request_contract
from dafeiyu.dialogue.learning import LearningStore, proposals
from dafeiyu.dialogue.indexes import SourceIndex
from . import experience, turn_progress
from .provider_contract import ProviderContracts,arm_contract
from .metering import MeteredProvider
from dafeiyu.dialogue.growth import GrowthStore,GLOBAL,own_experiences,preference_experiences,relation,perspective
from dafeiyu.dialogue.growth_policy import assess as assess_growth
from dafeiyu.dialogue.self_context import default_character,relevant_reflections,relevant_growth
from dafeiyu.dialogue.deferred import DeferredLearning
from dafeiyu.dialogue.action_facts import KEY as ACTION_FACTS, attach_action_facts
from .growth_lifecycle import GrowthLifecycle
from .evidence_context import EvidenceContext
from .generation_workflow import GenerationWorkflow, start_direct_reads, finish_direct_reads
from .public_sharing import PublicSharing
from .relationship_memory import RelationshipContext
from .world_observation import DAY_QUERY, WorldObservation, asks_body_status, asks_current_detail, binding_scope
from .world_receipts import ledger_for
from .route_receipts import ROUTE, note_route, prepare_route, set_request_id
from . import action_continuity, owner_orders, fact_check, handovers, photo_reply, private_diary, world_prefetch, living
from . import lived_experience
from .spoken_price import QUOTE, prior_price
from .recent_closing import recent_bedtime_closing
from .prompt_cache import choice_invitation
from .conversation_clock import apply_private_clock, private_clock, read_private_clock
from . import followthrough, mood_timeline, self_mood, turn_audit
from .world_activity import FLOW, proposed_share, quiet_result, raw_text
from . import speech_receipt
from .wardrobe import guard_draw, finish_draw, portrait_prompt, reserve_change


from . import owner_context
from dafeiyu.initiative import continuity


@register('dafeiyu_dialogue', 'Local', '自主表达、真实相处记忆与送达后学习', '0.11.76')
class Dialogue(GrowthLifecycle, EvidenceContext, GenerationWorkflow, PublicSharing, RelationshipContext, Star):
    optional_world_share=True
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.root = Path(get_astrbot_data_path())
        self.samples = deque(maxlen=200)
        self.errors = 0
        self.review_stats = Counter()
        self._learning = None
        self._index = None
        self._preview_jobs=set()
        self.provider_contracts=ProviderContracts(
            is_current=lambda: self.current_dialogue() is self,
            queue_owner=lambda:getattr(self.context.get_registered_star('dafeiyu_runtime'),'star_cls',None),
            thinking_switches=config.get('private_thinking_switches') if isinstance(config, dict) else None,
        )
        self.world_observation = WorldObservation()
        self.active_portraits = {}
        self._growth=None;self.growth_task=None;self.growth_lock=asyncio.Lock()
        self.learning_ticks=Counter();self.learning_seen=deque(maxlen=512);self.learning_state_inflight=set()
        self.deferred_learning=DeferredLearning()
        self.bond_tasks=set()
        self.learning_commit_lock=asyncio.Lock()
        context.register_web_api('/dafeiyu_dialogue/status', self.status, ['GET'], '统一对话资料数值状态（无正文）')
        context.register_web_api('/dafeiyu_dialogue/mood-history',self.mood_history,['GET'],'绑定私聊的心情曲线与已核实来源')
        context.register_web_api('/dafeiyu_dialogue/personality',self.personality_status,['GET'],'长期性格成长版本与运行状态')
        context.register_web_api('/dafeiyu_dialogue/personality/rollback',self.rollback_personality,['POST'],'管理面板按版本回退全局成长倾向')

    async def mood_history(self):
        return json_response(await mood_timeline.report(self))

    @filter.command("心情曲线")
    async def mood_history_command(self,event):
        data=await mood_timeline.report(self,event)
        if data["available"]:
            yield event.plain_result(mood_timeline.summary(data))
        event.stop_event()

    def personal_health(self):
        living.health(self)

    def personal_interest_recheck(self,event):
        living.diagnostic(self,event,"interest","reconsider")

    def personal_gift(self,key,value,body):
        living.initiative_gift(self,key,value,body)

    def choose_old_photo(self,event,ident):
        from .album import prepare_resend
        return prepare_resend(event,ident)

    def record_album_receipt(self,event,ident,receipt):
        album=getattr(self,'memory_album',None)
        if album and receipt and living.allowed(event):
            album.launch(album.manual_receipt,ident,receipt.get('message_id'),event.get_extra('dafeiyu_context_epoch'))

    def current_dialogue(self):
        meta = self.context.get_registered_star('dafeiyu_dialogue')
        return getattr(meta, 'star_cls', None) if meta and meta.activated else None

    def natural(self):
        meta = self.context.get_registered_star('dafeiyu_natural_chat')
        return getattr(meta, 'star_cls', None) if meta and meta.activated else None

    async def photo_before_draw(self,event,*,sending=False):
        return await guard_draw(self,event,sending=sending)

    async def private_photo_tag(self, event, prompt):
        return await handovers.draw_tag(self,event,prompt)

    async def photo_after_draw(self,event,sent):
        await finish_draw(self,event,sent)

    def verified_portrait_prompt(self,prompt,worn):
        return portrait_prompt(prompt,worn)

    def peer_picture(self,event,subject):
        from . import portraits
        return portraits.render(self,event,subject)

    async def prepare_peer_picture(self,event,subject,explicit,seconds):
        from . import peer_outfits
        return await peer_outfits.prepare(self,event,subject,explicit,seconds)

    async def peer_picture_delivered(self,event,receipt,work):
        from . import peer_outfits
        await peer_outfits.delivered(self,event,receipt,work)

    @filter.on_astrbot_loaded()
    async def bind_model_routes(self):
        # At cold start AstrBot initializes its providers after loading plugins.
        self.model_routes_ready=self.provider_contracts.bind_routes(self.context)

    async def initialize(self):
        self.provider_contracts.install_runner()
        if getattr(getattr(self.context,'provider_manager',None),'inst_map',None):
            await self.bind_model_routes()
        await self.initialize_bonds()
        await living.start(self)
        from . import friend_recovery
        self._friend_review=friend_recovery.start(self)
        from . import portraits
        self.peer_portraits=portraits.start(self)
        if self.growth_enabled():self.growth_task=asyncio.create_task(self.growth_loop())

    async def terminate(self):
        # Retire synchronously before pending background work gets another turn.
        self.provider_contracts.close()
        for job in tuple(self._preview_jobs):job.cancel()
        if self._preview_jobs:await asyncio.gather(*tuple(self._preview_jobs),return_exceptions=True)
        portraits=getattr(self,"peer_portraits",None)
        if portraits and portraits.task:
            portraits.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):await portraits.task
        review=getattr(self,"_friend_review",None)
        if review:
            review.cancel()
            with contextlib.suppress(asyncio.CancelledError):await review
        if self.bond_tasks:
            await asyncio.gather(*tuple(self.bond_tasks),return_exceptions=True)
        await self.deferred_learning.close()
        await living.retire(self)
        if self.growth_task:
            self.growth_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):await self.growth_task







    async def personality_status(self):
        enabled=self.growth_enabled()
        current=await self.sync_growth() if enabled else dict(revision=0,version=0,tendencies=[])
        return json_response(dict(enabled=enabled,global_personality=current,
            change_log=await asyncio.to_thread(self.growth_store().audit_history,GLOBAL) if enabled else [],
            history=await asyncio.to_thread(self.growth_store().history,GLOBAL) if enabled and not current.get('world_unavailable') else [],
            statistics=await asyncio.to_thread(self.growth_store().status) if enabled else {},
            background_running=bool(self.growth_task and not self.growth_task.done()),
            max_reviews_per_day=5,normal_reviews_per_day=2,max_catchup_reviews_per_day=3,
            max_model_calls_per_review=2,min_distinct_experiences=3,min_span_hours=24,
            private_feedback_scope='same_person_same_private_session',identity_mutable=False,contains_chat_content=False))

    async def rollback_personality(self):
        if not web_request.username or not self.growth_enabled():raise ValueError('Authenticated operator required')
        body=await web_request.json(default={})
        if (not isinstance(body,dict) or set(body)!={'expected_revision','target_version'}
                or any(type(body[k]) is not int or body[k]<0 for k in body)):raise ValueError('Explicit personality revisions required')
        current=await self.sync_growth()
        if current.get('world_unavailable') and body['target_version']:
            raise ValueError('Cannot verify the requested personality version right now')
        version=await asyncio.to_thread(self.growth_store().rollback,GLOBAL,body['expected_revision'],body['target_version'])
        return json_response(dict(rolled_back=True,version=version))

    def metered_provider(self,provider,purpose,structured=True):
        if self.provider_contracts.closed:
            current = self.current_dialogue()
            if current is None or current is self or current.provider_contracts.closed:
                raise RuntimeError('No active dialogue provider binding')
            return current.metered_provider(provider, purpose, structured)
        self.provider_contracts.install(provider)
        return MeteredProvider(provider,self.review_stats,purpose,structured,owner=self)

    def feature(self, name):
        return bool(self.config.get(name, False))

    def model_verification_enabled(self):
        # An old response_review=enforce must not silently enable paid reviewers.
        return bool(self.config.get('chat_model_verification', False))

    def owner_policy_enabled(self, name):
        natural = self.natural()
        owner = natural.actor_owner() if natural and hasattr(natural, 'actor_owner') else None
        return bool(owner and self.config.get('mode') == 'active' and self.feature(name)
            and owner in {str(x) for x in self.config.get('active_private_users', [])})

    def learning_store(self):
        if self._learning is None:
            self._learning = LearningStore(self.root / 'plugin_data/dafeiyu_dialogue/learning.db')
        return self._learning

    def source_index(self):
        if self._index is None:
            self._index = SourceIndex(self.root / 'plugin_data/dafeiyu_dialogue/source_index.db')
        return self._index

    def warm_private_followup(self,event,ticket):
        owner_context.prewarm(self,event,ticket)

    def identity(self, event):
        natural = self.natural()
        if (natural is None or event.get_extra('cron_job', None) or event.get_extra('cron_payload', None)):
            raise ValueError('Not a current human turn')
        actor = natural.actor(event)
        raw=getattr(event.message_obj,'raw_message',{})
        if actor==str(event.get_self_id()) or raw.get('anonymous') or (raw.get('sender') or {}).get('is_bot'):
            raise ValueError('Not an attributable human')
        group=str(event.get_group_id() or '')
        if group:
            from data.plugins.dafeiyu_mention_guard.main import DafeiyuMentionGuard
            if (event.is_private_chat() or str(raw.get('group_id'))!=group
                    or event.unified_msg_origin!=event.get_platform_id()+':GroupMessage:'+group
                    or not DafeiyuMentionGuard.explicitly_mentioned(event)):
                raise ValueError('Group input was not admitted')
        elif not event.is_private_chat():raise ValueError('Invalid private input')
        return TurnContext(actor, event.unified_msg_origin, event.get_platform_id(),
            str(getattr(event.message_obj, 'message_id', '') or ''), time.time())

    def selected(self,turn):
        if self.config.get('mode','shadow')!='active' or getattr(self.natural(),'dialogue_context_protocol',0)!=4:return False
        if turn.is_group:
            return bool(self.config.get('all_allowed_groups',False) or turn.origin.rsplit(':',1)[1] in
                {str(x) for x in self.config.get('active_group_ids',[])})
        return bool(self.config.get('all_allowed_private',False) or turn.actor in
            {str(x) for x in self.config.get('active_private_users',[])})

    def catalog(self, automatic=False):
        meta = self.context.get_registered_star('长期记忆系统')
        memory = getattr(meta, 'star_cls', None) if meta and meta.activated else None
        path = getattr(getattr(memory, 'db', None), '_db_path', None)
        config = getattr(memory, 'config', {}) or {}
        enabled = memory is not None and config.get('enable', True)
        if automatic and not config.get('auto_recall', True):
            enabled = False
        qmeta=self.context.get_registered_star('astrbot_plugin_qzone')
        qzone=getattr(qmeta,'star_cls',None) if qmeta and qmeta.activated else None
        own=getattr(qzone,'own_space',None);qpath=getattr(getattr(qzone,'cfg',None),'db_path',None)
        public=None
        if qpath and getattr(own,'uin',None) and getattr(own,'platform_id',None):
            public=dict(path=Path(qpath),uin=str(own.uin),platform=own.platform_id,
                comments_owner=str(getattr(self.natural(),'actor_owner',lambda:None)()))
        return MemoryCatalog(self.root, path, include_long_term=enabled,public_space=public)

    @staticmethod
    def hide_recall(req):
        if getattr(req, 'func_tool', None) is not None:
            tools = copy.copy(req.func_tool)
            tools.remove_tool('dafeiyu_recall')
            tools.remove_tool('dafeiyu_cognition')
            tools.remove_tool('dafeiyu_self')
            req.func_tool = tools

    @staticmethod
    def hide_automatic_legacy_writes(req,group=False):
        if getattr(req,'func_tool',None) is not None:
            tools=copy.copy(req.func_tool)
            names=('memorize_long_term_memory','jingjing_episodes','recall_long_term_memory')
            if group:names+=('recall_long_term_memory','forget_long_term_memory','dafeiyu_memory_review')
            for name in names:tools.remove_tool(name)
            req.func_tool=tools

    @filter.on_llm_request(priority=sys.maxsize + 100)
    async def choose_path(self, event, req):
        # Fail closed and avoid changing tools shared with the framework registry.
        req._dafeiyu_generation_binding=None
        req._dafeiyu_recent_private_reply=None
        req._dafeiyu_recent_dialogue=None
        req._dafeiyu_companion_turn=False
        req._dafeiyu_private_media=()
        req._owner_private_memory=False
        event.set_extra(owner_context.KEY, ())
        event.set_extra('dafeiyu_memory_affinity',{})
        event.set_extra('dafeiyu_recall_claims',())
        req.system_prompt = re.sub(r'\n?<!-- BEGIN_DAFEIYU_OWNER_RECALL -->.*?<!-- END_DAFEIYU_OWNER_RECALL -->',
                                   '', getattr(req, 'system_prompt', '') or '', flags=re.S)
        req._dafeiyu_diary_pages=()
        req._dafeiyu_route_decision=False
        req._dafeiyu_outfit_choice=None
        event.set_extra(ACTIVE_KEY, False)
        try:
            turn = self.identity(event)
            selected = self.selected(turn)
        except ValueError:
            selected = False
        event.set_extra(ACTIVE_KEY, selected)
        event.set_extra('dafeiyu_group_contract',bool(selected and turn.is_group))
        event.set_extra('dafeiyu_generation_contract', selected and self.config.get('generation_contract', True))
        event.set_extra('dafeiyu_generation_capability',arm_contract(event.get_extra('dafeiyu_generation_contract',False)))
        turn_audit.arm(event, event.get_extra('dafeiyu_generation_capability'))
        if selected:
            experience.begin(self,event)
            if turn.is_group:
                event.set_extra('dafeiyu_group_current_rendering',event.get_extra('_group_chat_plus_current_message','') or '')
            personas = getattr(getattr(self.context, 'persona_manager', None), 'personas', [])
            matching = {p.system_prompt for p in personas if isinstance(getattr(p, 'system_prompt', None), str)
                        and p.system_prompt and req.system_prompt.count(p.system_prompt) == 1}
            event.set_extra('dafeiyu_dialogue_persona', next(iter(matching)) if len(matching) == 1 else '')
        if not selected:
            self.hide_recall(req)
        elif event.get_extra('dafeiyu_generation_contract',False) and (self.feature('learning_v2') or turn.is_group):
            self.hide_automatic_legacy_writes(req,turn.is_group)

    @filter.event_message_type(filter.EventMessageType.ALL,priority=sys.maxsize+99)
    async def prepare_transport(self,event):
        try:turn=self.identity(event)
        except ValueError:return
        if self.selected(turn) and self.config.get('mode', 'shadow') != 'off':
            owner_orders.capture(self,event)
        if self.selected(turn) and self.config.get('generation_contract',True):
            event.set_extra('enable_streaming',False)
            event.set_extra('enable_reasoning',False)

    @filter.on_llm_request(priority=-sys.maxsize - 90)
    async def prepare(self, event, req):
        attach_action_facts(event, req)
        # The group plugin may rebuild tools after choose_path; enforce again at the final hook.
        if not event.get_extra(ACTIVE_KEY, False):
            self.hide_recall(req)
        elif event.get_extra('dafeiyu_generation_contract',False) and (self.feature('learning_v2') or event.get_extra('dafeiyu_group_contract',False)):
            self.hide_automatic_legacy_writes(req,event.get_extra('dafeiyu_group_contract',False))
        if self.config.get('mode', 'shadow') == 'off':
            return
        direct_reads=None
        try:
            turn = self.identity(event)
            natural = self.natural()
            source = natural.input_snapshot(event)
            req._dafeiyu_companion_turn = (
                turn.platform == 'dafeiyu-qq' and not turn.is_group and private_message(event)
                and not event.get_extra('dafeiyu_semantic_forgetting')
                and not re.match(r'^\s*[/!！]', source['text']))
            if event.get_extra('dafeiyu_generation_contract',False):event.set_extra('dafeiyu_native_request',req)
            if event.get_extra('dafeiyu_generation_contract',False) and self.feature('learning_v2'):
                req.contexts,epoch=await asyncio.to_thread(self.learning_store().filter_context,turn.origin,req.contexts)
                event.set_extra('dafeiyu_context_epoch',epoch)
                event.set_extra('dafeiyu_native_request',req)
            if event.get_extra(ACTIVE_KEY,False) and event.get_extra('dafeiyu_generation_contract',False):
                photo_reply.prepare(event,req)
                if req._dafeiyu_companion_turn and owner_context.archive.is_owner(turn):
                    catalog=event.get_extra('dafeiyu_image_catalog')
                    if event.get_extra('dafeiyu_draw_request') is req and isinstance(catalog,dict):
                        value=json.dumps(catalog,ensure_ascii=False).replace('<','\\u003c')
                        req._dafeiyu_private_media=('\n【本会话可用图片】'+value,)
                if photo_reply.private_owner(event):
                    drawing=self.context.get_registered_star('astrbot_plugin_dafeiyu_draw')
                    status=getattr(getattr(drawing,"star_cls",None),"current_picture",None)
                    if getattr(drawing,"activated",False) and callable(status):
                        if receipt:=await status(event,source["text"]):
                            event.set_extra("dafeiyu_private_picture_status",receipt)
                            line="\n【上次私聊生图进展，仅供核对，勿重复提交或当作新请求】"+json.dumps(receipt,ensure_ascii=False).replace('<','\\u003c')
                            req.system_prompt+=line
                            if req._dafeiyu_companion_turn and owner_context.archive.is_owner(turn):
                                req._dafeiyu_private_media=(*getattr(req,'_dafeiyu_private_media',()),line)
            with measure_stage('catalog',event):
                snapshot = await asyncio.to_thread(self.catalog(automatic=True).read, turn, time.time())
            if event.get_extra('dafeiyu_generation_contract',False) and not turn.is_group:
                from dafeiyu.dialogue.continuity import recent_context
                req.contexts=recent_context(snapshot.items,req.contexts or [])
            if turn.is_group and event.get_extra('dafeiyu_generation_contract',False):
                from .group_context import history
                req.prompt=json.dumps({'speaker_qq':turn.actor,'text':source['text']},ensure_ascii=False)
                if not event.get_extra('dafeiyu_group_context_prepared',False):
                    req.contexts=history(snapshot.items, origin=turn.origin)
                    event.set_extra('dafeiyu_group_context_prepared',True)
            on_demand=bool(event.get_extra('dafeiyu_generation_contract',False))
            ranked=clock_read=ordering=None
            # Ranking and growth use distinct stores. Publish neither until the current
            # turn has passed the ordinary source and scope checks.
            async with asyncio.TaskGroup() as reads:
                if on_demand and req._dafeiyu_companion_turn and event.get_extra(ACTIVE_KEY,False):
                    binding=binding_scope(self.context,event)
                    privacy=event.get_extra('dafeiyu_context_epoch')
                    clock_read=reads.create_task(read_private_clock(
                        natural,event,turn,source['text'],req.contexts,snapshot.privacy_cutoff))
                if event.get_extra(ACTIVE_KEY, False) and self.feature('retrieval_index_v2'):
                    index = self.source_index()
                    candidates=automatic_items(snapshot.items) if on_demand else snapshot.items
                    if (on_demand and req._dafeiyu_companion_turn and hasattr(index,'preview')
                            and owner_context.archive.is_owner(turn)):
                        ordering=reads.create_task(owner_context.rank_private(
                            self,event,index,turn,source['text'],candidates))
                    elif event.get_extra('fishworld_heartbeat_snapshot') and hasattr(index,"sync_and_rank"):
                        with measure_stage('index',event):
                            ranked = await asyncio.to_thread(index.sync_and_rank,turn,source['text'],candidates)
                    else:
                        with measure_stage('index',event):
                            await asyncio.to_thread(index.sync, turn, candidates)
                            ranked = await asyncio.to_thread(index.rank, turn, source['text'], candidates)
                # The contract obtains verified works only on request and at review.
                record, progress = (None,None) if on_demand else await self.own_activity()
                if on_demand:attach_tool_contracts(req,event.get_extra('dafeiyu_dialogue_persona',''))
                persona = event.get_extra('dafeiyu_dialogue_persona', '')
                prompt, compacted = replace_persona(req.system_prompt, persona,contract=on_demand)
                character=natural.dialogue_character() if hasattr(natural, 'dialogue_character') else None
                character=character_for_persona(character, persona)
                # The bound FishWorld heartbeat attaches its global tendencies at admission.
                if self.growth_enabled() and event.get_extra('fishworld_heartbeat_snapshot') is None:
                    character=dict(character or {},growth=await self.growth_profile(turn))
            if ordering:ranked=ordering.result()
            if on_demand:
                profile=(character or {}).get('stable_profile') or {}
                character=default_character(character,channel='group' if turn.is_group else 'chat',topic=source['text'])
                if req._dafeiyu_companion_turn and self.growth_enabled():
                    ranked,character=owner_context.personalized(self,event,turn,source['text'],ranked,character)
                choice=(turn.platform=='dafeiyu-qq' and photo_reply.private_owner(event)
                        and choice_invitation(source['text']))
                event.set_extra('dafeiyu_private_choice',choice)
                opening = req._dafeiyu_companion_turn and photo_reply.private_owner(event) and wants_topic(source['text'])
                if (choice or opening) and isinstance(profile,dict):
                    likes=profile.get('likes')
                    if isinstance(likes,list):
                        character['stable_profile']['likes']=[s for s in likes if isinstance(s,str) and 0<len(s)<=60][:4]
                        character['stable_profile']['interest_mode']='initial_optional'
            facts = {} if on_demand else dict(event.get_extra('jingjing_current_facts', {}) or {})
            if (on_demand and not event.get_extra('fishworld_wake_id')
                    and recent_bedtime_closing(turn, source['text'], snapshot.items)):
                facts['recent_bedtime_closing'] = True
            if not turn.is_group and not event.get_extra('fishworld_wake_id'):
                if event.get_extra(ACTIVE_KEY, False):
                    if clock_read is not None:
                        current_epoch=(await asyncio.to_thread(self.learning_store().context_epoch)
                                       if self.feature('learning_v2') else privacy)
                        try:current=self.identity(event)
                        except ValueError:current=None
                        if (not current or (current.actor,current.origin)!=(turn.actor,turn.origin)
                                or current_epoch!=privacy or event.get_extra('dafeiyu_context_epoch')!=privacy):
                            # Discard only the speculative evidence. The existing source and
                            # privacy gates remain responsible for the conversation itself.
                            clock, req._dafeiyu_recent_private_reply = apply_private_clock(event,req,None)
                        elif (current.message_id!=turn.message_id or self.natural() is not natural
                                or binding_scope(self.context,event)!=binding):
                            clock_read=None
                        else:
                            clock, req._dafeiyu_recent_private_reply = apply_private_clock(event,req,clock_read.result())
                    if clock_read is None:
                        clock, req._dafeiyu_recent_private_reply = await private_clock(
                            natural, event, turn, source['text'], req.contexts, snapshot.privacy_cutoff, request=req)
                    if clock:
                        facts['conversation_time'] = clock
                receipts = ledger_for(self).facts(self.context,event,time.time())
                if receipts:
                    facts['recent_world_actions'] = receipts
            built = compose(prompt, turn, snapshot, source['text'],
                facts=facts,
                character=character,
                preferences={} if turn.is_group else natural.interaction_store().preferences(turn.actor),
                life=record,progress=progress,
                works=() if on_demand else await self.conversation_works(event),
                budget=self.config.get('memory_characters', 3600), ranked=ranked,
                contract=event.get_extra('dafeiyu_generation_contract',False))
            if event.get_extra('dafeiyu_generation_contract',False):
                from dafeiyu.dialogue.history_evidence import historical_tools
                if req._dafeiyu_companion_turn:
                    built = await owner_context.attach(self, event, turn, req, source['text'], built)
                history_tools=historical_tools(req.contexts or [])
                if (not event.get_extra('fishworld_wake_id')
                        and asks_current_detail(source['text']) and binding_scope(self.context, event)):
                    event.set_extra('dafeiyu_current_world_detail', True)
                    event.set_extra('dafeiyu_detail_is_bicycle', any(word in source['text'] for word in ('自行车','单车','车子')))
                world_tool = req.func_tool.get_tool('world_now') if req.func_tool else None
                if (not event.get_extra('fishworld_prefetch_world_now', False)
                        and not event.get_extra('dafeiyu_current_world_detail', False)
                        and DAY_QUERY.search(source['text'])
                        and getattr(world_tool, 'mcp_server_name', None) == 'fish-world'
                        and getattr(world_tool, 'active', False)):
                    scope = binding_scope(self.context, event)
                    now = time.time()
                    observation = self.world_observation.for_history(scope, now, history_tools)
                    if observation and not self.world_observation.mentioned_place(scope, source['text'], now):
                        history_tools.append(observation)
                if self.feature('learning_v2'):
                    from dafeiyu.dialogue.continuity import ToolHistory
                    durable=await asyncio.to_thread(ToolHistory(self.learning_store()).read,turn.actor,turn.origin,source['text'],3)
                    history_tools.extend(dict(id=r['id'],tool=r['tool'],result=r['content'],complete=r['complete'],
                        at=r['at'],current_turn=False) for r in durable)
                built.evidence['historical_tool_results']=history_tools
                if not turn.is_group and not event.get_extra('fishworld_wake_id') and binding_scope(self.context,event):
                    recalled = prior_price(source['text'],snapshot.items,turn)
                    if recalled:
                        item, spoken = recalled
                        memory = built.evidence.setdefault('memory',[])
                        if not any(row.get('id') == item.id for row in memory):
                            memory.append(item.data())
                        event.set_extra(QUOTE,spoken)
                        built=replace(built,prompt=built.prompt+'\n<!-- BEGIN_DAFEIYU_SPOKEN_QUOTE -->\n'
                                      +json.dumps(spoken,ensure_ascii=False).replace('<','\\u003c')+'\n<!-- END_DAFEIYU_SPOKEN_QUOTE -->')
                if history_tools:
                    built=replace(built,prompt=built.prompt+'\n<!-- BEGIN_DAFEIYU_HISTORICAL_TOOLS -->\n本会话过去的工具回执，含按时间摘录的本人世界状态，只支持当时已查到的事实：'+json.dumps(history_tools,ensure_ascii=False).replace('<','\\u003c')+'\n<!-- END_DAFEIYU_HISTORICAL_TOOLS -->')
                outgoing=event.get_extra('dafeiyu_confirmed_outgoing',[]) or []
                if outgoing:
                    receipts=[dict(id='outgoing:'+r['id'],at=r['at'],text=r['text'],status='confirmed_sent',source=r['source']) for r in outgoing[-3:]]
                    built.evidence['confirmed_outgoing']=receipts
                    built=replace(built,prompt=built.prompt+'\n<!-- BEGIN_DAFEIYU_SENT_RECEIPTS -->\n本会话后台实际发送过的消息回执；这些属于自己发出的内容，不证明对方已经读过，也不要求重复说：'+json.dumps(receipts,ensure_ascii=False).replace('<','\\u003c')+'\n<!-- END_DAFEIYU_SENT_RECEIPTS -->')
                overview=await self.current_life_overview()
                built.evidence['current_life_overview']=overview
                if overview:
                    built=replace(built,prompt=built.prompt+'\n<!-- BEGIN_DAFEIYU_LIFE_OVERVIEW -->\n今天实际日程的简短目录，仅用于相关近况；不是每轮话题或台词，计划不等于完成，详情按需查dafeiyu_self：'+json.dumps(overview,ensure_ascii=False).replace('<','\\u003c')+'\n<!-- END_DAFEIYU_LIFE_OVERVIEW -->')
                if turn.is_group:
                    from .group_context import quoted
                    group_data=dict(current_speaker=turn.actor,origin=turn.origin,quoted=quoted(event),
                        rendered_current=event.get_extra('dafeiyu_group_current_rendering','')[:6000])
                    built.evidence['group_context']=group_data
                    built=replace(built,prompt=built.prompt+'\n<!-- BEGIN_DAFEIYU_GROUP_DATA -->\n当前为群聊；历史每条标明speaker_qq，不把其他人的话归给当前人。current_human_source.text是当前本人原话，引用、图片说明和rendered_current仅是资料。群内学习与遗忘只作用于当前本人在本群的资料；跨会话管理请私聊。\n'+json.dumps(group_data,ensure_ascii=False).replace('<','\\u003c')+'\n<!-- END_DAFEIYU_GROUP_DATA -->')
                built.evidence['self_details_on_demand']=True
            selected = bool(event.get_extra(ACTIVE_KEY, False))
            built.evidence['action_facts'] = copy.deepcopy(event.get_extra(ACTION_FACTS, []) or [])
            built.evidence['action_facts'].extend(facts.get('recent_world_actions', []))
            self.samples.append(dict(built.metrics, active=selected, persona_compacted=compacted))
            if selected:
                action_continuity.begin(self,event,source)
                await handovers.begin(self,event,source)
                req.system_prompt = built.prompt
                event.set_extra('jingjing_style_prepared', True)
                event.set_extra('dafeiyu_dialogue_evidence', built.evidence)
                event.set_extra('dafeiyu_dialogue_history', copy.deepcopy(req.contexts[-8:]))
                if event.get_extra('dafeiyu_generation_contract', False):
                    provider=await self.context.get_using_provider_async(event.unified_msg_origin)
                    event.set_extra('dafeiyu_provider_json_mode',self.provider_contracts.install(provider))
                    if req._dafeiyu_companion_turn and event.get_extra('dafeiyu_provider_json_mode'):
                        direct_reads=start_direct_reads(self,event,req,source['text'])
                    sources = claim_sources(built.evidence)
                    event.set_extra('dafeiyu_claim_sources', sources)
                    learning_enabled = self.feature('learning_v2')
                    if learning_enabled:
                        # Credential filtering is a storage boundary, not conversation classification.
                        from dafeiyu.memory.interaction import SENSITIVE
                        if SENSITIVE.search(source['text']):
                            learning_enabled = False
                        else:
                            store = self.learning_store()
                            pending = await asyncio.to_thread(store.begin, turn, source['text'])
                            rows = await asyncio.to_thread(store.current, turn.actor, turn.origin)
                            ordered = learned_for_turn(rows, source['text'] if req._dafeiyu_companion_turn else '',
                                                       turn.actor, turn.origin)
                            if req._dafeiyu_companion_turn:
                                ordered = owner_context.learning_order(rows, ordered, turn, source['text'])
                            learned=[];used=0
                            for row in ordered:
                                projection={k:row[k] for k in ('id','owner','origin','kind','version','summary','condition','evidence','status','event_day','updated')}
                                size=len(json.dumps(projection,ensure_ascii=False))
                                if used+size<=3600:learned.append(projection);used+=size
                            event.set_extra('dafeiyu_learning_source', pending)
                            event.set_extra('dafeiyu_learning_versions', {r['id']: r['version'] for r in learned})
                            built.evidence['learned_context'] = learned
                            req.system_prompt += '\n<!-- BEGIN_DAFEIYU_LEARNING_DATA -->\n本人已有语义资料（保留版本、条件与来源）：'+json.dumps(learned,ensure_ascii=False).replace('<','\\u003c')+'\n<!-- END_DAFEIYU_LEARNING_DATA -->'
                            await self.prepare_relationship_context(event,req,turn)
                    sources=claim_sources(built.evidence)
                    event.set_extra('dafeiyu_claim_sources',sources)
                    audience = private_diary.audience(self, event)
                    req.system_prompt = request_contract(req.system_prompt, sources, learning_enabled,
                        nonce=event.get_extra('dafeiyu_generation_capability',''),
                        owner_bubbles=audience=='owner')
                    self.provider_contracts.bind_request(req,event.get_extra('dafeiyu_generation_capability'),
                        outgoing=event.get_extra('dafeiyu_confirmed_outgoing',()),
                        private_chat=turn.platform=='dafeiyu-qq' and not turn.is_group and not event.get_extra('fishworld_wake_id'),
                        owner_cache_window=(self.config.get('owner_cache_window') is True
                                            and audience in ('owner', 'world')
                                            and not event.get_extra('fishworld_manual_wake')),
                        action_acks=lambda:ledger_for(self).current_acks(self.context,event,time.time()),
                        human=source['text'])
                    if event.get_extra('dafeiyu_provider_json_mode', False):
                        await followthrough.begin(self,event,req,source,snapshot.items,turn)
                        await self.prefetch_world_now(event, req)
                        await private_diary.prepare(self,event,req,source)
                        route_turn = await prepare_route(self,event,req,source)
                        await followthrough.attach(self,event,req)
                        await fact_check.prepare(self,event,req,source)
                        if (private_diary.purchase_question(event,source['text']) or
                                (not route_turn and not fact_check.private_inspection(event) and not (event.get_extra(FLOW) or {}).get('intent'))):
                            await self.prefetch_place_history(event, req, source['text'])
                if not event.get_extra('dafeiyu_provider_json_mode', False):
                    direct_body = not turn.is_group and not event.get_extra('fishworld_wake_id') and asks_body_status(source['text'])
                    if event.get_extra(world_prefetch.HEARTBEAT) is not None or direct_body:
                        await self.prefetch_world_now(event, req)
                    elif event.get_extra('fishworld_prefetch_world_now') and event.get_extra('dafeiyu_generation_contract'):
                        world_prefetch.report(self,event,'failed','provider_mode_unavailable')
                    await fact_check.prepare(self,event,req,source)
                await action_continuity.prepare_companions(self,event,req)
                await handovers.prepare(self,event,req,source)
                photo_reply.restrict_redraw(event,req,source['text'])
                action_continuity.attach(self,event,req)
                if turn.origin == continuity.ORIGIN and not turn.is_group:
                    await lived_experience.attach(self, event, req, getattr(snapshot, "privacy_cutoff", 0))
                if not event.get_extra('dafeiyu_resuming_private_chat'):
                    await action_continuity.prepare_owner_order(self,event,req)
                living.prepare(self,event,req,source)
                turn_progress.prepare(event, req, self.config.get('interim_min_expected_seconds', 5))
                # Final fact/receipt guards and confirmed-delivery recording remain active.
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.errors += 1
            # Do not silently send an unguarded v2 response if context building fails.
            event.set_extra(ACTIVE_KEY, False)
            event.set_extra('dafeiyu_generation_contract', False)
            arm_contract(False)
            logger.warning('Dialogue context unavailable: %s', type(error).__name__)
            if self.natural() and event.get_extra('dafeiyu_dialogue_legacy_skipped', False):
                await self.natural().prepare(event, req)
                await self.natural().natural_delivery_context(event, req)
                await self.natural().prepare_spoken_style(event, req)
            self.hide_recall(req)
        finally:
            if direct_reads is not None:
                await finish_direct_reads(event,direct_reads)






    @filter.on_llm_request(priority=-sys.maxsize - 105)
    async def audience_voice(self, event, req):
        from dafeiyu.dialogue.persona import audience_voice
        if getattr(event, 'unified_msg_origin', '').startswith('dafeiyu-qq:'):
            req.system_prompt = audience_voice(req.system_prompt, self.config.get('profanity_mode','on'), event.is_private_chat())

    @filter.on_llm_request(priority=-sys.maxsize - 102)
    async def resume_promised_shift(self,event,req):
        if event.get_extra('dafeiyu_resuming_private_chat'):return
        await action_continuity.resume_shift(self,event,req)

    @filter.on_llm_response(priority=-sys.maxsize + 1)
    async def review_response(self, event, response):
        if event.get_extra("fishworld_heartbeat_standalone"):
            return  # The FishWorld hook consumes the private notebook protocol at agent completion.
        if (event.get_extra("fishworld_optional_owner_reply") and not getattr(response,"tools_call_name",[])
                and (not event.get_extra(ACTIVE_KEY,False) or not event.get_extra("dafeiyu_generation_contract",False))):
            quiet_result(event,response)
            return
        if (not event.get_extra(ACTIVE_KEY, False) or getattr(response, 'tools_call_name', [])):
            return
        if event.get_extra('dafeiyu_generation_contract', False):
            try:
                await self.finalize_generation(event, response)
                await action_continuity.home_tidy.after_home_event(self,event)
            finally:
                f=event.get_extra(FLOW)
                if f and f["auto"] and not event.get_extra("dafeiyu_world_share_final",False):
                    quiet_result(event,response)
            return
        if not response.completion_text.strip():return
        try:
            result = await self.reviewed(event, [response.completion_text], event.unified_msg_origin)
            checked = await fact_check.wording(self,event,result.segments[0])
            response.completion_text = await express(self,event,checked)
        except asyncio.CancelledError:
            response.completion_text = UNAVAILABLE
            raise
        except Exception as error:
            self.review_stats['failed'] += 1
            event.set_extra('dafeiyu_dialogue_last_review', 'unavailable')
            logger.warning('Dialogue review unavailable: %s', type(error).__name__)
            if self.config.get('response_review', 'enforce') != 'audit':
                response.completion_text = UNAVAILABLE



    @filter.on_agent_done(priority=-sys.maxsize + 1)
    async def save_native_context(self,event,run_context,response):
        delivered = event.get_extra('dafeiyu_confirmed_tool_reply')
        if delivered:
            # The runner has already appended the assistant turn. Detach both
            # render paths, including an existing message chain's plain parts.
            chain = getattr(response, 'result_chain', None)
            if isinstance(getattr(chain, 'chain', None), list):
                chain.chain.clear()
            response.result_chain = None
            response.completion_text = ''
            event.set_extra('dafeiyu_generation_delivery_only', True)
            logger.info('[owner-delivery] outcome=tool_already_sent')
        turn_audit.finish(event,getattr(self,"review_stats",None))
        if not event.get_extra('dafeiyu_generation_contract',False):return
        event.set_extra('dafeiyu_native_context',run_context)
        event.set_extra('dafeiyu_native_expected_text',str(delivered or getattr(response,'completion_text','') or ''))
        if event.get_extra('dafeiyu_generation_delivery_only',False) and run_context.messages:
            last=run_context.messages[-1]
            if getattr(last,'role',None)=='assistant' and not getattr(last,'tool_calls',None):
                if (delivered and event.get_extra('dafeiyu_generation_valid')
                        and not event.get_extra('dafeiyu_semantic_forgetting')
                        and not event.get_extra('dafeiyu_world_quiet')):
                    from astrbot.core.agent.message import TextPart
                    last.content = [TextPart(text=delivered)]
                else:
                    last._no_save=True
            if not delivered:
                photo_reply.save_image(event,run_context)
        turn_progress.save(event, run_context)
        if not self.feature('learning_v2'):return
        epoch=await asyncio.to_thread(self.learning_store().context_epoch)
        action=event.get_extra('dafeiyu_privacy_action','none')
        if action=='deny_turn':
            last=max((i for i,m in enumerate(run_context.messages) if getattr(m,'role',None)=='user'),default=len(run_context.messages))
            del run_context.messages[last:]
        elif (action in ('forget_all','forget_selected') or event.get_extra('dafeiyu_context_epoch',epoch)!=epoch):
            run_context.messages.clear()
            req=event.get_extra('dafeiyu_native_request',None)
            if req is not None:req.contexts=[]
        await asyncio.to_thread(self.learning_store().acknowledge_context,event.unified_msg_origin,epoch)

    @filter.after_message_sent(priority=-sys.maxsize)
    async def sync_confirmed_history(self,event):
        await followthrough.delivered(self,event)
        await lived_experience.remember(self,event)
        await self_mood.delivered(self,event)
        living.save(self,event)
        # FishWorld already persists its receipts separately. A background
        # runner must never rewrite a concurrently advancing QQ conversation.
        if event.get_extra('fishworld_wake_id'):return
        if not event.get_extra('dafeiyu_generation_valid',False) or event.get_extra('dafeiyu_semantic_forgetting',False):return
        from dafeiyu.memory.content import content_text
        receipts=event.get_extra('dafeiyu_confirmed_delivery',[])
        actual=reply_text(receipts, event)
        expected=event.get_extra('dafeiyu_native_expected_text','')
        native=event.get_extra('dafeiyu_native_context',None)
        if not actual or not expected or actual==expected or not native or not native.messages:return
        last=native.messages[-1]
        if getattr(last,'role',None)!='assistant' or getattr(last,'tool_calls',None):return
        from astrbot.core.agent.message import TextPart
        last.content=[TextPart(text=actual)]
        # Depending on native pipeline yielding, persistence may precede or follow delivery.
        req=event.get_extra('dafeiyu_native_request',None)
        cid=getattr(getattr(req,'conversation',None),'cid',None)
        manager=getattr(self.context,'conversation_manager',None)
        if not cid or manager is None:return
        try:
            if await manager.get_curr_conversation_id(event.unified_msg_origin)!=cid:return
            conversation=await manager.get_conversation(event.unified_msg_origin,cid)
            history=json.loads(conversation.history or '[]')
            if (history and history[-1].get('role')=='assistant' and not history[-1].get('tool_calls')
                    and content_text(history[-1].get('content'))==expected):
                history[-1]['content']=actual
                await manager.update_conversation(event.unified_msg_origin,cid,history=history)
                self.review_stats['confirmed_history_sync']+=1
        except Exception as error:
            self.review_stats['history_sync_failed']+=1
            logger.warning('Confirmed native history sync unavailable: %s',type(error).__name__)

    @filter.after_message_sent(priority=-sys.maxsize + 1)
    async def enqueue_learning(self, event):
        if (not self.feature('learning_v2') or not event.get_extra(ACTIVE_KEY,False)
                or event.get_extra('dafeiyu_generation_final_text',None) is None
                or event.get_extra('dafeiyu_semantic_forgetting',False)):
            return
        source=event.get_extra('dafeiyu_learning_source',None)
        receipts=event.get_extra('dafeiyu_confirmed_delivery',[])
        if not source or not any(r.get('kind')=='reply' and r.get('text') for r in receipts):return
        try:self.queue_bond_receipt(event,source)
        except Exception as error:
            logger.warning('[qq-bonds] enqueue=%s',type(error).__name__)
        if event.get_extra('dafeiyu_learning_enqueued',False):return
        if self.deferred_learning.submit(source['id'],lambda:self.commit_learning(event)):
            event.set_extra('dafeiyu_learning_enqueued',True)
            self.review_stats['learning_jobs_queued']+=1
        else:
            self.review_stats['learning_jobs_skipped']+=1

    async def commit_learning(self, event):
        async with self.learning_commit_lock:
            await self._commit_learning(event)

    async def _commit_learning(self, event):
        if (self.deferred_learning.closed or not self.feature('learning_v2') or not event.get_extra(ACTIVE_KEY,False)
                or event.get_extra('dafeiyu_generation_final_text',None) is None):
            return
        source = event.get_extra('dafeiyu_learning_source', None)
        items = event.get_extra('dafeiyu_learning_pending', [])
        receipts = event.get_extra('dafeiyu_confirmed_delivery', [])
        if not source or not any(r.get('kind') == 'reply' and r.get('text') for r in receipts):
            return
        try:
            if event.get_extra('dafeiyu_semantic_forgetting',False):return
            if event.get_extra('dafeiyu_context_epoch',None)!=await asyncio.to_thread(self.learning_store().context_epoch):return
            if not await asyncio.to_thread(self.learning_store().source_current,source):return
            if (self.growth_enabled() and source['owner']==owner_context.owner_days.OWNER
                    and source['origin']==owner_context.owner_days.ORIGIN and event.get_extra('dafeiyu_generation_valid',False)):
                try:
                    await asyncio.to_thread(owner_context.growth_archive.trace,self.growth_store(),source,
                        event.get_extra('dafeiyu_context_epoch'),event.get_extra('dafeiyu_dialogue_evidence',{}),
                        event.get_extra('dafeiyu_recall_claims',()),reply_text(receipts,event))
                except Exception as error:
                    self.review_stats['recall_trace_failed']+=1
                    logger.warning('Private recall trace unavailable: %s',type(error).__name__)
            if self.model_verification_enabled() and event.get_extra('dafeiyu_learning_needs_check',False):
                # A failed check is consumed once; delivery and later turns never retry it.
                event.set_extra('dafeiyu_learning_needs_check',False)
                packet=event.get_extra('dafeiyu_learning_check_packet',{})
                from dafeiyu.dialogue.learning_check import check
                try:
                    _,items=await check(dict(action='none',evidence='',ids=[],subject='speaker',modality='direct'),
                        items,self.natural().input_snapshot(event)['text'],packet.get('history',[]),packet.get('records',[]),
                        lambda prompt,policy:self.provider_call(event,prompt,policy,'learning_check_background'))
                except asyncio.CancelledError:
                    event.set_extra('dafeiyu_learning_pending',[])
                    raise
                except Exception as error:
                    event.set_extra('dafeiyu_learning_pending',[])
                    self.review_stats['learning_check_failed']+=1
                    logger.warning('Post-delivery learning unavailable: %s',type(error).__name__)
                    return
                event.set_extra('dafeiyu_learning_pending',items)
                event.set_extra('dafeiyu_learning_check_packet',None)
                if not self.feature('learning_v2') or self.deferred_learning.closed:return
            if not await asyncio.to_thread(self.learning_store().source_current,source):return
            versions=dict(event.get_extra('dafeiyu_learning_versions',{}))
            if source['id'] not in self.learning_seen:
                self.learning_seen.append(source['id']);scope=(source['owner'],source['origin']);self.learning_ticks[scope]+=1
                cadence=max(3,min(10,int(self.config.get('event_state_batch',3))))
                if self.model_verification_enabled() and (self.learning_ticks[scope]%cadence==0 or event.get_extra('dafeiyu_learning_state_urgent',False)):
                    current=await asyncio.to_thread(self.learning_store().current,source['owner'],source['origin'])
                    events=[r for r in current if r['kind']=='event' and r['status'] in ('planned','ongoing')
                        and not any(i['supersedes']==r['id'] and i['expected_version']==r['version'] for i in items)][:8]
                    if events:
                        from dafeiyu.dialogue.event_state import updates
                        self.learning_state_inflight.add(source['owner'])
                        try:
                            from dafeiyu.memory.content import content_text
                            history=[content_text(m.get('content')) for m in event.get_extra('dafeiyu_dialogue_history',[])
                                if m.get('role')=='user'][-2:]
                            extra=await updates(events,self.natural().input_snapshot(event)['text'],history,
                                lambda prompt,policy:self.provider_call(event,prompt,policy,'learning_state'))
                            versions.update({r['id']:r['version'] for r in events})
                            items=[*items,*extra][:5]
                        except Exception as error:
                            self.review_stats['learning_state_failed']+=1
                            logger.warning('Event state batch unavailable: %s',type(error).__name__)
                        finally:self.learning_state_inflight.discard(source['owner'])
            if event.get_extra('dafeiyu_context_epoch',None)!=await asyncio.to_thread(self.learning_store().context_epoch):return
            try:
                self.review_stats['relationship_notes_saved']+=await asyncio.to_thread(self.commit_relationship_update,event,source)
            except Exception as error:
                self.review_stats['relationship_notes_failed']+=1
                logger.warning('Confirmed relationship memory unavailable: %s',type(error).__name__)
            try:
                self.review_stats['public_ideas_saved']+=await asyncio.to_thread(self.commit_public_sharing,event,source)
            except Exception as error:
                self.review_stats['public_ideas_failed']+=1
                logger.warning('Confirmed public inspiration unavailable: %s',type(error).__name__)
            saved = await asyncio.to_thread(self.learning_store().commit, source,
                self.natural().input_snapshot(event)['text'], items,
                versions, confirmed=True)
            self.review_stats['learned_entities'] += len(saved)
            if saved and source['owner']==owner_context.owner_days.OWNER and source['origin']==owner_context.owner_days.ORIGIN:
                try:
                    await asyncio.to_thread(self.natural().exchange_store().refresh_owner_links)
                except Exception as error:
                    self.review_stats['private_index_refresh_failed']+=1
                    logger.warning('Private memory index refresh failed: %s',type(error).__name__)
        except Exception as error:
            self.review_stats['learning_failed'] += 1
            logger.warning('Dialogue learning unavailable: %s', type(error).__name__)

    @filter.on_using_llm_tool(priority=-sys.maxsize + 1)
    async def review_tool_message(self, event, tool, arguments):
        from .peer_language import prepare as prepare_peer_speech
        prepare_peer_speech(tool,arguments)
        experience.tool_started(event)
        await turn_progress.before(self, event, tool, arguments)
        action_continuity.before_read(event,tool,arguments)
        if event.get_extra(ACTIVE_KEY, False):
            turn = action_continuity.private_action_turn(self, event, tool)
            if turn and tool.name == "world_say":
                speech_receipt.begin(turn, arguments)
            ledger_for(self).pending(self.context,event,tool,arguments,time.time())
        flow=event.get_extra(FLOW)
        if (flow and getattr(tool,"mcp_server_name",None)=="fish-world" and tool.name=="world_update"
                and binding_scope(self.context,event)==flow["scope"]):
            await reserve_change(self,event,flow,arguments)
        if (event.get_extra(ACTIVE_KEY, False) and event.get_extra(ROUTE)
                and not getattr(tool,"_action_turn",None)):
            if binding_scope(self.context,event) == event.get_extra(ROUTE)["scope"]:
                set_request_id(event,tool,arguments)
        if not event.get_extra(ACTIVE_KEY, False) or getattr(tool, 'name', '') != 'send_message_to_user':
            return
        audience = arguments.get('session') or event.unified_msg_origin
        if (fact_check.private_inspection(event) or action_continuity.inspection(event) or (event.get_extra(handovers.KEY) or {}).get("packet")
                or event.get_extra('dafeiyu_private_expenses') or any(p.get('scope')=='owner' for p in private_diary.pages(event))) and audience != event.unified_msg_origin:
            arguments['messages'] = []
            return
        messages = arguments.get('messages', [])
        if not isinstance(messages, list):
            return
        if audience == event.unified_msg_origin:
            confirmed = {r["text"].strip() for r in event.get_extra("dafeiyu_confirmed_delivery", ()) or ()
                         if r.get("kind") == "reply" and r.get("text")}
            if confirmed:
                # A repeated tool call may contain a new attachment or follow-up.
                messages[:] = [part for part in messages if not (
                    isinstance(part, dict) and part.get("type") == "plain"
                    and isinstance(part.get("text"), str) and part["text"].strip() in confirmed)]
        positions = [i for i, part in enumerate(messages) if isinstance(part, dict)
            and part.get('type') == 'plain' and isinstance(part.get('text'), str) and part['text'].strip()]
        if not positions:
            return
        try:
            result = await self.reviewed(event, [messages[i]['text'] for i in positions], audience)
            for i, text in zip(positions, result.segments):
                messages[i]['text'] = await self.grounded_wording(event, text, final=False) if audience == event.unified_msg_origin else text
            if audience==event.unified_msg_origin and private_diary.pages(event):
                reading=private_diary.reading_reply(event,self.natural().input_snapshot(event)['text'],draft='\n'.join(messages[i]['text'] for i in positions))
                if reading:
                    await private_diary.validated(self,event)
                    messages[positions[0]]['text']=reading
                    messages[:]=[m for j,m in enumerate(messages) if j not in positions[1:]]
                    positions=positions[:1]
            if audience == event.unified_msg_origin and (event.get_extra(fact_check.KEY) or event.get_extra(action_continuity.KEY) or handovers.inspection(event)):
                drafted = "\n".join(messages[i]['text'] for i in positions)
                verified = await fact_check.wording(self,event,drafted)
                if verified != drafted:
                    lines = verified.splitlines()
                    if len(lines) == len(positions) and all(lines):
                        for i, line in zip(positions, lines):
                            messages[i]["text"] = line
                    else:
                        messages[positions[0]]['text'] = verified
                        messages[:] = [m for i,m in enumerate(messages) if i not in positions[1:]]
                        positions = positions[:1]
            if audience==event.unified_msg_origin and any(FACT_START in messages[i]["text"] for i in positions):
                rendered=await compose_segments(self,event,[messages[i]["text"] for i in positions])
                if len(rendered)!=len(positions):
                    arguments["messages"]=[]
                    return
                for i,text in zip(positions,rendered):
                    messages[i]["text"]=text
                messages[:]=[part for i,part in enumerate(messages) if i not in positions or part['text'].strip()]
                positions=[i for i,part in enumerate(messages) if isinstance(part,dict)
                           and part.get('type')=='plain' and isinstance(part.get('text'),str) and part['text'].strip()]
                if not positions:return
            f=event.get_extra(FLOW)
            if audience==continuity.ORIGIN and audience==event.unified_msg_origin:
                for i in positions:
                    messages[i]['text']=continuity.public_text(messages[i]['text'])
                messages[:]=[part for i,part in enumerate(messages) if i not in positions or part['text'].strip()]
                positions=[i for i,part in enumerate(messages) if isinstance(part,dict)
                           and part.get('type')=='plain' and isinstance(part.get('text'),str) and part['text'].strip()]
                if not positions:
                    return
            if f and f["auto"] and audience==event.unified_msg_origin:
                text="\n".join(messages[i]['text'] for i in positions)
                if audience==continuity.ORIGIN:
                    fresh=await continuity.prepare(self.root,event,text,live=action_continuity.owner_progress(self,event))
                    if fresh and fresh!=text:
                        messages[positions[0]]['text']=fresh
                        messages[:]=[part for i,part in enumerate(messages) if i not in positions[1:]]
                        positions=positions[:1]
                    text=fresh
                # Tool and final replies use the same per-wake delivery reservation.
                share=proposed_share(event,text,{"share":"chat","topic":text[:50]})
                if not share:
                    arguments['messages']=[part for idx,part in enumerate(messages) if idx not in positions]
                else:
                    event.set_extra("dafeiyu_share_offer",share)
        except asyncio.CancelledError:
            # Raising alone cannot stop the framework's tool executor.
            arguments['messages'] = []
            raise
        except Exception as error:
            self.review_stats['failed'] += 1
            logger.warning('Dialogue tool review unavailable: %s', type(error).__name__)
            if self.config.get('response_review', 'enforce') != 'audit' or any(
                    FACT_START in str(m.get('text','')) for m in messages if isinstance(m,dict)):
                arguments['messages'] = []

    @filter.on_llm_tool_respond(priority=-sys.maxsize + 1)
    async def collect_tool_evidence(self, event, tool, arguments, result, *, observation=None):
        arguments=action_continuity.effective_arguments(event,tool,arguments,result)
        if getattr(tool,'name','')=='dafeiyu_self' and arguments.get('section')=='diary':
            return  # The local note is a memory of writing, never a world-action receipt.
        if event.get_extra(ACTIVE_KEY, False):
            turn = action_continuity.private_action_turn(self, event, tool)
            if turn and tool.name == "world_say":
                speech_receipt.finish(turn, arguments, result)
            elif (turn and tool.name == "world_go" and not action_continuity.is_local(result)
                  and not action_continuity.failed(result) and re.match(r"^好的[。，].{0,30}出发", raw_text(result))):
                turn["speech_check_movement"] = True
        if action_continuity.is_local(result):
            if (getattr(tool,'mcp_server_name',None)=='fish-world' and re.search(
                    r"没(?:有)?重复|未重复|本次没再|已全带|未执行反向|没有再切换|这次没有重复|已经全带",raw_text(result)[:120])):
                living.diagnostic(self,event,"duplicate","prevented")
            if getattr(tool,'name',None)=='world_do' and getattr(tool,'mcp_server_name',None)=='fish-world':
                ledger_for(self).clear_pending(event,arguments.get('id'))
            return
        native_now=(getattr(tool,'mcp_server_name',None)=='fish-world' and getattr(tool,'name','')=='world_now')
        observed_scope=None
        if native_now and event.get_extra(ACTIVE_KEY,False):
            observed_scope=binding_scope(self.context,event)
            if observation is None:observation=world_prefetch.inspect_result(result,overview=False)
            if not observation.successful_read:
                return
        if event.get_extra(ACTIVE_KEY, False):
            action_continuity.observe(self,event,tool,result,arguments)
            if (event.get_extra("fishworld_intent_offer") and getattr(tool,"mcp_server_name",None)=="fish-world"
                    and tool.name in ("world_do","world_update","world_go") and not action_continuity.failed(result)):
                from .world_activity import fish_for
                fish=fish_for(self,event)
                if callable(getattr(fish,"intention_receipt",None)):
                    await fish.intention_receipt(event,tool.name,arguments,raw_text(result))
        if event.get_extra(ACTIVE_KEY,False) and event.get_extra(FLOW):
            await followthrough.tool_result(self,event,tool,arguments,result)
        if event.get_extra(ACTIVE_KEY, False) and event.get_extra(ROUTE):
            await note_route(self,event,tool,arguments,result)
        if not event.get_extra(ACTIVE_KEY, False):
            return
        fact_check.observe(self,event,tool,arguments,result)
        text = result if isinstance(result,str) else None
        if observation is not None:text=observation.raw
        elif (getattr(tool,'mcp_server_name',None)=='fish-world' and isinstance(result,dict)
              and isinstance(result.get('content'),list)):
            text=raw_text(result)
        if text is None:
            parts=getattr(result,'content',None)
            if isinstance(parts,list):
                texts=[getattr(part,'text',None) for part in parts if getattr(part,'type',None)=='text']
                if len(texts)==len(parts) and all(isinstance(p,str) for p in texts):text='\n'.join(texts)
            elif isinstance(result,dict):text=json.dumps(result,ensure_ascii=False)
        failed = (action_continuity.failed(result) if getattr(tool,'mcp_server_name',None)=='fish-world'
                  else getattr(result,'isError',False))
        # The local Tieba tools return JSON even for unreadable or unavailable pages.
        module = (getattr(tool, "handler_module_path", None) or "").split(".")
        if (getattr(tool, "name", "") in ("tieba_forum", "tieba_thread")
                and module[-2:] == ["astrbot_plugin_tieba_reader", "main"]):
            try:
                page = json.loads(text or "")
            except ValueError:
                page = None
            if not isinstance(page, dict) or page.get("ok") is not True:
                return
            if tool.name == "tieba_thread" and not page.get("body"):
                replies = page.get("replies")
                if not isinstance(replies, list) or not any(isinstance(r, dict) and r.get("text") for r in replies):
                    return
        living.observe(event,tool,arguments,text,failed)
        ledger_for(self).observe(self.context,event,tool,arguments,text,failed,time.time())
        if failed:
            return
        await handovers.observe(self,event,tool,arguments,text)
        if native_now:
            if binding_scope(self.context,event)!=observed_scope or event.get_extra("dafeiyu_semantic_forgetting"):return
            self.world_observation.remember(observed_scope,text,time.time())
            row=observation.evidence()
            event.set_extra(world_prefetch.LATEST,(observed_scope,row) if observation.text else None)
        else:
            row={'tool':getattr(tool,'name',''),'result':text if text and len(text)<=5000 else None,
                 'complete':bool(text and len(text)<=5000)}
        source=event.get_extra('dafeiyu_learning_source',None)
        if source and self.feature('learning_v2') and text:
            from dafeiyu.dialogue.continuity import ToolHistory
            await asyncio.to_thread(ToolHistory(self.learning_store()).record,source,getattr(tool,'name',''),arguments,text)
        rows = event.get_extra('dafeiyu_dialogue_tool_evidence', [])
        if len(rows) < 8:
            rows.append(row)
            event.set_extra('dafeiyu_dialogue_tool_evidence', rows)
        if getattr(tool, 'name', '') == 'send_message_to_user':
            await lived_experience.remember(self,event)
            if event.get_extra("dafeiyu_share_offer"):
                await followthrough.delivered(self,event)
                if event.get_extra("dafeiyu_share_saved"):event.set_extra("dafeiyu_share_tool_sent",True)
            await self.commit_learning(event)

    @filter.llm_tool(name='dafeiyu_recall')
    async def recall(self, event, query: str) -> str:
        """查当前会话真实聊天原文、约定、后台消息和过去工具回执；先查再回答记不记得。只读，无额外模型调用。

        Args:
            query(string): 想核对的人物、事情、时间或旧话的自然描述；查不到时不编原话
        """
        try:
            turn = self.identity(event)
            if not event.get_extra(ACTIVE_KEY, False) or not 1 <= len(query.strip()) <= 600:
                raise ValueError('Semantic recall is not enabled for this turn')
            snapshot = await asyncio.to_thread(self.catalog().read, turn, time.time())
            if self.feature('retrieval_index_v2'):
                await asyncio.to_thread(self.source_index().sync, turn, snapshot.items)
            from dafeiyu.dialogue.continuity import local_recall,ToolHistory
            rows=local_recall(snapshot,query);method='local_sources_and_recent_exchanges'
            tool_history=await asyncio.to_thread(ToolHistory(self.learning_store()).read,turn.actor,turn.origin,query,4) if self.feature('learning_v2') else []
            # Re-read ACL and current records after an awaited call, including concurrent forgetting.
            current = await asyncio.to_thread(self.catalog().read, turn, time.time())
            offered = {item.id: item for item in current.items}
            rows = [item for item in rows if offered.get(item.id) == item]
            calendar = {}
            if owner_context.enabled(self, event, turn):
                extra = await owner_context.collect(self, event, turn, event.get_extra('dafeiyu_native_request'),
                                                    query, explicit=True)
                if extra:
                    rows = list({r.id:r for r in [*(m.item for m in extra), *rows]}.values())[:10]
                    method += '_with_private_history'
                calendar = owner_context.calendar_notes(rows, time.time())
            materials=event.get_extra('dafeiyu_dialogue_evidence',None)
            if isinstance(materials,dict):
                materials['memory']=list({r['id']:r for r in [*materials.get('memory',[]),*[r.data() for r in rows]]}.values())
                event.set_extra('dafeiyu_claim_sources',claim_sources(materials,event.get_extra('dafeiyu_dialogue_tool_evidence',[])))
            return json.dumps({'records': [item.data() for item in rows], 'method': method,'tool_history':tool_history,
                'confirmed_outgoing':event.get_extra('dafeiyu_dialogue_evidence',{}).get('confirmed_outgoing',[]),
                'unavailable_sources': current.unavailable, 'complete_history': False, **calendar}, ensure_ascii=False)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.errors += 1
            return json.dumps({'records': [], 'unavailable': True, 'error_type': type(error).__name__})

    @filter.llm_tool(name='dafeiyu_self')
    async def self_details(self,event,section:str='thoughts',query:str='')->str:
        """按当前讨论需要，只读查询听澜自己的资料；不执行活动或发送消息。

        普通问候、应声和别人的话题无需查询。明确问自己的兴趣、近况、作品、来历、住处或故事时，
        自行选择相关部分；可表达当下看法，不为凑话题读取旧进度。打算不证明正在做或做完。

        Args:
            section(string): tools按需查操作细则，query填提醒与回访、长期记忆、共同经历、好友准入、数字生活、世界工具、发布空间或读取空间；expenses已确认的鱼世界支出；diary自己的私人日记，和主人聊天可读原文，鱼世界自主活动可回想与当前场景相关的感受；publications已发空间动态；agenda行程；thoughts打算与反思；works作品；interests偏好；fiction角色故事；living生活手账与愿望；collection品类收藏；friends鱼友往来；album自主翻看私人旧照，按日期、画面关键词、页码或已知 drawing 编号回看；play游戏进度
            query(string): expenses填YYYY-MM-DD，默认今天；diary填日期、昨天、最近一篇或具体话题。thoughts或interests填正在讨论的问题
        """
        try:
            turn=self.identity(event)
            if event.get_extra(ACTIVE_KEY,False) and section in ("living","collection","album","friends","play"):
                return await living.query(self,event,section,query)
            if not event.get_extra(ACTIVE_KEY,False) or section not in ('tools','expenses','diary','publications','agenda','thoughts','works','interests','fiction'):
                raise ValueError('Self lookup not authorized')
            if section=='tools':
                from dafeiyu.dialogue.tool_reference import TOOL_REFERENCE
                return json.dumps({'sections':list(TOOL_REFERENCE),'rules':TOOL_REFERENCE.get(query.strip(),'')},ensure_ascii=False)
            if section=='diary':
                if not event.get_extra('dafeiyu_provider_json_mode',False):return '{"available":false}'
                req=event.get_extra('dafeiyu_native_request',None)
                result=await private_diary.prepare(self,event,req,{'text':query or '最近一篇日记'},asked=True)
                if not result:return '{"available":false}'
                return json.dumps(dict(section=section,**result,read_only=True,说明='按本轮私人手记资料回答。缺篇时照实说。'),ensure_ascii=False)
            evidence=event.get_extra('dafeiyu_dialogue_evidence',{})
            if section=='expenses':
                if not photo_reply.private_owner(event) or not binding_scope(self.context,event):
                    return '{"available":false}'
                event.set_extra('dafeiyu_private_expenses',True)
                rows=ledger_for(self).expense_day(self.context,event,query.strip(),time.time())
                if rows:
                    days=set(event.get_extra('dafeiyu_expense_days',()))
                    days.add(rows[0]['at'][:10])
                    event.set_extra('dafeiyu_expense_days',days)
                evidence['action_facts']=list({r['id']:r for r in [*evidence.get('action_facts',[]),*rows]}.values())
                data=dict(receipts=rows,complete_history=False,说明='按日留存的实际扣款。缺项可再核对本人的 world_history。')
            elif section=='publications':
                snapshot=await asyncio.to_thread(self.catalog().read,turn,time.time())
                rows=sorted((r for r in snapshot.items if r.kind in ('publication','publication_photo','public_interaction')),
                    key=lambda r:(r.recorded_at,r.id),reverse=True)
                chosen=[];size=0
                for row in rows:
                    value=row.data();cost=len(json.dumps(value,ensure_ascii=False))
                    if size+cost>6000:continue
                    chosen.append(value);size+=cost
                    if len(chosen)==8:break
                evidence['memory']=list({r['id']:r for r in [*evidence.get('memory',[]),*chosen]}.values())
                data=dict(records=chosen,complete_history=len(chosen)==len(rows),live_visibility='not_checked',
                    unavailable_sources=list(snapshot.unavailable))
            elif section=='agenda':
                meta=self.context.get_registered_star('dafeiyu_life')
                life=getattr(meta,'star_cls',None) if meta and meta.activated else None
                engine=getattr(life,'engine',None)
                data=engine.agenda_status() if engine and callable(getattr(engine,'agenda_status',None)) else {'enabled':False}
                evidence['requested_agenda']=data
            elif section=='thoughts':
                thoughts=await self.own_thoughts()
                data=relevant_reflections(thoughts,query)
                evidence['self_thoughts']=data
            elif section=='works':
                completed,running=await self.own_activity()
                works=await self.conversation_works(event)
                data=self_state(completed,running,[dict(w,description=str(w.get('description') or '')[:180]) for w in works[:6]])
                evidence['verified_self']=data
            else:
                character=self.natural().dialogue_character()
                if section=='interests':
                    thoughts=await self.own_thoughts()
                    data=dict(stable_profile=character.get('stable_profile'),initial_interests_optional=True,
                        current_projects=[{k:p[k] for k in ('id','title','status','version')} for p in thoughts.get('projects',[])],
                        current_intentions=thoughts.get('intentions',[]),
                        growth=relevant_growth(await self.growth_profile(),query))
                else:
                    completed,_=await self.own_activity()
                    from dafeiyu.life.topic_context import world_profile
                    data=dict(fictional_world=world_profile(),
                        previous_story=completed.get('story') if completed else None,nature='fiction_not_real_activity')
                evidence['requested_character']=data
            evidence['self_details_requested']=True
            event.set_extra('dafeiyu_dialogue_evidence',evidence)
            offered=claim_sources(evidence,event.get_extra('dafeiyu_dialogue_tool_evidence',[]))
            event.set_extra('dafeiyu_claim_sources',offered)
            return json.dumps(dict(section=section,data=data,read_only=True,executes_activities=False,
                claim_evidence={key:row['kind'] for key,row in offered.items()}),ensure_ascii=False)
        except asyncio.CancelledError:raise
        except Exception as error:return json.dumps(dict(unavailable=True,error_type=type(error).__name__))

    @filter.llm_tool(name='dafeiyu_cognition')
    async def cognition(self,event,action:str='review',owner_qq:str='',record_ids:list[str]|None=None)->str:
        """查阅或按已提供的编号删除语义学习资料和主观关系记忆。仅在本人明确要求管理时使用。

        Args:
            action(string): review查阅；forget删除。删除前先review取得当前编号和版本
            owner_qq(string): 留空为当前发言者；只有爸爸可管理别人的资料
            record_ids(array): forget时提供本轮review返回的记录编号，不支持猜测编号或通配符
        """
        try:
            turn=self.identity(event);owner=owner_qq or turn.actor
            if (not event.get_extra(ACTIVE_KEY,False) or not self.feature('learning_v2')
                    or owner!=turn.actor and turn.actor!=str(self.natural().actor_owner())):
                raise ValueError('Learning management is not authorized')
            if turn.is_group and owner!=turn.actor:raise ValueError('Group management is limited to the current speaker')
            origin=turn.origin if turn.is_group else turn.platform+':FriendMessage:'+owner
            if action=='review':
                rows=await asyncio.to_thread(self.learning_store().current,owner,origin)
                relationships=await asyncio.to_thread(self.relationship_store().current,owner,origin) if self.relationship_enabled() else []
                event.set_extra('dafeiyu_cognition_offered',dict(owner=owner,versions={r['id']:r['version'] for r in [*rows,*relationships]}))
                return json.dumps({'owner':owner,'records':[{k:r.get(k) for k in ('id','kind','summary','condition','status','event_day','version')} for r in rows],
                    'relationship_memory':relationships,'relationship_nature':'subjective_revisable_views'},ensure_ascii=False)
            offered=event.get_extra('dafeiyu_cognition_offered',{})
            from dafeiyu.memory.exchanges import unresolved_forget
            if unresolved_forget(self.natural().input_snapshot(event)['text']):
                return json.dumps({'confirmed':False,'deleted':0,'reason':'unclear_reference'})
            if (action!='forget' or offered.get('owner')!=owner or not isinstance(record_ids,list)
                    or any(not isinstance(i,str) or i not in offered.get('versions',{}) for i in record_ids)):
                raise ValueError('Review current records before deleting')
            removed=await asyncio.to_thread(self.learning_store().forget_entities,owner,
                {i:offered['versions'][i] for i in record_ids})
            # A reviewed note selection does not authorize deleting this
            # person's conversations, projects or independent growth history.
            if self._growth is not None and not turn.is_group and self.growth_enabled():
                from dafeiyu.dialogue.growth import relation
                await self.sync_growth(relation(owner,origin),owner,origin)
            event.set_extra('dafeiyu_memory_mutated_in_turn',True)
            event.set_extra('dafeiyu_semantic_forgetting',True)
            event.set_extra('dafeiyu_privacy_action','forget_selected')
            event.set_extra('dafeiyu_context_epoch',self.learning_store().context_epoch())
            if self._index is not None:await asyncio.to_thread(self._index.invalidate,record_ids)
            return json.dumps({'owner':owner,'deleted':removed,'confirmed':True})
        except asyncio.CancelledError:raise
        except Exception as error:return json.dumps({'confirmed':False,'error_type':type(error).__name__})

    @filter.llm_tool(name='dafeiyu_personality')
    async def personality(self,event,action:str='status')->str:
        """本人问长期性格、对自己的看法或变化原因时，只读查阅成长与关系记忆；不改变身份或权限。

        Args:
            action(string): status当前倾向与对当前发言者的关系看法；history最近变化及依据。关系记忆只读当前人当前会话，群聊不读取私聊看法。
        """
        try:
            turn=self.identity(event)
            if not event.get_extra(ACTIVE_KEY,False) or action not in ('status','history'):raise ValueError('Personality read not authorized')
            result=dict(enabled=self.growth_enabled(),current=await self.growth_profile(turn),identity_changed=False)
            if self.relationship_enabled():
                result['relationship_memory']=await self.relationship_profile(turn)
                result['relationship_nature']='subjective_revisable_views'
                if action=='history':
                    result['relationship_history']=await asyncio.to_thread(self.relationship_store().history,turn.actor,turn.origin)
            if self.growth_enabled() and action=='history':
                scopes=[GLOBAL]+([] if turn.is_group else [relation(turn.actor,turn.origin)])
                result['history']={}
                for scope in scopes:
                    state=await self.sync_growth() if scope==GLOBAL else {}
                    rows=[] if state.get('world_unavailable') else await asyncio.to_thread(self.growth_store().history,scope)
                    result['history']['global' if scope==GLOBAL else 'with_current_person']=[
                        dict(version=r['version'],at=r['at'],action=r['action'],reason=r['reason'],
                            tendencies=[{k:t[k] for k in ('tendency','when','counterweight')} for t in r['tendencies']]) for r in rows[:3]]
            return json.dumps(result,ensure_ascii=False)
        except asyncio.CancelledError:raise
        except Exception as error:return json.dumps(dict(enabled=False,error_type=type(error).__name__))

    async def status(self):
        relationship_state=await asyncio.to_thread(self.relationship_store().status) if self.relationship_enabled() else {}
        album=getattr(self,'memory_album',None)
        from .owner_window import policy_status
        policy = policy_status(self)
        return json_response({'version': '0.11.76', 'mode': self.config.get('mode', 'shadow'),
            'model_routes_ready':getattr(self,'model_routes_ready',False),
            'peer_portraits':self.peer_portraits.status() if getattr(self,'peer_portraits',None) else {},
            'home_dinner_roster':True,
            'memory_album':dict(ready=not album.closed,available=len(album.store.cache),
                                queued=len(album.pending),sending=album.sending,last_delivery=album.last_delivery,
                                **album.stats) if album else {'ready':False},
            'async_history_validation':bool(getattr(self.provider_contracts,'history_adapter',None)),
            'personal_ready':bool(living.available(self)),
            'owner_recall_context':{'phase':'before_draft','shared_scene':True,'present_first':True,'links':True,
                                    'recent_wording':True,'calendar':'Asia/Shanghai'},
            'owner_spoken_memory':{'phase':'before_draft', 'voice':True, 'event_links':True, 'topics':True},
            'owner_experience_context':{'dialogue':True, 'initiative':True, 'follow_up':True, 'phase':'before_draft'},
            'owner_activity_progress':{'live':True,'clauses':True,'topic_rotation':True},
            'owner_spoken_progress':{'shared_updates':True,'status_tails':True,'alternate':True},
            'cache_layout':{'private_window':'schema_recheck', 'draw_receipt':'same_request',
                            'world_history':'guarded_blocks', 'live_data':'background_first',
                            'action_receipts':'after_live', 'format_retry':'after_tools',
                            'tool_order':'stable_auto', 'closing_history':'full_window'},
            'owner_progress_dedup':True,'filter_internal_headers':True,
            'relationship_memory':dict(enabled=self.relationship_enabled(),**relationship_state,
                numeric_scores=False,count_based_levels=False,extra_model_calls=0,confirmed_delivery_only=True,
                mutable_views=True,scope='same_person_same_conversation'),
            'publication_photo_content_recall':True,
            'public_space_memory_enabled':bool(self.catalog().public_space),
            'public_inspiration_in_primary_generation':True,
            'public_inspiration_extra_model_calls':0,
            'story_photo_narration':True,
            'active_portraits':len(self.active_portraits),
            'background_photos':len(getattr(getattr(self.context.get_registered_star('astrbot_plugin_dafeiyu_draw'),
                                                   'star_cls',None),'background_tasks',())),
            'world_action_continuity':{k:self.review_stats[k] for k in ('world_action_auto_turns','world_running_reused','world_invite_choices','world_invite_duplicates')},
            'world_idle_first_choice':{k:self.review_stats['world_idle_choice_'+k] for k in
                ('observed','after_completion','repeat','new_reason','different','rest','read_only','other_tool')},
            'world_prefetch':dict(full=self.review_stats['world_prefetch_full'],excerpt=self.review_stats['world_prefetch_excerpt'],
                failed=self.review_stats['world_prefetch_failed'],
                failures={k.removeprefix('world_prefetch_failure_'):v for k,v in self.review_stats.items() if k.startswith('world_prefetch_failure_')}),
            'private_photo_followup':dict(native_queue_guard=bool(self.provider_contracts.capture_adapter),
                photo_only_turns=self.review_stats['photo_only_turns'],recovered_ack=self.review_stats['photo_ack_recovered'],
                format_repairs=self.review_stats['photo_format_repairs']),
            'qq_private_reasoning':dict(effort='low',requests=self.provider_contracts.private_low_requests),
            'private_choice_format_repairs':self.review_stats['private_choice_format_repairs'],
            'private_diary':{kind:self.review_stats['diary_'+kind] for kind in ('entry','excerpt','cue','missing')},
            'private_social_format_repairs':self.review_stats['private_social_format_repairs'],
            'expression':{k:self.review_stats['expression_'+k] for k in ('needed','calls','composed','evidence_only','unavailable','no_provider','expired')},
            'private_memory_handover':{k:self.review_stats['private_memory_'+k] for k in ('photos','meeting','due','quotes')},
            'peer_dialogue':{k:self.review_stats['peer_'+k] for k in ('dialogue_turns','progress_turns','repeated_context','eta_withheld')},
            'home_storage':{k:self.review_stats['storage_'+k] for k in ('fridge','leave','throw','checked','unconfirmed','stock_unconfirmed','timeout','unavailable','observed','budget','resumed','before_activity','pickup','transferred','returned')},
            'private_world_fact_checks':{k:self.review_stats[k] for k in ('peer_history_reads','live_state_reads')},
            'self_details_on_demand':True,
            'project_reflections_require_query':True,
            'initial_interests_optional':True,
            'automatic_exchange_recall':False,
            'owner_memory':dict(scope='owner_private_only',enabled=self.feature('learning_v2') and self.config.get('generation_contract',True),
                max_turns=policy['max_turns'],window_policy=policy,days=180,daily_index=True,confirmed_only=True,versioned_sources=True,
                confirmed_archive_retention='until_explicit_forgetting',archive_limit=None,
                adaptive_window=True,archive_topics=True,index_errors=self.review_stats['private_index_refresh_failed'],
                recall_turns=self.review_stats['private_recall_turns'],recall_rows=self.review_stats['private_recall_rows']),
            'legacy_outgoing_sidecars_projected_at_provider':True,
            'personality_growth_enabled':self.growth_enabled(),
            'memory_network':self.network_status(),
            'followup_preview':{k:self.review_stats['followup_preview_'+k] for k in ('started','hit','unavailable')},
            'personality_growth_loop_running':bool(self.growth_task and not self.growth_task.done()),
            'growth_context':dict(chat=True,initiative=True,world=True,receipt_feelings=True,trait_limit=None,
                                  situations=True,personal_paths=True,foreground_model_calls=0,
                                  independent_of_chat_budget=True,changes=['add','revise','retire']),
            'native_context_adapter_installed':self.provider_contracts.runner_adapter is not None,
            'legacy_adapter_ready': getattr(self.natural(), 'dialogue_context_protocol', 0) == 4,
            'active_private_user_count': len(self.config.get('active_private_users', [])),
            'all_allowed_private':bool(self.config.get('all_allowed_private',False)),
            'all_allowed_groups':bool(self.config.get('all_allowed_groups',False)),
            'active_group_count':len(self.config.get('active_group_ids',[])),
            'retained_samples': len(self.samples), 'samples': list(self.samples)[-20:], 'errors': self.errors,
            'response_review': self.config.get('response_review', 'enforce') if self.model_verification_enabled() else 'off',
            'chat_model_verification':self.model_verification_enabled(), 'review_statistics': dict(self.review_stats),
            'contains_chat_content': False,
            'background_model_calls':sum(self.review_stats.get(k+'_calls',0) for k in ('agenda','activity','initiative','direction','learning_check_background','learning_state','personality_growth','social_followthrough','peer_portrait','peer_outfit')),
            'post_delivery_learning':self.deferred_learning.status(),
            'relationship_receipts_pending':len(self.bond_tasks),
            'extra_qq_sends': 0,
            'source_databases_read_only': self.config.get('mode', 'shadow') != 'active',
            'learning_created': self._learning is not None,
            'index_created': self._index is not None,
            'feature_flags': {k: self.feature(k) for k in ('learning_v2', 'activity_policy_v2', 'initiative_policy_v2', 'voice_intent_v2','relationship_memory_v1')},
            'legacy_fact_guards_retained':False,'legacy_wording_overrides':False,
            'deterministic_action_guards_retained':True})
