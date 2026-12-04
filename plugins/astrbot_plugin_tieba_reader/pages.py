"""Read the public forum listing and post floors served by Baidu Tieba."""
import json
import re
from copy import copy
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup


ORIGIN = "https://tieba.baidu.com"
THREAD_ID = re.compile(r"[1-9][0-9]{0,19}")
FORUM_LINKS = (
    "#thread_list a[href], .j_thread_list a.j_th_tit[href], .threadlist_title a[href], "
    ".feed-title a[href], a.feed-title[href], .thread-card a[href]"
)
FLOORS = ".pb-comment-item, .l_post"


class TiebaError(ValueError):
    pass


def page_url(kind, target):
    """Rebuild a canonical Tieba URL from the public identifier and page only."""
    if not isinstance(target, str) or not 1 <= len(target.strip()) <= 2048:
        raise TiebaError("请提供吧名、帖子编号或对应的贴吧链接。")
    target = target.strip()
    page = None
    if "://" in target or target.startswith("/"):
        try:
            parts = urlsplit(target)
            if parts.scheme not in ("http", "https") or parts.netloc.lower() != "tieba.baidu.com":
                raise ValueError
            query = parse_qs(parts.query)
            if kind == "forum" and parts.path.rstrip("/") == "/f":
                target = query["kw"][0].strip()
            elif kind == "thread" and (match := re.fullmatch(r"/p/([0-9]+)/?", parts.path)):
                target = match[1]
            else:
                raise ValueError
            if "pn" in query:
                raw_page = query["pn"][0]
                if not re.fullmatch(r"[0-9]{1,9}", raw_page):
                    raise ValueError
                page = int(raw_page)
        except (ValueError, KeyError):
            raise TiebaError("链接应指向 tieba.baidu.com 的吧首页或帖子。") from None
    if kind == "thread":
        if not THREAD_ID.fullmatch(target):
            raise TiebaError("请提供数字帖子编号或原帖链接。")
        return f"{ORIGIN}/p/{target}" + (f"?pn={page}" if page and page > 1 else "")
    if kind != "forum" or not 1 <= len(target) <= 80 or not target.isprintable():
        raise TiebaError("请提供有效吧名。")
    params = {"kw": target, "ie": "utf-8"}
    if page:
        params["pn"] = str(page)
    return f"{ORIGIN}/f?{urlencode(params)}"


def short(value, limit):
    value = " ".join(value.split())
    return value if len(value) <= limit else value[:limit - 1] + "…"


def content_text(node, limit):
    if node is None:
        return ""
    node = copy(node)
    for nested in node.select(".pb-comment-item, .pc-pb-comments-desc, .feed-ad-container, [hidden], script, style"):
        nested.decompose()
    for image in node.select("img"):
        image.replace_with(image.get("alt") or "[图片]")
    return short(node.get_text(" ", strip=True), limit)


def thread_link(url):
    try:
        return page_url("thread", urljoin(ORIGIN, url)).partition("?")[0]
    except TiebaError:
        return None


def next_link(soup, kind, url):
    current = urlsplit(url)
    params = parse_qs(current.query)
    for link in soup.select('a[href][rel~="next"], a.next[href], .l_pager a[href], .pagination a[href], .pager a[href]'):
        if ("next" not in link.get("rel", []) and "next" not in link.get("class", [])
                and not re.fullmatch(r"(?:下一页|下页)[\s>›»]*", link.get_text(strip=True))):
            continue
        try:
            candidate = page_url(kind, urljoin(url, link["href"]))
        except TiebaError:
            continue
        parts = urlsplit(candidate)
        other = parse_qs(parts.query)
        if (parts.path == current.path and params.get("kw") == other.get("kw")
                and int(other.get("pn", [0])[0]) > int(params.get("pn", [0])[0])):
            return candidate
    return None


@dataclass
class Page:
    url: str
    title: str
    body: str = ""
    threads: dict[str, str] = field(default_factory=dict)
    replies: list[dict] = field(default_factory=list)
    next_url: str | None = None

    def window(self, kind, start):
        result = {"ok": True, "url": self.url, "title": self.title}
        if kind == "forum":
            rows = [{"title": title, "url": url} for url, title in self.threads.items()]
            key, size = "threads", 10
        else:
            result["body"] = self.body or None
            rows = self.replies
            key, size = "replies", 7
            if not rows:
                result["reply_notice"] = "当前页面未显示可读取的文字回复。"
        result[key] = rows[start - 1:start - 1 + size]
        if start - 1 + size < len(rows):
            result["next_start"] = start + size
        if self.next_url:
            result["next_page_url"] = self.next_url
        return result


def forum_cards(entries):
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for key, component_name in (("feed", "feed_title"), ("frs_top_thread_card", "frs_top_thread")):
            wrapper = entry.get(key)
            if not isinstance(wrapper, dict):
                continue
            for component in wrapper.get("components") or []:
                card = component.get(component_name) if isinstance(component, dict) else None
                if isinstance(card, dict):
                    if key == "feed":
                        yield wrapper, card.get("data")
                    else:
                        yield card, card.get("title")


def rendered_feed(data):
    """Titles and destinations of the cards delivered to the current forum page."""
    if not isinstance(data, dict) or not isinstance(data.get("page_data"), dict):
        return {}
    threads = {}
    for card, parts in forum_cards(data["page_data"].get("feed_list") or []):
        words = [part.get("text_info") for part in parts or [] if isinstance(part, dict)]
        title = "".join(word["text"] for word in words if isinstance(word, dict) and isinstance(word.get("text"), str))
        tid = str(card.get("tid") or "")
        for info in card.get("log_info") or []:
            if THREAD_ID.fullmatch(tid):
                break
            if not isinstance(info, dict) or info.get("key") != "common_info_of_ubc_stat":
                continue
            value = info.get("value")
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    continue
            try:
                tid = str(value["base_info"]["ext"]["tid"])
            except (TypeError, KeyError):
                continue
        if title.strip() and THREAD_ID.fullmatch(tid):
            threads[f"{ORIGIN}/p/{tid}"] = short(title, 120)
    return threads


def parse_page(html, kind, url, cards=None):
    soup = BeautifulSoup(html, "html.parser")
    title = short(soup.title.get_text(strip=True), 180) if soup.title else ""
    if any(marker in title for marker in ("百度安全验证", "访问验证", "百度账号登录")):
        raise TiebaError("贴吧要求验证或登录，这一页还没读到。")
    page = Page(url, title, next_url=next_link(soup, kind, url))
    if kind == "forum":
        for link in soup.select(FORUM_LINKS):
            target = thread_link(link["href"])
            label = short(link.get("title") or link.get_text(" ", strip=True), 120)
            if target and label:
                page.threads.setdefault(target, label)
        page.threads.update(cards or {})
        return page if page.threads else None

    heading = soup.select_one(".pb-title, .core_title_txt")
    if heading:
        page.title = short(heading.get_text(" ", strip=True), 180)
    page.body = content_text(soup.select_one(".pb-content-wrap"), 1400)
    for post in soup.select(FLOORS):
        if post.select_one(".ad-content, .ad-title, .ad-pb-title-wrapper") or post.find_parent(class_="pb-comment-item"):
            continue
        old = "l_post" in post.get("class", [])
        block = post.select_one(".d_post_content" if old else ".pb-rich-text, .pb-content-item")
        floor = None
        if old:
            try:
                floor = int(json.loads(post.get("data-field", "{}"))["content"]["post_no"])
            except (ValueError, KeyError, TypeError):
                pass
        if floor is None:
            for mark in post.select(".tail-info, .floor, .floor-info"):
                match = re.fullmatch(r"([0-9]{1,9})\s*楼", mark.get_text(strip=True))
                if match:
                    floor = int(match[1])
                    break
        if floor == 1 and old:
            page.body = content_text(block, 1400)
        elif text := content_text(block, 240):
            reply = {"text": text}
            if floor is not None:
                reply["floor"] = floor
            page.replies.append(reply)
    return page if page.body or page.replies else None
