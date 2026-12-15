"""5-signal annotation per item, ported from vendor/last30days-skill/.../lib/signals.py.

The 5 signals are:
  - local_relevance: 0-1, token-overlap relevance (vendor: relevance.token_overlap_relevance)
  - freshness:       0-100, recency score with mode-aware adjustment
  - engagement_score: 0-100, normalized per-source weighted engagement
  - source_quality:  0-1, editorial signal-to-noise
  - local_rank_score: composite of the above, used for intra-source ranking

The output is stored on `EvidenceItem.signals` (a dict) and ALSO mapped
into `EvidenceItem.subscores` for backward compatibility with render /
diagnose / JSON consumers that read subscores.

Note: this module coexists with `scoring.py::rescore_item`. The two produce
slightly different but consistent outputs. rescore_item stays as the
postprocess entry point; signals.annotate_stream is the more explicit
research-orchestration layer that runs *before* rescore, populating the
5 signals.
"""

from __future__ import annotations

import math
import re
from typing import Any

from insight_os.research.lib.scoring import (
    recency_score as _insight_recency_score,
    source_authority_score as _insight_authority_score,
)
from insight_os.research.lib.schema import EvidenceItem, SubScores

# Editorial signal-to-noise scores, ported verbatim from vendor
# signals.py:11-23.
SOURCE_QUALITY: dict[str, float] = {
    "xiaohongshu": 0.7,
    "hackernews": 0.8,
    "youtube": 0.85,
    "digg": 0.85,
    "reddit": 0.6,
    "x": 0.68,
    "bluesky": 0.66,
    "truthsocial": 0.6,
    "polymarket": 0.5,
    "instagram": 0.58,
    "tiktok": 0.58,
}

_DEFAULT_QUALITY = 0.6

# Per-source engagement weights, ported verbatim from vendor signals.py:92-100.
# These are (engagement_field_name, weight) tuples.
ENGAGEMENT_WEIGHTS: dict[str, list[tuple[str, float]]] = {
    "x":            [("likes", 0.55), ("reposts", 0.25), ("replies", 0.15), ("quotes", 0.05)],
    "instagram":    [("views", 0.50), ("likes", 0.30), ("comments", 0.20)],
    "hackernews":   [("points", 0.55), ("comments", 0.45)],
    "bluesky":      [("likes", 0.40), ("reposts", 0.30), ("replies", 0.20), ("quotes", 0.10)],
    "truthsocial":  [("likes", 0.45), ("reposts", 0.30), ("replies", 0.25)],
    "polymarket":   [("volume", 0.60), ("liquidity", 0.40)],
    "digg":         [("postCount", 0.40), ("uniqueAuthors", 0.30), ("rank_score", 0.30)],
}

# Top-comment slot (signals.py:81-85, 110-140)
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def source_quality(source: str) -> float:
    return SOURCE_QUALITY.get(source, _DEFAULT_QUALITY)


def _log1p_safe(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return 0.0
    if numeric <= 0:
        return 0.0
    return math.log1p(numeric)


def _tokenize(text: str) -> set[str]:
    return set(t.lower() for t in _TOKEN_RE.findall(text or ""))


def local_relevance(item: EvidenceItem, ranking_query: str = "") -> float:
    """Token-overlap relevance in [0, 1].

    Vendor uses a richer implementation (relevance.py::token_overlap_relevance)
    that includes phrase bonuses and CJK stopwords. We use a faithful but
    simpler version: Jaccard of query tokens vs item text tokens.
    """
    query_tokens = _tokenize(ranking_query or "")
    if not query_tokens:
        return 0.5  # no query → neutral relevance
    item_text = " ".join([item.title or "", item.summary or ""])
    item_tokens = _tokenize(item_text)
    if not item_tokens:
        return 0.0
    intersection = query_tokens & item_tokens
    union = query_tokens | item_tokens
    return len(intersection) / len(union) if union else 0.0


def freshness(item: EvidenceItem, freshness_mode: str = "balanced_recent") -> int:
    """Mode-aware freshness in [0, 100].

    - strict_recent:  raw recency score (penalizes old material)
    - balanced_recent: 0.8 * recency + 10 (default)
    - evergreen_ok:   0.6 * recency + 40 (allows older material)
    """
    raw = _insight_recency_score(
        item.provenance.published_at,
        date_confidence=item.provenance.date_confidence,
    )
    if freshness_mode == "strict_recent":
        return int(round(raw))
    if freshness_mode == "evergreen_ok":
        return int(round(raw * 0.6 + 40))
    return int(round(raw * 0.8 + 10))


def _top_comment_score(item: EvidenceItem) -> float:
    raw = getattr(item.provenance, "raw", None)
    if not isinstance(raw, dict):
        return 0.0
    comments = raw.get("top_comments") or []
    if not comments or not isinstance(comments, list) or not isinstance(comments[0], dict):
        return 0.0
    return _log1p_safe(comments[0].get("score"))


def _weighted_engagement(item: EvidenceItem, weights: list[tuple[str, float]]) -> float | None:
    # Map vendor's engagement field names onto insight-os's Engagement dataclass.
    # "comments" → num_comments; "score" → likes; etc.
    field_aliases = {
        "comments": "num_comments",
        "score":    "likes",
    }
    values: list[tuple[float, float]] = []
    for field, weight in weights:
        attr = field_aliases.get(field, field)
        # Use to_dict() to get only non-None values, then look up the (possibly
        # aliased) attribute. This avoids the hasattr check on Engagement
        # dataclass (which always returns True for declared fields).
        raw_value = getattr(item.engagement, attr, None)
        values.append((_log1p_safe(raw_value), weight))
    if not any(v for v, _ in values):
        return None
    return sum(v * w for v, w in values)


def _reddit_engagement(item: EvidenceItem) -> float | None:
    score = _log1p_safe(item.engagement.likes or 0)
    comments = _log1p_safe(item.engagement.num_comments or 0)
    ratio = float(getattr(item.engagement, "upvote_ratio", 0.0) or 0.0)
    top_comment = _top_comment_score(item)
    if not any([score, comments, ratio, top_comment]):
        return None
    return (0.50 * score) + (0.35 * comments) + (0.05 * (ratio * 10.0)) + (0.10 * top_comment)


def _youtube_engagement(item: EvidenceItem) -> float | None:
    views = _log1p_safe(item.engagement.views or 0)
    likes = _log1p_safe(item.engagement.likes or 0)
    comments = _log1p_safe(item.engagement.num_comments or 0)
    top_comment = _top_comment_score(item)
    if not any([views, likes, comments, top_comment]):
        return None
    return (0.45 * views) + (0.32 * likes) + (0.13 * comments) + (0.10 * top_comment)


def _tiktok_engagement(item: EvidenceItem) -> float | None:
    views = _log1p_safe(item.engagement.views or 0)
    likes = _log1p_safe(item.engagement.likes or 0)
    comments = _log1p_safe(item.engagement.num_comments or 0)
    top_comment = _top_comment_score(item)
    if not any([views, likes, comments, top_comment]):
        return None
    return (0.45 * views) + (0.27 * likes) + (0.18 * comments) + (0.10 * top_comment)


def _generic_engagement(item: EvidenceItem) -> float | None:
    metrics = item.engagement.to_dict()
    values: list[float] = []
    for v in metrics.values():
        if v is None:
            continue
        logged = _log1p_safe(v)
        if logged > 0:
            values.append(logged)
    if not values:
        return None
    return sum(values) / len(values)


def engagement_raw(item: EvidenceItem) -> float | None:
    """Raw per-source engagement (log-space average), or None if no metrics."""
    if item.source == "reddit":
        return _reddit_engagement(item)
    if item.source == "youtube":
        return _youtube_engagement(item)
    if item.source == "tiktok":
        return _tiktok_engagement(item)
    weights = ENGAGEMENT_WEIGHTS.get(item.source)
    if weights:
        return _weighted_engagement(item, weights)
    return _generic_engagement(item)


def normalize_to_100(values: list[float | None]) -> list[int | None]:
    """Scale measured engagement within a source. A tied group is neutral."""
    observations = {value for value in values if value is not None and math.isfinite(value)}
    if len(observations) < 2:
        return [50] * len(values)

    baseline = min(observations)
    span = max(observations) - baseline
    scores = {value: round(100 * (value - baseline) / span) for value in observations}
    return [scores.get(value) if value is not None else None for value in values]


def _annotate_one(item: EvidenceItem, ranking_query: str, freshness_mode: str) -> dict[str, Any]:
    rel = local_relevance(item, ranking_query)
    fresh = freshness(item, freshness_mode)
    raw_eng = engagement_raw(item)
    qual = source_quality(item.source)
    # Composite (vendor signals.py uses 0.65*rel + 0.25*fresh + 0.10*eng; we
    # keep the same shape but map to 0-100 scale).
    if raw_eng is not None:
        composite = 0.65 * (rel * 100) + 0.25 * fresh + 0.10 * min(raw_eng * 25, 100)
    else:
        composite = 0.65 * (rel * 100) + 0.25 * fresh
    return {
        "local_relevance": round(rel, 4),
        "freshness": int(fresh),
        "engagement_raw": round(raw_eng, 4) if raw_eng is not None else None,
        "source_quality": qual,
        "local_rank_score": round(composite, 2),
    }


def annotate_stream(
    items: list[EvidenceItem],
    ranking_query: str = "",
    freshness_mode: str = "balanced_recent",
) -> list[EvidenceItem]:
    """Annotate a list of items with the 5 signals, and write them back to
    each item's `signals` field. Also maps into `subscores` for backward
    compat with the postprocess / render path.

    Returns the same list (mutated in place).
    """
    if not items:
        return items

    # Compute raw engagement per source, tracking each item's index.
    per_source: dict[str, list[tuple[int, float | None]]] = {}
    for idx, item in enumerate(items):
        per_source.setdefault(item.source, []).append((idx, engagement_raw(item)))

    # Per-source min-max normalize engagement_raw → 0-100.
    by_source_score: dict[int, int] = {}
    for _source, pairs in per_source.items():
        raws = [r for _, r in pairs]
        normalized = normalize_to_100(raws)
        for (idx, raw), score in zip(pairs, normalized):
            by_source_score[idx] = score if score is not None else 0

    for idx, item in enumerate(items):
        signals = _annotate_one(item, ranking_query, freshness_mode)
        signals["engagement_score"] = by_source_score.get(idx, 0)
        signals.pop("engagement_raw", None)

        # Mirror to subscores (backward compat with render).
        item.subscores = SubScores(
            relevance=signals["local_relevance"] * 100,
            recency=signals["freshness"],
            engagement=signals["engagement_score"],
            authority=_insight_authority_score(item.source),
            provenance=min(100.0, 20.0 + 80.0 * signals["source_quality"]),
        )
        item.signals = signals

    return items
