"""Bounded, non-streaming client for the owner-selected SheApi endpoint."""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import io
import ipaddress
import json
import logging
from pathlib import Path
import time

import aiohttp
from PIL import Image
from yarl import URL

ENDPOINT = 'https://cf.sheapi.cc/v1/images/generations'
EDIT_ENDPOINT = 'https://cf.sheapi.cc/v1/images/edits'
MODEL = 'gpt-image-2'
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


async def generate(
    key: str, prompt: str, timeout: int = 180, *, reference: Path | None = None,
    size: str = '1024x1024', quality: str | None = None, max_retries: int = 0
) -> tuple[bytes, str, tuple[int, int]]:
    if size not in ('1024x1024', '1536x1024', '1024x1536'):
        raise DrawingError('不支持这个画布尺寸。', stage='preparing')
    if quality is not None and quality not in QUALITIES:
        raise DrawingError('不支持这个画质档位。', stage='preparing')
    retries = max(0, min(int(max_retries or 0), 2))
    fields = {'model': MODEL, 'prompt': prompt, 'size': size, 'response_format': 'b64_json'}
    endpoint = ENDPOINT
    reference_bytes = None
    reference_filename = None
    reference_mime = None
    if reference is None:
        LOG.info("Drawing input: reference=none")
    else:
        try:
            reference_bytes = await asyncio.to_thread(reference.read_bytes)
        except OSError:
            LOG.warning("Drawing input: reference=unreadable")
            raise DrawingError('听澜的形象参考图暂时无法读取。', stage='preparing') from None
        reference_mime = 'image/jpeg'
        if reference_bytes.startswith(b'\x89PNG\r\n\x1a\n'):
            reference_mime = 'image/png'
        elif reference_bytes.startswith(b'RIFF') and reference_bytes[8:12] == b'WEBP':
            reference_mime = 'image/webp'
        suffixes = {'image/jpeg': ('.jpg', '.jpeg'), 'image/png': ('.png',), 'image/webp': ('.webp',)}[reference_mime]
        reference_filename = reference.name if reference.suffix.lower() in suffixes else reference.with_suffix(suffixes[0]).name
        endpoint = EDIT_ENDPOINT
        LOG.info("Drawing input: reference=loaded name=%s sha256=%s", reference.name, hashlib.sha256(reference_bytes).hexdigest())

    def build_request_body():
        if reference_bytes is None:
            payload = {**fields, 'n': 1, 'stream': False}
            if quality is not None:
                payload['quality'] = quality
            return {'json': payload}
        form = aiohttp.FormData()
        for name, value in fields.items():
            form.add_field(name, value)
        form.add_field('n', '1')
        form.add_field('quality', quality or 'medium')
        form.add_field('image', reference_bytes, filename=reference_filename, content_type=reference_mime)
        return {'data': form}

    total_timeout = max(30, min(int(timeout), 240))
    started = time.monotonic()
    retry_budget = max(30, total_timeout // 2)
    for attempt in range(retries + 1):
        request_body = build_request_body()
        remaining = max(15, int(total_timeout - (time.monotonic() - started)))
        limits = aiohttp.ClientTimeout(total=remaining, connect=15)
        try:
            async with aiohttp.ClientSession(timeout=limits, trust_env=False, headers={'User-Agent':'Mozilla/5.0'},
                                             connector=aiohttp.TCPConnector(resolver=PublicResolver())) as session:
                async with session.post(endpoint, **request_body, allow_redirects=False,
                                        headers={'Authorization': 'Bearer '+key}) as response:
                    if response.status in (401, 403):
                        raise DrawingError('画图密钥或接口访问被拒绝，请管理员检查（HTTP {}）。'.format(response.status),http_status=response.status)
                    if response.status in RETRYABLE_STATUSES and attempt < retries and (time.monotonic() - started) < retry_budget:
                        delay = 1.5 * (attempt + 1)
                        LOG.warning("Drawing transient HTTP %s (attempt %s/%s), retrying in %.1fs", response.status, attempt + 1, retries + 1, delay)
                        await asyncio.sleep(delay)
                        continue
                    if response.status == 429:
                        raise DrawingError('画图服务繁忙，稍后再试。',http_status=response.status)
                    if response.status != 200:
                        raise DrawingError('画图接口暂时失败（HTTP {}），没有自动重试。'.format(response.status),http_status=response.status)
                    raw = await bounded_body(response, MAX_JSON_BYTES)
                try:
                    body = json.loads(raw)
                    item = body['data'][0]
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
                elif image_url:
                    url = URL(image_url)
                    if url.scheme != 'https' or not url.host or url.user or url.password:
                        raise DrawingError('图片下载地址无效。')
                    try:
                        if not ipaddress.ip_address(url.host).is_global:
                            raise DrawingError('图片下载地址无效。')
                    except ValueError:
                        pass
                    try:
                        async with session.get(url, allow_redirects=False) as response:
                            if response.status != 200:
                                raise DrawingError('图片已经生成，但暂时无法下载；没有重新生成。',http_status=response.status,stage='download')
                            image = await bounded_body(response, MAX_IMAGE_BYTES)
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
        except asyncio.TimeoutError:
            raise DrawingError('画图等待超时，没有自动重试；稍后再试。') from None
        except (aiohttp.ClientError, OSError) as error:
            if attempt < retries and (time.monotonic() - started) < retry_budget:
                delay = 1.5 * (attempt + 1)
                LOG.warning("Drawing connection error (%s, attempt %s/%s), retrying in %.1fs", type(error).__name__, attempt + 1, retries + 1, delay)
                await asyncio.sleep(delay)
                continue
            raise DrawingError('暂时连接不上画图服务，没有自动重试。') from None
