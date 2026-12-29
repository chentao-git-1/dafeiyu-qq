"""Measure admitted human turns, including media-only and unsuccessful turns."""
import asyncio
import time
import uuid
from astrbot.api import logger
from dafeiyu.runtime.experience import save
from dafeiyu.runtime.load_control import TurnWindow, write_signal

_traffic = TurnWindow()


async def signal(directory, count):
    try:
        await asyncio.to_thread(write_signal, directory, time.time(), count)
    except OSError as error:
        logger.warning("Traffic signal unavailable: %s", type(error).__name__)


def tool_started(event):
    if event.get_extra('dafeiyu_experience_id'):
        event.set_extra('dafeiyu_tool_calls',event.get_extra('dafeiyu_tool_calls',0)+1)


def begin(plugin,event):
    if event.get_extra('fishworld_wake_id') or event.get_extra('dafeiyu_experience_id'):
        return
    event.set_extra('dafeiyu_experience_id',uuid.uuid4().hex)
    if count := _traffic.add(time.monotonic()):
        asyncio.create_task(signal(plugin.root/'plugin_data/dafeiyu_dialogue', count))
    received=getattr(event,'created_at',None)
    event.set_extra('dafeiyu_received_at',received if isinstance(received,(float,int)) else time.time())
    async def flush():
        try:
            await asyncio.to_thread(save,plugin.root/'plugin_data/dafeiyu_dialogue/experience.db',
                event.get_extra('dafeiyu_experience_id'),event.get_extra('dafeiyu_received_at'),
                event.get_extra('dafeiyu_confirmed_delivery',[]),event.get_extra('dafeiyu_tool_calls',0),
                event.get_extra('dafeiyu_format_retries',0),bool(event.get_extra('dafeiyu_invalid_format')),
                event.get_extra('dafeiyu_generation_failure_kind')=='format')
        except Exception as error:
            logger.warning('Experience measurement unavailable: %s',type(error).__name__)
    event.set_extra('dafeiyu_flush_experience',flush)
