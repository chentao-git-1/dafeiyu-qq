"""Bounded per-sender debounce and stale-response tracking."""
import asyncio
from collections import OrderedDict
import re
import time


def private_message(event):
    """A real incoming OneBot private message, even when a wake shares its session."""
    raw = getattr(getattr(event, 'message_obj', None), 'raw_message', None)
    return (callable(getattr(raw, 'get', None))
            and raw.get('post_type') == 'message' and raw.get('message_type') == 'private'
            and not any(event.get_extra(k) for k in ('fishworld_wake_id', 'fishworld_manual_wake',
                                                       'fishworld_manual_test', 'cron_job', 'cron_payload')))


_OPEN_END = re.compile(
    r'(?:[,，、:：;；…—]|\.{2,}|(?:然后|因为|不过|但是|所以|还有|要是|如果|就是|比如|其实|关于|'
    r'我觉得|我想说|我想问|我跟你说|我告诉你|还没说完|先别回|还有一条|后面还有)[啊呀呢]?)$'
)
_LEAD_IN = re.compile(
    r'(?:陈?听澜|小澜|大肥鱼|那个|唔+|呃+|诶|欸|等一[下会]儿?|等等|先别回|你听我说|'
    r'我有[个件]事|我想|我刚[刚才]|我今天|我其实|跟你说[件个]事|我想跟你说[件个]事)[呀啊呢]?[，,。！!~～]*'
)
_QUESTION = re.compile(
    r'(?:[?？]|(?:[吗嘛]|在哪[里儿]?|干[啥嘛]|怎么[样了]|好不好|行不行|是不是|能不能|可不可以|对不对)[呢呀啊]?[。！!~～]?)$'
)


def private_pause(text):
    """Seconds of silence for a single text. None keeps the full burst window."""
    line = text.strip()
    if not line or _LEAD_IN.fullmatch(line) or _OPEN_END.search(line):
        return None
    if any(line.count(a) > line.count(b) for a, b in (('“','”'), ('「','」'), ('（','）'), ('(',')'))):
        return None
    if _QUESTION.search(line):
        return .30
    if len(line) <= 2 and line not in ('嗯', '嗯嗯', '好', '好的', '好呀', '行', '晚安', '早', '早安', '谢谢', '收到', '抱抱'):
        return None
    return .50


class ChatFlow:
    def __init__(self,quiet=1.8,maximum=4.0,on_merge=None):
        self.quiet=quiet; self.maximum=maximum
        self.on_merge=on_merge
        self.buckets={}; self.epochs=OrderedDict(); self.seen=OrderedDict()
        self.stats={'merged_messages':0,'duplicate_events':0,'stale_replies':0}

    def observe(self,key,message_id):
        now=time.monotonic()
        if message_id:
            identity=(key,str(message_id))
            if identity in self.seen:
                self.stats['duplicate_events']+=1
                return None
            self.seen[identity]=now
            while self.seen and (len(self.seen)>1024 or now-next(iter(self.seen.values()))>600):self.seen.popitem(last=False)
        epoch=self.epochs.get(key,0)+1
        self.epochs[key]=epoch; self.epochs.move_to_end(key)
        while len(self.epochs)>256:self.epochs.popitem(last=False)
        return epoch

    def fresh(self,key,epoch):return self.epochs.get(key)==epoch

    async def collect(self,key,event,text,*,pause=None):
        now=time.monotonic()
        bucket=self.buckets.get(key)
        if bucket is None:
            bucket={'start':now,'events':[]}
            self.buckets[key]=bucket
        bucket['latest']=event
        bucket['events'].append((text,event))
        # Once a burst starts, let it finish, subject to the original hard cap.
        window = self.quiet if pause is None or len(bucket['events']) > 1 else min(pause, self.quiet)
        bucket['until'] = min(now + window, bucket['start'] + self.maximum)
        if len(bucket['events'])>16:bucket['events']=bucket['events'][-16:]
        while True:
            remaining=bucket['until']-time.monotonic()
            if remaining<=0:break
            await asyncio.sleep(remaining)
        if bucket['latest'] is not event:return None
        if self.buckets.get(key) is bucket:self.buckets.pop(key,None)
        if window < self.quiet:
            self.stats['shortened_pauses'] = self.stats.get('shortened_pauses', 0) + 1
        self.stats['merged_messages']+=max(0,len(bucket['events'])-1)
        if self.on_merge is not None and len(bucket['events'])>1:
            self.on_merge(event,[source for _,source in bucket['events']])
        return '\n'.join(body for body,_ in bucket['events'])
