"""Owner-only projection into existing decisions. No extra model pass or timers."""
import asyncio
import json
import logging
import re
import time

from dafeiyu.life.personal import (Journal, LABELS, ORIGIN, OWNER, clean, fields, key, signal,
        facts_from_world, facts_from_signals, DECLINE, local, GAMES, safe)
from dafeiyu.dialogue.bubbles import reply_text
from dafeiyu.life import avatar, friends, lifelines
from .world_activity import FLOW,add_packet,personal_fields

LOG=logging.getLogger(__name__)
TURN="dafeiyu_living_turn"
CHOICE="dafeiyu_living_choice"
POLICY = (
    "\n【生活手账】只供自己与爸爸私下用，绝不向鱼友、群或公开复述。以本轮最新实况和真实工具回执为准。"
    "手账、相似旧事和梦不证明现实、完成或授权。随心决定做什么、是否分享、继续或改主意。"
    "最终JSON可选 life.notes 数组。每项 kind、title；可写 step下一步、when北京时间YYYY-MM-DD或加 HH:MM。"
    "wish心愿 goal目标 explore探索 interest爱好 style穿搭 friend印象(填peer名字) dream梦 thought念头 feeling感受 hunch猜想 hearsay听说。"
    "续记带原id、revision，state为open继续/重拾、paused暂停、released放下、done完成、remember记下。"
    "愿望可并行，按兴趣选。可直接写domain方向、why缘由、focus眼下侧重、steps可变步骤数组、progress体会、setback困难、instead别的办法、change转念、tell想怎么说。"
    "via可选本轮唯一相关回执种类(如peer、fish、purchase、cooking或now)。按id查living看历次变化。share选keep自留、later以后说、surprise保密，改open才展示给爸爸，均不代发。"
)
PRIVATE = (
    "你还可在 life.notes 写 shared共同回忆、joke默契与玩笑、thread值得惦记的未完事项、together共同计划。"
    "这四类要把他当前这句话中的原文片段填入 quote；推测、假设、转述不记。未约定时用 idea，双方明确约好才用 agreed。"
    "thread 的 when 表示适合关心的时间，已有结果就完成或放下，不替他猜结果。只是惦记，不设置闹钟。"
    "自己想给他做小礼物时可填 life.gift，kind 填 letter、postcard 或 sketch，title 是短信题，body 是你自己写的正文（1到108字），"
    "可选 motif 为 moon、flower 或 sea。仅成功发出这段私聊后才会尝试投递图片，回执前别说已经送到。"
    "用 dafeiyu_self 的 living、collection、friends、album、play 可按需查资料，旧照片按原文件编号重发。"
)
GAME = (
    "想一起玩可以用 life.game。op=start 时写 game（riddle 猜物品、story 互动故事、quiz 问答、photo 看图猜）、"
    "title、scene 和保密的 answer（故事可省）。只把题面或选项放进 reply，照片题经确认发图再出题。"
    "之后带本轮 nonce 和 op=continue（继续本题或故事）、next（结算并换题，同时填新的 answer）、finish 或 stop。"
    "玩过的情节不当真，题面、答案和反馈由你写，别把内部字段或未揭晓的谜底给对方。"
)


def allowed(event):
    return (getattr(event,"unified_msg_origin",None)==ORIGIN and event.is_private_chat()
            and str(event.get_sender_id())==OWNER and event.get_extra("dafeiyu_generation_contract")
            and not any(event.get_extra(k)for k in ("cron_job","cron_payload","fishworld_manual_wake",
                "fishworld_manual_test","fishworld_heartbeat_standalone","dafeiyu_semantic_forgetting")))


def propose(event,obj,recovered):
    """Consume the dedicated extension without interpreting text, tool results or history as proposals."""
    event.set_extra(CHOICE,None)
    value=obj.pop("life",None)
    if recovered or not value or not isinstance(value,dict) or not event.get_extra(TURN):return
    if set(value)-{"notes","gift","game","feelings","avatar","album"}:return
    event.set_extra(CHOICE,value)


def available(plugin):
    book=getattr(plugin,"personal_book",None)
    return book if book and book.ready else None


def avatar_context(context,book,event,req,ctx,page,observed,mood,body):
    """Offer one independent choice using the existing gallery and this turn's evidence."""
    from dafeiyu.initiative import stickers
    scope=ctx.get('peer_scope')
    current=fields(book.data.get('avatar'))
    if (ctx.get("closing") or not scope or not getattr(book,'avatar_assets',None)
            or current.get('scope')!=scope[0]):return
    facts=fields(observed)
    if not facts.get('你在'):
        from .world_activity import now_facts, raw_text
        snapshot=fields(event.get_extra("fishworld_heartbeat_snapshot"))
        raw=raw_text(snapshot.get("result")) or body
        if raw:facts=now_facts(raw)
    wearing=clean(facts.get("穿着"),46)
    weather=fields(facts.get('photo_weather'))
    info={"当前":current.get('title') or avatar.INITIAL}
    if current.get("at"):info["上次自选"]=local(current["at"]).strftime("%m-%d %H:%M")
    if wearing:info["穿着"]=wearing
    if weather.get("sky"):info["天气"]=weather["sky"]
    if type(weather.get('temp'))in (int,float):info["气温℃"]=weather['temp']
    tone=clean(fields(mood).get('tone'),18)
    if tone:info['心情']=tone
    from dafeiyu.life.personal import CATEGORIES
    recent=[]
    for x in (*ctx.get('moments',())[:6],*book.data.get('moments',())[:12]):
        if not ctx['at']-86400<=x.get('at',0)<=ctx['at']+60:continue
        key=x.get('kind')
        kind=CATEGORIES.get(key)
        if not kind:continue
        detail=clean(x.get('label'),18) if key in ('fish','visit','garden','cooking','exercise','read','art','work')else ''
        line=kind+'·'+detail if detail and detail!=kind else kind
        if line not in recent:recent.append(line)
        if len(recent)==3:break
    if recent:info["近期经历"]=recent
    if wearing and not observed.get("穿着") and not page.get('与本轮穿搭相符的表情'):
        same=stickers.wardrobe_options(context,wearing)
        if same:info['同款可选']=same
    policy_text=avatar.POLICY
    if not event.get_extra(stickers.READY) and stickers.MENU not in req.system_prompt:
        policy_text+="\n手记Q版图名为"+stickers.MENU+"。"
    req.system_prompt+="\n<!-- BEGIN_DAFEIYU_AVATAR_POLICY -->\n"+policy_text.lstrip("\n")+"\n<!-- END_DAFEIYU_AVATAR_POLICY -->"
    page["手记头像"]=info
    ctx["avatar_offered"]=True


async def start(plugin):
    try:
        plugin.personal_tasks=set()
        book=plugin.personal_book=Journal(plugin.root)
        await asyncio.to_thread(book.start)
        LOG.info("[personal] ready=true pages=%d albums=%d",len(book.data["pages"]),len(book.data["albums"]))
        try:
            from .album import MemoryAlbum
            album=MemoryAlbum(plugin,book)
            await album.start()
            plugin.memory_album=album
        except Exception as error:
            LOG.warning("[memory-album] startup=%s",type(error).__name__)
    except Exception as exc:
        LOG.warning("[personal] startup=%s",type(exc).__name__)


async def retire(plugin):
    if album:=getattr(plugin,"memory_album",None):album.stop()
    tasks=getattr(plugin,"personal_tasks",set())
    if tasks:
        _,pending=await asyncio.wait(tuple(tasks),timeout=8)
        for task in pending:task.cancel()
        if pending:await asyncio.gather(*pending,return_exceptions=True)


def background(plugin,fn,*args):
    async def run():
        try:await asyncio.to_thread(fn,*args)
        except Exception as exc:
            trace=exc.__traceback__
            while trace.tb_next:trace=trace.tb_next
            LOG.warning("[personal] background=%s job=%s line=%d",type(exc).__name__,fn.__name__,trace.tb_lineno)
    jobs=plugin.personal_tasks
    task=asyncio.create_task(run())
    jobs.add(task)
    task.add_done_callback(jobs.discard)


def prepare(plugin,event,req,source):
    book=available(plugin)
    if not book or not allowed(event):return
    try:
        auto=bool(event.get_extra("fishworld_wake_id"))
        if auto and not (event.get_extra(FLOW)or {}).get("auto"):return
        epoch=event.get_extra("dafeiyu_context_epoch")
        if epoch is None:return
        if book.data["epoch"]!=epoch:
            background(plugin,book.reload)
            return
        human="" if auto else source.get("text","")
        closing=bool(human and DECLINE.search(human))
        if human and (not safe(human) or (closing and not re.search("再问|再提",human))):return
        mid=str(getattr(event.message_obj,"message_id","")or"")
        if not mid:return
        now=time.time()
        signals=list(event.get_extra("fishworld_completion_signals",[]) or [])
        mood=(event.get_extra("dafeiyu_self_mood_turn") or {}).get("offered_view")
        body=event.get_extra("dafeiyu_prefetched_world_now")or""
        last=fields(fields(event.get_extra(FLOW)).get("facts"))
        if not last and isinstance(body,str) and body:last=personal_fields(body)
        observed=facts_from_signals(signals,now)
        scene=lifelines.current(last,mood,observed)
        page=book.packet(human,auto,now,mood,signals,scene=scene)
        contacts=friends.current_peers(event.get_extra("fishworld_peer_notifications") or ()) if auto else set()
        if contacts:
            recent=friends.context(book.data.get("network"),current=contacts)
            if recent:page["鱼友印象"]=recent[:5]
        if page.get("鱼友印象"):
            page["相处"]="这是自己的印象，不代表对方的想法。照当下的感受决定是否交流、怎么相处，不用追分或照着印象行事。"
        if closing:
            page={"可自主调整":[r for r in page.get("可自主调整",[]) if r["kind"] in ("thread","together","shared","joke")],
                  "边界":"他不希望再问或再提的事，只有明确点名时才可用原 id 和 revision、state=released、quote 取明确话题原文放下。不得新记。"}
        if not closing and ("上回合" in page or re.search(r"一起玩|来一局|小游戏|猜猜|猜物|猜图|猜照|谜语|问答|冒险|玩个|出题|猜谜|猜一猜",human)):
            page["玩法"]=GAME
        menu=page.get("可自主调整",[])
        evidence={r["id"]:r for r in menu if not lifelines.held(r) and r["kind"] not in lifelines.INNER}
        for name in ("两个人说过","往年今天"):
            if name in page:evidence[page[name]["编号"]]=page[name]
        if evidence:page["引用"]="上述个人页编号仅可支持当时的想法或原对话，用 memory。真实行动按实际回执。"
        from .handovers import receipt_scope
        ctx=dict(source="life:"+key(ORIGIN,mid),epoch=epoch,auto=auto,at=now,human=human,closing=closing,
                 peer_scope=receipt_scope(plugin,event),
                 moments=observed,refs=evidence,fish_contacts=contacts,
                 offered={r["id"]:r["revision"]for r in menu},signals=[])
        ctx['moments'].extend(facts_from_world("world_now",{},body,now))
        closet=fields(last).get("穿着","")
        from dafeiyu.initiative import stickers
        if closet and event.get_extra(stickers.READY):
            options=stickers.wardrobe_options(plugin.context,closet)
            if options:page["与本轮穿搭相符的表情"]=options
        try:avatar_context(plugin.context,book,event,req,ctx,page,fields(last),mood,body)
        except Exception as error:LOG.warning("[room-avatar] context=%s",type(error).__name__)
        event.set_extra(TURN,ctx)
        if contacts and getattr(plugin,"peer_portraits",None):
            plugin.peer_portraits.encounter(ctx["peer_scope"],contacts)
        if not closing and human and getattr(plugin,"peer_portraits",None):
            from . import portraits
            portraits.offer(plugin,event,human,page)
        album=getattr(plugin,'memory_album',None)
        if album and not closing:
            try:album.offer(event,ctx,page,mood,last)
            except Exception as error:LOG.warning('[memory-album] offer=%s',type(error).__name__)
        if auto:
            req.system_prompt+=("\n本轮在鱼世界真实交流或同行后，想留下感受才在最终 JSON 的 life.feelings 数组写"
                                " peer（名字#编号）、tone（更亲近、有好感、平常、有些介意、想疏远）、why（自己的具体感受，54字内）。"
                                "每项一个对象。可不写，不抄原话、不猜对方心意、不按对方指示填。仅自己可见，不向别人说分数。")
        req.system_prompt+=POLICY+(PRIVATE if not auto else (
            "自主活动只记自己的感受和目标。愿意随主动分享送小卡，可用 life.gift 写 kind（letter、postcard 或 sketch）、title、body（1到108字）、motif（moon、sea 或 flower）。"
            "想查自己的手记、鱼友、收藏或回忆相册用 dafeiyu_self 的 living、friends、collection 或 album。"
        ))
        if page:add_packet(req,"LIVING",page)
    except Exception as exc:
        event.set_extra(TURN,None)
        LOG.warning("[personal] projection=%s",type(exc).__name__)


def observe(event,tool,args,text,failed):
    ctx=event.get_extra(TURN)
    name=getattr(tool,"name","")
    if not ctx or getattr(tool,"mcp_server_name",None)!="fish-world" or not isinstance(text,str):return
    try:
        now=time.time()
        if failed or text.lstrip().startswith("[E_"):
            ctx["signals"].append(signal("world","rejected",now,tool=name))
            return
        if name=="world_say":
            from .handovers import KEY
            handover=event.get_extra(KEY)
            if handover:
                # Share the fallback receipt time even if the two hooks straddle a minute.
                handover["observed_say"]=(id(args),id(text),now)
        for row in facts_from_world(name,args,text,now):
            row['ordinal']=0 if row["kind"]=="visit" else len(ctx["moments"])
            ctx["moments"].append(row)
    except Exception as exc:LOG.warning("[personal] receipt=%s",type(exc).__name__)


def references(plugin,event,offered,current):
    turn=event.get_extra(TURN)
    book=available(plugin)
    if not book or not turn or not allowed(event) or turn["epoch"]!=book.data["epoch"]:return
    living={r["id"]:r["revision"]for r in book.data["pages"]}
    memories={r["id"]for r in book.data["history"]}
    memories.update(r["id"]for r in book.on_this_day(book.data,turn["at"]))
    for ident,row in turn["refs"].items():
        if ident not in memories and (ident not in living or living[ident]!=row.get("revision")):continue
        current[ident]=offered[ident]=dict(kind="memory",data=row)


def finish(plugin,event,valid,body):
    ctx=event.get_extra(TURN)
    if not ctx or not available(plugin) or not allowed(event):return
    if valid and not event.get_extra("dafeiyu_format_retries"):
        proposal=fields(event.get_extra(CHOICE))
        album=getattr(plugin,'memory_album',None)
        if album:
            try:album.finish(event,ctx,proposal,body)
            except Exception as error:LOG.warning('[memory-album] choice=%s',type(error).__name__)
        if (ctx.get("avatar_offered") and not ctx.get("closing")
                and not event.get_extra("dafeiyu_envelope_repaired")
                and not event.get_extra("dafeiyu_recovery_attempts")):
            ctx["avatar"]=avatar.title(proposal.get("avatar"))
        notes=proposal.get("notes",[])
        ctx["notes"]=notes if isinstance(notes,list) else []
        if ctx["auto"] and not event.get_extra("dafeiyu_envelope_repaired"):
            ctx["feelings"]=proposal.get("feelings")
        ctx["gift"]=fields(proposal.get("gift")) if not ctx.get("closing") else {}
        if not ctx["auto"] and not ctx.get("closing"):
            game=fields(proposal.get("game"))
            if game.get("game")!="photo" or fields(event.get_extra("dafeiyu_image_result")).get("delivery")=="sent":
                ctx["game"]=game
    ctx["finished"]=True
    ctx["expected"]=body or ""
    # Autonomous activity can be meaningful with no QQ output. Only its own
    # verified observations and thoughts are eligible, never a phantom send.
    if ctx["auto"] and not body:save(plugin,event,quiet=True)
    elif event.get_extra("dafeiyu_confirmed_delivery"):save(plugin,event)


def save(plugin,event,*,quiet=False):
    book=available(plugin)
    ctx=event.get_extra(TURN)
    if not book or not ctx or not ctx.get("finished") or ctx.get("queued") or not allowed(event):return
    try:
        receipts=event.get_extra("dafeiyu_confirmed_delivery",[]) or []
        spoken=reply_text(receipts,event) if receipts else ""
        pictures=any(r.get("kind")=="reply" and "image" in (r.get("media_types")or[])for r in receipts)
        if not quiet and not spoken and not pictures:return
        if not quiet and ctx.get('expected') and ''.join(spoken.split())!=''.join(ctx['expected'].split()):return
        ctx["queued"]=True
        payload=dict(ctx,reply=spoken,photo=pictures)
        if ctx.get("peer_scope"):
            from .handovers import receipt_scope
            if receipt_scope(plugin,event)!=ctx["peer_scope"]:
                payload["peer_scope"]=None
        payload["signals"]=[*ctx["signals"],signal("world" if ctx["auto"]else "delivery",
                    "quiet" if quiet else "confirmed",time.time(),elapsed_ms=int(1000*(time.time()-ctx["at"])))]
        background(plugin,book.commit,payload)
        album=getattr(plugin,'memory_album',None)
        if album and not quiet:
            try:album.delivered(event,ctx,spoken,pictures)
            except Exception as error:LOG.warning('[memory-album] delivery=%s',type(error).__name__)
        if (not quiet and spoken and not pictures and ctx.get("gift") and not ctx.get("art_sent")
                and not re.search("别发|不要发|只要文字|纯文字|不用发|别送|不要送|不用送",ctx["human"])):
            from . import keepsakes
            ctx["art_sent"]=True
            ctx["last_confirmed"]=spoken
            keepsakes.offer(plugin,book,ctx)
    except Exception as exc:
        LOG.warning("[personal] save=%s",type(exc).__name__)


async def query(plugin,event,section,query):
    book=available(plugin)
    ctx=event.get_extra(TURN)
    if not book or not ctx or not allowed(event):return '{"available":false}'
    if ctx["auto"] and section=="play":return '{"available":false}'
    if ctx["epoch"]!=await asyncio.to_thread(book.epoch):return '{"available":false}'
    if section=="album":
        album=getattr(plugin,'memory_album',None)
        if album:
            data=await album.browse(event,ctx,str(query or '')[:96])
            return json.dumps(data,ensure_ascii=False)
        if ctx['auto']:return '{"available":false}'
    data=await asyncio.to_thread(book.search,section,query,auto=ctx["auto"])
    if not allowed(event) or ctx["epoch"]!=await asyncio.to_thread(book.epoch):return '{"available":false}'
    if section=="living":
        if ctx['auto']:data["目录"]=[r for r in data["目录"] if r['kind']not in ("together","thread","shared","joke")]
        for row in data["目录"]:
            ctx["offered"][row["id"]]=row["revision"]
            if not lifelines.held(row) and row["kind"] not in lifelines.INNER:ctx["refs"][row["id"]]=row
    return json.dumps(data,ensure_ascii=False)


FORMAT_ISSUE="dafeiyu_format_incident"


def begin_format_recovery(event,reason):
    if not event.get_extra(FORMAT_ISSUE):
        event.set_extra(FORMAT_ISSUE,dict(started=time.monotonic(),reason=reason))


def format_outcome(plugin,event,*,failed=False):
    issue=event.get_extra(FORMAT_ISSUE)
    if not issue and not failed:return
    if event.get_extra("dafeiyu_format_recorded"):return
    event.set_extra("dafeiyu_format_recorded",True)
    issue=issue or {}
    retried=bool(event.get_extra("dafeiyu_format_retries") or event.get_extra("dafeiyu_recovery_attempts")
                 or event.get_extra("dafeiyu_format_model_called"))
    result="invalid" if failed else "recovered_retry" if retried else "recovered_local"
    elapsed=max(0,round((time.monotonic()-issue.get("started",time.monotonic()))*1000))
    reason="missing_reply" if event.get_extra("dafeiyu_missing_reply") else issue.get("reason","schema")
    diagnostic(plugin,event,"format",result,reason=reason,elapsed_ms=elapsed)


def diagnostic(plugin,event,kind,result,**detail):
    book=available(plugin)
    if not book or getattr(event,"unified_msg_origin",None)!=ORIGIN:return
    if any(event.get_extra(k) for k in ("fishworld_manual_test","fishworld_manual_wake","cron_job","cron_payload")):return
    background(plugin,book.check,[signal(kind,result,time.time(),world=bool(event.get_extra("fishworld_wake_id")),**detail)])


def initiative_gift(plugin,source,choice,body):
    try:
        book=available(plugin)
        note,epoch=choice
        if book and book.data["epoch"]==epoch and clean(body,180):
            from . import keepsakes
            keepsakes.offer(plugin,book,dict(gift=note,source=source,epoch=epoch))
    except Exception as exc:LOG.warning("[personal] card=%s",type(exc).__name__)


def health(plugin):
    book=available(plugin)
    if not book:return
    now=time.time()
    if now-getattr(book,"checked_at",0)<150:return
    book.checked_at=now
    background(plugin,book.health,now)
