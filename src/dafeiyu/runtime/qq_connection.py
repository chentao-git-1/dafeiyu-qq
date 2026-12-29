"""Coordinate existing NapCat maintenance with outbound QQ delivery, without a send cooldown."""
import asyncio
import logging
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar

try:
    import fcntl
except ImportError:  # The shared maintenance lock is only used on the Linux host.
    fcntl=None

from .outbound import BOT, PREFIX, message_id

LOG=logging.getLogger(__name__)
ACTIVE_REPLY=ContextVar('dafeiyu_qq_delivery_receipt',default=None)


@contextmanager
def receipt_for(event):
    current={'event':event,'mid':None}
    token=ACTIVE_REPLY.set(current)
    try:yield current
    finally:ACTIVE_REPLY.reset(token)


class NotSubmitted(ConnectionError):
    """A local refusal before the OneBot transport was called."""
    result={'status':'failed'}


class ConnectionGate:
    def __init__(self,path):
        self.path=path
        self.closed=False
        self.waiting=0
        self.resumed=0
        self.expired=0
        self.lock_warning=False

    @contextmanager
    def activity(self):
        fd=None
        acquired=True
        try:
            if fcntl is not None:
                try:
                    fd=os.open(self.path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
                    fcntl.flock(fd,fcntl.LOCK_SH|fcntl.LOCK_NB)
                except BlockingIOError:
                    acquired=False
                except OSError as error:
                    # Maintenance refuses to restart without the marker. Never
                    # turn a missing runtime directory into a chat outage.
                    if not self.lock_warning:
                        LOG.warning('[qq-handoff] lock=%s',type(error).__name__)
                        self.lock_warning=True
            yield acquired
        finally:
            if fd is not None:os.close(fd)

    async def deliver(self,bot,send,action,params,*,still_current):
        if action not in ('send_private_msg','send_group_msg','send_msg','send_private_forward_msg','send_group_forward_msg'):
            return await send(action,**params)
        if str(params.get('self_id') or BOT)!=BOT:return await send(action,**params)
        ticket=ACTIVE_REPLY.get()
        started=time.monotonic()
        waited=False
        try:
            while True:
                with self.activity() as available:
                    clients=getattr(bot,'_wsr_api_clients',None)
                    # This QQ platform uses reverse OneBot. HTTP-only adapters
                    # and test doubles have no such registry.
                    online=not isinstance(clients,dict) or clients.get(BOT) is not None
                    if available and online:
                        if waited:
                            if self.closed or not await still_current():raise NotSubmitted('stale audience')
                            if isinstance(clients,dict) and clients.get(BOT) is None:continue
                            self.resumed+=1
                            LOG.info('[qq-handoff] ready wait_ms=%d',round((time.monotonic()-started)*1000))
                        # Exactly one call. Even a socket close or timeout after
                        # this boundary goes to receipt reconciliation, not retry.
                        result=await send(action,**params)
                        if (ticket is not None and not ticket['mid'] and params.get('user_id') and
                                getattr(ticket['event'],'unified_msg_origin',None)==PREFIX+str(params['user_id'])):
                            ticket['mid']=message_id(result)
                        return result
                if not waited:
                    self.waiting+=1
                    waited=True
                if self.closed or time.monotonic()-started>=32:
                    self.expired+=1
                    LOG.warning('[qq-handoff] outcome=not_submitted')
                    raise NotSubmitted('no QQ connection before dispatch')
                await asyncio.sleep(.15)
        finally:
            if waited:self.waiting-=1
