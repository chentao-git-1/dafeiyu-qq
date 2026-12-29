"""Adapt a selected message to AstrBot at the QQ transport boundary."""
from astrbot.api.event import MessageChain
from astrbot.core.message.components import Plain

from dafeiyu.initiative import stickers
from dafeiyu.runtime.outbound import PREFIX


async def send_body(context, origin, body, lane):
    sender = stickers.service(context) if '〔' in body else None
    with stickers.speech(sender, origin, origin.removeprefix(PREFIX), body, lane):
        return await context.send_message(origin, MessageChain(chain=[Plain(body)]))
