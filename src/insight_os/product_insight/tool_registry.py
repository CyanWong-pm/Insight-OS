"""Tool registry: name -> (Anthropic tool schema, callable).

Roles declare which tools they may call (``Role.tools``). The RoleRunner
executes a ReAct loop: when the model emits a ``tool_use`` block, the runner
looks the tool up here, runs it, and feeds the result back. Each tool is a
thin wrapper over an existing Insight OS capability so the agent loop does
not duplicate collection logic.
"""

from __future__ import annotations

from typing import Any, Callable

from insight_os.product_insight.web_search import web_search


def _tool(schema: dict[str, Any], func: Callable[..., Any]) -> dict[str, Any]:
    return {"schema": schema, "call": func}


def _search_producthunt(query: str, days: int = 1, limit: int = 8) -> dict[str, Any]:
    """Return recent Product Hunt posts matching a query as candidate records."""
    from insight_os.research.lib.registry import create_default_registry
    from insight_os.research.lib.schema import ResearchQuery
    from insight_os.research.lib.pipeline import ResearchPipeline

    try:
        pipeline = ResearchPipeline(create_default_registry(), daily=True)
        run = pipeline.run(
            ResearchQuery(topic=query, days=days, limit=limit, sources=["producthunt"], query_type="product")
        )
    except Exception as exc:  # noqa: BLE001 - missing token/network must not kill the loop
        return {"error": str(exc), "posts": []}
    posts = []
    for item in run.items[:limit]:
        raw = item.provenance.raw or {}
        website = str(raw.get("website") or item.provenance.url or "")
        posts.append(
            {
                "name": item.title,
                "url": website,
                "tagline": str(raw.get("tagline") or ""),
                "votes": int(raw.get("votesCount") or 0),
                "comments": int(raw.get("commentsCount") or 0),
                "topics": [t.get("name", "") for t in raw.get("topics") or []],
            }
        )
    return {"posts": posts}


def _search_twitter(query: str, limit: int = 5) -> dict[str, Any]:
    """Twitter/X search; returns empty when no credentials are configured."""
    try:
        from insight_os.research.lib.intl.x import search_x  # type: ignore
    except Exception:
        return {"error": "twitter search unavailable (no adapter/credentials)", "posts": []}
    try:
        posts = search_x(query, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "posts": []}
    return {"posts": [{"text": p.get("text", ""), "url": p.get("url", "")} for p in posts]}


def _search_reddit(query: str, limit: int = 5) -> dict[str, Any]:
    """Reddit search; returns empty when the adapter is unavailable."""
    try:
        from insight_os.research.lib.intl.reddit import search_reddit_posts  # type: ignore
    except Exception:
        return {"error": "reddit search unavailable", "posts": []}
    try:
        posts = search_reddit_posts(query, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "posts": []}
    return {"posts": [{"title": p.get("title", ""), "url": p.get("url", "")} for p in posts]}


def _fetch_page(url: str) -> dict[str, Any]:
    """Return a public page's title and visible text (no screenshot)."""
    from insight_os.product_insight.capture import capture_public_page
    import tempfile
    from pathlib import Path

    try:
        with tempfile.TemporaryDirectory() as tmp:
            cap = capture_public_page(url, Path(tmp) / "page.png")
        return {"title": cap.title, "text": cap.visible_text[:4000], "url": url}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "url": url}


TOOLS: dict[str, dict[str, Any]] = {
    "web_search": _tool(
        {
            "name": "web_search",
            "description": "用 Bing 搜索公开网页，返回 [{title, url, snippet}]",
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
        lambda query: {"results": web_search(query, limit=6)},
    ),
    "search_producthunt": _tool(
        {
            "name": "search_producthunt",
            "description": "搜索 Product Hunt 上的产品候选，返回 [{name,url,tagline,votes,comments}]",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "days": {"type": "integer"},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
        lambda query, days=1, limit=8: _search_producthunt(query, days=days, limit=limit),
    ),
    "search_twitter": _tool(
        {
            "name": "search_twitter",
            "description": "搜索 Twitter/X 上关于某话题的讨论，返回 [{text,url}]",
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
        lambda query: _search_twitter(query),
    ),
    "search_reddit": _tool(
        {
            "name": "search_reddit",
            "description": "搜索 Reddit 上关于某话题的讨论，返回 [{title,url}]",
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
        lambda query: _search_reddit(query),
    ),
    "fetch_page": _tool(
        {
            "name": "fetch_page",
            "description": "抓取一个公开页面的标题和可见文本（不截图）",
            "input_schema": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
        lambda url: _fetch_page(url),
    ),
}


def tool_schemas(names: set[str]) -> list[dict[str, Any]]:
    """Return the Anthropic tool schemas for the given tool names."""
    return [TOOLS[name]["schema"] for name in sorted(names) if name in TOOLS]


def call_tool(name: str, arguments: dict[str, Any]) -> Any:
    """Invoke a registered tool by name with parsed arguments."""
    entry = TOOLS.get(name)
    if entry is None:
        raise ValueError(f"unknown tool: {name}")
    return entry["call"](**arguments)
