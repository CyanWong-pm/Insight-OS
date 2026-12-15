"""Run a bounded, user-requested social search and expose public result fields."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit, urlunsplit

from insight_os.research.lib.cn.douyin import DouyinSource
from insight_os.research.lib.cn.xiaohongshu import XiaohongshuSource
from insight_os.research.lib.schema import ResearchQuery


def run_search(channel: str, keyword: str, config: dict[str, Any]) -> dict:
    query = ResearchQuery(keyword, limit=5, depth="quick")
    if channel == "xiaohongshu":
        result = XiaohongshuSource().search_configured(
            query, api_base=config.get("XIAOHONGSHU_API_BASE") or "",
            mcp_token=config.get("XIAOHONGSHU_MCP_TOKEN") or "",
        )
    elif channel == "douyin_browser":
        result = DouyinSource().search_browser(query)
    elif channel == "douyin_tikhub":
        result = DouyinSource().search_configured(query, api_key=config.get("TIKHUB_API_KEY") or "")
    else:
        raise ValueError("未知搜索渠道。")

    items = []
    platform = "xiaohongshu.com" if channel == "xiaohongshu" else "douyin.com"
    for item in result.items[:query.limit]:
        url = urlsplit(item.provenance.url)
        public_url = None
        if url.scheme == "https" and url.hostname in {platform, "www." + platform}:
            public_url = urlunsplit(("https", url.hostname, url.path, "", ""))
        payload = item.provenance.raw.get("payload") or {}
        items.append({
            "title": item.title, "summary": item.summary, "author": item.provenance.author,
            "published_at": item.provenance.published_at.isoformat() if item.provenance.published_at else None,
            "kind": payload.get("content_kind") if channel == "xiaohongshu" else "video",
            "url": public_url,
        })
    return {"channel": channel, "query": keyword, "status": result.status, "message": result.error,
            "cache_hit": result.cache_hit, "fetched_at": result.fetched_at, "items": items}
