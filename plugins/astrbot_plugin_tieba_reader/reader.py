import asyncio
import json
import logging
import shutil
from time import monotonic
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.request import getproxies, proxy_bypass

import aiohttp

from .pages import FORUM_LINKS, TiebaError, page_url, parse_page, rendered_feed


MAX_PAGE_BYTES = 3 * 1024 * 1024


def check_status(status):
    if status in (401, 403, 429):
        raise TiebaError(f"贴吧暂时限制了这次访问（HTTP {status}）。")
    if status == 404:
        raise TiebaError("贴吧找不到这一页。")
    if status >= 400:
        raise TiebaError(f"未能读取贴吧页面（HTTP {status}）。")


def check_destination(kind, destination, requested):
    try:
        matches = page_url(kind, destination) == requested
    except TiebaError:
        matches = False
    if not matches:
        raise TiebaError("贴吧跳转到了其他页面，可能需要验证或登录。")


async def public_html(kind, url):
    timeout = aiohttp.ClientTimeout(total=10)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=True, cookie_jar=aiohttp.DummyCookieJar()) as session:
        destination = url
        for _ in range(3):
            async with session.get(destination, allow_redirects=False) as response:
                if response.status in (301, 302, 303, 307, 308):
                    destination = urljoin(destination, response.headers.get("Location", ""))
                    check_destination(kind, destination, url)
                    if urlsplit(destination).scheme != "https":
                        raise TiebaError("贴吧返回了非 HTTPS 的跳转。")
                    continue
                check_status(response.status)
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    data.extend(chunk)
                    if len(data) > MAX_PAGE_BYTES:
                        raise TiebaError("这页内容过大，请选择其他帖子。")
                if response.charset:
                    try:
                        return data.decode(response.charset)
                    except (LookupError, UnicodeError):
                        pass
                return bytes(data)
    raise TiebaError("贴吧页面反复跳转，暂时读不到。")


async def filter_resources(route):
    request = route.request
    parts = urlsplit(request.url)
    host = parts.hostname or ""
    first_party = any(host == domain or host.endswith("." + domain)
                      for domain in ("baidu.com", "bdstatic.com", "bdimg.com", "baidustatic.com"))
    if (parts.scheme != "https" or not first_party or request.resource_type in ("image", "media", "font")
            or (request.resource_type == "document" and host != "tieba.baidu.com")):
        await route.abort()
    else:
        await route.continue_()


async def browser_page(kind, url):
    try:
        from playwright.async_api import Error, TimeoutError as BrowserTimeout, async_playwright
    except ImportError:
        raise TiebaError("这页需要浏览器渲染。请在 AstrBot 的运行环境安装插件依赖和 Chromium。") from None

    executable = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    proxy = getproxies().get("https")
    launch = {"executable_path": executable, "headless": True}
    if proxy and not proxy_bypass("tieba.baidu.com"):
        launch["proxy"] = {"server": proxy}
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(**launch)
            try:
                context = await browser.new_context(accept_downloads=False, service_workers="block")
                await context.route("**/*", filter_resources)
                page = await context.new_page()
                feeds = []

                def observe(response):
                    parts = urlsplit(response.url)
                    if (len(feeds) < 3 and response.ok and parts.hostname == "tieba.baidu.com"
                            and parts.path.rstrip("/").endswith("/page_pc")):
                        feeds.append(response)

                if kind == "forum":
                    page.on("response", observe)
                response = await page.goto(url, wait_until="domcontentloaded", timeout=13000)
                check_destination(kind, page.url, url)
                if response:
                    check_status(response.status)
                selector = FORUM_LINKS if kind == "forum" else ".pb-content-wrap, .l_post, .pb-comment-item"
                try:
                    await page.locator(selector).first.wait_for(state="attached", timeout=5500)
                    if kind == "thread":
                        replies = page.locator(".pb-comment-item .pb-rich-text, .pb-comment-item .pb-content-item, "
                                               ".l_post ~ .l_post .d_post_content")
                        if not await replies.count():
                            await page.mouse.wheel(0, 800)
                            await replies.first.wait_for(state="attached", timeout=3000)
                except BrowserTimeout:
                    pass
                cards = {}
                for feed in feeds:
                    size = feed.headers.get("content-length")
                    if size and size.isdigit() and int(size) > MAX_PAGE_BYTES:
                        continue
                    try:
                        raw = await feed.body()
                        if len(raw) <= MAX_PAGE_BYTES:
                            cards.update(rendered_feed(json.loads(raw)))
                    except (Error, ValueError, AttributeError, TypeError):
                        continue
                check_destination(kind, page.url, url)
                html = await page.content()
                if len(html.encode()) > MAX_PAGE_BYTES:
                    raise TiebaError("这页内容过大，请选择其他帖子。")
                return await asyncio.to_thread(parse_page, html, kind, url, cards)
            finally:
                await browser.close()
    except Error as exc:
        if "Executable doesn't exist" in str(exc) or "missing dependencies" in str(exc):
            raise TiebaError("这页需要 Chromium。请在 AstrBot 运行环境中安装浏览器和系统依赖。") from None
        raise TiebaError("浏览器未能打开贴吧页面，请检查服务器的网络和 Chromium 运行环境。") from None


class Reader:
    def __init__(self, logger=None):
        self.slot = asyncio.Semaphore(1)
        self.logger = logger or logging.getLogger(__name__)

    async def read(self, kind, target, start=1):
        began = monotonic()
        subject = "吧内列表" if kind == "forum" else "帖子"
        stage = "参数校验"
        partial = None
        try:
            if isinstance(start, float) and start.is_integer():
                start = int(start)
            if type(start) is not int or start < 1:
                raise TiebaError("起始位置须为从 1 开始的整数。")
            url = page_url(kind, target)
            parts = urlsplit(url)
            identifier = parse_qs(parts.query)["kw"][0] if kind == "forum" else parts.path.rsplit("/", 1)[-1]
            subject = f"{subject} {identifier}"
            stage = "等待读取"
            async with asyncio.timeout(35), self.slot:
                stage = "直接读取"
                html = await public_html(kind, url)
                page = await asyncio.to_thread(parse_page, html, kind, url)
                if page is None or (kind == "thread" and not page.replies):
                    partial = page
                    stage = "浏览器渲染"
                    page = await browser_page(kind, url)
                    if page is None:
                        raise TiebaError("页面没有显示可读取的帖子内容。")
                result = page.window(kind, start)
        except (TiebaError, TimeoutError, aiohttp.ClientError) as exc:
            if isinstance(exc, TiebaError):
                reason = str(exc)
            elif isinstance(exc, TimeoutError):
                reason = "读取贴吧超时，请稍后再试。"
            elif isinstance(exc, aiohttp.ClientHttpProxyError):
                reason = f"服务器的网络代理未能连接贴吧（HTTP {exc.status}）。"
            else:
                reason = "服务器未能连接贴吧，请检查网络。"
            self.logger.warning("贴吧｜%s｜%s｜%s｜%.2f 秒｜%s", subject, stage,
                                "仅取得正文" if partial else "读取失败", monotonic() - began, reason)
            if partial:
                result = partial.window(kind, start)
                result["reply_notice"] = "只读到了页面正文，回复未能加载。"
                return result
            if isinstance(exc, TiebaError):
                raise
            raise TiebaError(reason) from None
        key, unit = ("threads", "个帖子") if kind == "forum" else ("replies", "条回复")
        self.logger.info("贴吧｜%s｜%s｜返回 %d %s｜%.2f 秒", subject, stage,
                         len(result[key]), unit, monotonic() - began)
        return result
