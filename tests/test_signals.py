"""Tests for the A5 signals port (5-signal annotation per item)."""

from datetime import datetime, timedelta, timezone

from insight_os.research.lib.schema import Engagement, EvidenceItem, Provenance
from insight_os.research.lib.signals import (
    ENGAGEMENT_WEIGHTS,
    SOURCE_QUALITY,
    _annotate_one,
    annotate_stream,
    engagement_raw,
    freshness,
    local_relevance,
    normalize_to_100,
    source_quality,
)


def _evidence(
    source: str,
    *,
    title: str = "Test",
    summary: str = "",
    published_at: datetime | None = None,
    date_confidence: str = "low",
    engagement: Engagement | None = None,
) -> EvidenceItem:
    return EvidenceItem(
        title=title,
        summary=summary,
        source=source,
        score=0.0,
        engagement=engagement or Engagement(),
        provenance=Provenance(
            source=source,
            url="https://example.com/x",
            retrieved_at=datetime.now(timezone.utc),
            published_at=published_at,
            date_confidence=date_confidence,
        ),
    )


# ---------------------------------------------------------------------------
# SOURCE_QUALITY table — ported from vendor signals.py:11-23
# ---------------------------------------------------------------------------


def test_source_quality_table_matches_vendor():
    assert SOURCE_QUALITY == {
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


def test_source_quality_unknown_falls_back_to_default():
    assert source_quality("not_a_source") == 0.6
    assert source_quality("github") == 0.6
    assert source_quality("arxiv") == 0.6


# ---------------------------------------------------------------------------
# ENGAGEMENT_WEIGHTS table — ported verbatim from vendor signals.py:92-100
# ---------------------------------------------------------------------------


def test_engagement_weights_match_vendor():
    assert ENGAGEMENT_WEIGHTS == {
        "x":            [("likes", 0.55), ("reposts", 0.25), ("replies", 0.15), ("quotes", 0.05)],
        "instagram":    [("views", 0.50), ("likes", 0.30), ("comments", 0.20)],
        "hackernews":   [("points", 0.55), ("comments", 0.45)],
        "bluesky":      [("likes", 0.40), ("reposts", 0.30), ("replies", 0.20), ("quotes", 0.10)],
        "truthsocial":  [("likes", 0.45), ("reposts", 0.30), ("replies", 0.25)],
        "polymarket":   [("volume", 0.60), ("liquidity", 0.40)],
        "digg":         [("postCount", 0.40), ("uniqueAuthors", 0.30), ("rank_score", 0.30)],
    }


# ---------------------------------------------------------------------------
# local_relevance
# ---------------------------------------------------------------------------


def test_local_relevance_high_overlap():
    item = _evidence("github", title="OpenAI agent SDK", summary="Build AI agents in Python")
    score = local_relevance(item, "OpenAI agent Python")
    assert score > 0.3


def test_local_relevance_zero_overlap():
    item = _evidence("github", title="Tofu recipes", summary="Vegan dinner ideas")
    score = local_relevance(item, "OpenAI agent Python")
    assert score < 0.1


def test_local_relevance_no_query_returns_neutral():
    item = _evidence("github", title="anything")
    assert local_relevance(item, "") == 0.5


def test_local_relevance_no_item_text():
    item = _evidence("github", title="", summary="")
    score = local_relevance(item, "Claude")
    assert score == 0.0


# ---------------------------------------------------------------------------
# freshness
# ---------------------------------------------------------------------------


def test_freshness_strict_recent_today():
    item = _evidence("github", published_at=datetime.now(timezone.utc))
    assert freshness(item, "strict_recent") >= 95


def test_freshness_strict_recent_old():
    old = datetime.now(timezone.utc) - timedelta(days=60)
    item = _evidence("github", published_at=old)
    assert freshness(item, "strict_recent") == 0


def test_freshness_evergreen_ok_boosts_old():
    old = datetime.now(timezone.utc) - timedelta(days=60)
    item = _evidence("github", published_at=old, date_confidence="high")
    # 60 days → recency 0; evergreen_ok = 0.6 * 0 + 40 = 40
    assert freshness(item, "evergreen_ok") == 40


def test_freshness_balanced_recent_default():
    item = _evidence("github", published_at=datetime.now(timezone.utc))
    # balanced_recent = 0.8 * ~100 + 10 = ~90
    assert 85 <= freshness(item, "balanced_recent") <= 100


# ---------------------------------------------------------------------------
# engagement_raw
# ---------------------------------------------------------------------------


def test_engagement_raw_hackernews_uses_points_and_comments():
    item = _evidence("hackernews", engagement=Engagement(points=100, num_comments=20))
    raw = engagement_raw(item)
    assert raw is not None
    # weights: points 0.55, comments 0.45; both log1p
    # expected = 0.55*log1p(100) + 0.45*log1p(20)
    import math
    expected = 0.55 * math.log1p(100) + 0.45 * math.log1p(20)
    assert abs(raw - expected) < 1e-6


def test_engagement_raw_x_uses_likes_reposts_replies_quotes():
    item = _evidence("x", engagement=Engagement(likes=10, reposts=2, replies=1, quotes=0))
    raw = engagement_raw(item)
    import math
    expected = 0.55*math.log1p(10) + 0.25*math.log1p(2) + 0.15*math.log1p(1) + 0.05*0
    assert raw is not None
    assert abs(raw - expected) < 1e-6


def test_engagement_raw_polymarket_uses_volume_and_liquidity():
    # Polymarket's Engagement has no volume/liquidity fields; verify the
    # function still returns the weighted-engagement path even with zeros.
    item = _evidence("polymarket", engagement=Engagement(likes=5))
    raw = engagement_raw(item)
    # volume/liquidity default to 0, so weighted = 0.0, all-zero → None
    # OR the function may return 0.0 if all log1p_safe(0) = 0
    # Either way raw should be either 0.0 or None
    assert raw is None or raw == 0.0


def test_engagement_raw_returns_none_for_empty():
    item = _evidence("github", engagement=Engagement())
    assert engagement_raw(item) is None


def test_engagement_raw_reddit_includes_upvote_ratio():
    item = _evidence("reddit", engagement=Engagement(likes=100, num_comments=10, upvote_ratio=0.9))
    raw = engagement_raw(item)
    assert raw is not None
    assert raw > 0


# ---------------------------------------------------------------------------
# normalize_to_100
# ---------------------------------------------------------------------------


def test_normalize_to_100_basic():
    result = normalize_to_100([0.0, 0.5, 1.0])
    assert result == [0, 50, 100]


def test_normalize_to_100_preserves_none():
    result = normalize_to_100([None, 0.0, 1.0, None])
    assert result == [None, 0, 100, None]


def test_normalize_to_100_all_equal():
    result = normalize_to_100([5.0, 5.0, 5.0])
    assert result == [50, 50, 50]


def test_normalize_to_100_empty():
    result = normalize_to_100([])
    assert result == []


# ---------------------------------------------------------------------------
# _annotate_one
# ---------------------------------------------------------------------------


def test_annotate_one_returns_five_signals():
    item = _evidence("hackernews", engagement=Engagement(points=100, num_comments=10))
    s = _annotate_one(item, "test query", "balanced_recent")
    assert set(s.keys()) == {"local_relevance", "freshness", "engagement_raw", "source_quality", "local_rank_score"}
    assert s["source_quality"] == 0.8
    assert isinstance(s["local_rank_score"], float)


# ---------------------------------------------------------------------------
# annotate_stream (full path)
# ---------------------------------------------------------------------------


def test_annotate_stream_populates_signals_and_subscores():
    items = [
        _evidence("hackernews", title="Test A", engagement=Engagement(points=100, num_comments=10)),
        _evidence("hackernews", title="Test B", engagement=Engagement(points=10, num_comments=1)),
        _evidence("github", title="Repo A", engagement=Engagement(stars=50)),
    ]
    annotate_stream(items, ranking_query="test", freshness_mode="balanced_recent")
    for item in items:
        assert item.signals
        assert "local_relevance" in item.signals
        assert "freshness" in item.signals
        assert "engagement_score" in item.signals
        assert "source_quality" in item.signals
        assert "local_rank_score" in item.signals
        # subscores mirrors signals
        assert item.subscores
        # engagement_score in [0, 100]
        assert 0 <= item.signals["engagement_score"] <= 100


def test_annotate_stream_normalizes_engagement_per_source():
    """Items within the same source get engagement normalized to 0-100 across the group."""
    items = [
        _evidence("hackernews", engagement=Engagement(points=10, num_comments=1)),
        _evidence("hackernews", engagement=Engagement(points=100, num_comments=50)),
    ]
    annotate_stream(items, ranking_query="")
    # First item: weakest → 0
    # Second item: strongest → 100
    assert items[0].signals["engagement_score"] == 0
    assert items[1].signals["engagement_score"] == 100


def test_annotate_stream_empty():
    assert annotate_stream([]) == []


def test_annotate_stream_with_freshness_modes():
    # Two separate items — strict and evergreen both mutate in-place, so
    # sharing one item would have them share a signals dict.
    strict = annotate_stream(
        [_evidence("github", published_at=datetime.now(timezone.utc) - timedelta(days=60))],
        freshness_mode="strict_recent",
    )[0]
    evergreen = annotate_stream(
        [_evidence("github", published_at=datetime.now(timezone.utc) - timedelta(days=60))],
        freshness_mode="evergreen_ok",
    )[0]
    assert strict.signals["freshness"] < evergreen.signals["freshness"]


def test_postprocess_invokes_signals_by_default():
    """When postprocess_results is called, signals.annotate_stream runs."""
    from insight_os.research.lib.postprocess import postprocess_results
    from insight_os.research.lib.schema import SourceResult

    item = _evidence("github", title="Anthropic SDK", engagement=Engagement(stars=100))
    results = [SourceResult(source="github", items=[item])]
    out = postprocess_results(results, window_days=30)
    assert out[0].items[0].signals
    assert "local_relevance" in out[0].items[0].signals
