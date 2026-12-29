"""Integrate relationship views with the existing generation and confirmed-delivery path."""
import asyncio
import json
import sqlite3
from astrbot.api import logger
from dafeiyu.dialogue.bubbles import INTERRUPTIBLE_TAIL, reviewed_parts, reply_text
from dafeiyu.dialogue.relationships import RelationshipMemory,POLICY,proposals
from dafeiyu.dialogue import qq_bonds


class RelationshipContext:
    def relationship_enabled(self):
        return (self.config.get('mode')=='active' and self.config.get('generation_contract',True)
            and self.feature('learning_v2') and self.feature('relationship_memory_v1'))

    def relationship_store(self):return RelationshipMemory(self.learning_store())

    async def initialize_bonds(self):
        if not self.relationship_enabled():return
        try:
            count=await asyncio.to_thread(lambda:qq_bonds.bootstrap(self.learning_store()))
            if count is not None:logger.info('[qq-bonds] initialized=%d',count)
        except Exception as error:
            logger.warning('[qq-bonds] bootstrap=%s',type(error).__name__)

    async def relationship_profile(self,turn):
        if not self.relationship_enabled():return []
        if str(getattr(turn,'message_id','')).startswith(('initiative:','social:')):
            notes,impression=await asyncio.to_thread(self.relationship_store().current,turn.actor,turn.origin,with_bond=True)
            if impression:notes.append({'自己的相处感受，仅供参考':impression})
            return notes
        return await asyncio.to_thread(self.relationship_store().current,turn.actor,turn.origin)

    async def prepare_relationship_context(self,event,request,turn):
        event.set_extra('dafeiyu_relationship_versions',{})
        event.set_extra('dafeiyu_relationship_pending',[])
        event.set_extra(qq_bonds.READY,False)
        event.set_extra(qq_bonds.RAW,None)
        event.set_extra(qq_bonds.PENDING,None)
        if not self.relationship_enabled():return
        enabled=qq_bonds.eligible(event.get_extra('dafeiyu_learning_source')) and not any(
            event.get_extra(k) for k in ('fishworld_wake_id','fishworld_manual_test','fishworld_manual_wake',
                                        'dafeiyu_semantic_forgetting','cron_job','cron_payload'))
        event.set_extra(qq_bonds.READY,enabled)
        rows,impression=await asyncio.to_thread(self.relationship_store().current,turn.actor,turn.origin,with_bond=True)
        if rows and getattr(request, '_owner_private_memory', False):
            from .owner_context import relevant
            rows = relevant(rows, self.natural().input_snapshot(event)['text'], ('view', 'context'))
        # Compact subjective views are separate from factual recall and public material.
        offered=[];size=0
        for row in rows:
            cost=len(json.dumps(row,ensure_ascii=False))
            if size+cost>2400:continue
            offered.append(row);size+=cost
        event.set_extra('dafeiyu_relationship_versions',{r['id']:r['version'] for r in offered})
        event.get_extra('dafeiyu_dialogue_evidence',{})['relationship_memory']=offered
        packet=dict(enabled=True,scope='same_person_same_conversation',nature='subjective_revisable_views',notes=offered)
        if enabled and impression:packet["自己的相处感受，仅供参考"]=impression
        policy=POLICY+(qq_bonds.POLICY if enabled else '')
        request.system_prompt+='\n<!-- BEGIN_DAFEIYU_RELATIONSHIP -->\n'+policy+'\n'+json.dumps(packet,ensure_ascii=False).replace('<','\\u003c')+'\n<!-- END_DAFEIYU_RELATIONSHIP -->'

    def prepare_relationship_update(self,event,generated,human,privacy):
        event.set_extra('dafeiyu_relationship_pending',[])
        event.set_extra(qq_bonds.PENDING,None)
        if (not self.relationship_enabled() or privacy['action']!='none'
                or any(event.get_extra(k) for k in ('dafeiyu_semantic_forgetting','fishworld_wake_id',
                    'fishworld_manual_wake','fishworld_manual_test','cron_job','cron_payload'))
                or event.get_extra('dafeiyu_learning_source',None) is None):return
        if (event.get_extra(qq_bonds.READY) and generated.metadata_valid and generated.claims_valid
                and not generated.framing_recovered and 'fiction' not in generated.focus
                and not any(event.get_extra(k)for k in ('dafeiyu_format_retries','dafeiyu_recovery_attempts',
                             'dafeiyu_envelope_repaired','dafeiyu_public_privacy','dafeiyu_generation_framing_recovered'))):
            source=event.get_extra('dafeiyu_learning_source')
            change=qq_bonds.proposed(event.get_extra(qq_bonds.RAW),human,source['owner'])
            event.set_extra(qq_bonds.PENDING,(source['id'],change))
        pending=proposals(generated.relationship,human)
        stats=getattr(self,'review_stats',None)
        if stats is not None:
            key='relationship_proposed' if pending else 'relationship_invalid' if generated.relationship else 'relationship_omitted'
            stats[key]=stats.get(key,0)+1
        event.set_extra('dafeiyu_relationship_pending',pending)
        if pending:logger.info('[关系记忆] 本轮产生 %d 条候选',len(pending))

    def queue_bond_receipt(self,event,source):
        """Detach only the verified relationship receipt, never an unreviewed proposal."""
        if not self.relationship_enabled() or not event.get_extra(qq_bonds.READY):return
        if event.get_extra('dafeiyu_bond_job'):return
        bond=event.get_extra(qq_bonds.PENDING)
        if (not qq_bonds.eligible(source) or (bond is not None and bond[0]!=source['id'])
                or not event.get_extra('dafeiyu_generation_valid')
                or event.get_extra('dafeiyu_privacy_action') not in (None,'none')
                or any(event.get_extra(k) for k in ('dafeiyu_public_privacy','dafeiyu_semantic_forgetting',
                     'dafeiyu_generation_failure_kind','fishworld_wake_id','fishworld_manual_wake',
                     'fishworld_manual_test','cron_job','cron_payload'))
                or source['origin']!=event.unified_msg_origin or source['owner']!=str(event.get_sender_id())):
            self.review_stats['bond_skip_ineligible']+=1
            return
        receipts=event.get_extra('dafeiyu_confirmed_delivery') or []
        actual=reply_text(receipts,event)
        final=event.get_extra('dafeiyu_generation_final_text') or ''
        partial=False
        if actual and final and event.get_extra('dafeiyu_tail_yielded_to_input') and event.get_extra(INTERRUPTIBLE_TAIL):
            parts=[p.strip() for p in reviewed_parts(event,final)]
            delivered=[x['text'].strip() for x in receipts if x.get('kind')=='reply' and x.get('text')]
            partial=bool(0<len(delivered)<len(parts) and parts[:len(delivered)]==delivered
                         and not (event.get_extra('dafeiyu_reply_delivery') or {}).get('delivery_failed'))
        if not actual or not partial and ''.join(actual.split())!=''.join(final.split()):
            self.review_stats['bond_await_full_receipt']+=1
            return
        snapshot=dict(source)
        epoch=event.get_extra('dafeiyu_context_epoch')
        if epoch is None:
            self.review_stats['bond_skip_missing_epoch']+=1
            return
        incoming=self.natural().input_snapshot(event)
        human=incoming['text']
        media=not human.strip() and incoming.get('image') is True
        media_at=max((r.get('at') or 0 for r in receipts if r.get('kind')=='reply' and r.get('text')),default=0)
        # A repaired envelope can have a valid, delivered answer without
        # trustworthy relationship metadata. Count only the verified exchange.
        neutral_only=bond is None or partial or media
        proposal=None if neutral_only else bond[1]
        if bond is None and not media and not partial:self.review_stats['bond_receipt_without_metadata']+=1
        async def persist():
            try:
                for pause in (0,.2,1):
                    if pause:await asyncio.sleep(pause)
                    try:
                        if media:
                            result=await asyncio.to_thread(qq_bonds.media_receipt,self.learning_store(),
                                snapshot,epoch,media_at,actual)
                        else:
                            result=await asyncio.to_thread(qq_bonds.commit_result,self.learning_store(),
                                snapshot,human,proposal,context_epoch=epoch,
                                receipt=actual if neutral_only else None)
                    except sqlite3.OperationalError:
                        result='store_busy'
                    if result not in ('archive_missing','store_busy'):break
                self.review_stats['bond_'+result]+=1
                if partial and result=='recorded':
                    self.review_stats['bond_interrupted_receipt']+=1
                    logger.info('[qq-bonds] outcome=interrupted_receipt')
                elif neutral_only and result=='recorded':
                    self.review_stats['bond_neutral_receipt']+=1
                    logger.info('[qq-bonds] outcome=receipt_only')
                elif result not in ('recorded','already_recorded'):
                    logger.info('[qq-bonds] outcome=%s',result)
            except Exception as exc:
                self.review_stats['bond_write_failed']+=1
                logger.warning('[qq-bonds] save=%s',type(exc).__name__)
        task=asyncio.create_task(persist())
        self.bond_tasks.add(task)
        task.add_done_callback(self.bond_tasks.discard)
        event.set_extra('dafeiyu_bond_job',True)

    def commit_relationship_update(self,event,source):
        if (not self.relationship_enabled() or not event.get_extra('dafeiyu_generation_valid',False)
                or event.get_extra('dafeiyu_semantic_forgetting') or event.get_extra('dafeiyu_generation_failure_kind')):return 0
        bond=event.get_extra(qq_bonds.PENDING)
        if not bond and not event.get_extra('dafeiyu_relationship_pending'):return 0
        receipts=event.get_extra('dafeiyu_confirmed_delivery',[])
        actual=reply_text(receipts, event)
        final=event.get_extra('dafeiyu_generation_final_text','') or ''
        if not actual or ''.join(actual.split())!=''.join(final.split()):return 0
        if (bond and not event.get_extra('dafeiyu_bond_job') and bond[0]==source['id'] and source['origin']==event.unified_msg_origin
                and str(event.get_sender_id())==source['owner'] and not event.get_extra('dafeiyu_public_privacy')):
            try:
                saved=qq_bonds.commit(self.learning_store(),source,self.natural().input_snapshot(event)['text'],bond[1])
                if saved and bond[1]:logger.info('[qq-bonds] confirmed_change=true')
            except Exception as error:
                logger.warning('[qq-bonds] save=%s',type(error).__name__)
        if not event.get_extra('dafeiyu_relationship_pending'):return 0
        saved=self.relationship_store().commit(source,self.natural().input_snapshot(event)['text'],
            event.get_extra('dafeiyu_relationship_pending',[]),event.get_extra('dafeiyu_relationship_versions',{}),actual,confirmed=True)
        if saved:logger.info('[关系记忆] 已写入 %d 条',len(saved))
        return len(saved)
