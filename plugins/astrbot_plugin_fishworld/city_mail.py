"""Preserve attributed new speech returned by any tool on this fish's MCP client."""
from __future__ import annotations

from collections import deque
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
import re
import time
from time import monotonic

from astrbot.api import logger

from .core import BEIJING
from .heartbeat_world import speech_rows
from . import heartbeat_scheduler as scheduler

# Only the autonomous overview reader sets this. Its result already goes
# through the scheduler, including any partial response before a resync.
READING = ContextVar("fishworld_autonomous_overview", default=False)
VISIBLE = "fishworld_visible_tool_mail"
NEW = re.compile(r"^(?:——\s*)?(?:【|\[)?(?:新消息|收到新消息|刚收到|新收到|新的话|鱼友新消息|未读消息|有人对你说)(?:】|\])?(?:[：:]|[（(].*|[ ，,·].*)?$")
PEER = re.compile(r"^([^#\s（）]{1,20}#\d{1,12})（(当面|消息|留言)[，,]\s*(\d{4}-\d\d-\d\d) (\d\d:\d\d)")
KINDS = {"当面":"talk","消息":"message","留言":"note"}


def field(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj,dict) else getattr(obj,key,default)


def text_parts(result):
    if isinstance(result,str):
        return [result]
    meta=field(result,"meta") or field(result,"_meta") or {}
    if meta.get("dafeiyu_local_action_notice"):
        return []
    return [field(p,"text") for p in field(result,"content",()) or ()
            if field(p,"type")=="text" and isinstance(field(p,"text"),str)]


def incoming(name, result):
    """No quoted commands, old chat pages, sample dialogue, or senderless counts."""
    if not isinstance(name,str) or not name.startswith("world_"):
        return []
    rows=[]
    for i,part in enumerate(text_parts(result)):
        if "#" not in part or "> " not in part:
            continue
        lines=part.splitlines()
        # History, posts and examples can themselves contain a conversation.
        # Only a distinct new-mail section is evidence there.
        if (name in ("world_history","world_guide","world_feed","world_profile") and not i
                or part.startswith("[E_") or field(result,"isError",False)):
            start=next((j+1 for j,s in enumerate(lines) if NEW.fullmatch(s.strip())),None)
            if start is None:
                continue
            lines=lines[start:]
        rows.extend(speech_rows(lines))
    return rows


def notice_match(speech, item, received):
    """Match a summary only to the same peer, channel and native minute."""
    head=PEER.match(speech)
    if not head or item.get("kind")!=KINDS[head[2]] or item.get("from")!=head[1]:
        return False
    stamp=item.get("t")
    if type(stamp) is not int or not 10**12<=stamp<10**13 or stamp>received*1000:
        return False
    return datetime.fromtimestamp(stamp/1000,BEIJING).strftime("%Y-%m-%d %H:%M")==head[3]+" "+head[4]


class RecentCalls:
    """Passive, client-local observation. Never reject, enqueue or retry a tool."""
    def __init__(self):
        self.times=deque(maxlen=30)
        self.resume=0.0

    def record(self):
        self.times.append(monotonic())

    def remaining(self,ceiling):
        now=monotonic()
        while self.times and now-self.times[0]>=60:
            self.times.popleft()
        return 0 if now<self.resume else max(0,ceiling-len(self.times))

    def response(self,result):
        # Only a native header may put *optional housekeeping* on hold.
        parts=text_parts(result)
        if parts and parts[0].startswith("[E_RATE]"):
            match=re.search(r"(\d{1,3})\s*秒后",parts[0].partition("\n")[0])
            self.resume=max(self.resume,monotonic()+(min(60,int(match[1])) if match else 60))


class ToolMail:
    def __init__(self, plugin):
        self.plugin=plugin
        self.client=self.wrapper=self.original=None
        self.state=self.binding=None
        self.buffer={}
        self.visible={}
        self.reads=0
        self.duplicates=0
        self.traffic=RecentCalls()

    def unbind(self):
        if self.state is not None and self.plugin.resident_link:
            self.plugin.resident_link.reset()
        if self.client and getattr(self.client,"call_tool_with_reconnect",None) is self.wrapper:
            self.client.call_tool_with_reconnect=self.original
        self.client=self.wrapper=self.original=None
        self.buffer.clear()
        self.visible.clear()
        self.state=self.binding=None

    def valid(self):
        p=self.plugin
        return bool(self.state is not None and p.store and p.store.data is self.state
                    and self.binding is self.state.get("binding") and self.binding
                    and not self.binding.get("group_id") and not p.storage_error and p.watch_key_matches()
                    and p.config.get("enabled",True) and scheduler.active(p._settings(),self.state))

    def sync(self, binding, client):
        """Attach only to this registered transport, including plugin-initiated reads."""
        p=self.plugin
        if binding is None or binding.get("group_id"):
            self.unbind()
            return
        if self.client is client and self.binding is binding and self.state is p.store.data:
            return
        self.unbind()
        self.state,self.binding=p.store.data,binding
        if not self.valid() or not callable(getattr(client,"call_tool_with_reconnect",None)):
            return
        original=client.call_tool_with_reconnect

        @wraps(original)
        async def observed(*args,**kwargs):
            name=kwargs.get("tool_name",args[0] if args else "")
            counted=self.wrapper is observed and isinstance(name,str) and name.startswith("world_")
            if counted:self.traffic.record()
            if not READING.get() and name=="world_now" and p.resident_link and self.wrapper is observed:
                p.resident_link.reset()
            result=await original(*args,**kwargs)
            try:
                if counted:self.traffic.response(result)
                if not READING.get() and self.wrapper is observed and self.valid():
                    if name in ("world_go","world_do","world_update") and p.resident_link:
                        # These native successes invalidate the available actions.
                        # Read the new scene once at the next scheduled observation.
                        head=next(iter(text_parts(result)),"").partition("\n")[0]
                        if (not field(result,"isError",False) and head.startswith(("好的，","好的。"))
                                and (name=="world_go" or re.search(r"开始|出发|到达|上了一班|甩出了一竿|换上了",head))):
                            p.resident_link.reset()
                    self.capture(incoming(name,result),time.time())
                    if self.buffer and not p.lock.locked():
                        async with p.lock:
                            self.flush()
            except Exception as error:
                # A completed native operation is never failed/retried for a side-channel error.
                logger.warning("[city-mail] capture=%s",type(error).__name__)
            return result

        observed._fishworld_recent_calls=self.traffic
        self.client,self.original,self.wrapper=client,original,observed
        client.call_tool_with_reconnect=observed
        logger.info("[city-mail] registered=true")

    def capture(self, rows, now, *, autonomous=False):
        if not rows or not self.valid():
            return set()
        record=self.state.get("heartbeat") or {}
        known=set(record.get("seen",[]))
        known.update(scheduler.speech_key(item["text"],item["at"]) for item in record.get("inbox",[]))
        keys=set()
        for row in rows:
            text=scheduler.dated_speech(row,now)
            key=scheduler.speech_key(text,now)
            keys.add(key)
            if key in known or key in self.buffer:
                self.duplicates+=1
                continue
            self.buffer[key]={"at":now,"text":text,"tool_mail":key}
            if autonomous:
                self.buffer[key]["autonomous"]=True
        if self.buffer and self.plugin.notifications:
            self.plugin.notifications.signal.set()
        return keys

    def flush(self):
        """Under the plugin lock. No network I/O or extra action is needed."""
        if not self.buffer or not self.valid():
            return
        scope=[self.binding["umo"],self.state["key_hash"]]
        record=self.state.get("heartbeat") or {}
        if record.get("scope")!=scope:
            record={"scope":scope,"inbox":[]}
        known=set(record.get("seen",[]))
        known.update(scheduler.speech_key(m["text"],m["at"]) for m in record["inbox"])
        new=[item for k,item in self.buffer.items() if k not in known]
        if new:
            record["inbox"].extend(new)
            self.state["heartbeat"]=record
            self.plugin._save()
            self.reads+=len(new)
            logger.info("[city-mail] new=%d total=%d",len(new),self.reads)
        self.buffer.clear()

    def presenting(self,event,rows):
        """A model-visible tool reply gets first chance to handle its own mail."""
        p=self.plugin
        if not self.valid() or p.follow_scope(event)!=(self.binding["umo"],self.state["key_hash"]):
            return
        keys=self.capture(rows,time.time())
        self.flush()
        pending={m.get("tool_mail") for m in (self.state.get("heartbeat") or {}).get("inbox",[])}
        keys.intersection_update(pending)
        if keys:
            limit=time.time()+p._settings()["busy_timeout_seconds"]
            for key in keys:
                self.visible[key]=(id(event),limit)
            event.set_extra(VISIBLE,(self.binding,self.state["key_hash"],keys|self._keys(event)))

    def _keys(self,event):
        value=event.get_extra(VISIBLE)
        if value and value[0] is self.binding and value[1]==self.state["key_hash"]:
            return value[2]
        return set()

    def finish(self,event,valid):
        if not self.valid():
            return
        keys={k for k in self._keys(event) if self.visible.get(k,(None,))[0]==id(event)}
        if not keys:
            return
        for key in keys:
            self.visible.pop(key,None)
        record=self.state["heartbeat"]
        if (valid and not event.get_extra("dafeiyu_semantic_forgetting")
                and self.plugin.follow_scope(event)==tuple(record["scope"])):
            seen=[m for m in record["inbox"] if m.get("tool_mail") in keys]
            record["inbox"]=[m for m in record["inbox"] if m not in seen]
            scheduler.mark_delivered(record,seen)
            self.remember_receipts(record,seen)
            self.plugin._save()
        if self.plugin.notifications:
            self.plugin.notifications.signal.set()

    def remember_receipts(self,record,received):
        # Compact correlation tags, no retained message bodies. A later SSE
        # summary can be consumed only once and only for an already seen line.
        tags=record.setdefault("answered_notices",[])
        for msg in received:
            head=PEER.match(msg["text"])
            if head and msg.get("tool_mail"):
                tags.append([head[0],msg["at"]])
        record["answered_notices"]=tags[-64:]

    def reconcile(self,now):
        self.flush()
        self.visible={k:v for k,v in self.visible.items() if v[1]>now}
        if not self.valid():
            return
        record=self.state.get("heartbeat") or {}
        tags=[r for r in record.get("answered_notices",[]) if 0<=now-r[1]<=600]
        consumed=[]
        for row in self.state["pending"]:
            item=row["item"]
            if item.get("kind") not in ("talk","message","note"):
                continue
            matches=[tag for tag in tags if notice_match(tag[0],item,tag[1])]
            count=re.search(r"(\d+)\s*(?:句|条|封)",item.get("text",""))
            n=int(count[1]) if count else 1
            if 0<n<=len(matches):
                consumed.append(row)
                for m in matches[:n]:
                    tags.remove(m)
        if consumed:
            self.plugin.store.consume(consumed)
            record["answered_notices"]=tags
            self.plugin._save()
            logger.info("[city-mail] matched_notices=%d",len(consumed))

    def available(self,record,now):
        return [m for m in record["inbox"] if not m.get("tool_mail")
                or m["tool_mail"] not in self.visible and (m.get("autonomous") or now>=m["at"]+2)]

    def receiving(self,record,row):
        return any(m.get("tool_mail") in self.visible and notice_match(m["text"],row["item"],m["at"])
                   for m in record["inbox"])
