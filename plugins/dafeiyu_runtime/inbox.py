"""Reconcile only recent, unanswered, trusted private QQ turns after a reconnect."""
import asyncio
from collections import Counter
from contextlib import closing
import hashlib
import json
import logging
import re
import sqlite3
import time
import weakref

from dafeiyu.memory.continuity import OWNER, BOT
from dafeiyu.memory.interaction import SENSITIVE, privacy_time
from dafeiyu.runtime.outbound import PREFIX

LOG = logging.getLogger(__name__)
RECOVERY = 'dafeiyu_resuming_private_chat'
TOKEN = 'dafeiyu_incoming_ticket'
MID = re.compile(r'-?[1-9]\d{0,23}')
ORIGIN = PREFIX + OWNER
# Never replay a management command or an operation just because its result is missing.
COMMAND = re.compile(r'^\s*[/!！#.]|(?:余额|查账|免密|付款|下单|支付|红包|授权|验证码|密码|转账|钱包|充值|订单|点外卖|确认点|'
                     r'删除|遗忘|忘掉|忘了吧|清空|别记|撤回|提醒|设定时|发说说|写说说|过稿|拒稿|同意申请|通过申请|改配置|重启|'
                     r'外卖|零花钱|帮我买|代付|转给|确认购买|管理员|切换账号|设置昵称|拉群|踢出|禁言|关掉|停用|解除绑定|'
                     r'游戏控制|发给别人|帮我发|给我转|关机|拉黑|\[CQ:|<system|[【\[]鱼的世界后台)',re.I)
SCHEMA = """CREATE TABLE IF NOT EXISTS inbox_receipts (
    ticket TEXT PRIMARY KEY, received REAL NOT NULL, state INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS inbox_receipt_time ON inbox_receipts(received);"""
# Monotone so a delayed background write can never reopen a settled turn.
OPEN, CLAIMED, UNSAFE, DONE = 1, 2, 3, 4


def ticket(mid):
    return hashlib.sha256((ORIGIN+'|'+str(mid)).encode()).hexdigest()


def eligible_event(event):
    if (event.get_extra('fishworld_wake_id') or event.get_extra('cron_job')
            or event.unified_msg_origin != ORIGIN or str(event.get_sender_id()) != OWNER
            or not event.is_private_chat()):
        return None
    raw = getattr(event.message_obj, 'raw_message', None)
    if (not isinstance(raw, dict) or raw.get('post_type') != 'message' or raw.get('message_type') != 'private'
            or str(raw.get('self_id')) != BOT or str(raw.get('user_id')) != OWNER):
        return None
    mid = str(raw.get('message_id',''))
    return mid if MID.fullmatch(mid) and mid == str(event.message_obj.message_id) else None


def messages(raw, since, until):
    """Scope-check the native reply. A later ordinary reply supersedes older questions."""
    if not isinstance(raw,dict) or raw.get('retcode',0)!=0 or raw.get('status')=='failed':return []
    data=raw.get('data',raw)
    rows=data.get('messages') if isinstance(data,dict) else None
    if not isinstance(rows,list):return []
    result=[]
    for row in rows:
        if not isinstance(row,dict) or not isinstance(row.get('sender'),dict):continue
        who=str(row['sender'].get('user_id',''))
        mid=str(row.get('message_id',''))
        stamp=row.get('time')
        if (who not in (BOT,OWNER) or str(row.get('self_id',BOT))!=BOT
                or row.get('message_type')!='private' or row.get('group_id')
                or row.get('post_type','message') not in ('message','message_sent')
                or row.get('target_id') and str(row['target_id'])!=(BOT if who==OWNER else OWNER)
                or not MID.fullmatch(mid) or type(stamp) not in (float,int) or not since<=stamp<=until):
            continue
        if who==OWNER and (str(row.get('user_id',OWNER))!=OWNER or row.get('post_type','message')!='message'
                           or row.get('sub_type') not in ('friend',None)):continue
        result.append((stamp,who,mid,row))
    return sorted(result,key=lambda r:r[0])


def ordinary(row):
    parts=row.get('message')
    if not isinstance(parts,list) or not parts:return False
    if not all(isinstance(p,dict) and p.get('type') in ('text','face','image')
               and isinstance(p.get('data'),dict) for p in parts):return False
    for p in parts:
        if p['type']=='image' and not (str(p['data'].get('url','')).startswith('https://')
                                      and not str(p['data'].get('file','')).startswith(('file:','/','..'))):
            return False
    text=''.join(str(p['data'].get('text','')) for p in parts if p['type']=='text')
    if not text.strip() and all(p['type']=='text' for p in parts):return False
    return not COMMAND.search(text) and not SENSITIVE.search(text)


class Inbox:
    def __init__(self,root,timeout,context):
        self.context=context
        self.data=root/'plugin_data'
        self.path=self.data/'dafeiyu_runtime/inbox.db'
        self.chat=self.data/'dafeiyu_natural_chat/interaction.db'
        self.initiative=self.data/'dafeiyu_companion/proactive.db'
        self.timeout=timeout
        self.stats=Counter()
        self.live=set()
        self.writes=set()
        self.job=None
        self.closed=False
        self.client=None
        self.online_at=0
        self.revision=0
        self.enabled=False

    def install(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        if self.path.resolve()!=self.path:raise ValueError('invalid inbox path')
        with closing(sqlite3.connect(self.path,timeout=3))as db,db:
            db.executescript(SCHEMA)
            db.execute('DELETE FROM inbox_receipts WHERE received<?',(time.time()-7*86400,))
        self.path.chmod(0o600)
        self.enabled=True

    def store(self, keys, state):
        with closing(sqlite3.connect(self.path,timeout=3))as db,db:
            db.executemany("""INSERT INTO inbox_receipts VALUES(?,?,?)
                 ON CONFLICT(ticket) DO UPDATE SET state=max(state,excluded.state)""",
                 [(ticket(k),time.time(),state)for k in keys])

    def record(self,event,state):
        keys=event.get_extra(TOKEN)
        if not keys or not self.enabled:return
        async def write():
            try:await asyncio.to_thread(self.store,keys,state)
            except Exception as exc:
                self.stats['write_failures']+=1
                LOG.warning('[inbox] ledger=%s',type(exc).__name__)
        task=asyncio.create_task(write())
        self.writes.add(task)
        task.add_done_callback(self.writes.discard)

    def begin(self,event):
        if not self.enabled:return
        mid=eligible_event(event)
        if not mid:return
        self.revision+=1
        self.live.add(mid)
        event.set_extra(TOKEN,event.get_extra(RECOVERY) or (mid,))
        self.record(event,OPEN)

    def finish(self,event,cancelled,state):
        if not event.get_extra(TOKEN):return
        self.live.discard(str(event.message_obj.message_id))
        receipts=event.get_extra('dafeiyu_confirmed_delivery') or ()
        if any(x.get('kind')=='reply' for x in receipts):
            self.record(event,DONE)
        elif state and (state.get('send_started') or state.get('write_started')):
            self.record(event,UNSAFE)
        elif not cancelled:
            # Intentional quiet, duplicate/malformed and merged turns aren't lost work.
            self.record(event,DONE)

    def _read(self,path,sql,args):
        if not path.is_file() or path.resolve()!=path:raise ValueError('missing store')
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=2))as db:
            return {str(r[0])for r in db.execute(sql,args)}

    def gaps(self,rows,start,stop,online):
        """Exclude acknowledged, merged, revoked, resubmitted and out-of-window rows."""
        if not rows:return []
        floor=privacy_time(self.chat,ORIGIN)
        known=self._read(self.chat,"""SELECT message_id FROM exchanges
            WHERE qq=? AND origin=? AND confirmed=1 AND at>=?
            UNION SELECT f.mid FROM exchange_followups f JOIN exchanges x ON x.id=f.exchange_id
            WHERE x.qq=? AND x.origin=? AND x.confirmed=1 AND f.at>=?""",
            (OWNER,ORIGIN,start-1,OWNER,ORIGIN,start-1))
        admitted=self._read(self.initiative,'SELECT mid FROM incoming WHERE at>=?',(start-1,))
        unrelated=self._read(self.initiative,"SELECT mid FROM share_dispatches WHERE started>=? AND outcome='delivered'",(start-1,))
        revoked=self._read(self.data/'dafeiyu_dialogue/learning.db',
            'SELECT mid FROM learning_sources WHERE owner=? AND origin=? AND revoked=1',(OWNER,ORIGIN))
        with closing(sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True,timeout=2))as db:
            states=dict(db.execute("SELECT ticket,state FROM inbox_receipts WHERE received>=?",(start-1,)))
        boundary=max((t for t,who,mid,_ in rows if who==BOT and mid not in unrelated),default=floor)
        pending={}
        for t,who,mid,row in rows:
            if who!=OWNER or t<=max(floor,boundary) or t<start or t>stop:continue
            state=states.get(ticket(mid))
            if (mid in known or mid in revoked or state in (CLAIMED,UNSAFE,DONE)
                    or state is None and t<int(online)
                    or mid in admitted and state!=OPEN or not ordinary(row)):
                pending.clear()
                continue
            signature=json_key(row)
            pending.pop(signature,None)
            pending[signature]=row
        return list(pending.values())

    def claim(self,keys):
        with closing(sqlite3.connect(self.path,timeout=2))as db,db:
            db.execute('BEGIN IMMEDIATE')
            if any(db.execute("SELECT 1 FROM inbox_receipts WHERE ticket=? AND state>=?",
                              (ticket(k),CLAIMED)).fetchone()for k in keys):
                return False
            db.executemany('INSERT OR REPLACE INTO inbox_receipts VALUES(?,?,?)',
                           [(ticket(k),time.time(),CLAIMED)for k in keys])
        return True

    def schedule(self,platform,since):
        if (self.closed or not self.enabled or not since or self.job and not self.job.done()):return
        self.job=asyncio.create_task(self.reconcile(platform,since))

    def attach(self,platform,since):
        if self.closed or not self.enabled or not platform:return
        bot=getattr(platform,'bot',None)
        if not bot or self.client is bot:return
        self.client=bot
        self.online_at=since
        hook=getattr(bot,'on_websocket_connection',None)
        if not callable(hook):return
        weak=weakref.ref(self)
        async def connected(event):
            obj=weak()
            if obj and not obj.closed and obj.client is bot and str(event.get('self_id',''))==BOT:
                obj.schedule(platform,obj.online_at)
        hook(connected)

    def online(self,platform,previous,check=False):
        first=not self.online_at or not self.stats['online_checks']
        self.attach(platform,previous)
        if check or first:self.schedule(platform,self.online_at or previous)
        self.online_at=time.time()
        self.stats['online_checks']+=1

    def trusted(self,platform):
        conf=self.context.get_config(ORIGIN)['platform_settings']
        return bool(self.context.get_platform('aiocqhttp') is platform and platform.meta().id=='dafeiyu-qq'
                    and (not conf.get('enable_id_white_list', True) or
                         {ORIGIN,OWNER}.intersection(str(x)for x in conf.get('id_whitelist',()))))

    async def reconcile(self,platform,since):
        try:
            # Let native live delivery win on a reconnect; no waiting on the chat path.
            await asyncio.sleep(1)
            if self.closed or self.live or platform.bot is not self.client or not self.trusted(platform):return
            bot=platform.bot
            version=self.revision
            started=time.time()
            start=int(started)-self.timeout
            stop=int(started)
            if not (0<since<=started and start<=stop):return
            info=await asyncio.wait_for(bot.call_action('get_login_info',self_id=int(BOT)),5)
            if str((info.get('data')or info).get('user_id'))!=BOT:return
            raw=await asyncio.wait_for(bot.call_action('get_friend_msg_history',user_id=int(OWNER),count=100,self_id=int(BOT)),8)
            rows=messages(raw,start,stop)
            self.stats['checks']+=1
            pending=await asyncio.to_thread(self.gaps,rows,start,stop,since)
            if not pending:
                LOG.info('[inbox] outcome=clear')
                return
            if self.closed or self.live or version!=self.revision or not self.trusted(platform):return
            from aiocqhttp import Event
            from astrbot.core.message.components import Plain
            incoming=[]
            for item in pending:
                msg=dict(item,self_id=int(BOT),post_type='message',user_id=int(OWNER),message_type='private')
                converted=await platform.convert_message(Event(msg))
                if not converted or str(converted.message_id)!=str(item['message_id']):return
                incoming.append(converted)
            newest=incoming[-1]
            if len(incoming)>1:
                newest.message=[s for i,m in enumerate(incoming)for s in
                                (([Plain('\n')] if i else [])+m.message)]
                newest.message_str='\n'.join(m.message_str for m in incoming)
            event=platform.create_event(newest)
            keys=tuple(str(x['message_id'])for x in pending)
            if (eligible_event(event)!=keys[-1] or self.closed or self.live or version!=self.revision
                    or platform.bot is not self.client or not self.trusted(platform)):return
            cutoff=await asyncio.to_thread(privacy_time,self.chat,ORIGIN)
            if min(t['time']for t in pending)<=max(cutoff,time.time()-self.timeout):return
            if not await asyncio.to_thread(self.claim,keys):return
            if self.closed or self.live or self.revision!=version:return
            event.set_extra(RECOVERY,keys)
            platform.commit_event(event)
            self.stats['restored']+=len(keys)
            LOG.info('[inbox] outcome=restored count=%d',len(keys))
        except Exception as exc:
            self.stats['check_failures']+=1
            LOG.warning('[inbox] recovery=%s',type(exc).__name__)

    async def close(self):
        self.closed=True
        if self.job and not self.job.done():
            self.job.cancel()
            await asyncio.gather(self.job,return_exceptions=True)
        if self.writes:await asyncio.gather(*tuple(self.writes),return_exceptions=True)


def json_key(row):
    return hashlib.sha256(json.dumps(row['message'],sort_keys=True,ensure_ascii=False).encode()).digest()
