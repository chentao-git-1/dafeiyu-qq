"""Resolve only actual conversation attachments or scoped, hash-verified owned images."""
import asyncio
import base64
import ipaddress
from pathlib import Path
from urllib.parse import urlparse,unquote
import aiohttp
from astrbot.api.message_components import Image,Reply
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from dafeiyu.media.drawing.drawing import PublicResolver,validate_image,bounded_body,MAX_IMAGE_BYTES


def attachments(event):
    direct=[p for p in event.get_messages() if isinstance(p,Image)]
    quoted=[p for reply in event.get_messages() if isinstance(reply,Reply) for p in (reply.chain or []) if isinstance(p,Image)]
    return direct or quoted


async def image_bytes(plugin,event,reference):
    actor,origin=str(event.get_sender_id()),event.unified_msg_origin
    if reference.startswith('drawing:'):
        path,_=await asyncio.to_thread(plugin.works.resolve,actor,origin,reference)
        return path.read_bytes()
    saved=await asyncio.to_thread(plugin.works.reference,actor,origin)
    if saved and reference==saved['id']:return saved['path'].read_bytes()
    items=event.get_extra('dafeiyu_reference_attachments',[]) or attachments(event)
    offered={'incoming:'+str(i+1):part for i,part in enumerate(items[:4])}
    if reference not in offered:raise ValueError('Reference was not provided in this conversation')
    part=offered[reference];value=str(part.url or part.file or '')
    if value.startswith(('http://','https://')):
        url=urlparse(value)
        if not url.hostname or url.username or url.password or url.port not in (None,80,443):raise ValueError('Invalid reference URL')
        try:address=ipaddress.ip_address(url.hostname)
        except ValueError:address=None
        if address is not None and not address.is_global:raise ValueError('Reference URL must be public')
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20),trust_env=False,
                connector=aiohttp.TCPConnector(resolver=PublicResolver())) as session:
            async with session.get(value,allow_redirects=False) as response:
                if response.status!=200:raise ValueError('Reference download unavailable')
                raw=await bounded_body(response,MAX_IMAGE_BYTES)
    elif value.startswith('base64://'):
        if len(value)>17*1024*1024:raise ValueError('Reference exceeds image budget')
        raw=base64.b64decode(value.removeprefix('base64://'),validate=True)
    else:
        path=Path(unquote(urlparse(value).path) if value.startswith('file://') else str(part.path or value)).resolve()
        root=Path(get_astrbot_temp_path()).resolve()
        if root not in path.parents or not path.is_file() or not 0<path.stat().st_size<=MAX_IMAGE_BYTES:
            raise ValueError('Reference local file is not a conversation attachment')
        raw=path.read_bytes()
    return validate_image(raw)[0]
