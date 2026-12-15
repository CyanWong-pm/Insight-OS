"""Read one first-party Douyin search page without modifying saved login state."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .douyin import _SearchFailure, _http_failure, _video_results

_COOKIE_PATH = Path.home() / ".config/last30days-cn/browser_cookies/douyin_cookies.json"
_SEARCH_PATHS = {"/aweme/v1/web/search/item", "/aweme/v1/web/general/search/single"}


def _read_cookies(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    try:
        with path.open("rb") as stream:
            value = stream.read(1024 * 1024 + 1)
        if len(value) > 1024 * 1024:
            raise ValueError
        cookies = json.loads(value)
        if not isinstance(cookies, list):
            raise ValueError
    except (ValueError, OSError):
        raise _SearchFailure("login_required", "保存的抖音登录信息无法读取，请重新登录。") from None
    return douyin_cookies(cookies)


def douyin_cookies(cookies: list) -> list[dict]:
    selected = []
    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        domain = str(cookie.get("domain", "")).lower().lstrip(".")
        if domain == "douyin.com" or domain.endswith(".douyin.com"):
            selected.append(cookie)
    return selected


def _matches_query(url: str, topic: str) -> bool:
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.hostname == "www.douyin.com"
            and parts.path.rstrip("/") in _SEARCH_PATHS and parse_qs(parts.query).get("keyword") == [topic])


# Restrict DOM fallback to the search results area. Recommended videos in sidebars
# and navigation links are not evidence for the search term.
_PAGE_STATE = r"""limit => {
    const visible = el => Boolean(el && el.getClientRects().length);
    const gate = [...document.querySelectorAll('dialog, [role="dialog"], [id*="captcha"], iframe[src*="captcha"], [data-e2e="login-mask"], [class*="login-mask"]')].find(visible);
    const gateText = gate?.innerText || '';
    const text = (document.body?.innerText || '').slice(0, 6000);
    if ((gate && /captcha/i.test(`${gate.id} ${gate.getAttribute('src') || ''}`)) ||
        /验证码|安全验证|登录后查看|扫码登录|请先登录/.test(gateText) ||
        /请完成下[列方]验证|完成验证后继续|登录后即可查看搜索结果|登录后可查看搜索结果/.test(text)) return {state:'gate'};
    const area = document.querySelector('[data-e2e="search-result"], [data-e2e="search-result-list"], #search-content-area');
    const cards = area ? Array.from(area.querySelectorAll('a[href*="/video/"]')) : [];
    const items = [];
    const seen = new Set();
    for (const link of cards) {
        if (!visible(link)) continue;
        const u = new URL(link.href, document.baseURI);
        const id = u.pathname.match(/^\/video\/(\d{1,32})\/?$/)?.[1];
        const title = (link.getAttribute('title') || link.innerText || link.querySelector('img')?.alt || '').trim();
        if (!id || u.hostname !== 'www.douyin.com' || !title || seen.has(id)) continue;
        seen.add(id);
        items.push({id, text:title.slice(0,1500), url:'https://www.douyin.com/video/'+id});
        if (items.length >= limit) break;
    }
    if (items.length) return {state:'items', items};
    if (/未找到相关(视频|结果|内容)|暂无相关(视频|结果|内容)|没有搜到相关(视频|结果|内容)/.test(area?.innerText || text)) return {state:'empty'};
    return {state:'pending'};
}"""


def _read_page(page, topic: str, limit: int) -> tuple[list[dict[str, Any]], str | None]:
    responses = []

    def capture(request):
        if _matches_query(request.url, topic):
            response = request.response()
            if response is not None:
                responses.append(response)

    page.on("requestfinished", capture)
    address = f"https://www.douyin.com/search/{quote(topic, safe='')}?type=video"
    nav = page.goto(address, wait_until="domcontentloaded", timeout=18000)
    if nav and nav.status >= 400:
        raise _http_failure(nav.status, "抖音")
    deadline = time.monotonic() + 9
    while True:
        location = urlsplit(page.url)
        host = location.hostname or ""
        if not (host == "douyin.com" or host.endswith(".douyin.com")):
            raise _SearchFailure("failed", "抖音搜索跳转到了站外页面。")
        state = page.evaluate(_PAGE_STATE, limit)
        if state["state"] == "gate" or re.search(r"/(?:login|verify|captcha)(?:[/#?]|$)", location.path):
            raise _SearchFailure("login_required", "抖音搜索页要求登录或完成验证，请更新浏览器登录状态。")
        if unquote(location.path).rstrip("/") != f"/search/{topic}".rstrip("/"):
            raise _SearchFailure("failed", "抖音页面未进入当前关键词的搜索结果。")
        while responses:
            response = responses.pop(0)
            if response.status >= 400:
                raise _http_failure(response.status, "抖音")
            try:
                payload = response.json()
            except Exception:
                continue  # A navigation/loading response may precede the results.
            return _video_results(payload, limit)
        if state["state"] == "empty":
            return [], None
        if state["state"] == "items":
            return state["items"], None
        if time.monotonic() >= deadline:
            raise _SearchFailure("failed", "抖音搜索页未返回可核对的视频或明确的零结果提示。请在抖音检查搜索页与登录状态。")
        page.wait_for_timeout(300)


def read_search_page(topic: str, limit: int) -> tuple[list[dict[str, Any]], str | None]:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        raise _SearchFailure("not_configured", "抖音浏览器搜索需要安装 Playwright 和 Chromium。") from None
    cookies = _read_cookies(_COOKIE_PATH)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, timeout=10000)
            try:
                context = browser.new_context(locale="zh-CN", timezone_id="Asia/Shanghai")
                if cookies:
                    try:
                        context.add_cookies(cookies)
                    except Error:
                        raise _SearchFailure("login_required", "保存的抖音登录信息无效，请重新登录。") from None
                return _read_page(context.new_page(), topic, limit)
            finally:
                browser.close()
    except Error as exc:
        if "Executable doesn't exist" in str(exc):
            raise _SearchFailure("not_configured", "抖音浏览器搜索需要安装 Chromium。") from None
        raise _SearchFailure("failed", "抖音搜索页未能打开，请检查浏览器、网络连接或稍后再试。") from None
