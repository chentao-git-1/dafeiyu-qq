"""Bounded image client with final-only OpenAI streaming and direct SheApi fallback."""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import io
import ipaddress
import json
import logging
import re
from pathlib import Path
import time

import aiohttp
from PIL import Image
from yarl import URL

ENDPOINT = 'https://cf.sheapi.cc/v1/images/generations'
EDIT_ENDPOINT = 'https://cf.sheapi.cc/v1/images/edits'
MODEL = 'gpt-image-2'
OPENAI_ENDPOINT = 'https://api.openai.com/v1/images/generations'
OPENAI_EDIT_ENDPOINT = 'https://api.openai.com/v1/images/edits'
OPENAI_MODELS = ('gpt-image-2.5-sunburst', 'gpt-image-2.5-flare')
PHOTO_JPEG_QUALITY = 98
MAX_GENERATION_SECONDS = 300
QUALITIES = ('low', 'medium', 'high', 'auto')
RETRYABLE_STATUSES = frozenset((429, 500, 502, 503, 504))
MAX_JSON_BYTES = 24 * 1024 * 1024
MAX_IMAGE_BYTES = 12 * 1024 * 1024
LOG = logging.getLogger(__name__)


class DrawingError(Exception):
    """Safe errors without remote response bodies or credentials."""
    def __init__(self,message,*,http_status=None,stage=None):
        super().__init__(message)
        self.http_status=http_status
        self.stage=stage


class PublicResolver(aiohttp.resolver.DefaultResolver):
    async def resolve(self, host, port=0, family=0):
        result = await super().resolve(host, port, family)
        if any(not ipaddress.ip_address(item['host']).is_global for item in result):
            raise OSError('Non-public image endpoint')
        return result


def validate_image(raw: bytes) -> tuple[bytes, str, tuple[int, int]]:
    if not 100 <= len(raw) <= MAX_IMAGE_BYTES:
        raise DrawingError('图片大小异常，这次没有发送。')
    try:
        with Image.open(io.BytesIO(raw)) as image:
            suffix = {'PNG': '.png', 'JPEG': '.jpg', 'WEBP': '.webp'}[image.format]
            size = image.size
            if not (0 < size[0] <= 8192 and 0 < size[1] <= 8192 and size[0]*size[1] <= 20_000_000):
                raise ValueError('Unexpected image dimensions')
            image.verify()
    except Exception:
        raise DrawingError('接口没有返回有效的图片。') from None
    return raw, suffix, size


async def bounded_body(response, maximum: int) -> bytes:
    if response.content_length and response.content_length > maximum:
        raise DrawingError('图片接口返回内容过大，这次停止接收。')
    body = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        body.extend(chunk)
        if len(body) > maximum:
            raise DrawingError('图片接口返回内容过大，这次停止接收。')
    return bytes(body)


def optional_field_error(raw, sent):
    """Only a typed schema rejection of a single optional field is repairable."""
    if not raw or len(raw)>16384:return None
    try:data=json.loads(raw)
    except (ValueError,UnicodeError):return None
    if not isinstance(data,dict) or data.get('data') or data.get('id'):return None
    if re.search(rb'safety|moderation|policy|nsfw|content_filter|blocked|billable|submitted|processing',raw,re.I):
        return None
    issue=data.get('error')
    if isinstance(issue,dict) and not data.get('detail'):
        if issue.get('code') not in ('unknown_parameter','unsupported_parameter','unrecognized_parameter','extra_forbidden'):
            return None
        field=issue.get('param')
    else:
        problems=data.get('detail')
        if not isinstance(problems,list) or len(problems)!=1 or not isinstance(problems[0],dict):return None
        loc=problems[0].get('loc')
        if (problems[0].get('type') not in ('extra_forbidden','value_error.extra')
                or not isinstance(loc,list) or len(loc)!=2 or loc[0]!='body'):return None
        field=loc[1]
    return field if isinstance(field,str) and field in ('response_format','stream','quality') and field in sent else None


_EVENT_END = re.compile(rb'\r?\n\r?\n')


def _final_image_event(block, expected):
    """Ignore heartbeats/previews. Only an explicit completion can carry our image."""
    event = b''
    data = []
    for line in block.splitlines():
        field, _, value = line.partition(b':')
        if field == b'event':
            event = value.strip()
        elif field == b'data':
            data.append(value.removeprefix(b' '))
    if event == b'error':
        raise DrawingError('画图接口返回错误，未重复生成。')
    if not data:
        return None
    body = b'\n'.join(data)
    if body.strip() == b'[DONE]':
        raise DrawingError('画图接口没有返回最终图片。')
    try:
        item = json.loads(body)
        if not isinstance(item, dict):
            raise ValueError
        kind = item.get('type') or event.decode('ascii')
    except (ValueError, UnicodeError):
        raise DrawingError('图片事件格式不完整，未重复生成。') from None
    if kind == 'error' or item.get('error'):
        raise DrawingError('画图接口返回错误，未重复生成。')
    if kind != expected or event not in (b'', b'message', expected.encode()):
        return None
    if not item.get('b64_json'):
        raise DrawingError('画图接口没有返回图片数据。')
    return item


async def _read_final_image(response, *, edit):
    # An SSE data line can span several MiB, well over aiohttp's readline limit.
    expected = 'image_edit.completed' if edit else 'image_generation.completed'
    pending = bytearray()
    received = 0
    first_data = None
    try:
        async for chunk in response.content.iter_chunked(65536):
            received += len(chunk)
            if received > MAX_JSON_BYTES:
                raise DrawingError('图片接口返回内容过大，这次停止接收。')
            if first_data is None and len(pending) + len(chunk) >= 4096:
                first_data = time.monotonic()
            offset = max(0, len(pending) - 3)
            pending.extend(chunk)
            while (end := _EVENT_END.search(pending, offset)) is not None:
                item = _final_image_event(bytes(pending[:end.start()]), expected)
                if item is not None:
                    return item, received, first_data
                del pending[:end.end()]
                offset = 0
                first_data = time.monotonic() if len(pending) >= 4096 else None
    except (aiohttp.ClientPayloadError,aiohttp.ServerDisconnectedError,ConnectionResetError):
        pass
    # A complete explicit final event may have arrived without the trailing
    # SSE blank line. It still has to pass JSON, base64 and image validation.
    if pending:
        try:item=_final_image_event(bytes(pending),expected)
        except DrawingError:item=None
        if item is not None:
            LOG.info("[photo-transfer] recovered=complete_final_event")
            return item,received,first_data
    raise DrawingError('图片流已中断，未收到完整成图。', stage='transfer')


async def _download_result(session,url):
    """Resume a verified stored result, never a generation request or a redirect."""
    data=bytearray()
    headers={'Accept-Encoding':'identity'}
    etag=None
    total=None
    for attempt in (0,1):
        try:
            async with session.get(url,allow_redirects=False,headers=headers) as response:
                if not attempt:
                    if response.status!=200:
                        raise DrawingError('已有成图未能下载。',http_status=response.status,stage='download')
                    etag=response.headers.get('ETag','')
                    total=response.content_length if response.headers.get('Content-Encoding','identity')=='identity' else None
                    if total and total>MAX_IMAGE_BYTES:raise DrawingError('成图太大。',stage='download')
                elif (response.status!=206 or response.headers.get('ETag')!=etag
                      or response.headers.get('Content-Range')!=f'bytes {len(data)}-{total-1}/{total}'
                      or response.headers.get('Content-Encoding','identity')!='identity'):
                    raise DrawingError('续传的成图与原任务不符，已停止。',stage='download')
                async for chunk in response.content.iter_chunked(65536):
                    data.extend(chunk)
                    if len(data)>MAX_IMAGE_BYTES:raise DrawingError('成图太大。',stage='download')
                if total is None or len(data)==total:
                    if attempt:LOG.info("[photo-transfer] recovered=verified_range")
                    return bytes(data)
        except (aiohttp.ClientPayloadError,aiohttp.ServerDisconnectedError,ConnectionResetError):
            if total and len(data)==total:return bytes(data)
        if attempt or not total or not 0<len(data)<total or not re.fullmatch(r'"[!#-~]{1,200}"',etag):
            break
        headers.update({'Range':f'bytes={len(data)}-','If-Range':etag})
    raise DrawingError('成图没有完整下载，未重复生成。',stage='download')


def _openai_transport(proxy: tuple[str, str] | None, slot: int = 0) -> dict:
    if proxy is None:
        return {}
    try:
        host, password = proxy
        address = ipaddress.IPv4Address(host)
        if not any(address in ipaddress.IPv4Network(block)
                   for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")):
            raise ValueError
        if not re.fullmatch(r"[a-f0-9]{64}", password) or type(slot) is not int or slot not in (0, 1, 2, 3):
            raise ValueError
        user = f"tinglan-draw-jp{slot}" if slot else "tinglan-draw"
        return {"proxy": f"http://{address}:7890",
                "proxy_auth": aiohttp.BasicAuth(user, password)}
    except (ValueError, TypeError):
        raise DrawingError("画图代理配置无效", stage="preparing") from None


async def generate(
    key: str, prompt: str, timeout: int = MAX_GENERATION_SECONDS, *, reference: Path | bytes | None = None,
    size: str = '1024x1024', quality: str | None = None, max_retries: int = 0,
    openai_model: str | None = None,
    openai_proxy: tuple[str, str] | None = None,
    sheapi_fallback_key: str | None = None,
    allow_repair: bool = True,
    photo_jpeg: bool = False,
    openai_routes=None,
) -> tuple[bytes, str, tuple[int, int]]:
    """One direct SheApi fallback only for a failed connection or explicit unavailability."""
    started = time.monotonic()
    try:
        return await _generate(key, prompt, timeout, reference=reference, size=size, quality=quality,
                               max_retries=max_retries, openai_model=openai_model, openai_proxy=openai_proxy,
                               allow_repair=allow_repair, photo_jpeg=photo_jpeg, openai_routes=openai_routes)
    except asyncio.CancelledError:
        if openai_routes is not None and time.monotonic() - started >= timeout - 1:
            openai_routes.avoid()
        raise
    except DrawingError as error:
        if openai_routes is not None and error.stage in ('connecting', 'transfer'):
            openai_routes.avoid()
        remaining = int(min(int(timeout), MAX_GENERATION_SECONDS) - (time.monotonic() - started))
        if (not openai_model or not sheapi_fallback_key or key == sheapi_fallback_key or remaining < 30
                or (error.stage != 'connecting' and error.http_status not in (401, 402, 404, 429, 503))):
            raise
        LOG.warning("OpenAI image unavailable, using SheApi once: stage=%s status=%s",
                    error.stage, error.http_status)
    return await _generate(sheapi_fallback_key, prompt, remaining, reference=reference,
                           size=size, quality=quality, allow_repair=False)


async def _generate(
    key: str, prompt: str, timeout: int, *, reference: Path | bytes | None,
    size: str, quality: str | None, max_retries: int = 0,
    openai_model: str | None = None, openai_proxy: tuple[str, str] | None = None,
    allow_repair: bool = True,
    photo_jpeg: bool = False,
    openai_routes=None,
) -> tuple[bytes, str, tuple[int, int]]:
    if size not in ('1024x1024', '1536x1024', '1024x1536'):
        raise DrawingError('不支持这个画布尺寸。', stage='preparing')
    if quality is not None and quality not in QUALITIES:
        raise DrawingError('不支持这个画质档位。', stage='preparing')
    fields = {'prompt': prompt, 'size': size}
    transport = {}
    if openai_model is not None:
        if openai_model not in OPENAI_MODELS:
            raise DrawingError('不支持这个 OpenAI 画图模型。', stage='preparing')
        # GPT Image returns base64 by default and rejects response_format.
        fields['model'] = openai_model
        # Avoid transferring a large base64 PNG only to turn it into a JPEG for QQ.
        if photo_jpeg:
            fields['output_format'] = 'jpeg'
        transport = _openai_transport(openai_proxy, openai_routes.selected if openai_routes is not None else 0)
        endpoint = OPENAI_ENDPOINT if reference is None else OPENAI_EDIT_ENDPOINT
        retries = 0
    else:
        if openai_proxy is not None:
            raise DrawingError('专用代理仅供 OpenAI 画图使用。', stage='preparing')
        fields.update(model=MODEL, response_format='b64_json')
        endpoint = ENDPOINT if reference is None else EDIT_ENDPOINT
        retries = max(0, min(int(max_retries or 0), 2))
    reference_bytes = None
    reference_filename = None
    reference_mime = None
    if reference is None:
        LOG.info("Drawing input: reference=none")
    elif isinstance(reference, bytes):
        reference_bytes, suffix, _ = validate_image(reference)
        reference_filename = 'reference' + suffix
        reference_mime = {'.png': 'image/png', '.jpg': 'image/jpeg', '.webp': 'image/webp'}[suffix]
    else:
        try:
            reference_bytes = await asyncio.to_thread(reference.read_bytes)
        except OSError:
            LOG.warning("Drawing input: reference=unreadable")
            raise DrawingError('听澜的形象参考图暂时无法读取。', stage='preparing') from None
        await asyncio.to_thread(validate_image,reference_bytes)
        reference_mime = 'image/jpeg'
        if reference_bytes.startswith(b'\x89PNG\r\n\x1a\n'):
            reference_mime = 'image/png'
        elif reference_bytes.startswith(b'RIFF') and reference_bytes[8:12] == b'WEBP':
            reference_mime = 'image/webp'
        suffixes = {'image/jpeg': ('.jpg', '.jpeg'), 'image/png': ('.png',), 'image/webp': ('.webp',)}[reference_mime]
        reference_filename = reference.name if reference.suffix.lower() in suffixes else reference.with_suffix(suffixes[0]).name
        LOG.info("Drawing input: reference=loaded name=%s sha256=%s", reference.name, hashlib.sha256(reference_bytes).hexdigest())

    omitted=None
    def build_request_body():
        if reference_bytes is None:
            payload = {**fields, 'n': 1, 'stream': openai_model is not None}
            if openai_model is not None:
                payload['partial_images'] = 0
            if fields.get('output_format') == 'jpeg':
                payload['output_compression'] = PHOTO_JPEG_QUALITY
            if quality is not None:
                payload['quality'] = quality
            payload.pop(omitted,None)
            return {'json': payload}
        form = aiohttp.FormData()
        for name, value in fields.items():
            if name!=omitted:form.add_field(name, value)
        form.add_field('n', '1')
        if openai_model is not None:
            form.add_field('stream', 'true')
            form.add_field('partial_images', '0')
        if fields.get('output_format') == 'jpeg':
            form.add_field('output_compression', str(PHOTO_JPEG_QUALITY))
        if omitted!='quality':form.add_field('quality', quality or 'medium')
        form.add_field('image', reference_bytes, filename=reference_filename, content_type=reference_mime)
        return {'data': form}

    total_timeout = max(30, min(int(timeout), MAX_GENERATION_SECONDS))
    started = time.monotonic()
    retry_budget = max(30, total_timeout // 2)
    for attempt in range(retries + 2):
        request_body = build_request_body()
        remaining = max(15, int(total_timeout - (time.monotonic() - started)))
        limits = aiohttp.ClientTimeout(total=remaining, connect=15)
        try:
            # The fixed OpenAI origin uses normal OS DNS and verified TLS. Only
            # the legacy client accepts remote download URLs and needs a public-IP resolver.
            connector = None if openai_model else aiohttp.TCPConnector(resolver=PublicResolver())
            headers = {} if openai_model else {'User-Agent': 'Mozilla/5.0'}
            async with aiohttp.ClientSession(timeout=limits, trust_env=False, headers=headers,
                                             connector=connector) as session:
                async with session.post(endpoint, **request_body, **transport, allow_redirects=False,
                                        headers={'Authorization': 'Bearer '+key}) as response:
                    if response.status in (401, 403):
                        raise DrawingError('画图密钥或接口访问被拒绝，请管理员检查（HTTP {}）。'.format(response.status),http_status=response.status)
                    if response.status==422:
                        field=None
                        if allow_repair and openai_model is None and omitted is None and (time.monotonic()-started)<retry_budget:
                            sent={'response_format'}
                            if reference_bytes is None:sent.add('stream')
                            if quality or reference_bytes is not None:sent.add('quality')
                            try:
                                error=await asyncio.wait_for(bounded_body(response,16384),timeout=1.5)
                                field=optional_field_error(error,sent)
                            except (aiohttp.ClientError,asyncio.TimeoutError,DrawingError,OSError):
                                pass
                        if field and total_timeout-(time.monotonic()-started)>30:
                            omitted=field
                            LOG.info("Drawing schema correction: field=%s",field)
                            continue
                        raise DrawingError('画图接口没有接受请求（HTTP 422），没有重复生成。',http_status=422,stage='generating')
                    if response.status in RETRYABLE_STATUSES and attempt < retries and (time.monotonic() - started) < retry_budget:
                        delay = 1.5 * (attempt + 1)
                        LOG.warning("Drawing transient HTTP %s (attempt %s/%s), retrying in %.1fs", response.status, attempt + 1, retries + 1, delay)
                        await asyncio.sleep(delay)
                        continue
                    if response.status == 429:
                        raise DrawingError('画图服务繁忙，稍后再试。',http_status=response.status)
                    if response.status != 200:
                        raise DrawingError('画图接口暂时失败（HTTP {}），没有自动重试。'.format(response.status),http_status=response.status)
                    headers_at = time.monotonic()
                    streamed = (openai_model is not None and
                                getattr(response, 'content_type', '') == 'text/event-stream')
                    if streamed:
                        item, received, first_data = await _read_final_image(response, edit=reference_bytes is not None)
                    else:
                        raw = await bounded_body(response, MAX_JSON_BYTES)
                        received, first_data = len(raw), headers_at
                    if openai_model is not None:
                        finished = time.monotonic()
                        body_seconds = finished - headers_at
                        transfer = finished - first_data if first_data else 0
                        if openai_routes is not None and transfer > 0:
                            openai_routes.record(received, transfer)
                        LOG.info("Image API transfer: requested=%s headers_ms=%d body_ms=%d response_bytes=%d "
                                 "streamed=%s transfer_ms=%d",
                                 fields.get('output_format', 'png'), round((headers_at-started)*1000),
                                 round(body_seconds*1000), received, streamed, round(transfer*1000))
                try:
                    if not streamed:
                        item = json.loads(raw)['data'][0]
                    encoded = item.get('b64_json')
                    image_url = item.get('url')
                except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                    raise DrawingError('画图接口没有返回图片数据。') from None
                if encoded:
                    try:
                        if not isinstance(encoded, str):
                            raise ValueError('Invalid base64 type')
                        if encoded.startswith('data:image/'):
                            encoded = encoded.split(',', 1)[1]
                        image = base64.b64decode(encoded, validate=True)
                    except (ValueError, IndexError, binascii.Error):
                        raise DrawingError('画图接口返回的图片编码无效。') from None
                elif image_url and openai_model is None:
                    url = URL(image_url)
                    if url.scheme != 'https' or not url.host or url.user or url.password:
                        raise DrawingError('图片下载地址无效。')
                    try:
                        if not ipaddress.ip_address(url.host).is_global:
                            raise DrawingError('图片下载地址无效。')
                    except ValueError:
                        pass
                    try:
                        image=await _download_result(session,url)
                    except asyncio.TimeoutError:
                        raise DrawingError('图片已经生成，但下载超时，还没拿到可发送的图片。',stage='download') from None
                    except DrawingError as error:
                        error.stage='download'
                        raise
                    except (aiohttp.ClientError,OSError):
                        raise DrawingError('图片已经生成，但下载连接中断，还没拿到可发送的图片。',stage='download') from None
                else:
                    raise DrawingError('画图接口没有返回图片数据。')
                return validate_image(image)
        except (aiohttp.ClientConnectorError, aiohttp.ClientHttpProxyError):
            if openai_model is not None:
                raise DrawingError('画图连接未建立。', stage='connecting') from None
            raise DrawingError('画图连接中断，结果未确认，没有自动重试。') from None
        except asyncio.TimeoutError as error:
            if openai_model is not None and isinstance(error, getattr(aiohttp, 'ConnectionTimeoutError', ())):
                raise DrawingError('画图连接超时。', stage='connecting') from None
            raise DrawingError('画图等待超时，没有自动重试；稍后再试。', stage='transfer') from None
        except (aiohttp.ClientError, OSError):
            # A reset can occur after the provider accepted the billable POST.
            # Only the explicit retryable HTTP statuses above permit another POST.
            raise DrawingError('画图连接中断，结果未确认，没有自动重试。', stage='transfer') from None
