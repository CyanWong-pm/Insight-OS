"""Tests for the A3 entity_extract port from vendor/last30days-skill/.../entity_extract.py."""

from datetime import datetime, timezone

from insight_os.research.lib.entity_extract import (
    GENERIC_HANDLES,
    extract_entities,
    extract_mentions,
)
from insight_os.research.lib.schema import EvidenceItem, Engagement, Provenance


def _evidence_item(
    text: str,
    source: str,
    author: str | None = None,
    subreddit: str | None = None,
    comment_insights: list[str] | None = None,
    top_comments: list[dict] | None = None,
) -> EvidenceItem:
    return EvidenceItem(
        title=text[:80] if text else "x",
        summary=text,
        source=source,
        score=1.0,
        engagement=Engagement(),
        provenance=Provenance(
            source=source,
            url="https://example.com/x",
            retrieved_at=datetime.now(timezone.utc),
            author=author,
            raw={
                "comment_insights": comment_insights or [],
                "top_comments": top_comments or [],
            }
            | ({"subreddit": subreddit} if subreddit else {}),
        ),
    )


def test_extract_x_handles_from_author_field():
    items = [
        {"author_handle": "DHH", "text": "great take"},
        {"author_handle": "sama", "text": "AGI soon"},
        {"author_handle": "DHH", "text": "agreed"},
    ]
    result = extract_entities([], items)
    # DHH appears twice, sama once — DHH should be first
    assert result["x_handles"][0] == "dhh"
    assert "sama" in result["x_handles"]


def test_extract_x_handles_from_at_mentions():
    items = [
        {"text": "good point @karpathy but @ylecun disagrees"},
        {"text": "responding to @karpathy directly"},
    ]
    result = extract_entities([], items)
    assert result["x_handles"][0] == "karpathy"


def test_extract_x_handles_filters_generic_accounts():
    items = [
        {"author_handle": "openai", "text": "we released GPT-5"},
        {"author_handle": "openai", "text": "we released GPT-5"},
        {"author_handle": "real_person", "text": "thoughts"},
    ]
    result = extract_entities([], items)
    assert "openai" not in result["x_handles"]
    assert "real_person" in result["x_handles"]


def test_extract_x_hashtags():
    items = [
        {"text": "AI #agent is changing everything"},
        {"text": "another #agent take"},
        {"text": "different #llm take"},
    ]
    result = extract_entities([], items)
    assert result["x_hashtags"][0] == "#agent"
    assert "#llm" in result["x_hashtags"]


def test_extract_subreddits_primary_field():
    items = [
        {"subreddit": "LocalLLaMA"},
        {"subreddit": "LocalLLaMA"},
        {"subreddit": "MachineLearning"},
    ]
    result = extract_entities(items, [])
    assert result["reddit_subreddits"][0] == "LocalLLaMA"


def test_extract_subreddits_from_cross_references_in_comments():
    items = [
        {
            "subreddit": "LocalLLaMA",
            "top_comments": [
                {"excerpt": "check out r/singularity for more"},
                {"excerpt": "and r/ArtificialInteligence"},
            ],
        }
    ]
    result = extract_entities(items, [])
    subs = result["reddit_subreddits"]
    assert "LocalLLaMA" in subs
    assert "singularity" in subs
    assert "ArtificialInteligence" in subs


def test_extract_subreddits_strips_r_prefix():
    items = [{"subreddit": "r/singularity"}]
    result = extract_entities(items, [])
    assert result["reddit_subreddits"][0] == "singularity"


def test_extract_entities_respects_max_caps():
    handles = [{"author_handle": f"user_{i}", "text": ""} for i in range(20)]
    result = extract_entities([], handles, max_handles=3)
    assert len(result["x_handles"]) == 3


def test_extract_entities_accepts_evidence_item_objects():
    items = [
        _evidence_item("@karpathy on transformers", "x", author="ylecun"),
        _evidence_item("@ylecun responds", "x", author="karpathy"),
        _evidence_item("r/MachineLearning", "reddit", subreddit="LocalLLaMA"),
    ]
    reddit = [i for i in items if i.source == "reddit"]
    x = [i for i in items if i.source == "x"]
    result = extract_entities(reddit, x)
    assert "karpathy" in result["x_handles"]
    assert "ylecun" in result["x_handles"]
    assert "LocalLLaMA" in result["reddit_subreddits"]


def test_extract_entities_empty_inputs():
    result = extract_entities([], [])
    assert result == {"x_handles": [], "x_hashtags": [], "reddit_subreddits": []}


def test_extract_mentions_helper():
    handles, hashtags = extract_mentions("great thread by @karpathy #ai #agent")
    assert handles == ["karpathy"]
    assert hashtags == ["#ai", "#agent"]


def test_extract_mentions_filters_generic_in_helper():
    handles, _ = extract_mentions("@openai is at it again @real_voice")
    assert "openai" not in handles
    assert "real_voice" in handles


def test_generic_handles_set_matches_vendor():
    """Vendor's GENERIC_HANDLES (entity_extract.py:9-14)."""
    expected = {
        "elonmusk", "openai", "google", "microsoft", "apple", "meta",
        "github", "youtube", "x", "twitter", "reddit", "wikipedia",
        "nytimes", "washingtonpost", "cnn", "bbc", "reuters",
        "verified", "jack", "sundarpichai",
    }
    assert GENERIC_HANDLES == expected


def test_pipeline_populates_entities_in_run():
    """End-to-end: pipeline fills query.entities from results."""
    from insight_os.research.lib.pipeline import ResearchPipeline
    from insight_os.research.lib.schema import ResearchQuery, SourceResult
    from insight_os.research.lib.source import ResearchSource

    class FakeX(ResearchSource):
        name = "x"
        def search(self, q):
            return SourceResult(source=self.name, items=[
                _evidence_item("@karpathy on agents", "x", author="sama"),
            ])

    class FakeReddit(ResearchSource):
        name = "reddit"
        def search(self, q):
            return SourceResult(source=self.name, items=[
                _evidence_item("r/MachineLearning", "reddit", subreddit="LocalLLaMA"),
            ])

    run = ResearchPipeline({"x": FakeX(), "reddit": FakeReddit()}).run(
        ResearchQuery(topic="AI agents", days=7, limit=5, sources=["x", "reddit"])
    )
    entities = run.query.entities
    assert "x_handles" in entities
    assert "reddit_subreddits" in entities
    assert "LocalLLaMA" in entities["reddit_subreddits"]
