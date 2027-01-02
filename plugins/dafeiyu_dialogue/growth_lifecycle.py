"""AstrBot orchestration for growth lifecycle.

Business rules live in dafeiyu; event registration remains in main.py.
"""
import asyncio
import copy
import sqlite3
import threading
import time
from types import SimpleNamespace
from astrbot.api import logger
from dafeiyu.dialogue.growth import GrowthStore,GLOBAL,own_experiences,world_experiences,preference_experiences,relation,perspective,supported_state,feeling_context
from dafeiyu.dialogue.growth_policy import assess as assess_growth
from dafeiyu.dialogue import growth_archive as archive
from . import review_commitments


class _GrowthYield(Exception):
    """A foreground turn began while an idle review was being prepared."""


class GrowthLifecycle:
    def growth_enabled(self):
        return self.config.get('mode')=='active' and self.config.get('generation_contract',True) and self.feature('personality_growth_v1')

    def growth_store(self):
        if self._growth is None:self._growth=GrowthStore(self.root/'plugin_data/dafeiyu_dialogue/personality_growth.db')
        return self._growth

    def world_growth_rows(self):
        try:
            entry = self.context.get_registered_star('astrbot_plugin_fishworld')
            fish = getattr(entry, 'star_cls', None) if getattr(entry, 'activated', False) else None
            read = getattr(fish, 'growth_world_actions', None)
            if not callable(read):return None
            snapshot=read()
            if snapshot is None:
                # A successful read of an unbound resident withdraws its evidence.
                # Missing plugins, storage failures and a temporarily mismatched
                # credential must only hide it until a trustworthy read succeeds.
                state=getattr(getattr(fish,'store',None),'data',None)
                if state and state.get('binding'):return None
                self._growth_receipts=None
                return []
            # Reading the signed view again still checks the live binding. Avoid grouping
            # hundreds of identical receipts three times during the same foreground turn.
            prior=getattr(self,'_growth_receipts',None)
            if prior and prior[0]==snapshot:return prior[1]
            rows=world_experiences(snapshot)
            # Readers can reuse their dictionaries and mutate nested lists.
            self._growth_receipts=(copy.deepcopy(snapshot),rows)
            return rows
        except Exception as error:
            logger.warning('FishWorld growth evidence unavailable: %s', type(error).__name__)
            return None

    def world_reflections(self):
        try:
            entry=self.context.get_registered_star('astrbot_plugin_fishworld')
            fish=getattr(entry,'star_cls',None) if getattr(entry,'activated',False) else None
            read=getattr(fish,'growth_world_reflections',None)
            value=read() if callable(read) else {}
            return value if isinstance(value,dict) else {}
        except Exception as error:
            logger.warning('Optional activity feelings unavailable: %s',type(error).__name__)
            return {}

    def own_growth_rows(self,retained):
        # The creator may be intentionally disabled. Reading the existing
        # archive must never construct a LifeStore or start its scheduler.
        try:
            meta=self.context.get_registered_star('dafeiyu_life')
            life=getattr(meta,'star_cls',None) if getattr(meta,'activated',False) else None
            store=getattr(life,'store',None)
            if store is None:
                folder=self.root/'plugin_data/dafeiyu_life'
                store=SimpleNamespace(root=folder,path=folder/'life.db')
            return own_experiences(store,retained=retained,all_records=True,strict=True)
        except (OSError,sqlite3.Error,ValueError,TypeError,AttributeError) as exc:
            logger.warning('Growth archive read unavailable: %s',type(exc).__name__)
            return None

    async def sync_growth(self,scope=GLOBAL,owner='',origin=''):
        growth=self.growth_store()
        if scope==GLOBAL:
            if not hasattr(self, '_world_growth_lock'):
                self._world_growth_lock = asyncio.Lock()
            async with self._world_growth_lock:
                for _ in range(2):
                    epoch = await asyncio.to_thread(growth.epoch, scope)
                    retained = await asyncio.to_thread(growth.retained, scope)
                    own=await asyncio.to_thread(self.own_growth_rows,retained)
                    rows=own or []
                    world = self.world_growth_rows()
                    missing=[]
                    if own is None:missing.append('own:')
                    if world is None:missing.append('fishworld:')
                    blocked=bool(own is None and retained or world is None and await asyncio.to_thread(growth.has_world_experiences))
                    visible=rows+(world or [])
                    if world is not None and world!=self.world_growth_rows():continue
                    current=await asyncio.to_thread(growth.reconcile,scope,visible,'','',epoch,unavailable=missing)
                    if world is None or world==self.world_growth_rows():
                        result=supported_state(current,visible)
                        if blocked:
                            result.update(world_unavailable=True,missing_sources=missing)
                        return result
                # Missing verification is temporary. Do not revoke stored evidence on this read.
                current = await asyncio.to_thread(growth.current, scope)
                return dict(supported_state(current, rows), world_unavailable=True)
        epoch=await asyncio.to_thread(growth.epoch,scope,owner,origin)
        retained=await asyncio.to_thread(growth.retained,scope)
        if not self.feature('learning_v2'):
            return dict(version=0,tendencies=[],world_unavailable=True)
        rows=await asyncio.to_thread(preference_experiences,self.learning_store(),owner,origin,retained=retained)
        return await asyncio.to_thread(growth.reconcile,scope,rows,owner,origin,epoch)

    async def growth_profile(self,turn=None):
        if not self.growth_enabled():return {}
        try:
            state=await self.sync_growth()
            result={'global':perspective(state)}
            if not state.get('world_unavailable'):
                result['global'].update(feeling_context(self.world_reflections()))
                result['global'].update(archive.apply_view(state,getattr(self,'_growth_views',{}).get(GLOBAL)))
            if turn is not None and not turn.is_group and self.feature('learning_v2'):
                scope=relation(turn.actor,turn.origin)
                local=await self.sync_growth(scope,turn.actor,turn.origin)
                result['with_current_person']=perspective(local)
                # Only dated, preclassified topics of this exact relation. No
                # private material can enter the global/public projection.
                result['with_current_person'].update(archive.apply_view(local,getattr(self,'_growth_views',{}).get(scope)))
            return result
        except asyncio.CancelledError:raise
        except Exception as error:
            self.review_stats['personality_growth_context_failed']+=1
            logger.warning('Personality context unavailable: %s',type(error).__name__)
            return {}

    def _growth_busy(self):
        def service(name):
            entry=self.context.get_registered_star(name)
            return getattr(entry,'star_cls',None) if getattr(entry,'activated',False) else None
        delivery=getattr(service('dafeiyu_runtime'),'replies',None)
        if getattr(delivery,'stats',{}).get('active'):return True
        fish=getattr(service('astrbot_plugin_fishworld'),'store',None)
        if (getattr(fish,'data',None) or {}).get('busy'):return True
        companion=service('dafeiyu_companion')
        for name in ('initiative_engine','social_engine'):
            lock=getattr(getattr(companion,name,None),'lock',None)
            if lock and lock.locked():return True
        return False

    async def _growth_text(self,provider,prompt,policy,catchup):
        if self._growth_busy():raise _GrowthYield
        request=self.metered_provider(provider,'personality_growth').text_chat(
            prompt=prompt,system_prompt=policy,contexts=[],func_tool=None,request_max_retries=0 if catchup else 1)
        # Only the background worker watches for new work. No checks or
        # extra awaits are added to the message handler.
        task=asyncio.ensure_future(request)
        try:
            while not task.done():
                await asyncio.wait({task},timeout=.25)
                if not task.done() and (not self.growth_enabled() or self._growth_busy()):raise _GrowthYield
            return task.result().completion_text
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)

    async def review_growth(self):
        if not self.growth_enabled() or self.growth_lock.locked():return 0
        async with self.growth_lock:
            from dafeiyu.memory.self_profile import identity_profile
            if self._growth_busy():
                self.review_stats['personality_growth_busy_skips']=self.review_stats.get('personality_growth_busy_skips',0)+1
                return 0
            global_state=await self.sync_growth();store=self.growth_store()
            scopes=await asyncio.to_thread(store.scopes)
            # At most one review per pass. Ordinary private and global reviews
            # have priority over the optional backlog allowance.
            ordered=sorted(scopes,key=lambda r:r['scope']!=GLOBAL)
            jobs=[(s,False) for s in ordered]+[(s,True) for s in ordered if s['scope']==GLOBAL]
            for scope,catchup in jobs:
                if not self.growth_enabled() or self._growth_busy():break
                state=global_state if scope['scope']==GLOBAL else await self.sync_growth(
                    scope['scope'],scope['owner'],scope['origin'])
                if state.get('world_unavailable'):continue
                natural=self.natural()
                if scope['scope']==GLOBAL and natural is None:continue
                origin=scope['origin'] or 'dafeiyu-qq:FriendMessage:'+str(natural.actor_owner())
                provider=await self.context.get_using_provider_async(origin)
                if provider is None or self._growth_busy():continue
                claim=await asyncio.to_thread(store.claim,scope['scope'],catchup=catchup)
                if not claim:continue
                try:
                    claim['packet']['stable_profile']=identity_profile()
                    if scope['scope']==GLOBAL:
                        await asyncio.to_thread(store.review_feelings,claim,self.world_reflections())
                    elif progress:=await review_commitments.check(self,scope,claim['packet']):
                        claim['packet'][review_commitments.FIELD]=progress
                    async def call(prompt,policy):
                        return await self._growth_text(provider,prompt,policy,catchup)
                    proposal,accepted=await assess_growth(claim['packet'],call)
                    if not self.growth_enabled():raise ValueError('Personality growth disabled during consolidation')
                    state=await self.sync_growth(scope['scope'],scope['owner'],scope['origin'])
                    if state.get('world_unavailable'):raise ValueError('FishWorld evidence unavailable during consolidation')
                    if scope['scope']==GLOBAL:
                        await asyncio.to_thread(store.review_feelings,claim,self.world_reflections(),verify=True)
                    elif accepted and review_commitments.FIELD in claim['packet']:
                        # A later receipt or withdrawal invalidates the comparison. No extra evaluation.
                        accepted=await review_commitments.verify(self,scope,claim['packet'],proposal)
                    applied=await asyncio.to_thread(store.finish,claim,proposal,accepted)
                    if topic:=claim.get('revisited_topic'):
                        # A hold leaves the trait revision intact. Suppress just the obsolete hint
                        # until the next ordinary network refresh, without evicting other contexts.
                        views=getattr(self,'_growth_views',{})
                        situations=views.get(GLOBAL,{}).get('situations',{})
                        if topic in situations:
                            revised=dict(situations[topic])
                            revised.pop('曾想试试（可改变）',None)
                            self._growth_views={**views,GLOBAL:dict(views[GLOBAL],situations={**situations,topic:revised})}
                    return int(applied)
                except asyncio.CancelledError:
                    await asyncio.to_thread(store.finish,claim,error='CancelledError')
                    raise
                except _GrowthYield:
                    await asyncio.to_thread(store.finish,claim,error='ForegroundBusy')
                    return 0
                except Exception as error:
                    await asyncio.to_thread(store.finish,claim,error=type(error).__name__)
                    self.review_stats['personality_growth_evaluation_failed']+=1
                    logger.warning('Personality consolidation unavailable: %s',type(error).__name__)
                    return 0
            return 0

    def network_status(self):
        views=getattr(self,'_growth_views',{})
        return dict(ready=GLOBAL in views,private_ready=archive.OWNER_SCOPE in views,
            linked=sum(v['count'] for v in views.values()),scopes=len(views),
            refresh_ms=self.review_stats.get('network_refresh_ms',0),
            failures=self.review_stats.get('network_failed',0),foreground_model_calls=0)

    async def refresh_network(self):
        """Refresh isolated, disposable views without calling the provider or scheduling actions."""
        if not self.growth_enabled() or self._growth_busy():return False
        store=self.growth_store()
        started=time.monotonic()
        views=dict(getattr(self,'_growth_views',{}))
        work=await asyncio.to_thread(store.scopes)
        work.sort(key=lambda r:0 if r['scope']==GLOBAL else 1 if r['scope']==archive.OWNER_SCOPE else 2)
        for row in work:
            if self._growth_busy() or not self.growth_enabled():return False
            scope=row['scope']
            if scope!=GLOBAL and not self.feature('learning_v2'):continue
            state=await self.sync_growth(scope,row['owner'],row['origin'])
            if state.get('world_unavailable'):
                views.pop(scope,None)
                self._growth_views=dict(views)
                continue
            if self._growth_busy():return False
            if scope==archive.OWNER_SCOPE:
                cat=self.catalog(automatic=True)
                path=cat.long_term_path if cat.include_long_term else None
                paused=threading.Event()
                job=asyncio.create_task(asyncio.to_thread(archive.build_private,store,self.root,
                    self.learning_store(),path,pause=paused.is_set))
                try:
                    while not job.done():
                        await asyncio.wait({job},timeout=.05)
                        if self._growth_busy() or not self.growth_enabled():paused.set()
                    result=job.result()
                finally:paused.set()
            else:
                snapshot=self.world_reflections() if scope==GLOBAL else {}
                result=await asyncio.to_thread(archive.materialize,store,scope,snapshot)
            if not result:return False
            views[scope]=result
            self._growth_views=dict(views)
        self._growth_views={r['scope']:views[r['scope']] for r in work if r['scope'] in views}
        self.review_stats['network_refresh_ms']=round((time.monotonic()-started)*1000)
        return True

    async def growth_loop(self):
        # A background refresh never claims a review or advances the chat/initiative clocks.
        review_at=time.monotonic()+30
        await asyncio.sleep(10)
        while True:
            ready=False
            try:ready=await self.refresh_network()
            except asyncio.CancelledError:raise
            except Exception as error:
                self.review_stats['network_failed']+=1
                logger.warning('Growth associations unavailable: %s',type(error).__name__)
            if time.monotonic()>=review_at:
                try:
                    if await self.review_growth():ready=False
                except asyncio.CancelledError:raise
                except Exception as error:logger.warning('Personality background unavailable: %s',type(error).__name__)
                review_at=time.monotonic()+600
            await asyncio.sleep(min(600 if ready else 45,max(1,review_at-time.monotonic())))
