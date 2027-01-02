"""Check unresolved old records after a verified encounter. No message sending or decision hook."""
import asyncio
from collections import defaultdict
from datetime import date, datetime
import logging
import re
import time

from dafeiyu.life import friends, friend_verify as verify
from dafeiyu.life.personal import OWNER,ORIGIN
from dafeiyu.memory.interaction import SENSITIVE
from . import peer_history

LOG=logging.getLogger(__name__)
NEW=re.compile(r"^(?:——\s*)?(?:【|\[)?(?:新消息|收到新消息|刚收到|新收到|新的话|鱼友新消息|未读消息|有人对你说)(?:】|\])?(?:[：:]|[（(].*|[ ，,·].*)?$")

def text_page(obj):
    # The registered client has already delivered any separately attached mail to the inbox.
    def field(x,k):return x.get(k) if isinstance(x,dict)else getattr(x,k,None)
    if field(obj,"isError"):raise ValueError("city")
    part=obj if isinstance(obj,str) else next((field(x,"text") for x in (field(obj,"content")or[])
        if field(x,"type")=="text" and isinstance(field(x,"text"),str)),"")
    lines=[]
    for s in part.splitlines():
        if NEW.fullmatch(s.strip()):break
        lines.append(s)
    return "\n".join(lines).strip()


def parse(text,peer,cutoff,through):
    """Keep direction, time, channel and verified header only. Never retain words or their digest."""
    today=datetime.now(friends.BEIJING).date()
    labels=defaultdict(set)
    for ln in text.splitlines():
        h=peer_history.HEADER.fullmatch(ln.strip())
        if not h or h[1]=='你':continue
        m=friends.SPEAKER.fullmatch(h[1])
        if not m or m[2]!=peer:raise ValueError('unexpected author')
        if '-' in h[3]:
            day=date.fromisoformat(h[3] if len(h[3])==10 else f"{today.year}-{h[3]}")
            if len(h[3])==5 and day>today:day=day.replace(year=day.year-1)
        else:day=peer_history.relative_day(h[3],today)
        if friends.label(m[1]):labels[day,h[2],h[4]].add(m[1])
    rows,cursor=peer_history.read_page(text,peer,today)
    if not rows and ('> 'in text or cursor or any(x in text for x in ('（当面','（消息','（留言'))):
        raise ValueError('incomplete history page')
    result=set()
    for row in rows:
        stamp=int(datetime.fromisoformat(str(row.day)+'T'+row.clock).replace(tzinfo=friends.BEIJING).timestamp())
        if not cutoff<=stamp<=through or SENSITIVE.search(row.text):continue
        names=labels.get((row.day,row.channel,row.clock),set())
        name=next(iter(names)) if not row.own and len(names)==1 else ''
        result.add((stamp,int(row.own),row.channel,name))
    return result,cursor


def evidence(tool,args,text):
    """Avoid inferring an identity from a statement or guessed tool arguments."""
    if not isinstance(text,str) or not text or text.lstrip().startswith('[E_'):return set()
    names=set()
    if tool=='world_friends' and args.get('action')=='list':
        from .world_precheck import directory_labels
        names.update(directory_labels(text))
    if tool=='world_now':
        from dafeiyu.world.companion_scene import parse_scene
        scene=parse_scene(text,time.time())
        if scene:names.update(scene["nearby"])
    if tool in ('world_now','world_history'):
        for line in text.splitlines():
            h=peer_history.HEADER.fullmatch(line.strip())
            if h and h[1]!='你':names.add(h[1])
    if tool=='world_say' and not args.get('with'):
        from dafeiyu.life.personal import peer_recipient
        first=text.partition('\n')[0].strip()
        match=peer_recipient(args,first)
        if match and match[0] and match[1] and match[0] in first:names.add('#'.join(match))
    return names


def observe(plugin,ctx,*,notices=(),tool='',args=None,text=''):
    worker=getattr(plugin,'friend_verifier',None)
    if not ctx or ctx.get('actor')!=OWNER or ctx.get('origin')!=ORIGIN:return
    try:
        pending=worker.book.data.get('network',{}).get('legacy') if worker else None
        painter=getattr(plugin,"peer_portraits",None)
        current=painter and painter.scope and painter.scope==(ctx.get("scope"),ctx.get("epoch"),ctx.get("cutoff"))
        if not pending and not current:return
        labels=set(notices)
        if tool and (pending or "#" in text):labels.update(evidence(tool,args or {},text))
        # Directory and scene identities are useful before there is a first conversation.
        # They are lookup candidates only; neither affection nor an encounter is created here.
        if current and labels:painter.observe_labels(labels)
        if not pending:return
        watched={item['name']for item in pending}
        for tag in labels:
            m=friends.SPEAKER.fullmatch(tag)
            if m and m[1] in watched:worker.enqueue(ctx['scope'],ctx['epoch'],m[1],m[2])
    except Exception as error:
        LOG.warning('[fish-friends] encounter=%s',type(error).__name__)


class Verifier:
    def __init__(self,plugin):
        self.plugin=plugin
        self.book=plugin.personal_book
        self.last=0
        self.wake=asyncio.Event()
        self.queue=defaultdict(set)
        self.scope=self.epoch=None
        self.current=None
        self.busy=set()

    def enqueue(self,scope,epoch,name,peer):
        key=(scope,epoch,name)
        if key==self.current and peer in self.busy:return
        self.queue[key].add(peer)
        self.wake.set()

    def tools(self,name,*,drawing=False):
        meta=self.plugin.context.get_registered_star("astrbot_plugin_fishworld")
        obj=getattr(meta,"star_cls",None)
        mail=getattr(obj,"tool_mail",None)
        if not mail or not mail.valid():return None,'inbox'
        binding=mail.binding
        if (str(binding.get("sender_id"))!=OWNER or binding.get("umo")!=ORIGIN or binding.get('group_id')
                or friends.digest(ORIGIN,mail.state['key_hash'],OWNER,self.epoch)!=self.scope):
            raise PermissionError()
        tool=self.plugin.context.get_llm_tool_manager().get_func(name)
        if not tool or not getattr(tool,'active',False) or getattr(tool,'mcp_server_name','')!='fish-world':
            return None,'tool'
        if (getattr(tool,'mcp_client',None) is not mail.client or mail.wrapper is None or
                mail.client.call_tool_with_reconnect is not mail.wrapper):return None,'client'
        if drawing and name in ("world_profile","world_now","world_friends"):
            # A foreground picture can be part of the current world turn. Don't wait for
            # that same turn to finish. Never bypass the mail wrapper or a city rate notice.
            if mail.traffic.remaining(25)<1:return None,'traffic'
            return tool,'ready'
        if obj.lock.locked() or mail.state.get("busy") or mail.state.get("pending"):return None,'active'
        if mail.traffic.remaining(17)<1:return None,'traffic'
        return tool,'ready'

    async def page(self,context,params):
        from astrbot.core.agent.run_context import ContextWrapper
        deadline=time.monotonic()+900
        for _ in range(3):
            while True:
                if time.monotonic()>deadline:raise TimeoutError('no idle city session')
                await asyncio.sleep(max(.1,self.last+5.2-time.monotonic()))
                await asyncio.to_thread(verify.check,self.book,context)
                tool,_reason=self.tools("world_history")
                if tool is not None:break
                await asyncio.sleep(4)
            self.last=time.monotonic()
            try:
                response=await asyncio.wait_for(tool.call(ContextWrapper(context=None,tool_call_timeout=12),**params),timeout=16)
                text=text_page(response)
                await asyncio.to_thread(verify.check,self.book,context)
                self.tools("world_history")
                if text.startswith('[E_RATE]'):
                    await asyncio.sleep(61)
                    continue
                if text and not text.startswith('[E_'):return text
            except (PermissionError,asyncio.CancelledError):raise
            except Exception:
                await asyncio.sleep(6)
        raise ValueError('history unavailable')

    async def thread(self,context,peer,through):
        # Only the existing mail-aware client may read the numbered conversation.
        params=dict(fish='#'+peer)
        rows=set()
        seen=set()
        while True:
            text=await self.page(context,params)
            batch,cursor=parse(text,peer,context[2],through)
            rows.update(batch)
            if not cursor:return rows
            if cursor in seen:raise ValueError('repeated cursor')
            seen.add(cursor)
            params['before']=cursor

    async def review(self,key,observed):
        scope,epoch,name=key
        context=await asyncio.to_thread(verify.identity,self.book)
        if context[:2]!=(scope,epoch):return
        self.scope,self.epoch=scope,epoch
        through=time.time()
        origins=await asyncio.to_thread(verify.prepare,self.book,context,name,observed,through)
        if not origins:return
        self.busy=set(origins)
        try:
            threads={}
            for peer in origins:
                threads[peer]=await self.thread(context,peer,through)
                if self.queue.get(key,set())-self.busy:
                    self.queue[key].update(self.busy)
                    return
            await asyncio.to_thread(verify.check,self.book,context)
            if self.queue.get(key,set())-self.busy:return
            matches,added=await asyncio.to_thread(verify.apply,self.book,context,name,origins,threads,through)
            LOG.info('[fish-friends] checked=%d minutes=%d added=%d',len(origins),matches,added)
        except (PermissionError,asyncio.CancelledError):raise
        except Exception:
            await asyncio.to_thread(verify.failed,self.book,context,name,time.time())
            raise

    async def run(self):
        try:
            context=await asyncio.to_thread(verify.identity,self.book)
            for name in await asyncio.to_thread(verify.waiting,self.book,context):
                self.queue.setdefault((context[0],context[1],name),set())
                self.wake.set()
        except Exception as error:
            LOG.warning('[fish-friends] pending=%s',type(error).__name__)
        while True:
            await self.wake.wait()
            self.wake.clear()
            # Combine a group of encounters before deciding which conversations need a lookup.
            await asyncio.sleep(1)
            while self.queue:
                key=next(iter(self.queue))
                observed=self.queue.pop(key)
                self.current=key
                self.busy=set(observed)
                try:await self.review(key,observed)
                except asyncio.CancelledError:raise
                except Exception as error:
                    LOG.warning('[fish-friends] verification=%s',type(error).__name__)
                finally:
                    self.current=None
                    self.busy.clear()


def start(plugin):
    book=getattr(plugin,'personal_book',None)
    if not book or not book.ready:return None
    plugin.friend_verifier=Verifier(plugin)
    return asyncio.create_task(plugin.friend_verifier.run())
