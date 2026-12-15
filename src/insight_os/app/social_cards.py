"""Bounded offline Chromium layout shared verbatim by preview and PNG exports.

Caller-provided resolvers are the sole asset authority; no browser network or
file loads are allowed. Final HTML is static and works with sandboxed iframes.
"""
from __future__ import annotations

from base64 import b64encode
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from html import escape
from importlib.metadata import version
from io import BytesIO
import json
from pathlib import Path
import threading
import time
from typing import Callable

from bs4 import BeautifulSoup

from .social_card_template import CSS, PAGINATE, TEMPLATE_VERSION, VERIFY

AssetResolver = Callable[[str], bytes]
MAX_HTML = 100_000
MAX_PAGES = 80
MAX_ASSETS = 24
MAX_ASSET_BYTES = 12 * 1024 * 1024
MAX_TOTAL_ASSET_BYTES = 32 * 1024 * 1024
_CACHE: OrderedDict[str, SocialLayout] = OrderedDict()
_LOCK = threading.RLock()


@dataclass(frozen=True)
class SocialLayout:
    document: str
    page_count: int
    fingerprint: str
    font_sha256: str
    browser_version: str
    input_sha256: str
    font_name: str

    @property
    def provenance(self) -> dict:
        return {"renderer": "playwright-chromium", "template_version": TEMPLATE_VERSION,
                "layout_sha256": self.fingerprint, "input_sha256": self.input_sha256,
                "font_sha256": self.font_sha256, "font_name": self.font_name,
                "browser_version": self.browser_version, "playwright_version": version("playwright"),
                "width": 1080, "height": 1440, "page_count": self.page_count,
                "note": "选定保存版本的HTML浏览器分页；与预览共享排版，非AI生图或产品截图"}


def _font_path() -> Path:
    for name in ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
                 "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                 "/System/Library/Fonts/STHeiti Light.ttc"):
        if Path(name).is_file():
            return Path(name)
    raise ValueError("卡片排版需要中文字体。请安装 Noto Sans CJK 后重试。")


@lru_cache(maxsize=8)
def _subset_font(path: str, mtime: int, characters: str) -> bytes:
    try:
        from fontTools import subset
        from fontTools.ttLib import TTFont
    except ImportError:
        raise ValueError("卡片排版缺少 fonttools；请安装项目依赖后重试。") from None
    font = TTFont(path, fontNumber=0, recalcTimestamp=False)
    cmap = font.getBestCmap()
    missing = [c for c in characters if not c.isspace() and ord(c) not in cmap and ord(c) not in {0x200d, 0xfe0f}]
    if missing:
        font.close()
        raise ValueError("卡片字体缺少字符：" + ''.join(missing[:12]) + "。请替换这些字符或安装覆盖它们的中文字体。")
    options = subset.Options()
    options.recalc_timestamp = False
    worker = subset.Subsetter(options=options)
    worker.populate(text=characters)
    worker.subset(font)
    out = BytesIO()
    font.save(out)
    font.close()
    return out.getvalue()


def _prepare(body_html: str, asset_resolver: AssetResolver | None) -> str:
    # Lazy import avoids exports -> publication_media -> social_cards cycle.
    from .exports import sanitize_html
    if len(body_html) > MAX_HTML:
        raise ValueError("当前内容过长，请拆成多篇再导出小红书图片（正文上限100000字符）。")
    soup = BeautifulSoup(sanitize_html(body_html), "html.parser")
    marker = soup.find("hr", id="publication-scope")
    if marker is not None:
        # Remove following siblings at every enclosing level, including nested
        # editor sections, without ever editing the complete saved article.
        current = marker
        while current is not soup:
            for sibling in list(current.next_siblings):
                sibling.extract()
            current = current.parent
        marker.decompose()
    if len(soup.find_all(True)) > 5000:
        raise ValueError("正文结构过于复杂，请拆分文章（最多5000个元素）。")
    images = soup.find_all("img")
    if len(images) > MAX_ASSETS:
        raise ValueError("单篇卡片最多支持24张已入库图片，请拆分文章。")
    total = 0
    resolved = {}
    for image in images:
        src = str(image.get("src") or "")
        if not src or asset_resolver is None or not src.startswith('/api/assets/') or '/' in src.removeprefix('/api/assets/') or '..' in src:
            raise ValueError("分页图片尚未入库或素材地址无效，请使用已保存的项目素材。")
        try:
            payload = resolved.setdefault(src, asset_resolver(src)) if src not in resolved else resolved[src]
        except (KeyError, OSError, ValueError):
            raise ValueError("分页图片缺失或校验失败，请重新保存项目素材后重试。") from None
        if not isinstance(payload, bytes) or len(payload) > MAX_ASSET_BYTES:
            raise ValueError("单张素材超过12MB或素材内容无效，请缩小图片。")
        total += len(payload)
        if total > MAX_TOTAL_ASSET_BYTES:
            raise ValueError("图片素材总量超过32MB，请缩小图片或拆分文章。")
        from PIL import Image
        try:
            with Image.open(BytesIO(payload)) as im:
                if im.format != 'PNG' or im.width * im.height > 24_000_000:
                    raise ValueError()
                im.verify()
        except Exception:
            raise ValueError("素材必须是有效的已入库PNG图片，且不超过2400万像素。") from None
        image['src'] = 'data:image/png;base64,' + b64encode(payload).decode('ascii')
        image.attrs.pop('width', None)
        image.attrs.pop('height', None)
    return str(soup)


def _document(title: str, font: bytes, cards: str = '') -> str:
    font_css = '@font-face{font-family:InsightCard;src:url(data:font/ttf;base64,' + b64encode(font).decode('ascii') + ') format("truetype");font-weight:400;font-display:block}'
    return '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=1080"><title>' + escape(title) + '</title><style>' + font_css + CSS + '</style></head><body><main>' + cards + '</main></body></html>'


@contextmanager
def _browser_page():
    try:
        from playwright.sync_api import sync_playwright, Error
    except ImportError:
        raise ValueError("卡片排版缺少 Playwright。请安装项目依赖，并运行 python -m playwright install chromium。") from None
    with sync_playwright() as runtime:
        try:
            browser = runtime.chromium.launch(headless=True, timeout=15_000)
        except Error:
            raise ValueError("卡片浏览器未安装或无法启动。请运行 .venv/bin/python -m playwright install chromium 后重试；本地运行环境需允许启动 Chromium。") from None
        try:
            context = browser.new_context(viewport={"width": 1080, "height": 1440}, device_scale_factor=1,
                                          offline=True, service_workers='block', locale='zh-CN', timezone_id='UTC')
            # Deny every request, including file:// and localhost. All approved
            # image/font bytes are inline data; links are never navigated.
            context.route('**/*', lambda route: route.abort('blockedbyclient'))
            page = context.new_page()
            page.set_default_timeout(15_000)
            yield page, browser.version
        except Error:
            raise ValueError("卡片浏览器排版失败或超时，请缩短内容、检查素材并重试。") from None
        finally:
            browser.close()


def _verify(page) -> None:
    results = page.evaluate(VERIFY)
    if not results or any(p['overflow'] or not p['images'] or (p['width'], p['height']) != (1080, 1440) for p in results):
        raise ValueError("卡片排版出现溢出或图片未加载，已停止导出，请简化内容后重试。")


def finalize_social_layout(title: str, body_html: str, *, asset_resolver: AssetResolver | None = None) -> SocialLayout:
    """Finalize static .card HTML; resolver accepts /api/assets/<name> only.

    Call from a synchronous worker/thread, not an asyncio event-loop thread.
    Every invocation validates asset bytes before checking the bounded LRU.
    """
    if len(title) > 300:
        raise ValueError("稿件标题过长，请缩短标题后导出图片（最多300字符）。")
    body = _prepare(body_html, asset_resolver)
    characters = ''.join(sorted(set(BeautifulSoup(body, 'html.parser').get_text() + title + '产品洞察依据公开资料整理，来源见配套稿件0123456789 /—•.')))
    font_path = _font_path()
    # Serialize layout work and cache access: no cross-thread Playwright handles,
    # duplicate render storms or concurrent mutable font subset operations.
    with _LOCK:
        font = _subset_font(str(font_path), font_path.stat().st_mtime_ns, characters)
        font_hash = sha256(font).hexdigest()
        key = sha256(json.dumps([TEMPLATE_VERSION, version('playwright'), CSS, PAGINATE, title, body, font_hash], ensure_ascii=False).encode()).hexdigest()
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
        with _browser_page() as (page, browser_version):
            page.set_content(_document(title, font), wait_until='load')
            page.evaluate("document.fonts.load('34px InsightCard').then(() => document.fonts.ready)")
            try:
                result = page.evaluate(PAGINATE, {"title": title, "body": body, "maxPages": MAX_PAGES, "budgetMs": 20_000})
            except Exception as error:
                # Only surface our own actionable pagination diagnostics; never
                # include browser stacks, local paths or untrusted HTML.
                message = str(error).splitlines()[0].removeprefix("Page.evaluate: Error: ")
                if message.startswith(("分页", "内容块", "稿件标题", "跨页表格")):
                    raise ValueError(message) from None
                raise
            page.evaluate("Promise.all([...document.images].map(i => i.decode()))")
            _verify(page)
        document = _document(title, font, result['html'])
        layout = SocialLayout(document, result['count'], sha256(document.encode()).hexdigest(), font_hash, browser_version, key, font_path.name)
        _CACHE[key] = layout
        while len(_CACHE) > 4 or (len(_CACHE) > 1 and sum(len(item.document) for item in _CACHE.values()) > 48 * 1024 * 1024):
            _CACHE.popitem(last=False)
        return layout


def render_layout_pngs(layout: SocialLayout, destination: Path) -> list[str]:
    """Screenshot the finalized preview HTML; never run a second pagination."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with _LOCK, _browser_page() as (page, browser_version):
        if browser_version != layout.browser_version:
            raise ValueError("卡片浏览器版本已变化，请刷新预览后重试导出。")
        page.set_content(layout.document, wait_until='load')
        page.evaluate("document.fonts.load('34px InsightCard').then(() => document.fonts.ready)")
        page.evaluate("Promise.all([...document.images].map(i => i.decode()))")
        _verify(page)
        files = []
        started = time.monotonic()
        for index, card in enumerate(page.locator('.card').all()):
            if time.monotonic() - started > 90:
                raise ValueError("图片导出超过90秒预算，请拆分文章后重试。")
            name = f'page-{index + 1:02d}.png'
            card.screenshot(path=str(destination / name), animations='disabled', timeout=15_000)
            files.append(name)
        return files
