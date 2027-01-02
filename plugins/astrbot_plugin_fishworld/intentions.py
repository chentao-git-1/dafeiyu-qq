"""An immediate intention shares the plan lifecycle but never schedules a wake."""
import asyncio
import hashlib
import math
import re
import time
from datetime import datetime

from .core import BEIJING, StateStore, day_at

WINDOW=86400  # The existing event-plan default horizon for an undated intention.
REPORTED=re.compile(r"[“”「」]|(?:听说|据说)|[^，,；;]{1,20}(?:说|问|提到|告诉我)[，,:：]")
OWN_FUTURE=re.compile(r"^(?:嗯|好的?|行|那我|那|所以|还是|不过|我)*"
                      r"(?:待会儿?|等会儿?|一会儿?|接下来|稍后|随后|先|就|打算|准备|决定|答应|改去|改成|改为|改主意|来|去|会|要)")


def short(value,limit):
    return isinstance(value,str) and 0<len(value.strip())<=limit and not re.search(r"[\r\n<>]",value)


def scope_key(scope,epoch):
    return hashlib.sha256(repr((scope,epoch)).encode()).hexdigest()


def clock(stamp):
    pattern="%H:%M" if day_at(stamp)==day_at(time.time()) else "%m-%d %H:%M"
    return datetime.fromtimestamp(stamp,BEIJING).strftime(pattern)


def origin_time(event,offer,now):
    stamp=getattr(event.message_obj,"timestamp",None)
    return stamp if type(stamp) in (int,float) and 0<stamp<=now+5 else offer["observed_at"]


def retired(row,event,offer,now):
    return {"id":row["id"],"scope":row["scope"],"at":now,"source_at":origin_time(event,offer,now)}


def target_of(target):
    if not isinstance(target,dict):return None
    tool=target.get("tool")
    field={"world_do":"id","world_update":"outfit","world_go":"place"}.get(tool) if isinstance(tool,str) else None
    if field and set(target)=={"tool",field} and short(target.get(field),75):
        return {"tool":tool,field:target[field]}


def visible(row,scope,epoch,now):
    if (isinstance(row,dict) and row.get("scope")==scope_key(scope,epoch) and short(row.get("next"),100)
            and short(row.get("id"),24) and type(row.get("at")) in (int,float) and math.isfinite(row["at"])
            and row.get("source") in ("私聊已说出口","自己决定")
            and 0<=now-row["at"]<WINDOW):
        anchor=row.get("after")
        if anchor is not None and (not isinstance(anchor,dict) or not short(anchor.get("label"),80)
                or not short(anchor.get("action"),80) or not all(type(anchor.get(k)) in (int,float)
                and math.isfinite(anchor[k]) and 0<=anchor[k]<=now+60 for k in ("start","finished"))):return None
        if row.get("target") is not None and not target_of(row["target"]):return None
        return row


def conditional(sentence,step):
    """Recover an unambiguous spoken sequence only when its first verb matches a real activity."""
    if not step or REPORTED.search(sentence) or re.search(r"[?？]|如果|要是|假如|本来|原本|之前|昨天|上次|以后|下次|明[早天晚]",sentence):return None
    match=re.search(r"(?:^|[，,])\s*(?:我|等我|等)?([^，。；！？,]{1,12}?)完(?:了)?([^，。；！？,]{0,8}?)[，,]?\s*就([^，。；！？,]{2,80})",sentence)
    if not match:return None
    verb=match[1]+match[2]
    if len(verb)<2 or verb not in step["label"]:return None
    return match[3].strip()


def explicit_clause(sentence,next_step):
    if not short(next_step,100) or next_step not in sentence:return False
    if REPORTED.search(sentence) or re.search(r"[?？]|如果|要是|本来|原本|以前|曾经|说过|也许|也可能|不打算|不准备|不想|不会|刚才",sentence):return False
    # Attach the speaker and future marker to the clause containing the proposed
    # action. A promise at the start of a sentence cannot vouch for someone else later.
    for clause in re.split(r"[，,；;]",sentence):
        clause=clause.strip()
        if next_step not in clause:continue
        lead=OWN_FUTURE.match(clause)
        if not lead or clause[lead.end():].startswith(("的","过")):continue
        if not any(marker in lead[0] for marker in ("我","待会","等会","一会","接下来","稍后","随后","打算","准备","决定","改")):continue
        gap=clause[lead.end():clause.index(next_step)]
        if gap and "我" not in lead[0] and not gap.startswith(("我","就","先","再","想","要","跟","和","陪")):continue
        if re.search(r"让|叫|听说|听见|转告|提醒",gap):continue
        return True
    return False


WORK_TARGET = {"tool":"world_do", "id":"work"}
SHIFT_PROMISE = re.compile(r"^(?:那|我|等我|等|好[啊呀的]?[，,]\s*)*吃完(?:了|饭|面|这碗面)?[，,]?\s*"
                           r"(?:我)?(?:就|再)(?P<next>(?:去|在[\w·]{1,12}?)?(?:打(?:打|个|份)?零工|上(?:一|个)?班))"
                           r"(?=$|[，,。！!])")
STOP_SHIFT = re.compile(r"^(?:(?:那|今天|先|你|吃完(?:饭|面)?)[，, ]*)*(?:别|不用|不要|不必|不去|别再)"
                        r"(?:再|去|在[\w·]{1,12})?(?:上(?:一|个)?班|打(?:打|个|份)?零工)(?:了|啦|吧|哈)?[。！! ]*$")
TRIP_FOLLOWON = (
    re.compile(r"取(?:完|了|到)?车[，,]?\s*(?:我)?(?:就|再)(?P<next>(?:骑(?:车|电动车)?|直接|顺路)?(?:去|回)[^，,。；！？\n]{2,40})"),
    re.compile(r"(?:到了?|走到|回去|回来)[^，,。；！？\n]{0,12}?(?:后|之后|以后)?[，,]?\s*(?:我)?(?:再|就)(?P<next>(?:骑(?:车|电动车)?|去|回|找|买|看|吃)[^，,。；！？\n]{2,40})"),
    re.compile(r"(?:先|回头|掉头)(?:回|去)[^，,。；！？\n]{1,18}[，,]?\s*(?:再|就|然后)(?P<next>(?:骑(?:车|电动车)?|去|回)[^，,。；！？\n]{2,40})"),
)


def trip_followon(sentence):
    """Capture an unambiguous second leg spoken right after starting a transit trip in QQ."""
    if (REPORTED.search(sentence)
            or re.search(r"[?？]|如果|要是|假如|本来|原本|之前|昨天|上次|以后|下次|明[早天晚]|也许|可能|开玩笑|算了|不去|不用", sentence)):
        return None
    for pattern in TRIP_FOLLOWON:
        match = pattern.search(sentence)
        if match:
            candidate = match.group("next").strip("，,、 ")
            if short(candidate, 80):
                return candidate
    return None


def spoken_meal_shift(row):
    return (isinstance(row,dict) and row.get("source") == "私聊已说出口" and row.get("target") == WORK_TARGET
            and isinstance(row.get("after"),dict) and str(row["after"].get("label","")).startswith("吃"))


def meal_shift(event, step):
    if (event.get_extra("fishworld_shift_retracted") or not step or step["finished"]
            or not step["label"].startswith("吃") or not step.get("place")):
        return None
    for row in event.get_extra("dafeiyu_confirmed_delivery", []) or ():
        if row.get("kind") != "reply" or not isinstance(row.get("text"),str):
            continue
        for sentence in re.split(r"[。！!\n]", row["text"]):
            if REPORTED.search(sentence) or re.search(r"[?？]|也许|可能|如果|要是|再说|开玩笑",sentence):
                continue
            match = SHIFT_PROMISE.match(sentence.strip())
            if match:
                venue = re.match(r"在(.+?)(?:上(?:一|个)?班|打(?:打|个|份)?零工)",match["next"])
                if venue and venue[1] not in ("这儿","这里","这家店") and venue[1] not in step["place"]:
                    continue
                return match["next"], "私聊已说出口", step, WORK_TARGET, row.get("at")


def proposed(event,change,step,auto):
    if not auto and (promise := meal_shift(event, event.get_extra("fishworld_meal_step") or step)):
        return promise
    if isinstance(change,dict) and change.get("op")!="intend":return None
    next_step=change.get("next") if change else None
    target=target_of(change.get("target")) if change else None
    anchor=None
    if auto:
        if not short(next_step,100):return None
        if step and change.get("after")==step["action"]:anchor=step
        return next_step,"自己决定",anchor,target,None
    receipts=event.get_extra("dafeiyu_confirmed_delivery",[]) or []
    trip_started=str((event.get_extra("dafeiyu_world_activity") or {}).get("change") or "").startswith("出发 ")
    for receipt in reversed(receipts):
        if not isinstance(receipt,dict) or receipt.get("kind")!="reply" or not isinstance(receipt.get("text"),str):continue
        for sentence in reversed(re.split(r"[。！!\n]",receipt["text"])):
            after=conditional(sentence,step)
            if after and (not next_step or next_step==after):return after,"私聊已说出口",step,target,receipt.get("at")
            if next_step and explicit_clause(sentence,next_step):
                if step and change.get("after")==step["action"]:anchor=step
                return next_step,"私聊已说出口",anchor,target,receipt.get("at")
            if not change and trip_started and (leg := trip_followon(sentence)):
                return leg,"私聊已说出口",None,None,receipt.get("at")
            if not change and step:
                statement=re.search(r"我(?:接下来打算|打算接着|决定现在|待会儿?就|等会儿?就)([^，。\n]{2,80})$",sentence)
                if statement and explicit_clause(sentence,statement[1]):
                    return statement[1],"私聊已说出口",None,None,receipt.get("at")


def decision(row,step):
    result={"id":row["id"],"时间":clock(row["at"]),"来源":row["source"],"当时打算接着做":row["next"]}
    anchor=row.get("after")
    if anchor:
        finished=anchor.get("finished")
        if step and (step["action"],step["start"])==(anchor["action"],anchor["start"]):
            finished=step["finished"] or finished
        if finished:result["前一步已完成"]={"动作":anchor["label"],"时间":clock(finished)}
    return result


def native_started(target,name,args,text):
    if not target or target["tool"]!=name:return False
    if not all(args.get(k)==v for k,v in target.items() if k!="tool"):return False
    head=text.partition("\n")[0]
    if re.search(r"失败|不能|无法|没有这|取消|找不到|未开始",head):return False
    if name=="world_do" and target.get("id")=="work":
        return bool(re.match(r"^好的[，。]\s*你在[^。，]{1,35}上了一班[（(]",head))
    if name=="world_go":return bool(args.get("by") and re.match(r"^好的[，。].{0,35}出发",head))
    if name=="world_update":return bool(re.match(r"^(?:好的[，。]\s*)?(?:你|已|开始|正在).{0,16}(?:换上|换衣|换成|开始换|正在换|换好)",head))
    return bool(re.match(r"^好的[，。]\s*你(?:又)?(?:开始|打包了|买了|吃了|把|完成了)",head))


class Intentions:
    async def _save_async(self):
        default_save = getattr(type(self), "_default_save", None)
        if (default_save is None or getattr(type(self), "_save", None) is not default_save
                or "_save" in vars(self) or type(self.store).save is not StateStore.save
                or "save" in vars(self.store)):
            self._save()
            return
        try:
            payload = self.store.serialize()
            await asyncio.to_thread(self.store.write_serialized, payload)
        except (OSError, ValueError, TypeError):
            self.storage_error = True
            raise RuntimeError("状态写入失败，已停止投递，请检查磁盘权限并重载插件") from None

    def intention_view(self,event,step):
        row=self.current_intention(event)
        return decision(row,step) if row else None

    def current_intention(self,event):
        scope=self.follow_scope(event)
        if not scope or self.store.data.get("paused"):
            return None
        row = visible(self.store.data.get("world_intention"),scope,event.get_extra("dafeiyu_context_epoch"),time.time())
        if self.config.get("plan_wakes",False) or self.config.get("heartbeat_enabled",True) and spoken_meal_shift(row):
            return row

    async def offer_intention(self,event,now,*,meal_only=False):
        if any(event.get_extra(k) for k in ("cron_job","cron_payload","fishworld_manual_wake","dafeiyu_semantic_forgetting")):
            return
        state = self.store.data
        offer = dict(binding=state["binding"],key_hash=state["key_hash"],epoch=event.get_extra("dafeiyu_context_epoch"),
                     observed_at=now,previous=state.get("world_intention"),meal_only=meal_only)
        if not event.get_extra("fishworld_wake_id") and STOP_SHIFT.fullmatch((getattr(event,"message_str","") or "").strip()):
            event.set_extra("fishworld_shift_retracted",True)
            current = self.current_intention(event)
            if spoken_meal_shift(current):
                if origin_time(event,offer,now) >= current.get("source_at",current["at"]):
                    await self.change_meal_shift(event,current)
            elif event.get_extra("fishworld_meal_step"):
                # A previous owner's turn may still be delivering its promise.
                # Advance the snapshot so its late receipt cannot revive this shift.
                scope = scope_key(self.follow_scope(event),offer["epoch"])
                previous = offer["previous"] or {}
                fence = dict(previous) if previous.get("scope")==scope else {"scope":scope}
                fence["shift_cancelled_at"] = origin_time(event,offer,now)
                offer["meal_retraction"] = True
                await self.swap_intention(event,offer,fence)
        else:
            await self.remember_finished_step(event,offer)
        offer["previous"] = state.get("world_intention")
        event.set_extra("fishworld_intent_offer",offer)

    async def remember_next(self,event):
        offer=event.get_extra("fishworld_intent_offer")
        if (not offer or not event.get_extra("fishworld_intent_eligible")
                or event.get_extra("dafeiyu_semantic_forgetting") or event.get_extra("fishworld_manual_test")
                or event.get_extra("fishworld_manual_wake") or event.get_extra("cron_job") or event.get_extra("cron_payload")):return
        scope=self.follow_scope(event)
        if not scope:return
        auto=bool(event.get_extra("fishworld_wake_id"))
        change=event.get_extra("fishworld_plan_change")
        step=event.get_extra("fishworld_local_step")
        row=offer["previous"]
        now=time.time()
        old=visible(row,scope,offer["epoch"],now)
        if auto and spoken_meal_shift(old) and event.get_extra("fishworld_shift_choice")!=old["id"]:
            return
        if old and isinstance(change,dict) and change.get("op")=="clear" and change.get("id")==old["id"]:
            new=retired(old,event,offer,now)
        else:
            if offer.get("meal_only"):
                item = None if auto else meal_shift(event,event.get_extra("fishworld_meal_step"))
            else:
                item=proposed(event,change,step,auto)
            if not item:return
            next_step,source,anchor,target,sent_at=item
            from dafeiyu.memory.interaction import SENSITIVE
            if SENSITIVE.search(next_step) or (old and old["next"]==next_step and old.get("target")==target):return
            source_at=origin_time(event,offer,now)
            if (target == WORK_TARGET and isinstance(row,dict) and row.get("scope")==scope_key(scope,offer["epoch"])
                    and source_at < row.get("shift_cancelled_at",0)):
                return
            if (isinstance(row,dict) and row.get("scope")==scope_key(scope,offer["epoch"])
                    and type(row.get("source_at")) in (int,float) and source_at<row["source_at"]):return
            at=sent_at if type(sent_at) in (int,float) and offer["observed_at"]-1<=sent_at<=now+1 else offer["observed_at"]
            if not 0<=now-at<WINDOW:return
            token=repr((scope,offer["epoch"],getattr(event.message_obj,"message_id",""),next_step))
            new=dict(id=hashlib.sha256(token.encode()).hexdigest()[:16],scope=scope_key(scope,offer["epoch"]),
                     at=at,source_at=source_at,source=source,next=next_step,after=anchor,target=target)
            if isinstance(row,dict) and row.get("id")==new["id"]:return
        await self.swap_intention(event,offer,new)

    async def change_meal_shift(self, event, row, *, reserve=False, rejected=False, remaining=None):
        if not row or self.current_intention(event) != row or row.get("target") != WORK_TARGET:
            return False
        now = time.time()
        state = self.store.data
        offer = dict(previous=row, binding=state["binding"], key_hash=state["key_hash"],
                     epoch=event.get_extra("dafeiyu_context_epoch"), observed_at=now)
        new = dict(row, attempted=True, attempted_at=now, remaining=remaining) if reserve else retired(row,event,offer,now)
        if reserve and row.get("attempted"):
            return False
        if rejected:
            new = dict(row,attempted=False)
            new.pop("attempted_at",None)
            new.pop("remaining",None)
        return await self.swap_intention(event,offer,new)

    async def swap_intention(self,event,offer,new):
        async with self.lock:
            state=self.store.data
            meal_enabled = self.config.get("heartbeat_enabled",True) and (
                offer.get("meal_retraction") or spoken_meal_shift(new)
                or spoken_meal_shift(offer["previous"]) and new.get("id") == offer["previous"]["id"])
            if (not self.follow_scope(event) or state["binding"] is not offer["binding"] or state["key_hash"]!=offer["key_hash"]
                    or state.get("paused") or not (self.config.get("plan_wakes",False) or meal_enabled)
                    or event.get_extra("dafeiyu_context_epoch")!=offer["epoch"]
                    or state.get("world_intention")!=offer["previous"]):return
            state["world_intention"]=new
            try:
                await self._save_async()
            except Exception:
                state["world_intention"]=offer["previous"]
                raise
            return True

    async def intention_receipt(self,event,tool,args,text):
        offer=event.get_extra("fishworld_intent_offer")
        row=self.current_intention(event) if offer else None
        if row and row==offer["previous"] and native_started(row.get("target"),tool,args,text):
            # This is a next decision. Starting it retires that decision and
            # makes no claim that a timed activity has already finished.
            closed=retired(row,event,offer,time.time())
            if await self.swap_intention(event,offer,closed):offer["previous"]=closed

    async def remember_finished_step(self,event,offer):
        row=self.current_intention(event)
        anchor=(row or {}).get("after")
        step=event.get_extra("fishworld_local_step")
        if (row==offer["previous"] and anchor and not anchor["finished"] and step and step["finished"]
                and (anchor["action"],anchor["start"])==(step["action"],step["start"])):
            await self.swap_intention(event,offer,dict(row,after=dict(anchor,finished=step["finished"])))
