"""Implementation bodies for Dialogue LLM tools (self/cognition/personality) and status endpoint."""
import asyncio
import json
import time

from astrbot.api.web import json_response
from dafeiyu.dialogue.contracts import ACTIVE_KEY
from dafeiyu.dialogue.generation import claim_sources
from dafeiyu.dialogue.growth import GLOBAL, relation
from dafeiyu.dialogue.self_context import relevant_growth, relevant_reflections
from dafeiyu.dialogue.self_state import self_state
from dafeiyu.runtime import diagnostics as reply_diag

from . import living, photo_reply, private_diary
from .world_observation import binding_scope
from .world_receipts import ledger_for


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


async def status(self, version='0.11.104'):
    relationship_state=await asyncio.to_thread(self.relationship_store().status) if self.relationship_enabled() else {}
    album=getattr(self,'memory_album',None)
    from .owner_window import policy_status, world_policy
    policy = policy_status(self)
    return json_response({'version': version, 'mode': self.config.get('mode', 'shadow'),
        'world_window':world_policy(self),
        'model_routes_ready':getattr(self,'model_routes_ready',False),
        'reply_speed':{'enabled':[i for i in range(1,13) if reply_diag.reply_enabled(i)],
                       'connections':self.provider_contracts.connections.status(),
                       'kept_voice':self.review_stats['expression_kept_voice']},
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
