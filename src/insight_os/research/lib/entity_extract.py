"""Entity extraction from initial search results for supplemental searches.

Pure rule-based, no LLM. Ported from
vendor/last30days-skill/skills/last30days/scripts/lib/entity_extract.py
(128 lines, verified) and adapted to work with both vendor dict payloads and
insight_os EvidenceItem objects.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Iterable, List, Union

# Handles that appear too frequently to be useful for targeted search.
# These are generic/platform accounts, not topic-specific voices.
# Ported verbatim from vendor.
GENERIC_HANDLES = {
    "elonmusk", "openai", "google", "microsoft", "apple", "meta",
    "github", "youtube", "x", "twitter", "reddit", "wikipedia",
    "nytimes", "washingtonpost", "cnn", "bbc", "reuters",
    "verified", "jack", "sundarpichai",
}

# Allowed X hashtag length. Vendor uses 2-30 char (entity_extract.py:88).
_HASHTAG_RE = re.compile(r"#(\w{2,30})")
# Allowed X mention length. X handles are 1-15 chars (entity_extract.py:69).
_MENTION_RE = re.compile(r"@(\w{1,15})")
# Subreddit cross-ref length. Vendor uses 2-30 char.
_SUBREF_RE = re.compile(r"r/(\w{2,30})")


ItemLike = Union[dict[str, Any], Any]  # Any = EvidenceItem (avoid import cycle)


def _coerce_field(item: ItemLike, *keys: str) -> str:
    """Read a string field from a dict OR an EvidenceItem (duck-typed)."""
    for key in keys:
        # Try attribute access (EvidenceItem / Provenance)
        value = getattr(item, key, None)
        if value:
            return str(value)
        # Try dict access (vendor payload)
        if isinstance(item, dict):
            value = item.get(key)
            if value:
                return str(value)
        # Try provenance.raw (insight-os extension; vendor stores subreddit
        # in top-level fields, insight-os's vendor normalize path doesn't,
        # so the test fixtures put it in raw)
        provenance = getattr(item, "provenance", None)
        raw = getattr(provenance, "raw", None) if provenance else None
        if isinstance(raw, dict) and raw.get(key):
            return str(raw[key])
    return ""


def _item_text(item: ItemLike) -> str:
    """Get the main text body of an item from either representation."""
    if isinstance(item, dict):
        for key in ("text", "body", "summary", "title", "content", "snippet", "desc"):
            value = item.get(key)
            if value:
                return str(value)
        return ""
    # EvidenceItem: prefer summary, fall back to title
    summary = getattr(item, "summary", None) or ""
    title = getattr(item, "title", None) or ""
    return f"{summary} {title}".strip()


def _item_subreddit(item: ItemLike) -> str:
    return _coerce_field(item, "subreddit", "container")


def _item_provenance_raw(item: ItemLike) -> dict[str, Any]:
    provenance = getattr(item, "provenance", None)
    raw = getattr(provenance, "raw", None) if provenance else None
    if isinstance(raw, dict):
        return raw
    if isinstance(item, dict):
        raw = item.get("raw")
        if isinstance(raw, dict):
            return raw
    return {}


def _item_comment_insights(item: ItemLike) -> list[Any]:
    raw = _item_provenance_raw(item)
    value = raw.get("comment_insights")
    if isinstance(value, list):
        return value
    if isinstance(item, dict):
        value = item.get("comment_insights")
        if isinstance(value, list):
            return value
    return []


def _item_top_comments(item: ItemLike) -> list[dict[str, Any]]:
    raw = _item_provenance_raw(item)
    value = raw.get("top_comments")
    if isinstance(value, list):
        return [c if isinstance(c, dict) else {"excerpt": str(c)} for c in value]
    if isinstance(item, dict):
        value = item.get("top_comments")
        if isinstance(value, list):
            return [c if isinstance(c, dict) else {"excerpt": str(c)} for c in value]
    return []


def extract_entities(
    reddit_items: Iterable[ItemLike],
    x_items: Iterable[ItemLike],
    *,
    max_handles: int = 5,
    max_hashtags: int = 3,
    max_subreddits: int = 5,
) -> dict[str, list[str]]:
    """Extract key entities from Phase 1 results for supplemental searches.

    Parses X results for @handles and #hashtags, Reddit results for subreddit
    names and cross-referenced communities.

    Args:
        reddit_items: Reddit items (vendor dicts OR EvidenceItem).
        x_items: X items (vendor dicts OR EvidenceItem).
        max_handles: Maximum handles to return
        max_hashtags: Maximum hashtags to return
        max_subreddits: Maximum subreddits to return

    Returns:
        Dict with keys: x_handles, x_hashtags, reddit_subreddits
    """
    handles = _extract_x_handles(x_items)
    hashtags = _extract_x_hashtags(x_items)
    subreddits = _extract_subreddits(reddit_items)

    return {
        "x_handles": handles[:max_handles],
        "x_hashtags": hashtags[:max_hashtags],
        "reddit_subreddits": subreddits[:max_subreddits],
    }


def _extract_x_handles(items: Iterable[ItemLike]) -> List[str]:
    handle_counts: Counter[str] = Counter()
    for item in items:
        # Author handle (vendor key: author_handle; insight-os: provenance.author)
        author = _coerce_field(item, "author_handle", "author").strip().lstrip("@").lower()
        if author and author not in GENERIC_HANDLES:
            handle_counts[author] += 1
        # @mentions in text
        for mention in _MENTION_RE.findall(_item_text(item)):
            ml = mention.lower()
            if ml not in GENERIC_HANDLES:
                handle_counts[ml] += 1
    return [h for h, _ in handle_counts.most_common()]


def _extract_x_hashtags(items: Iterable[ItemLike]) -> List[str]:
    hashtag_counts: Counter[str] = Counter()
    for item in items:
        for tag in _HASHTAG_RE.findall(_item_text(item)):
            hashtag_counts[tag.lower()] += 1
    return [f"#{t}" for t, _ in hashtag_counts.most_common()]


def _extract_subreddits(items: Iterable[ItemLike]) -> List[str]:
    sub_counts: Counter[str] = Counter()
    for item in items:
        sub = _item_subreddit(item).strip().removeprefix("r/")
        if sub:
            sub_counts[sub] += 1
        for insight in _item_comment_insights(item):
            for ref in _SUBREF_RE.findall(str(insight)):
                sub_counts[ref] += 1
        for comment in _item_top_comments(item):
            excerpt = comment.get("excerpt", "") if isinstance(comment, dict) else str(comment)
            for ref in _SUBREF_RE.findall(excerpt):
                sub_counts[ref] += 1
    return [sub for sub, _ in sub_counts.most_common()]


def extract_mentions(text: str) -> tuple[list[str], list[str]]:
    """Helper: pull @handles and #hashtags out of a single text blob.

    Useful when the caller already has a string (e.g. a topic expansion
    prompt) and wants to surface entities without iterating items.
    """
    handles = [m for m in _MENTION_RE.findall(text) if m.lower() not in GENERIC_HANDLES]
    hashtags = [f"#{t}" for t in _HASHTAG_RE.findall(text)]
    return handles, hashtags
