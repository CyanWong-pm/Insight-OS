from datetime import datetime, timezone

from insight_os.research.lib.scoring import (
    engagement_score,
    recency_score,
    score_arxiv_paper,
    score_github_repository,
    score_product_insight,
    source_authority_score,
)
from insight_os.research.lib.schema import Engagement, EvidenceItem, Provenance, utc_now


def test_github_scoring_rewards_engagement():
    pushed_at = datetime.now(timezone.utc)

    low = score_github_repository(stars=1, forks=0, open_issues=0, pushed_at=pushed_at)
    high = score_github_repository(stars=1000, forks=100, open_issues=20, pushed_at=pushed_at)

    assert high > low


def test_arxiv_scoring_uses_metadata_density():
    published_at = datetime.now(timezone.utc)

    sparse = score_arxiv_paper(published_at=published_at, author_count=1, category_count=1)
    dense = score_arxiv_paper(published_at=published_at, author_count=6, category_count=3)

    assert dense > sparse


def test_recency_score_uses_date_confidence_when_missing():
    assert recency_score(None, date_confidence="high") == 35.0
    assert recency_score(None, date_confidence="med") == 20.0
    assert recency_score(None, date_confidence="low") == 5.0
    # monotonic decrease
    assert recency_score(None, date_confidence="high") > recency_score(None, date_confidence="med") > recency_score(None, date_confidence="low")


def test_recency_score_ignores_confidence_when_date_present():
    """When published_at is present, confidence is irrelevant — score is age-based."""
    fixed_now = datetime.now(timezone.utc)
    ts = fixed_now
    assert recency_score(ts, now=fixed_now, date_confidence="low") == recency_score(
        ts, now=fixed_now, date_confidence="high"
    )


def test_source_authority_covers_every_registered_source():
    # explicit known entries that previously fell back to 55
    assert source_authority_score("x") == 70.0
    assert source_authority_score("perplexity") == 75.0
    assert source_authority_score("bluesky") == 65.0
    assert source_authority_score("threads") == 62.0
    assert source_authority_score("polymarket") == 58.0
    assert source_authority_score("producthunt") == 64.0
    assert source_authority_score("web") == 50.0
    assert source_authority_score("digg") == 45.0
    assert source_authority_score("pinterest") == 45.0
    # sanity: unknown source still falls back
    assert source_authority_score("__nope__") == 55.0


def _product_item(name, *, votes=0, comments=0, reviews=0, rating=None, daily_rank=None, description="", topics=None, makers=None, top_comments=None):
    raw = {
        "votes_count": votes,
        "comments_count": comments,
        "reviews_count": reviews,
        "reviews_rating": rating,
        "daily_rank": daily_rank,
        "description": description,
        "topics": topics or [],
        "makers": makers or [],
        "comments": top_comments or [],
    }
    return EvidenceItem(
        title=name,
        summary="",
        source="producthunt",
        score=0.0,
        engagement=Engagement(score=votes, num_comments=comments),
        provenance=Provenance(
            source="producthunt",
            url=f"https://www.producthunt.com/posts/{name}",
            retrieved_at=utc_now(),
            published_at=datetime.now(timezone.utc),
            date_confidence="high",
            raw=raw,
        ),
    )


def test_score_product_insight_ranks_rich_vs_bare():
    rich = _product_item(
        "Rich",
        votes=800,
        comments=120,
        reviews=12,
        rating=4.8,
        daily_rank=2,
        description="A full-featured product that solves real problems for developers and teams. " * 5,
        topics=[{"name": "AI", "slug": "ai"}, {"name": "Developer Tools", "slug": "developer-tools"}],
        makers=[{"name": "Maker"}],
        top_comments=[{"body": "great"}],
    )
    bare = _product_item("Bare")

    rich_score = score_product_insight(rich)
    bare_score = score_product_insight(bare)

    assert rich_score > bare_score
    assert rich.score == rich_score
    assert "insight" in rich.signals
    assert rich.signals["insight"]["reasons"]


def test_score_product_insight_is_bounded():
    item = _product_item("Max", votes=1_000_000, comments=1_000_000, reviews=1_000_000, rating=5.0, daily_rank=1)
    assert 0.0 <= score_product_insight(item) <= 100.0
