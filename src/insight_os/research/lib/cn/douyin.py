"""Read Douyin video search results from TikHub or the first-party search page."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.client import HTTPException
from typing import Any, Callable

from insight_os.research.lib.config import get_config_value
from insight_os.research.lib.http import _ssl_context
from insight_os.research.lib.schema import CollectionStatus, ResearchQuery, SourceResult
from insight_os.research.lib.source_adapter import raw_items_to_result

from . import relevance

_TIKHUB_URL = "https://api.tikhub.io/api/v1/douyin/search/fetch_video_search_v1"
_MAX_JSON = 8 * 1024 * 1024


class _SearchFailure(Exception):
    """A user-facing status and message without response bodies or credentials."""

    def __init__(self, status: CollectionStatus, message: str):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The bearer token belongs exclusively to api.tikhub.io.
        return None


def _http_failure(code: int, provider: str) -> _SearchFailure:
    if code in (401, 403):
        action = "请检查 TikHub 密钥和接口权限。" if provider == "TikHub" else "请在抖音完成登录或验证。"
        return _SearchFailure("login_required", f"{provider} 拒绝访问（HTTP {code}）。{action}")
    if code == 429:
        return _SearchFailure("rate_limited", f"{provider} 限制了请求频率，请稍后再试。")
    if code == 402 and provider == "TikHub":
        return _SearchFailure("failed", "TikHub 提示账户余额或配额不足。")
    return _SearchFailure("failed", f"{provider} 搜索请求失败（HTTP {code}）。")


def _parse_aweme(aweme: dict[str, Any]) -> dict[str, Any] | None:
    video_id = str(aweme.get("aweme_id", ""))
    desc = aweme.get("desc")
    if not re.fullmatch(r"[0-9]{1,32}", video_id) or not isinstance(desc, str) or not desc.strip():
        return None
    author = aweme.get("author") or {}
    stats = aweme.get("statistics") or {}
    if not isinstance(author, dict) or not isinstance(stats, dict):
        return None
    try:
        stamp = int(aweme.get("create_time") or 0)
        published = datetime.fromtimestamp(stamp, timezone.utc).isoformat() if stamp > 0 else None
    except (OSError, OverflowError, ValueError, TypeError):
        published = None
    metrics = {"views": "play_count", "likes": "digg_count", "comments": "comment_count", "shares": "share_count"}
    tags = aweme.get("text_extra")
    tags = tags if isinstance(tags, list) else []
    return {
        "id": video_id,
        "text": desc.strip(),
        "url": f"https://www.douyin.com/video/{video_id}",
        "author_name": author.get("nickname") or "",
        "author_id": author.get("uid") or "",
        "date": published,
        "date_confidence": "high" if published else "low",
        "engagement": {key: stats[field] for key, field in metrics.items() if field in stats},
        "hashtags": [tag["hashtag_name"] for tag in tags if isinstance(tag, dict) and tag.get("hashtag_name")],
        "duration": aweme.get("duration") or 0,
    }


def _video_results(payload: Any, limit: int) -> tuple[list[dict[str, Any]], str | None]:
    if not isinstance(payload, dict):
        raise _SearchFailure("failed", "抖音返回的数据格式无法识别。")
    if str(payload.get("status_code")) != "0":
        message = str(payload.get("status_msg") or "")[:300]
        if any(word in message for word in ("登录", "验证", "验证码")):
            raise _SearchFailure("login_required", "抖音要求登录或完成验证。")
        if any(word in message for word in ("频繁", "频率", "限流")):
            raise _SearchFailure("rate_limited", "抖音限制了请求频率，请稍后再试。")
        raise _SearchFailure("failed", "抖音返回的搜索状态异常。")
    rows = payload.get("data")
    if not isinstance(rows, list) or (not rows and str(payload.get("has_more")) == "1"):
        raise _SearchFailure("failed", "抖音响应中缺少有效的搜索结果列表。")
    items = []
    seen: set[str] = set()
    invalid = False
    for row in rows:
        video = row.get("aweme_info") if isinstance(row, dict) else None
        item = _parse_aweme(video) if isinstance(video, dict) else None
        if not item:
            invalid = True
            continue
        if item["id"] not in seen:
            seen.add(item["id"])
            items.append(item)
        if len(items) >= limit:
            break
    if rows and not items:
        raise _SearchFailure("failed", "搜索返回了内容，但没有可核对的视频描述和链接。")
    return items, "部分搜索条目缺少视频描述或标识。" if invalid else None


def _request_json(req: urllib.request.Request | str, provider: str, timeout: int) -> Any:
    try:
        opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=_ssl_context()))
        with opener.open(req, timeout=timeout) as response:
            raw = response.read(_MAX_JSON + 1)
        if len(raw) > _MAX_JSON:
            raise _SearchFailure("failed", f"{provider} 响应超过单次读取上限。")
        return json.loads(raw)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise _http_failure(exc.code, provider) from None
    except (OSError, ValueError, HTTPException):
        raise _SearchFailure("failed", f"无法读取{provider}搜索响应，请检查网络和服务。") from None


def _search_via_tikhub(topic: str, limit: int, token: str) -> tuple[list[dict[str, Any]], str | None]:
    body = {"keyword": topic, "cursor": 0, "sort_type": "0", "content_type": "1", "search_id": "", "backtrace": ""}
    req = urllib.request.Request(
        _TIKHUB_URL, method="POST", data=json.dumps(body, ensure_ascii=False).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json"},
    )
    data = _request_json(req, "TikHub", timeout=30)
    if not isinstance(data, dict) or not isinstance(data.get("code"), int):
        raise _SearchFailure("failed", "TikHub 返回的数据格式无法识别。")
    if data["code"] != 200:
        raise _http_failure(data["code"], "TikHub")
    return _video_results(data.get("data"), limit)


def _search_via_public(topic: str, limit: int) -> tuple[list[dict[str, Any]], str | None]:
    # The legacy unauthenticated CLI fallback is used only when a browser cannot run.
    params = urllib.parse.urlencode({"keyword": topic, "count": min(limit, 20), "search_channel": "aweme_general"})
    url = "https://www.douyin.com/aweme/v1/web/general/search/single/?" + params
    data = _request_json(url, "抖音", timeout=12)
    return _video_results(data, limit)


def _search_result(
    query: ResearchQuery, provider: str, fetch: Callable[[], tuple[list[dict[str, Any]], str | None]],
) -> SourceResult:
    try:
        items, warning = fetch()
    except _SearchFailure as exc:
        return SourceResult(source="douyin", status=exc.status, error=str(exc))
    for item in items:
        text = item["text"]
        item["relevance"] = relevance.token_overlap_relevance(query.topic, text)
        item["why_relevant"] = f"抖音视频：{text[:50]}"
    items.sort(key=lambda item: item["relevance"], reverse=True)
    return raw_items_to_result(
        source="douyin", raw_items=items, module_path=__file__, engine_name=provider,
        limit=query.limit, error=warning,
    )


class DouyinSource:
    name = "douyin"

    def search_configured(self, query: ResearchQuery, *, api_key: str | None = None) -> SourceResult:
        """Fetch only the first TikHub page. No retries or fallback provider calls."""
        key = get_config_value("TIKHUB_API_KEY") if api_key is None else api_key
        if not key.strip():
            return SourceResult(source=self.name, status="not_configured", error="请配置 TikHub 提供的 TIKHUB_API_KEY。")
        return _search_result(query, "tikhub", lambda: _search_via_tikhub(query.topic, query.limit, key.strip()))

    def search_browser(self, query: ResearchQuery) -> SourceResult:
        """Read the first-party search page with an ephemeral browser context."""
        from .douyin_browser import read_search_page

        return _search_result(query, "douyin-browser", lambda: read_search_page(query.topic, query.limit))

    def _search_keyless(self, query: ResearchQuery) -> SourceResult:
        result = self.search_browser(query)
        if result.status != "not_configured":
            return result
        alternate = _search_result(query, "douyin-public", lambda: _search_via_public(query.topic, query.limit))
        if alternate.status in {"ok", "partial"}:
            detail = "浏览器组件未配置，已从抖音公开搜索取得部分结果。"
            if alternate.error:
                detail += alternate.error
            return SourceResult(source=self.name, items=alternate.items, status="partial", error=detail)
        return alternate

    def search(self, query: ResearchQuery) -> SourceResult:
        key = get_config_value("TIKHUB_API_KEY")
        if key:
            return self.search_configured(query, api_key=key)
        return self._search_keyless(query)


def search_douyin(topic: str, from_date: str, to_date: str, depth: str = "default", token: str | None = None) -> list[dict[str, Any]]:
    """Compatibility entry point for callers consuming raw video records."""
    limit = {"quick": 10, "default": 20, "deep": 40}.get(depth, 20)
    source = DouyinSource()
    query = ResearchQuery(topic, limit=limit, depth=depth)
    result = source.search_configured(query, api_key=token) if token else source._search_keyless(query)
    return [dict(item.provenance.raw["payload"]) for item in result.items]
