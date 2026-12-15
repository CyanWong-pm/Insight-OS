from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone

from insight_os.research.lib.schema import Engagement, EvidenceItem, SubScores


@dataclass(frozen=True)
class ScoreWeights:
    relevance: float = 0.35
    recency: float = 0.20
    engagement: float = 0.30
    authority: float = 0.10
    provenance: float = 0.05


DEFAULT_WEIGHTS = ScoreWeights()


def recency_score(
    published_at: datetime | None,
    now: datetime | None = None,
    window_days: int = 30,
    date_confidence: str = "low",
) -> float:
    if not published_at:
        # Give undated items a conservative score based on timestamp reliability.
        return 5.0 + 15.0 * {"low": 0, "med": 1, "high": 2}.get(date_confidence, 0)
    now = now or datetime.now(timezone.utc)
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=timezone.utc)
    age_days = max((now - published_at).total_seconds() / 86400, 0)
    return max(0.0, 100.0 * (1.0 - min(age_days, window_days) / window_days))


def blend_score(
    relevance: float,
    recency: float,
    engagement: float,
    authority: float = 50.0,
    provenance: float = 50.0,
    weights: ScoreWeights = DEFAULT_WEIGHTS,
) -> float:
    return (
        weights.relevance * relevance
        + weights.recency * recency
        + weights.engagement * engagement
        + weights.authority * authority
        + weights.provenance * provenance
    )


# Per-query-type weight overrides. Higher engagement for opinion, higher
# authority for product, higher recency for breaking_news, etc.
# These are mild adjustments; the scoring formula stays the same.
QUERY_TYPE_WEIGHTS: dict[str, ScoreWeights] = {
    "product":        ScoreWeights(relevance=0.45, recency=0.10, engagement=0.15, authority=0.25, provenance=0.05),
    "concept":        ScoreWeights(relevance=0.50, recency=0.10, engagement=0.10, authority=0.25, provenance=0.05),
    "opinion":        ScoreWeights(relevance=0.30, recency=0.15, engagement=0.40, authority=0.10, provenance=0.05),
    "how_to":         ScoreWeights(relevance=0.40, recency=0.10, engagement=0.20, authority=0.25, provenance=0.05),
    "comparison":     ScoreWeights(relevance=0.45, recency=0.10, engagement=0.20, authority=0.20, provenance=0.05),
    "breaking_news":  ScoreWeights(relevance=0.30, recency=0.40, engagement=0.20, authority=0.05, provenance=0.05),
    "prediction":     ScoreWeights(relevance=0.35, recency=0.20, engagement=0.20, authority=0.20, provenance=0.05),
}


def weights_for_query_type(query_type: str) -> ScoreWeights:
    """Resolve a query type to ScoreWeights. Unknown/auto → DEFAULT_WEIGHTS."""
    return QUERY_TYPE_WEIGHTS.get(query_type, DEFAULT_WEIGHTS)


def engagement_score(source: str, engagement: Engagement) -> float:
    source = source.lower()
    metrics = engagement.to_dict()
    if not metrics:
        return 35.0

    if source == "github":
        raw = (
            math.log1p(max(engagement.stars or 0, 0)) * 60
            + math.log1p(max(engagement.forks or 0, 0)) * 25
            + math.log1p(max(engagement.open_issues or 0, 0)) * 15
        )
        return min(100.0, raw)
    if source == "arxiv":
        return min(100.0, 40.0 + (engagement.authors or 0) * 4.0 + (engagement.categories or 0) * 3.0)
    if source in {"xiaohongshu", "xhs"}:
        raw = (
            math.log1p(max(engagement.likes or 0, 0)) * 35
            + math.log1p(max(engagement.collects or 0, 0)) * 30
            + math.log1p(max(engagement.num_comments or 0, 0)) * 25
            + math.log1p(max(engagement.shares or 0, 0)) * 10
        ) / 4
        return min(100.0, raw)
    if source == "douyin":
        raw = (
            math.log1p(max(engagement.likes or 0, 0)) * 35
            + math.log1p(max(engagement.num_comments or 0, 0)) * 30
            + math.log1p(max(engagement.shares or 0, 0)) * 20
            + math.log1p(max((engagement.views or 0) / 1000, 0)) * 15
        ) / 4
        return min(100.0, raw)
    if source in {"youtube", "tiktok", "instagram", "threads", "reddit", "hackernews", "producthunt"}:
        raw = sum(math.log1p(max(float(value), 0.0)) for value in metrics.values()) * 12
        return min(100.0, raw)
    return min(100.0, sum(math.log1p(max(float(value), 0.0)) for value in metrics.values()) * 10)


def source_authority_score(source: str) -> float:
    return {
        "arxiv": 88.0,
        "github": 82.0,
        "perplexity": 75.0,
        "hackernews": 76.0,
        "x": 70.0,
        "youtube": 70.0,
        "reddit": 72.0,
        "bluesky": 65.0,
        "threads": 62.0,
        "xiaohongshu": 62.0,
        "douyin": 60.0,
        "polymarket": 58.0,
        "producthunt": 64.0,
        "web": 50.0,
        "tiktok": 55.0,
        "instagram": 55.0,
        "digg": 45.0,
        "pinterest": 45.0,
    }.get(source.lower(), 55.0)


def provenance_quality_score(item: EvidenceItem) -> float:
    score = 20.0
    if item.provenance.url:
        score += 35.0
    if item.provenance.external_id:
        score += 15.0
    if item.provenance.published_at:
        score += 15.0
    if item.provenance.author:
        score += 10.0
    if item.provenance.raw:
        score += 5.0
    return min(100.0, score)


def rescore_item(item: EvidenceItem, window_days: int = 30, weights: ScoreWeights | None = None) -> EvidenceItem:
    weights = weights or DEFAULT_WEIGHTS
    relevance = max(0.0, min(100.0, item.relevance * 100 if item.relevance <= 1 else item.relevance))
    recency = recency_score(
        item.provenance.published_at,
        window_days=window_days,
        date_confidence=item.provenance.date_confidence,
    )
    engagement = engagement_score(item.source, item.engagement)
    authority = source_authority_score(item.source)
    provenance = provenance_quality_score(item)
    item.subscores = SubScores(
        relevance=relevance,
        recency=recency,
        engagement=engagement,
        authority=authority,
        provenance=provenance,
    )
    item.score = round(blend_score(relevance, recency, engagement, authority, provenance, weights=weights), 2)
    return item


def score_github_repository(
    *,
    stars: int | None,
    forks: int | None,
    open_issues: int | None,
    pushed_at: datetime | None,
    query_relevance: float = 75.0,
) -> float:
    engagement_raw = (
        math.log1p(max(stars or 0, 0)) * 60
        + math.log1p(max(forks or 0, 0)) * 25
        + math.log1p(max(open_issues or 0, 0)) * 15
    )
    engagement = min(100.0, engagement_raw)
    return round(blend_score(query_relevance, recency_score(pushed_at), engagement, 82.0, 95.0), 2)


def score_arxiv_paper(
    *,
    published_at: datetime | None,
    author_count: int,
    category_count: int,
    query_relevance: float = 80.0,
) -> float:
    engagement = min(100.0, 40.0 + author_count * 4.0 + category_count * 3.0)
    return round(blend_score(query_relevance, recency_score(published_at), engagement, 88.0, 95.0), 2)


def score_product_insight(item: EvidenceItem) -> float:
    """Score a ProductHunt item for "deep insight worthiness" (0-100).

    Composite of four weighted signals: traction (votes/comments/reviews),
    recency (featured freshness), information richness (enough material to
    deep-dive), and review quality. Sets ``item.score`` and writes the
    breakdown into ``item.signals["insight"]``.
    """
    raw = item.provenance.raw or {}
    votes = _to_number(raw.get("votes_count") if raw.get("votes_count") is not None else item.engagement.score)
    comments = _to_number(
        raw.get("comments_count") if raw.get("comments_count") is not None else item.engagement.num_comments
    )
    reviews = _to_number(raw.get("reviews_count"))
    rating = _to_number(raw.get("reviews_rating"))
    daily_rank = _to_int_value(raw.get("daily_rank"))

    # Traction: log-scaled engagement blend + daily-rank bonus.
    traction = min(
        100.0,
        math.log1p(max(votes, 0.0)) * 18.0
        + math.log1p(max(comments, 0.0)) * 12.0
        + math.log1p(max(reviews, 0.0)) * 10.0,
    )
    if daily_rank is not None and 1 <= daily_rank <= 10:
        traction = min(100.0, traction + (11 - daily_rank) * 1.5)

    # Recency: how freshly featured, over a 1-day window.
    recency = recency_score(
        item.provenance.published_at,
        window_days=1,
        date_confidence=item.provenance.date_confidence,
    )

    # Richness: is there enough material to actually deep-dive?
    description = str(raw.get("description") or "").strip()
    topics = raw.get("topics") or []
    makers = raw.get("makers") or []
    top_comments = raw.get("comments") or []
    richness = 30.0
    if description:
        richness += 20.0
    if topics:
        richness += 15.0
    if makers:
        richness += 15.0
    if top_comments:
        richness += 20.0
    if len(description) > 200:
        richness += 10.0
    richness = min(100.0, richness)

    # Review quality: rating (0-5) blended with review volume; neutral when absent.
    if rating > 0:
        review = (rating / 5.0) * 70.0 + min(30.0, math.log1p(max(reviews, 0.0)) * 6.0)
    elif reviews > 0:
        review = min(100.0, 40.0 + math.log1p(max(reviews, 0.0)) * 15.0)
    else:
        review = 50.0

    reasons: list[str] = []
    if votes:
        reasons.append(f"{_format_count(votes)} votes")
    if comments:
        reasons.append(f"{_format_count(comments)} comments")
    if daily_rank is not None:
        reasons.append(f"daily rank #{daily_rank}")
    if reviews:
        rating_text = f"{rating:g}" if rating > 0 else "?"
        reasons.append(f"rating {rating_text} ({_format_count(reviews)} reviews)")
    if topics:
        topic_names = [str(t.get("name") or t.get("slug")) for t in topics[:3] if isinstance(t, dict)]
        if topic_names:
            reasons.append(f"{len(topics)} topics: {', '.join(topic_names)}")

    item.signals = dict(item.signals or {})
    item.signals["insight"] = {
        "traction": round(traction, 2),
        "recency": round(recency, 2),
        "richness": round(richness, 2),
        "review": round(review, 2),
        "reasons": reasons,
    }
    score = round(
        min(100.0, 0.35 * traction + 0.25 * recency + 0.20 * richness + 0.20 * review),
        2,
    )
    item.score = score
    return score


def _to_number(value: object) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _to_int_value(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _format_count(value: float) -> str:
    if value >= 1000:
        return f"{value / 1000:.1f}k"
    return str(int(value))
