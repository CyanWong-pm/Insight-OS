"""Intent classification and source preference contracts."""

import pytest

from insight_os.research.lib.query_type import (
    QUERY_TYPES,
    TIEBREAKER_BY_TYPE,
    WEBSEARCH_PENALTY_BY_TYPE,
    detect_query_type,
    is_source_enabled,
    source_priority,
    source_tier,
)


@pytest.mark.parametrize(("topic", "kind"), [
    ("比较两款设备，应该怎么选？", "comparison"),
    ("SQLite ＶＳ. DuckDB pricing", "comparison"),
    ("HOW-TO back up a repository", "how_to"),
    ("手把手教你导出账单", "how_to"),
    ("这个插件值得购买吗？", "opinion"),
    ("Customer reviews of note apps", "opinion"),
    ("云存储每年多少钱", "product"),
    ("查一下Pro的PRICING", "product"),
    ("Weather outlook for June", "prediction"),
    ("可穿戴设备的未来", "prediction"),
    ("流水线的工作原理", "concept"),
    ("What is a vector database?", "concept"),
    ("December launch highlights", "breaking_news"),
    ("surprise preview", "breaking_news"),
    ("", "breaking_news"),
])
def test_intent(topic, kind):
    assert detect_query_type(topic) == kind


@pytest.mark.parametrize("kind", QUERY_TYPES)
def test_priority_uses_the_same_sources_as_tiers(kind):
    tiers = source_tier(kind)
    main, extra = tiers["tier1"], tiers["tier2"]
    assert not main & extra
    assert main | extra == set(TIEBREAKER_BY_TYPE[kind])
    assert max(source_priority(s, kind) for s in main) < min(source_priority(s, kind) for s in extra)
    assert all(is_source_enabled(s, kind) for s in main | extra)
    assert (WEBSEARCH_PENALTY_BY_TYPE[kind] == 0) == ("web" in main)


def test_optional_sources_remain_separate_from_primary_product_search():
    product = source_tier("product")
    assert {"producthunt", "github"} <= product["tier1"]
    assert {"xiaohongshu", "douyin"} <= product["tier2"]
    product["tier1"].clear()
    assert "github" in source_tier("product")["tier1"]


def test_explicit_source_override():
    assert not is_source_enabled("perplexity", "opinion")
    assert is_source_enabled("perplexity", "opinion", explicitly_requested=True)
    assert source_priority("unregistered", "opinion") == 999


def test_query_type_in_pipeline_output():
    """End-to-end: query_type surfaces in ResearchRun.to_dict()."""
    from insight_os.research.lib.schema import ResearchQuery, ResearchRun
    from insight_os.research.lib.source import ResearchSource

    class Stub(ResearchSource):
        name = "stub"
        def search(self, query):
            from insight_os.research.lib.schema import SourceResult
            return SourceResult(source=self.name, items=[])

    from insight_os.research.lib.pipeline import ResearchPipeline
    run = ResearchPipeline({"stub": Stub()}).run(
        ResearchQuery(topic="Claude vs GPT", days=7, limit=5, sources=["stub"])
    )
    assert run.query.query_type == "comparison"
    serialized = run.to_dict()
    assert serialized["query"]["query_type"] == "comparison"


def test_weights_for_query_type_changes_scoring():
    """product weights differ from default — product should weight authority higher."""
    from insight_os.research.lib.scoring import (
        DEFAULT_WEIGHTS,
        QUERY_TYPE_WEIGHTS,
        weights_for_query_type,
    )
    assert weights_for_query_type("product") != DEFAULT_WEIGHTS
    assert QUERY_TYPE_WEIGHTS["product"].authority > DEFAULT_WEIGHTS.authority
    assert QUERY_TYPE_WEIGHTS["breaking_news"].recency > DEFAULT_WEIGHTS.recency
