"""Bilingual intent hints for the research pipeline and source ranking."""

from __future__ import annotations

import re
import unicodedata
from typing import Literal, get_args

QueryType = Literal["product", "concept", "opinion", "how_to", "comparison", "breaking_news", "prediction"]
QUERY_TYPES: tuple[QueryType, ...] = get_args(QueryType)


def detect_query_type(topic: str) -> QueryType:
    """Recognize question forms and subject terms, defaulting to current events."""
    text = unicodedata.normalize("NFKC", topic).casefold()
    # Preserve boundaries for English names next to Chinese characters.
    words = re.findall(r"[a-z0-9]+", text)
    vocabulary = set(words)
    phrases = set(zip(words, words[1:]))

    if vocabulary & {"vs", "versus", "compare", "comparison", "differences"} or re.search(
        r"对比|差异|区别|哪个更|怎么选|两者比较", text
    ):
        return "comparison"
    if vocabulary & {"review", "reviews", "feedback", "worth", "opinions"} or (
        ("thoughts", "on") in phrases or re.search(r"口碑|实测|值得|好用吗|怎么样|评价", text)
    ):
        return "opinion"
    if phrases & {("how", "to"), ("how", "can"), ("how", "do")} or (
        vocabulary & {"setup", "walkthrough", "tutorial", "install", "deploy"}
        or re.search(r"如何|怎么|教程|实操|手把手|部署|安装", text)
    ):
        return "how_to"
    if vocabulary & {"forecast", "predict", "predictions", "outlook", "odds"} or re.search(
        r"会不会|预期|未来|趋势|预测|走向", text
    ):
        return "prediction"
    if vocabulary & {"pricing", "price", "prices", "buy", "alternative", "alternatives", "subscription"} or re.search(
        r"多少钱|报价|定价|价格|购买|平替|竞品|收费", text
    ):
        return "product"
    if vocabulary & {"explain", "meaning", "basics", "definition"} or (
        phrases & {("what", "is"), ("what", "are"), ("how", "does")}
        or re.search(r"是什么|什么是|原理|解释|含义|科普", text)
    ):
        return "concept"
    return "breaking_news"


# The first tuple lists primary sources. The second contains optional sources
# whose availability depends on the local setup. Order within a tuple breaks ties.
_SOURCES: dict[QueryType, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "product": (
        ("github", "arxiv", "hackernews", "reddit", "producthunt"),
        ("xiaohongshu", "douyin", "youtube", "x", "tiktok", "instagram", "pinterest", "web"),
    ),
    "concept": (
        ("arxiv", "github", "hackernews", "web", "reddit"),
        ("youtube",),
    ),
    "opinion": (
        ("x", "reddit", "hackernews", "threads", "bluesky"),
        ("xiaohongshu", "douyin", "youtube", "tiktok", "instagram", "pinterest"),
    ),
    "how_to": (
        ("github", "youtube", "reddit", "hackernews", "web"),
        ("xiaohongshu", "douyin", "tiktok", "instagram"),
    ),
    "comparison": (
        ("github", "arxiv", "hackernews", "reddit", "x", "web"),
        ("xiaohongshu", "douyin", "youtube", "tiktok", "instagram", "bluesky", "producthunt"),
    ),
    "breaking_news": (
        ("x", "reddit", "hackernews", "web", "polymarket"),
        ("douyin", "xiaohongshu", "youtube", "tiktok", "instagram", "threads", "bluesky", "pinterest", "digg", "producthunt"),
    ),
    "prediction": (
        ("polymarket", "web", "reddit", "hackernews", "x"),
        ("github", "arxiv"),
    ),
}

TIEBREAKER_BY_TYPE: dict[str, dict[str, int]] = {
    kind: {source: index for index, source in enumerate(primary + optional)}
    for kind, (primary, optional) in _SOURCES.items()
}

# Generic web results are less useful in searches focused on community sources.
WEBSEARCH_PENALTY_BY_TYPE: dict[str, int] = {
    kind: 0 if "web" in primary else 6 if "web" in optional else 12
    for kind, (primary, optional) in _SOURCES.items()
}


def source_tier(query_type: QueryType) -> dict[str, set[str]]:
    primary, optional = _SOURCES.get(query_type, _SOURCES["breaking_news"])
    return {"tier1": set(primary), "tier2": set(optional)}


def source_priority(source: str, query_type: QueryType) -> int:
    order = TIEBREAKER_BY_TYPE.get(query_type, TIEBREAKER_BY_TYPE["breaking_news"])
    return order.get(source, 999)


def is_source_enabled(source: str, query_type: QueryType, explicitly_requested: bool = False) -> bool:
    """Allow explicit overrides for other registered sources, including custom ones."""
    return explicitly_requested or source_priority(source, query_type) != 999
