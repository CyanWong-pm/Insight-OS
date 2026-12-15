"""One daily live discovery search; admit only dated, source-confirmed product events."""
from __future__ import annotations

from datetime import datetime, timedelta
import fcntl
import json
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .codex_web_search import search_web
from .discovery import AI, _add_source, _base_candidate, _check, _identity, _write, product_url
from .source_reader import SourceReadError, fetch_original


NAME = "codex_live"
LABEL = "Codex 实时搜索"
_EVENT = re.compile(r"\b(?:introduc(?:e[ds]?|ing)|launch(?:ed|ing|es)?|releas(?:e[ds]?|ing)|"
                    r"announce(?:d|ment|s)?|now available|roll(?:ed|ing) out|new feature|changelog|show hn)\b"
                    r"|发布|推出|上线|更新|公测|开源", re.I)
_PRODUCT = re.compile(r"\b(?:agents?|agentic|Claude|Codex|DeepSeek|Qwen|MCP|Gemini)\b", re.I)


def _published(page):
    stamp = page.metadata.get("published_at")
    if not stamp:
        records = list(page.metadata.get("jsonld", []))
        for record in list(records):
            if isinstance(record, dict):
                graph = record.get("@graph")
                if isinstance(graph, list):
                    records.extend(graph)
        for record in records:
            if not isinstance(record, dict) or record.get("@type") not in ("Article", "NewsArticle", "BlogPosting", "TechArticle"):
                continue
            if (record.get("url") and _identity(str(record["url"])) == _identity(page.url)
                    or record.get("headline") and str(record["headline"]).casefold() in page.title.casefold()):
                stamp = record.get("datePublished")
                if stamp:
                    break
    try:
        value = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo else None


def _event(hit, page, start, end):
    name = hit.get("product_name", "").strip()
    website = product_url(hit.get("product_url", ""))
    if not name or not website or name.casefold() not in page.title.casefold():
        raise ValueError("原文标题未确认产品身份或缺少官网")
    published = _published(page)
    if not published or not start <= published <= end:
        raise ValueError("原页未提供可核对且位于本期窗口的发布时间")
    home, origin = urlsplit(website), urlsplit(page.url)
    linked = {_identity(url) for url in page.links if product_url(url)}
    # Do not accept an invented product deep link. For a company's bare
    # homepage, the article host itself is also a publisher identity signal.
    same_home = (home.path in {"", "/"} and home.hostname.removeprefix("www.") == origin.hostname.removeprefix("www.")
                 and home.hostname.removeprefix("www.") not in {"github.com", "producthunt.com", "news.ycombinator.com"})
    if not same_home and _identity(website) not in linked and _identity(website) != _identity(page.url):
        raise ValueError("原页未链接给定产品入口")
    original = " ".join(page.excerpt.split())
    if not (AI.search(original) or _PRODUCT.search(original)):
        raise ValueError("原文未确认 AI 产品关联")
    sentences = re.split(r"(?<=[.!?。！？])\s+", original)
    quote = " ".join(str(hit.get("snippet", "")).split()).strip()
    if not (len(quote) >= 20 and quote in original and name.casefold() in quote.casefold()):
        quote = next((s for s in sentences if name.casefold() in s.casefold() and _EVENT.search(s)), "")
    if not quote or not _EVENT.search(page.title + " " + quote):
        raise ValueError("原文中缺少对应产品的发布或更新说明")
    quote = quote[:900]
    stamp = published.isoformat()
    item = _base_candidate(name=name, website=website, tagline=quote, description=quote, url=page.url, source=NAME,
                           source_date=stamp, collected_at=page.fetched_at, external_id=page.url)
    item["source_event_type"] = "dated_product_announcement"
    item["source_coverage"][NAME] = True
    item["signals"].append({"source": NAME, "created_at": stamp, "collected_at": page.fetched_at,
                            "event_type": "dated_product_announcement", "url": page.url,
                            "metrics_scope": "原页在本时间窗发布了该产品的公告，不代表首次上线或产品热度。"})
    _add_source(item, url=page.url, title=page.title, excerpt=quote, kind="launch_record",
                fetched_at=page.fetched_at, source_date=stamp)
    return item


def discover_events(data_dir, start, end, *, cancelled, search=None, read=None, retry_failed=False):
    """Persist tool results before page reads. Retry a failed search at most once per edition."""
    day = end.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
    base = data_dir / "cache" / "product-discovery"
    base.mkdir(parents=True, exist_ok=True)
    cache = base / (day + ".json")
    with (base / (day + ".lock")).open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
        retry = False
        if state.get("status") == "failed" and state.get("calls", 1) < 2:
            last = state.get("reserved_at") or state.get("searched_at")
            retry = bool(retry_failed or (last and end - datetime.fromisoformat(last) >= timedelta(minutes=10)))
        if not state or retry:
            _check(cancelled)
            query = (f"new AI developer tool product announcements, official release posts after:{start.date()} "
                     f"before:{(end + timedelta(days=1)).date()}")
            history = [{k: state.get(k) for k in ("query", "searched_at", "error", "search_count", "timeout_stage")}] if retry else []
            state = {"query": query, "status": "failed", "error": "搜索中断，留存本期搜索记录。", "attempts": [], "candidates": [],
                     "reserved_at": end.isoformat(), "calls": 2 if retry else 1, "previous_failures": history}
            _write(data_dir, cache, state)
            response = (search or search_web)(query, purpose="查找近期有可核对原始公告的 AI 产品候选。",
                                               product_events=True, limit=4, timeout=90)
            state.update(status=response["status"], error=response.get("error", ""), results=response.get("results", []),
                         search_count=response.get("search_count", 0), searched_at=response.get("searched_at"),
                         timeout_stage=response.get("timeout_stage"))
            _write(data_dir, cache, state)
        checked = {row["url"] for row in state["attempts"]}
        for hit in state.get("results", [])[:4]:
            _check(cancelled)
            url = product_url(hit.get("url", ""), allow_platforms=True)
            if not url or url in checked:
                continue
            checked.add(url)
            attempt = {"url": url, "status": "rejected"}
            try:
                page = (read or fetch_original)(url, kind="discovery_event", timeout=8, cancelled=cancelled)
                item = _event(hit, page, start, end)
                state["candidates"].append(item)
                attempt.update(status="verified", item_id=item["id"], event_date=item["source_date"])
            except (ValueError, OSError, SourceReadError) as exc:
                _check(cancelled)
                attempt["reason"] = str(exc)[:240]
            state["attempts"].append(attempt)
            _write(data_dir, cache, state)
        leads = [item for item in state["candidates"] if start <= datetime.fromisoformat(item["source_date"]) <= end]
        return {**state, "candidates": leads}
