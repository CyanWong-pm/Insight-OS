"""Bounded Show HN product discovery over the existing keyless HTTP client."""
from __future__ import annotations

import html
import ipaddress
import re
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit

from insight_os.research.lib import http
from insight_os.research.lib.native.hackernews import _as_int, _parse_unix


class HackerNewsDiscoveryError(RuntimeError):
    pass


AI = re.compile(r"(?<![A-Za-z0-9])(?:AI|LLMs?|GPT(?:-\d+)?|ChatGPT|Claude|Codex|DeepSeek|Qwen)(?![A-Za-z0-9])|artificial intelligence|machine learning|generative|text.to.(?:image|video)|人工智能|大模型|智能体", re.I)
SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"
ITEM_URL = "https://hacker-news.firebaseio.com/v0/item/{id}.json"
HEADERS = {"Accept": "application/json", "User-Agent": "Insight-OS/1.0 (read-only Show HN product discovery)"}
MAX_PAGES = 2
PAGE_SIZE = 100
MAX_LEADS = 8
MAX_DETAIL_STORIES = 2
MAX_COMMENTS_PER_STORY = 2


def _plain(value: object, limit: int = 6000) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", str(value or ""))).split())[:limit]


def _check(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise HackerNewsDiscoveryError("Hacker News 采集已取消。")


def _id(value: object) -> str:
    text = str(value or "")
    return text if text.isdigit() and 0 < int(text) and len(text) <= 20 else ""


def _website(value: object) -> str:
    """Keep an explicit public product link; the app rechecks DNS before fetch."""
    text = str(value or "").strip()
    try:
        parsed = urlsplit(text)
        host = (parsed.hostname or "").rstrip(".").lower()
        if parsed.scheme not in {"https", "http"} or not host or parsed.username or parsed.password:
            return ""
        if parsed.port not in {None, 80, 443} or host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
            return ""
        try:
            if not ipaddress.ip_address(host).is_global:
                return ""
        except ValueError:
            pass
        if host in {"news.ycombinator.com", "hn.algolia.com"}:
            return ""
        return text
    except ValueError:
        return ""


def _source_error(exc: Exception, part: str) -> str:
    code = getattr(exc, "status_code", None)
    status = f"HTTP {code}" if isinstance(code, int) else type(exc).__name__
    return f"Hacker News {part}读取失败（{status}）；未用旧内容冒充本轮新线索。"


def _ai_product(title: str, body: str) -> bool:
    # Building an unrelated game with Claude does not make it an AI product.
    # Keep explicit AI capabilities and integrations (including agent hooks).
    title = re.sub(r"\bAI[- ](?:built|written|coded|developed)\b", "", title, flags=re.I)
    title = re.sub(r"\b(?:built|made|written|coded|developed)(?:\s+\w+){0,3}\s+(?:with|using|by)\s+(?:AI|LLMs?|Claude(?: Code)?|ChatGPT|Codex|GPT[-\w]*)", "", title, flags=re.I)
    if AI.search(title):
        return True
    if not AI.search(body):
        return False
    return bool(re.search(
        r"(?:AI|LLM)[ -](?:powered|native)|powered by (?:AI|LLMs?|Claude|GPT|DeepSeek|Qwen)|"
        r"(?:AI|LLM)[ -](?:assistant|agent|chatbot|copilot|tool|app|platform|gateway|proxy|inference)|"
        r"(?:Claude|Codex|ChatGPT|DeepSeek|Qwen).{0,35}(?:hooks?|MCP|API|integrat|plugins?|monitor|notifications?)|"
        r"\b(?:inference|embeddings?|retrieval[- ]augmented|fine[- ]tuning|model serving|model router)\b|"
        r"人工智能(?:助手|工具|应用)|智能体(?:工具|平台|工作流)", body, re.I))


class HackerNewsDiscoverySource:
    def __init__(self, config: dict | None = None):
        self.config = config or {}

    def search(self, *, window_start: datetime, window_end: datetime, cancelled: Callable[[], bool]) -> dict:
        if window_start.tzinfo is None or window_end.tzinfo is None or window_start >= window_end:
            raise HackerNewsDiscoveryError("Hacker News 需要带时区的有效采集时间窗。")
        start = window_start.astimezone(timezone.utc)
        end = window_end.astimezone(timezone.utc)
        fetched_at = datetime.now(timezone.utc).isoformat()
        limitations = [
            "只取窗口内 Show HN 里有明确 AI 线索和产品外链的样本，不含普通新闻；提交时间不等于产品首次上线。",
            "最多读取 200 条索引记录、返回 8 条线索，并为最多 2 条线索读取各 2 条评论；不是全部评论或独立用户评价。",
            "HN points/评论数是采集时的平台存量信号，不是产品质量、付费用户数或 48 小时增长。",
            "HN 不提供收费事实；商业模式、价格和免费额度仍需读取产品方公开网页，缺失则保留未知。",
        ]
        hits = []
        received = 0
        index_partial = False
        for page in range(MAX_PAGES):
            _check(cancelled)
            try:
                payload = http.get(SEARCH_URL, headers=HEADERS,
                    params={"tags": "show_hn", "numericFilters": f"created_at_i>={int(start.timestamp())},created_at_i<={int(end.timestamp())}",
                            "hitsPerPage": PAGE_SIZE, "page": page}, timeout=12, retries=1, max_429_retries=1)
                if not isinstance(payload.get("hits"), list):
                    raise HackerNewsDiscoveryError("Hacker News 索引未返回有效列表。")
            except Exception as exc:
                _check(cancelled)
                if not hits:
                    raise HackerNewsDiscoveryError(_source_error(exc, "Show HN 索引")) from None
                index_partial = True
                limitations.append(_source_error(exc, "后续索引页"))
                break
            rows = payload["hits"][:PAGE_SIZE]
            hits.extend(row for row in rows if isinstance(row, dict))
            received += len(rows)
            pages = _as_int(payload.get("nbPages")) or 1
            if page + 1 >= pages or len(rows) < PAGE_SIZE:
                break
            if page + 1 == MAX_PAGES:
                index_partial = True
                limitations.append("索引仍有后续页，当前请求预算未覆盖整个 48 小时窗口。")
        leads = []
        seen = set()
        authors = {}
        for hit in hits:
            story_id = _id(hit.get("objectID"))
            title = _plain(hit.get("title"), 500)
            body = _plain(hit.get("story_text"))
            published = _parse_unix(hit.get("created_at_i"))
            website = _website(hit.get("url"))
            if (not story_id or story_id in seen or not published or not start <= published <= end or not website
                    or not re.match(r"^Show HN(?:\s*[:：–—-]|\s+)", title, re.I) or not _ai_product(title, body)):
                continue
            if hit.get("_tags") and "show_hn" not in hit["_tags"]:
                continue
            seen.add(story_id)
            label = re.sub(r"^Show HN\s*[:：–—-]?\s*", "", title, flags=re.I)
            name = re.split(r"\s+[–—|]\s+|:\s+", label, maxsplit=1)[0][:100] or label[:100]
            hn_url = f"https://news.ycombinator.com/item?id={story_id}"
            signal = {"source": "hackernews", "created_at": published.isoformat(), "collected_at": fetched_at,
                "metrics_scope": "该 Show HN 帖子采集时的平台 points 与总评论数；不是独立用户数量或产品质量评分。"}
            for key, raw in (("points", hit.get("points")), ("comments", hit.get("num_comments"))):
                if (number := _as_int(raw)) is not None:
                    signal[key] = number
            lead = {"id": story_id, "name": name, "tagline": label, "description": body or label,
                "website": website, "url": hn_url, "published_at": published.isoformat(), "event_type": "show_hn_post",
                "signals": [signal], "sources": [{"title": title, "url": hn_url, "kind": "launch_record",
                    "excerpt": title + ("\n" + body if body else ""), "fetched_at": fetched_at}], "feedback": []}
            leads.append(lead)
            authors[story_id] = str(hit.get("author") or "")
        leads.sort(key=lambda lead: (-(lead["signals"][0].get("points") or 0), -(lead["signals"][0].get("comments") or 0), lead["id"]))
        leads = leads[:MAX_LEADS]
        removed = set()
        for lead in leads[:MAX_DETAIL_STORIES]:
            _check(cancelled)
            try:
                detail = http.get(ITEM_URL.format(id=lead["id"]), headers=HEADERS, timeout=10, retries=1, max_429_retries=1)
                if detail.get("deleted") or detail.get("dead"):
                    removed.add(lead["id"])
                    continue
                if detail.get("type") != "story":
                    raise HackerNewsDiscoveryError("HN 详情不是有效帖子。")
                body = _plain(detail.get("text"))
                if body:
                    lead["description"] = body
                    lead["sources"][0]["excerpt"] = _plain(detail.get("title"), 500) + "\n" + body
                author = str(detail.get("by") or authors[lead["id"]])
                for raw_id in (detail.get("kids") or [])[:MAX_COMMENTS_PER_STORY]:
                    comment_id = _id(raw_id)
                    if not comment_id:
                        continue
                    _check(cancelled)
                    try:
                        comment = http.get(ITEM_URL.format(id=comment_id), headers=HEADERS, timeout=10, retries=1, max_429_retries=1)
                        text = _plain(comment.get("text"), 1200)
                        if comment.get("type") != "comment" or comment.get("dead") or comment.get("deleted") or not text:
                            continue
                        is_op = bool(author and str(comment.get("by") or "") == author)
                        url = f"https://news.ycombinator.com/item?id={comment_id}"
                        lead["feedback"].append({"source": "hackernews", "url": url, "text": text, "kind": "community_comment",
                            "author_role": "submitter" if is_op else "unknown"})
                        lead["sources"].append({"title": "Show HN 提交者自述（身份未核验）" if is_op else "HN 评论（身份未核验）",
                            "url": url, "kind": "community_comment", "excerpt": text, "fetched_at": fetched_at})
                    except Exception as exc:
                        _check(cancelled)
                        index_partial = True
                        limitations.append(_source_error(exc, "评论"))
            except Exception as exc:
                _check(cancelled)
                index_partial = True
                limitations.append(_source_error(exc, "帖子详情"))
        return {"leads": [lead for lead in leads if lead["id"] not in removed], "received_count": received,
            "transport": "algolia_show_hn+official_hn_items", "limitations": list(dict.fromkeys(limitations)),
            "partial": index_partial}
