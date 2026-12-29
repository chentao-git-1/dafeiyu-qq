"""A private image outlives the chat runner, never its audience or original consent."""
import asyncio
import contextvars
from dataclasses import dataclass,field
import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing

from astrbot.api import logger
from astrbot.api.event import MessageChain
from dafeiyu.initiative.stickers import TRANSPORT
from dafeiyu.memory.owner_days import OWNER,ORIGIN
from dafeiyu.runtime.outbound import message_id
from dafeiyu.runtime.share_receipts import rejected

KEY="dafeiyu_background_picture"
PENDING='rendering'
CANCEL=re.compile(r'(?:先不|别|不用|不要)(?:再|继续)?(?:给我)?(?:画|拍|生成|发(?:这张|刚才的|刚才那张)?(?:照片|图))'
                  r'|(?:取消|停下|停止)(?:之前|刚才|原来|这次|那张|这张|的){0,4}(?:生图|画图|拍照|照片|图)'
                  r'|(?:照片|那张图|这张图|自拍|画图)[^，。！？,!?\n]{0,5}(?:算了|取消|不用了|别发)')
STATE={'preparing':'准备中','rendering':'后台正在生成','uploading':'发送中，尚未确认',
       'sent':'已收到 QQ 图片回执','cancelled':'已取消，未发送','withheld':'现场或授权变化，未发送',
       'unknown':'上次提交的结果未确认，未自动重试','failed':'本次未发出，未自动重画',
       'transfer':'成图传输中断，没有完整结果，未自动重画','rejected':'QQ 明确未接收'}


def scene_changed(scene,latest):
    if not latest:return "照片任务状态=现场未核实，未发送"
    place=scene.get("photo_place")
    if place and place!=latest.get("photo_place"):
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
    with closing(sqlite3.connect(works.path,timeout=3)) as db,db:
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

    def reserve(self):
        with closing(sqlite3.connect(self.plugin.works.path,timeout=3)) as db,db:
            self.plugin.works.schema(db)
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT epoch FROM scopes WHERE actor=? AND origin=?',(OWNER,ORIGIN)).fetchone()
            if not row or row[0]!=self.work_epoch:return False
            now=time.time()
            return bool(db.execute('INSERT OR IGNORE INTO drawing_jobs(token,actor,origin,epoch,privacy,state,created,updated) '
                'VALUES(?,?,?,?,?,?,?,?)',(self.token,OWNER,ORIGIN,self.work_epoch,self.epoch,'rendering',now,now)).rowcount)

    def checkpoint(self,state):
        with closing(sqlite3.connect(self.plugin.works.path,timeout=3)) as db,db:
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
            self.state="withheld"
            return False
        if not await asyncio.to_thread(self.checkpoint,'uploading') or not self.live():
            self.state="withheld"
            return False
        self.state="uploading"
        async def current():
            return self.live() and await asyncio.to_thread(self.current_epoch) and self.live()
        status={'target':OWNER,'mid':None,'fresh_draw':True,'allowed':self.live,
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
                    elif self.cancelled or (self.event.get_extra("dafeiyu_world_activity") or {}).get("cancelled"):self.state="cancelled"
                    elif self.event.get_extra('dafeiyu_photo_withheld'):self.state='withheld'
                    elif detail.get('phase') in ('transfer','download'):self.state='transfer'
                    elif self.state in ("preparing","rendering"):self.state='failed'
                    await asyncio.to_thread(self.checkpoint,self.state)
            except (sqlite3.Error,OSError) as exc:
                logger.warning('[private-photo] checkpoint=%s',type(exc).__name__)
            finally:
                if self.plugin.pending is self:self.plugin.pending=None
                logger.info('[private-photo] job=%s outcome=%s archived=%s',self.token[:10],self.state,self.archived)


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
    with closing(sqlite3.connect(works.path.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
        row=db.execute('SELECT state,updated,work_id FROM drawing_jobs WHERE actor=? AND origin=? AND privacy=? '
            'ORDER BY created DESC LIMIT 1',(OWNER,ORIGIN,epoch)).fetchone()
        if not row or row[0] not in STATE or row[1]>time.time():return None
        return {"状态":STATE[row[0]],"距今秒":int(time.time()-row[1]),"已送达作品":row[2] or ""}
