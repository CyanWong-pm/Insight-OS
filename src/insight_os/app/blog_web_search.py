"""Recover a missing publisher article using links from a live web search."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from . import daily_sources


def publisher(item):
    url = item.get("url", "")
    return next((blog for blog in daily_sources.BLOGS
                 if daily_sources._url(url, blog.feed, blog.host) and urlsplit(url).path.startswith(blog.path)), None)


def reserve(store, item_id, manual):
    # Shared by the background worker, CLI and explicit reading requests. Never wait for search
    # while holding the SQLite transaction. A process crash consumes only this day's allowance.
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    with store.connection(write=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS daily_blog_search_attempts (
            day TEXT NOT NULL, item_id TEXT NOT NULL, PRIMARY KEY(day,item_id))""")
        if not manual and db.execute("SELECT count(*) FROM daily_blog_search_attempts WHERE day=?", (day,)).fetchone()[0] >= 3:
            return False
        inserted = db.execute("INSERT OR IGNORE INTO daily_blog_search_attempts VALUES (?,?)", (day, item_id)).rowcount
        return bool(inserted or manual)


def _published_date(soup):
    for selector, attr in (('meta[property="article:published_time"],meta[itemprop="datePublished"]', "content"),
                           ('time[datetime]', "datetime")):
        element = soup.select_one(selector)
        if element:
            stamp = daily_sources._date(element.get(attr))
            if stamp:
                return stamp.date()
    for block in soup.select('script[type="application/ld+json"]'):
        raw = block.string or ""
        match = re.search(r'"datePublished"\s*:\s*"([^"]+)"', raw)
        if match and (stamp := daily_sources._date(match[1])):
            return stamp.date()
    # Some publishers place the article date next to the headline without machine-readable markup.
    for region in soup.select("article header, main header, .article-meta, time"):
        match = re.search(r"\b([A-Z][a-z]{2,8} \d{1,2}, 20\d{2})\b", region.get_text(" ", strip=True))
        if match:
            for fmt in ("%b %d, %Y", "%B %d, %Y"):
                try:
                    return datetime.strptime(match[1], fmt).date()
                except ValueError:
                    continue
    return None


def _same_article(item, html, url):
    soup = BeautifulSoup(html, "html.parser")
    def normalize(s):
        return " ".join(re.findall(r"\w+", s.casefold()))
    wanted = normalize(item["title"])
    headings = [h.get_text(" ", strip=True) for h in soup.select("h1")]
    if not wanted or not any(normalize(h) == wanted for h in headings):
        return False
    published = daily_sources._date(item.get("published_at"))
    found = _published_date(soup)
    if found and published:
        return found == published.date()
    # At the exact URL identified by the dated official feed, the article identity is already
    # established. An alternate URL must supply its own matching publication date.
    return bool(published and urlsplit(url)._replace(query="", fragment="").geturl().rstrip("/")
                == urlsplit(item["url"])._replace(query="", fragment="").geturl().rstrip("/"))


def recover(item, previous, reason, *, fetch, search, extract, render=None):
    source = publisher(item)
    if not source:
        return [], {}
    domains = (source.host, "blog.google") if source.host == "deepmind.google" else (source.host,)
    query = f'{item["title"]} — {source.name} official original article'
    snapshot = "".join(b.get("text", "") for b in (previous or {}).get("blocks", []))
    prior_text = snapshot or item.get("content") or item.get("summary") or ""
    trace = {"provider": "codex_live", "status": "failed", "query": query, "searched_at": datetime.now(timezone.utc).isoformat(),
             "original_url": item["url"], "original_status": reason, "previous_scope": (previous or {}).get("scope", "excerpt"),
             "previous_chars": len(prior_text), "results": []}
    try:
        response = search(query, allowed_domains=domains, purpose="查找这篇同名文章的官方正文页面，保留原始网页链接。", limit=3)
    except (OSError, ValueError, RuntimeError) as exc:
        trace["error"] = f"搜索调用未完成（{type(exc).__name__}）"
        return [], trace
    trace["searched_at"] = response.get("searched_at") or trace["searched_at"]
    trace["search_count"] = response.get("search_count", 0)
    trace["status"] = response["status"]
    if response["status"] != "ok":
        trace["error"] = response.get("error") or "没有找到可核对的官方原文"
        return [], trace
    rows = response.get("results", [])
    # A different official route is more helpful when the original feed link has just timed out.
    candidates = sorted(rows, key=lambda r: r.get("url", "").rstrip("/") == item["url"].rstrip("/"))
    seen = set()
    render_used = False
    for row in candidates[:3]:
        url = row.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            continue
        url = next((approved for domain in domains if (approved := daily_sources._url(url, item["url"], domain))), "")
        if not url or url in seen:
            continue
        seen.add(url)
        attempt = {"url": url}
        trace["results"].append(attempt)
        resolved = url
        def verified_blocks(html):
            if not _same_article(item, html, url):
                attempt["status"] = "标题或发布日期未能核对"
                return []
            blocks = extract(html, resolved, expected_title=item["title"])
            if not blocks:
                attempt["status"] = "未取得可识别的文章正文"
            return blocks

        try:
            if fetch is daily_sources._fetch:
                data, resolved = daily_sources._fetch_with_url(url)
            else:
                data = fetch(url)
            blocks = verified_blocks(data.decode("utf-8", errors="replace"))
        except (OSError, ValueError, daily_sources.SourceError, daily_sources.httpx.RequestError) as exc:
            attempt["status"] = daily_sources._error(exc)
            blocks = []
            if fetch is daily_sources._fetch and not re.search(r"HTTP (?:401|403|429)", attempt["status"]):
                from .runtime import host_proxy_environment
                proxies = host_proxy_environment()
                if any(k.lower() in {"https_proxy", "all_proxy"} for k in proxies):
                    attempt["original_fetch_error"] = attempt["status"]
                    try:
                        data, resolved = daily_sources._fetch_with_url(url, host_proxies=proxies)
                        blocks = verified_blocks(data.decode("utf-8", errors="replace"))
                    except (OSError, ValueError, ImportError, daily_sources.SourceError, daily_sources.httpx.RequestError) as retry:
                        attempt["status"] = daily_sources._error(retry)
        if not blocks and render and not render_used and not re.search(r"HTTP (?:401|403|429)", attempt.get("status", "")):
            render_used = True
            try:
                blocks = verified_blocks(render(url))
            except Exception as exc:
                attempt["render_error"] = type(exc).__name__
        if not blocks:
            continue
        attempt["status"] = "已核对"
        paragraphs = [b["text"] for b in blocks if b["kind"] in {"paragraph", "list_item", "quote"}]
        excerpt = next((p for p in paragraphs if len(p) > 60 and p not in prior_text), paragraphs[0] if paragraphs else "")
        trace.update(status="verified", title=item["title"], url=resolved, block_count=len(blocks),
                     body_chars=sum(len(b["text"]) for b in blocks), excerpt=excerpt[:460])
        return blocks, trace
    trace.update(status="unverified", error="搜索已完成，候选页面没有通过同篇原文与正文核验")
    return [], trace
