"""A private image outlives the chat runner, never its audience or original consent."""
import asyncio
import contextvars
from dataclasses import dataclass,field
import hashlib
import json
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time
from contextlib import closing

from astrbot.api import logger
from astrbot.api.event import MessageChain
from dafeiyu.initiative.stickers import TRANSPORT
from dafeiyu.memory.owner_days import OWNER,ORIGIN
from dafeiyu.runtime.outbound import message_id
from dafeiyu.runtime import diagnostics as diag
from dafeiyu.dialogue.long_tools import DRAW_INTERIM
from dafeiyu.runtime.share_receipts import rejected

KEY="dafeiyu_background_picture"
PENDING='rendering'
CANCEL=re.compile(r'(?:先不|别|不用|不要)(?:再|继续)?(?:给我)?(?:画|拍|生成|发(?:这张|刚才的|刚才那张)?(?:照片|图))'
                  r'|(?:取消|停下|停止)(?:之前|刚才|原来|这次|那张|这张|的){0,4}(?:生图|画图|拍照|照片|图)'
                  r'|(?:照片|那张图|这张图|自拍|画图)[^，。！？,!?\n]{0,5}(?:算了|取消|不用了|别发)')
STATE={'preparing':'准备中','rendering':'后台正在生成','uploading':'发送中，尚未确认',
       'sent':'已收到 QQ 图片回执','cancelled':'已取消，未发送','withheld':'发送前核验未通过，未发送，未自动重画',
       'state_unverified':'已成图，发送前未能核实现场，未发送，未自动重画',
       'unknown':'上次提交的结果未确认，未自动重试','failed':'本次未发出，未自动重画',
       'transfer':'成图传输中断，没有完整结果，未自动重画','rejected':'QQ 明确未接收'}

# Only fixed codes enter drawing_jobs and the next private turn. Old "withheld"
# rows carry no cause, so never infer a change of scene from them.
_FRAME = {'clothing':'穿着', 'subject':'主体', 'lighting':'光照', 'travel':'行程画面',
          'location':'地点', 'accessory':'配饰', 'framing':'构图', 'request':'内容'}
_CHANGES = {'travel_changed':'行程阶段已经变化', 'place_changed':'拍摄位置已经变化',
            'lighting_changed':'现场光照条件已经变化', 'outfit_changed':'复核时的衣饰与取景记录不一致'}
_BLOCKS = {
    **{'frame_'+key:'成图中的'+label+'与取景要求不符' for key,label in _FRAME.items()},
    'frame_mismatch':'成图与取景要求不符', 'frame_timeout':'成图核验超时，未能确认画面符合要求',
    'frame_unverified':'未能核实成图是否符合取景要求', 'frame_unclear':'成图细节未能核实',
    'frame_unparsed':'未能识别成图核验结果', 'request_unverified':'请求或会话授权未通过复核',
    'binding_changed':'会话绑定已变更', 'agreement_unverified':'拍照约定未通过复核',
    'outfit_unverified':'发送前未能核实衣饰', 'route_unverified':'发送前未能核实行程',
    **_CHANGES,
}
STATE.update({key:message+'，未发送，未自动重画' for key,message in _BLOCKS.items()})


def frame_state(verdict, reason):
    if verdict == 'mismatch':
        return 'frame_'+reason if type(reason) is str and reason in _FRAME else 'frame_mismatch'
    if verdict == 'timeout':return 'frame_timeout'
    if type(reason) is str and reason in ('unclear','unparsed'):return 'frame_'+reason
    return 'frame_unverified'


def recheck_state(reason, unavailable=False):
    if unavailable:return 'state_unverified'
    if not isinstance(reason, str):return 'withheld'
    if reason == '照片任务状态=会话绑定变更':return 'binding_changed'
    if reason in ('照片任务状态=当前会话已变化','照片任务状态=请求或会话已变化，未发送',
                  '照片任务状态=已结束','照片任务状态=请求已更新'):return 'request_unverified'
    if reason.startswith('预约拍照状态='):return 'agreement_unverified'
    if reason.startswith('换装照状态='):return 'outfit_unverified'
    if reason in ('照片任务状态=现场未核实，未发送','照片任务状态=当前场景未核实，未发送',
                  '照片任务状态=拍摄地点或世界时间未核实'):return 'state_unverified'
    if reason in ('照片任务状态=当前行程未核实，未发送','照片任务状态=未拍摄，所乘路段未核实',
                  '照片任务状态=未拍摄，当前取景位置未核实'):return 'route_unverified'
    for code, label in _CHANGES.items():
        if reason == '照片任务状态='+label+'，未发送':return code
    return 'withheld'


def scene_changed(scene,latest,*,detached=True):
    latest=latest or {}
    if any(view.get(k) for view in (scene,latest) for k in ("travel","waiting_for","in_vehicle","boarding_unverified")):
        if not latest.get("photo_place") or latest.get("boarding_unverified"):
            return "照片任务状态=当前行程未核实，未发送"
        if (scene.get("photo_place")!=latest.get("photo_place")
                or bool(scene.get("travel"))!=bool(latest.get("travel"))
                or (scene.get("waiting_for") or "")!=(latest.get("waiting_for") or "")
                or scene.get("in_vehicle")!=latest.get("in_vehicle")):
            return "照片任务状态=行程阶段已经变化，未发送"
    if not detached:return ""
    if not latest:return "照片任务状态=现场未核实，未发送"
    place=scene.get("photo_place")
    if place and place!=latest.get("photo_place"):
        if not latest.get("photo_place"):return "照片任务状态=现场未核实，未发送"
        return "照片任务状态=拍摄位置已经变化，未发送"
    before=scene.get("lighting") or {}
    after=latest.get("lighting") or {}
    if any(before.get(k) and after.get(k) and before[k]!=after[k] for k in ("季节","时段","天气")):
        return "照片任务状态=现场光照条件已经变化，未发送"
    return ""


def owner_turn(event):
    return (event.unified_msg_origin==ORIGIN and str(event.get_sender_id())==OWNER
            and not event.get_group_id() and event.is_private_chat()
            and not any(event.get_extra(k) for k in ("fishworld_wake_id","cron_job","cron_payload",
                        "fishworld_manual_test","dafeiyu_semantic_forgetting","dafeiyu_group_contract")))


def identity(event):
    mid=str(getattr(getattr(event,'message_obj',None),'message_id','') or '')
    if not re.fullmatch(r'-?[1-9]\d{0,23}',mid):return ''
    return hashlib.sha256((ORIGIN+'\n'+mid).encode()).hexdigest()


def recover(works):
    # A process restart is not authority to reissue a POST or a QQ send.
    with closing(_connect_db(works.path,timeout=3)) as db,db:
        works.schema(db)
        return db.execute("UPDATE drawing_jobs SET state='unknown' WHERE state IN ('preparing','rendering','uploading')").rowcount


@dataclass
class Job:
    plugin:object
    event:object
    dialogue:object
    token:str
    epoch:int
    ready:asyncio.Future
    started:float=field(default_factory=time.monotonic)
    work_epoch:int|None=None
    cancelled:bool=False
    admitted:bool=False
    detached:bool=False
    state:str="preparing"
    mid:str=""
    seen_text:bool=False
    archived:bool=False
    clothing_note:bool=False

    def reserve(self):
        with closing(_connect_db(self.plugin.works.path,timeout=3)) as db,db:
            self.plugin.works.schema(db)
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT epoch FROM scopes WHERE actor=? AND origin=?',(OWNER,ORIGIN)).fetchone()
            if not row or row[0]!=self.work_epoch:return False
            now=time.time()
            return bool(db.execute('INSERT OR IGNORE INTO drawing_jobs(token,actor,origin,epoch,privacy,state,created,updated) '
                'VALUES(?,?,?,?,?,?,?,?)',(self.token,OWNER,ORIGIN,self.work_epoch,self.epoch,'rendering',now,now)).rowcount)

    def checkpoint(self,state):
        with closing(_connect_db(self.plugin.works.path,timeout=3)) as db,db:
            return bool(db.execute("UPDATE drawing_jobs SET state=?,receipt=?,updated=? WHERE token=? "
                "AND epoch=? AND privacy=? AND state IN ('rendering','uploading')",
                (state,self.mid,time.time(),self.token,self.work_epoch,self.epoch)).rowcount)

    def live(self):
        e=self.event
        ctrl=self.plugin.context.get_registered_star("dafeiyu_dialogue")
        return (not self.cancelled and self.plugin.pending is self and not self.plugin.closing and
                self.plugin._allowed(e) and owner_turn(e) and identity(e)==self.token
                and getattr(ctrl,'activated',False) and getattr(ctrl,'star_cls',None) is self.dialogue
                and self.epoch==e.get_extra("dafeiyu_context_epoch")
                and not (e.get_extra("dafeiyu_reply_delivery") or {}).get("expired")
                and not (e.get_extra("dafeiyu_world_activity") or {}).get("cancelled"))

    def current_epoch(self):
        return (self.dialogue.learning_store().context_epoch()==self.epoch and
                self.plugin.works.begin(OWNER,ORIGIN)==self.work_epoch)

    async def start(self,epoch):
        self.work_epoch=epoch
        if epoch is None or not self.live() or not await asyncio.to_thread(self.current_epoch):return False
        self.admitted=await asyncio.to_thread(self.reserve)
        if not self.admitted or not self.live():return False
        self.state=PENDING
        self.detached=True
        self.ready.set_result(True)
        diag.increment('picture_jobs',self.event)
        diag.record_ms('picture_handoff',(time.monotonic()-self.started)*1000,self.event,first=True)
        logger.info('[private-photo] job=%s stage=rendering handoff_ms=%d',self.token[:10],round((time.monotonic()-self.started)*1000))
        return True

    def text_receipt(self):
        if self.seen_text:return
        self.seen_text=True
        logger.info('[private-photo] job=%s stage=first_text elapsed_ms=%d',self.token[:10],
                    round((time.monotonic()-self.started)*1000))

    async def send(self,chain):
        # Exactly one owner-only image. The runtime adapter records its actual OneBot id
        # separately from any text or new message currently being processed.
        if not self.live() or not await asyncio.to_thread(self.current_epoch):
            self.state="request_unverified"
            return False
        if not await asyncio.to_thread(self.checkpoint,'uploading') or not self.live():
            self.state="request_unverified"
            return False
        self.state="uploading"
        async def current():
            return self.live() and await asyncio.to_thread(self.current_epoch) and self.live()
        status={'target':OWNER,'mid':None,'fresh_draw':True,'allowed':self.live,
                'clothing_note':self.clothing_note,
                'verify_after_reconnect':current}
        mark=TRANSPORT.set(status)
        try:
            async with asyncio.timeout(60):
                result=await self.plugin.context.send_message(ORIGIN,MessageChain(chain=chain))
            self.mid=status.get('mid') or message_id(result) or ""
            if not self.mid:self.state='rejected' if rejected(result) or status.get('rejected') else 'unknown'
        except Exception as error:
            self.mid=status.get("mid") or ""
            if not self.mid:self.state='rejected' if rejected(error) or status.get('rejected') else 'unknown'
        finally:
            TRANSPORT.reset(mark)
        if self.mid:self.state='sent'
        logger.info('[private-photo] job=%s stage=%s elapsed_ms=%d',self.token[:10],self.state,
                    round((time.monotonic()-self.started)*1000))
        return bool(self.mid)

    async def run(self,controller,render):
        try:
            return await render()
        except asyncio.CancelledError:
            if not self.mid:self.state='unknown' if self.state=='uploading' else 'cancelled'
            raise
        finally:
            if self.detached and controller is not None:
                try:
                    await controller.photo_after_draw(self.event,bool(self.mid))
                except Exception as exc:
                    logger.warning('[private-photo] follow=%s',type(exc).__name__)
            try:
                if self.admitted and not self.archived:
                    detail=self.event.get_extra('dafeiyu_draw_error_detail') or {}
                    if self.mid:self.state='sent'
                    elif self.state=="uploading":self.state="unknown"
                    # A late cancellation cannot turn a submitted request into a known non-send.
                    elif self.state not in ("unknown","rejected") and (
                            self.cancelled or (self.event.get_extra("dafeiyu_world_activity") or {}).get("cancelled")):
                        self.state="cancelled"
                    elif self.state in ("preparing",PENDING):
                        if self.event.get_extra('dafeiyu_photo_recheck_unavailable'):self.state='state_unverified'
                        elif self.event.get_extra('dafeiyu_photo_withheld'):self.state='withheld'
                        elif detail.get('phase') in ('transfer','download'):self.state='transfer'
                        else:self.state='failed'
                    await asyncio.to_thread(self.checkpoint,self.state)
            except (sqlite3.Error,OSError) as exc:
                logger.warning('[private-photo] checkpoint=%s',type(exc).__name__)
            finally:
                if self.plugin.pending is self:self.plugin.pending=None
                logger.info('[private-photo] job=%s outcome=%s archived=%s',self.token[:10],self.state,self.archived)
                if diag.reply_enabled(12) and self.admitted:
                    trace=getattr(self.event.get_extra(diag.KEY),'trace_id','')
                    logger.info('[reply-picture] trace=%s elapsed_ms=%d delivered=%d archived=%d',
                                trace[:12],round((time.monotonic()-self.started)*1000),bool(self.mid),self.archived)


def eligible(plugin,event):
    if (not hasattr(plugin,"pending") or plugin.closing or not owner_turn(event) or
            type(event.get_extra("dafeiyu_context_epoch")) is not int or not identity(event)
            or not event.get_extra("dafeiyu_generation_contract")):return None
    meta=plugin.context.get_registered_star("dafeiyu_dialogue")
    if not getattr(meta,"activated",False):return None
    ctrl=getattr(meta,"star_cls",None)
    if not callable(getattr(ctrl,'learning_store',None)):return None
    platform=plugin.context.get_platform("aiocqhttp")
    if not getattr(getattr(getattr(platform,"bot",None),"call_action",None),"_dafeiyu_outbound_owner",None):return None
    return ctrl


async def launch(plugin,event,ctrl,controller,render):
    if plugin.pending or plugin.lock.locked():return "画图状态=原有任务尚在进行，本次没有重复生成"
    ready=asyncio.get_running_loop().create_future()
    job=Job(plugin,event,ctrl,identity(event),event.get_extra("dafeiyu_context_epoch"),ready,
            started=event.get_extra("dafeiyu_draw_started") or time.monotonic())
    plugin.pending=job
    event.set_extra(KEY,job)
    task=asyncio.create_task(job.run(controller,render),name="dafeiyu-private-photo",context=contextvars.Context())
    plugin.background_tasks.add(task)
    def finished(future):
        plugin.background_tasks.discard(future)
        if not future.cancelled() and (error:=future.exception()):
            logger.warning('[private-photo] task=%s',type(error).__name__)
    task.add_done_callback(finished)
    try:
        await asyncio.wait({task,ready},return_when=asyncio.FIRST_COMPLETED)
        if not job.detached:return await task
        # The render continues independently. Only an optional, explicit author
        # draft may be spoken once, after reservation of this exact job.
        speak=event.get_extra(DRAW_INTERIM)
        req=event.get_extra('dafeiyu_native_request')
        if (diag.reply_enabled(6) and getattr(req,'_dafeiyu_background_draft',False)
                and callable(speak) and not task.done() and job.live() and job.state==PENDING):
            try:
                if await asyncio.to_thread(job.current_epoch) and job.live() and job.state==PENDING:
                    await speak(event)
            except Exception as exc:
                logger.debug('Optional picture opening unavailable: %s',type(exc).__name__)
            finally:
                if event.get_extra(DRAW_INTERIM) is speak:event.set_extra(DRAW_INTERIM,None)
        if diag.reply_enabled(6) and job.mid and job.state=='sent':
            return json.dumps(dict(status='sent',delivery='sent',generated=True,
                note="本次后台图片已取得发送回执，不代表对方已读。"),ensure_ascii=False)
        if diag.reply_enabled(6) and task.done() and job.state in STATE and job.state!=PENDING:
            return json.dumps(dict(status=job.state,delivery="unconfirmed",note=STATE[job.state]),ensure_ascii=False)
        return json.dumps(dict(status=PENDING,delivery="pending",generated=False,
            note="后台生成中，图片还没有发送。现在可以自然回应本次聊天，完成后单独核对并发图。无需等待或重复调用。"),ensure_ascii=False)
    except asyncio.CancelledError:
        job.cancelled=True
        if not job.detached:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        raise


def cancel_requested(plugin,event):
    job=getattr(plugin,"pending",None)
    if not job or not owner_turn(event) or job.event is event or not plugin._allowed(event):return
    if identity(event)==job.token:return
    if CANCEL.search(event.message_str or ""):
        job.cancelled=True
        event.set_extra("dafeiyu_picture_stop",job.state not in ("uploading","sent"))
        logger.info("[private-photo] job=%s stage=cancel_request",job.token[:10])


def recent_status(works,epoch):
    if type(epoch) is not int or not works.path.is_file():return None
    with closing(_connect_db(works.path.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
        row=db.execute('SELECT state,updated,work_id FROM drawing_jobs WHERE actor=? AND origin=? AND privacy=? '
            'ORDER BY created DESC LIMIT 1',(OWNER,ORIGIN,epoch)).fetchone()
        if not row or row[0] not in STATE or row[1]>time.time():return None
        receipt={"状态":STATE[row[0]],"距今秒":int(time.time()-row[1]),"已送达作品":row[2] or ""}
        if row[0] in _CHANGES:
            receipt.update(状态=STATE['withheld'],原因=_CHANGES[row[0]])
        return receipt
