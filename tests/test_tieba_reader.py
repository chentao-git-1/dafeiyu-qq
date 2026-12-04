"""Read-only Tieba tools, public page boundaries and real browser rendering."""
import asyncio
import importlib.util
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import aiohttp

from astrbot_plugin_tieba_reader import reader
from astrbot_plugin_tieba_reader.main import TiebaReader
from astrbot_plugin_tieba_reader.pages import TiebaError, page_url, parse_page, rendered_feed


FORUM = page_url("forum", "天文")
POST = page_url("thread", "1234")
SHELL = '<html><meta charset="utf-8"><title>百度贴吧</title><main id="app"></main></html>'
MODERN = """
<h1 class="pb-title">月面速写</h1>
<div class="pb-content-wrap">我画了终结线旁的环形山。<img alt="素描"></div>
<div class="pb-comment-item"><span class="floor-info">2楼</span><div class="pb-content-item">阴影画得很清楚。</div></div>
<div class="pb-comment-item"><span class="ad-content">广告</span><div class="pb-content-item">广告文案</div></div>
"""


def legacy_floor(number, text):
    return (f"""<div class="l_post" data-field='{{"content":{{"post_no":{number}}}}}'>"""
            f'<div class="d_post_content">{text}</div></div>')


class Pages(unittest.TestCase):
    def test_targets_use_canonical_source_and_preserve_verified_pages(self):
        self.assertEqual(page_url("thread", POST + "?fr=share&pn=2#r"), POST + "?pn=2")
        self.assertEqual(page_url("forum", "A & B"), "https://tieba.baidu.com/f?kw=A+%26+B&ie=utf-8")
        self.assertEqual(page_url("forum", "贴吧"), page_url("forum", "https://tieba.baidu.com/f?kw=贴吧"))
        for value in ("https://tieba.baidu.com.example/p/1234", "https://user@tieba.baidu.com/p/1234",
                      "https://tieba.baidu.com:8080/p/1234", "file:///p/1234", "//127.0.0.1/p/1234",
                      "https://tieba.baidu.com/p/1234?pn=-2", FORUM):
            with self.subTest(value=value), self.assertRaises(TiebaError):
                page_url("thread", value)

    def test_results_keep_order_scope_and_continuations(self):
        entries = "".join(f'<div class="threadlist_title"><a href="/p/{1000+i}">话题{i}</a></div>' for i in range(12))
        html = (entries + '<div class="threadlist_title"><a href="https://elsewhere.example/p/1000">外链</a></div>'
                '<a href="/p/9876">其他吧的侧栏</a>'
                '<a class="next" href="/f?kw=别的吧&amp;pn=50">下一页</a>'
                '<a class="next" href="/f?kw=天文&amp;pn=50">下一页</a>')
        page = parse_page(html, "forum", FORUM)
        first = page.window("forum", 1)
        self.assertEqual(len(first["threads"]), 10)
        self.assertEqual(first["next_start"], 11)
        self.assertEqual(first["next_page_url"], FORUM + "&pn=50")
        remaining = page.window("forum", first["next_start"])
        self.assertEqual([t["title"] for t in remaining["threads"]], ["话题10", "话题11"])
        self.assertNotIn("next_start", remaining)

    def test_legacy_floors_not_invented_when_opening_later_pages(self):
        body = legacy_floor(1, "楼主正文") + "".join(legacy_floor(i, f"回复{i}") for i in range(3, 12))
        doc = parse_page(body, "thread", POST)
        first = doc.window("thread", 1)
        self.assertEqual(first["body"], "楼主正文")
        self.assertEqual(first["replies"][0], {"floor": 3, "text": "回复3"})
        self.assertEqual(doc.window("thread", first["next_start"])["replies"][-1]["floor"], 11)
        later = parse_page(legacy_floor(32, "新回复"), "thread", POST + "?pn=2").window("thread", 1)
        self.assertIsNone(later["body"])
        self.assertEqual(later["replies"], [{"floor": 32, "text": "新回复"}])

    def test_public_card_data_only_exposes_titles_and_destinations(self):
        info = {"key": "common_info_of_ubc_stat", "value": json.dumps({"base_info": {"ext": {"tid": "1234"}}})}
        feed = {"components": [{"feed_title": {"data": [{"text_info": {"text": "月面速写"}}]}}],
                "log_info": [{"key": "unused"}, info]}
        pinned = {"frs_top_thread_card": {"components": [{"frs_top_thread": {
            "tid": "2222", "title": [{"text_info": {"text": "观测指南"}}]}}]}}
        self.assertEqual(rendered_feed({"page_data": {"feed_list": [None, {"feed": {}}, pinned, {"feed": feed}]}}),
                         {page_url("thread", "2222"): "观测指南", POST: "月面速写"})


class Tools(unittest.IsolatedAsyncioTestCase):
    async def test_qq_agent_tools_can_pick_listed_post_then_read_replies(self):
        plugin = TiebaReader(None)
        listing = '<div class="threadlist_title"><a href="/p/1234">月面速写</a></div>'
        with patch.object(reader, "public_html", AsyncMock(side_effect=[listing, MODERN])) as fetch, \
             patch.object(reader, "browser_page", AsyncMock()) as render, \
             self.assertLogs(plugin.logger, level="INFO") as logs:
            topics = json.loads(await plugin.forum(None, "天文"))
            result = json.loads(await plugin.thread(None, topics["threads"][0]["url"] + "?fr=private-tag"))
            render.assert_not_awaited()
        self.assertEqual([call.args[1] for call in fetch.await_args_list], [FORUM, POST])
        self.assertEqual(result["url"], POST)
        self.assertIn("环形山", result["body"])
        self.assertEqual(result["replies"], [{"floor": 2, "text": "阴影画得很清楚。"}])
        self.assertEqual([r.levelname for r in logs.records], ["INFO", "INFO"])
        self.assertIn("天文｜直接读取｜返回 1 个帖子", logs.output[0])
        self.assertIn("帖子 1234｜直接读取｜返回 1 条回复", logs.output[1])
        self.assertRegex(logs.output[1], r"\d+\.\d{2} 秒$")
        for content in ("月面速写", "环形山", "阴影", "private-tag"):
            self.assertNotIn(content, "".join(logs.output))

    async def test_failed_page_never_becomes_a_successful_read(self):
        plugin = TiebaReader(None)
        with patch.object(reader, "public_html", AsyncMock(return_value="<title>百度安全验证</title>")), \
             patch.object(reader, "browser_page", AsyncMock()) as render:
            result = json.loads(await plugin.thread(None, "1234"))
            self.assertFalse(result["ok"])
            self.assertIn("验证", result["error"])
            render.assert_not_awaited()
        with patch.object(reader, "public_html", AsyncMock(side_effect=aiohttp.ClientConnectionError())):
            self.assertFalse(json.loads(await plugin.forum(None, "天文"))["ok"])
        with patch.object(reader, "public_html", AsyncMock()) as fetch:
            self.assertFalse(json.loads(await plugin.thread(None, "1234", start=-1))["ok"])
            self.assertFalse(json.loads(await plugin.thread(None, "https://example.org/p/1234"))["ok"])
            fetch.assert_not_awaited()

    async def test_keeps_confirmed_body_when_dynamic_replies_are_unavailable(self):
        client = reader.Reader()
        with patch.object(reader, "public_html", AsyncMock(return_value='<div class="pb-content-wrap">已经读到</div>')), \
             patch.object(reader, "browser_page", AsyncMock(side_effect=TiebaError("需要浏览器"))), \
             self.assertLogs(client.logger, level="INFO") as logs:
            result = await client.read("thread", POST)
        self.assertEqual(result["body"], "已经读到")
        self.assertEqual(result["replies"], [])
        self.assertIn("未能加载", result["reply_notice"])
        self.assertEqual([r.levelname for r in logs.records], ["WARNING"])
        self.assertIn("浏览器渲染｜仅取得正文", logs.output[0])
        self.assertIn("需要浏览器", logs.output[0])

    async def test_failed_request_logs_proxy_status_without_proxy_details(self):
        plugin = TiebaReader(None)
        error = aiohttp.ClientHttpProxyError(None, (), status=503, message="private-proxy-details")
        with patch.object(reader, "public_html", AsyncMock(side_effect=error)), \
             self.assertLogs(plugin.logger, level="INFO") as logs:
            result = json.loads(await plugin.forum(None, "天文"))
        self.assertFalse(result["ok"])
        self.assertEqual([r.levelname for r in logs.records], ["WARNING"])
        self.assertIn("直接读取｜读取失败", logs.output[0])
        self.assertIn("HTTP 503", logs.output[0])
        self.assertNotIn("private-proxy-details", logs.output[0])

    async def test_only_one_reader_at_a_time_and_cancel_releases_slot(self):
        entered, finish = asyncio.Event(), asyncio.Event()
        async def fetch(kind, url):
            entered.set()
            await finish.wait()
            return MODERN
        client = reader.Reader()
        with patch.object(reader, "public_html", AsyncMock(side_effect=fetch)) as request:
            first = asyncio.create_task(client.read("thread", POST))
            await entered.wait()
            second = asyncio.create_task(client.read("thread", POST))
            await asyncio.sleep(0)
            self.assertEqual(request.await_count, 1)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            finish.set()
            self.assertTrue((await second)["ok"])
            self.assertEqual(request.await_count, 2)

    @unittest.skipUnless(importlib.util.find_spec("playwright") and shutil.which("chromium"),
                         "requires Playwright and a local Chromium")
    async def test_real_chromium_reads_javascript_listing_and_delayed_replies(self):
        # The real browser renders local fixtures. Every request is fulfilled here.
        feed = {"tid": "1234", "components": [{"feed_title": {"data": [{"text_info": {"text": "月面速写"}}]}}]}
        async def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/c/f/frs/page_pc":
                await route.fulfill(json={"page_data": {"feed_list": [{"feed": feed}]}})
            elif path == "/f":
                js = """fetch('/c/f/frs/page_pc').then(r=>r.json()).then(()=>{
                    document.body.insertAdjacentHTML('beforeend','<div class="threadlist_title"><a href="#app">首页</a></div>');
                });"""
                await route.fulfill(content_type="text/html;charset=utf-8", body=SHELL + "<script>" + js + "</script>")
            elif path == "/p/1234":
                js = f"setTimeout(()=>document.querySelector('main').innerHTML={json.dumps(MODERN)}, 100);"
                await route.fulfill(content_type="text/html;charset=utf-8", body=SHELL + "<script>" + js + "</script>")
            else:
                await route.abort()
        plugin = TiebaReader(None)
        with patch.object(reader, "public_html", AsyncMock(return_value=SHELL)), \
             patch.object(reader, "filter_resources", serve), self.assertLogs(plugin.logger, level="INFO") as logs:
            listing = json.loads(await plugin.forum(None, "天文"))
            self.assertEqual(listing.get("threads"), [{"title": "月面速写", "url": POST}], listing)
            result = json.loads(await plugin.thread(None, listing["threads"][0]["url"]))
            self.assertIn("环形山", result.get("body", ""), result)
            self.assertEqual(result["replies"][0]["floor"], 2)
        self.assertEqual([r.levelname for r in logs.records], ["INFO", "INFO"])
        self.assertTrue(all("浏览器渲染" in line for line in logs.output))


if __name__ == "__main__":
    if len(sys.argv) > 1 and Path(sys.argv[1]).is_dir():
        sys.argv.pop(1)
    unittest.main()
