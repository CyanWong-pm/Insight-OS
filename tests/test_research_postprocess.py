from insight_os.research.lib.postprocess import postprocess_results
from insight_os.research.lib.schema import Engagement, EvidenceItem, Provenance, ResearchQuery, SourceResult, utc_now


def _item(source: str, title: str, url: str, likes: int = 0) -> EvidenceItem:
    return EvidenceItem(
        title=title,
        summary=title,
        source=source,
        score=1,
        relevance=0.8,
        engagement=Engagement(likes=likes),
        provenance=Provenance(source=source, url=url, retrieved_at=utc_now(), external_id=url),
    )


def test_postprocess_rescores_and_dedupes_same_url():
    first = _item("xiaohongshu", "AI 搜索产品", "https://example.com/a", likes=100)
    second = _item("xiaohongshu", "AI 搜索产品", "https://example.com/a", likes=1)

    results = postprocess_results([SourceResult(source="xiaohongshu", items=[first, second])], window_days=30)

    kept = [item for item in results[0].items if not item.duplicate_of]
    duplicates = [item for item in results[0].items if item.duplicate_of]
    assert len(kept) == 1
    assert len(duplicates) == 1
    assert kept[0].score > 1


def test_cross_source_fusion_marks_related_items():
    github = _item("github", "Open Agent Browser", "https://github.com/acme/open-agent-browser", likes=0)
    arxiv = _item("arxiv", "Open Agent Browser", "https://arxiv.org/abs/1234.1", likes=0)

    results = postprocess_results(
        [
            SourceResult(source="github", items=[github]),
            SourceResult(source="arxiv", items=[arxiv]),
        ],
        window_days=30,
    )

    all_items = [item for result in results for item in result.items]
    representatives = [item for item in all_items if not item.duplicate_of]
    fused = [item for item in representatives if item.cross_refs]
    assert len(representatives) == 1
    assert fused


def test_research_query_still_constructs():
    assert ResearchQuery(topic="agents").days == 30


def test_postprocess_merges_cross_source_duplicates_via_fusion_key():
    """After fuse→dedupe ordering, a strongly-related reddit+x+hackernews triplet
    should collapse to one representative with two duplicate_of markers."""
    reddit = _item("reddit", "OpenAI announces Operator agent", "https://reddit.com/r/LocalLLaMA/agent", likes=0)
    x_post = _item("x", "OpenAI announces Operator agent", "https://x.com/openai/status/1", likes=0)
    hn = _item("hackernews", "OpenAI announces Operator agent", "https://news.ycombinator.com/item?id=1", likes=0)

    results = postprocess_results(
        [
            SourceResult(source="reddit", items=[reddit]),
            SourceResult(source="x", items=[x_post]),
            SourceResult(source="hackernews", items=[hn]),
        ],
        window_days=30,
    )

    all_items = [item for result in results for item in result.items]
    representatives = [item for item in all_items if not item.duplicate_of]
    assert len(representatives) == 1, f"expected 1 representative, got {len(representatives)}"
    duplicates = [item for item in all_items if item.duplicate_of]
    assert len(duplicates) == 2
    # The two duplicates should reference the same representative
    assert {d.duplicate_of for d in duplicates} == {representatives[0].identity()}
