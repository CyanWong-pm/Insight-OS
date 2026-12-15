"""Tests for the A2 deterministic planner port."""

from insight_os.research.lib.llm.providers import ProviderRuntime
from insight_os.research.lib.planner import (
    _comparison_entities,
    _default_cluster_mode,
    _default_freshness,
    _default_source_weights,
    _extract_core_subject,
    _has_intent_modifier,
    _infer_intent,
    _max_subqueries,
    plan_query,
)
from insight_os.research.lib.schema import SubQuery


SOURCES = [
    "github", "arxiv", "hackernews", "reddit", "x", "youtube",
    "polymarket", "tiktok", "weibo", "xiaohongshu", "douyin", "web",
]


# ---------------------------------------------------------------------------
# _infer_intent
# ---------------------------------------------------------------------------


def test_infer_intent_comparison():
    assert _infer_intent("Claude vs GPT") == "comparison"
    assert _infer_intent("iPhone 15 vs iPhone 16") == "comparison"
    assert _infer_intent("difference between React and Vue") == "comparison"
    assert _infer_intent("compared to ChatGPT") == "comparison"


def test_infer_intent_slash_separated_proper_nouns():
    assert _infer_intent("React/Vue/Svelte") == "comparison"
    # URL-like strings (with http) should NOT be detected as comparison
    assert _infer_intent("https://example.com/foo") != "comparison"


def test_infer_intent_prediction():
    assert _infer_intent("predict 2027 AI market") == "prediction"
    assert _infer_intent("odds on Trump winning") == "prediction"
    assert _infer_intent("forecast election") == "prediction"


def test_infer_intent_how_to():
    assert _infer_intent("how to deploy a python app") == "how_to"
    assert _infer_intent("tutorial for React") == "how_to"
    assert _infer_intent("step by step kubernetes setup") == "how_to"


def test_infer_intent_factual():
    assert _infer_intent("what is an AI agent") == "factual"
    assert _infer_intent("release date of GPT-5") == "factual"


def test_infer_intent_opinion():
    assert _infer_intent("thoughts on Claude Code") == "opinion"
    assert _infer_intent("is Cursor worth it?") == "opinion"


def test_infer_intent_breaking_news():
    assert _infer_intent("latest news today") == "breaking_news"
    assert _infer_intent("OpenAI just shipped GPT-5") == "breaking_news"
    assert _infer_intent("Anthropic announced Claude 4.5") == "breaking_news"


def test_infer_intent_product():
    assert _infer_intent("best tools for React in 2026") == "product"
    assert _infer_intent("pricing of Cursor Pro") == "product"


def test_infer_intent_concept():
    assert _infer_intent("explain transformers") == "concept"
    assert _infer_intent("protocol architecture") == "concept"


def test_infer_intent_unknown_falls_back_to_concept():
    """vendor default since 2026-04-19: unclassified topics get "concept" (planner.py:493)."""
    assert _infer_intent("foo bar baz") == "concept"


# ---------------------------------------------------------------------------
# _comparison_entities
# ---------------------------------------------------------------------------


def test_comparison_entities_basic():
    assert _comparison_entities("Claude vs GPT") == ["Claude", "GPT"]


def test_comparison_entities_three_way():
    assert _comparison_entities("React/Vue/Svelte") == ["React", "Vue", "Svelte"]


def test_comparison_entities_difference_between():
    assert _comparison_entities("difference between SQL and NoSQL") == ["SQL", "NoSQL"]


def test_comparison_entities_strips_trailing_context():
    """Vendor strips trailing "for/in/on/..." context from entity parts."""
    ents = _comparison_entities("Svelte for frontend in 2026 vs React for frontend in 2026")
    # "Svelte" and "React" survive after stripping "for frontend in 2026"
    assert "Svelte" in ents
    assert "React" in ents


def test_comparison_entities_non_comparison_returns_empty():
    assert _comparison_entities("best AI tools") == []


# ---------------------------------------------------------------------------
# _default_freshness / _default_cluster_mode / _default_source_weights
# ---------------------------------------------------------------------------


def test_default_freshness():
    assert _default_freshness("breaking_news") == "strict_recent"
    assert _default_freshness("prediction") == "strict_recent"
    assert _default_freshness("concept") == "evergreen_ok"
    assert _default_freshness("how_to") == "evergreen_ok"
    assert _default_freshness("comparison") == "balanced_recent"
    assert _default_freshness("product") == "balanced_recent"


def test_default_cluster_mode():
    assert _default_cluster_mode("breaking_news") == "story"
    assert _default_cluster_mode("comparison") == "debate"
    assert _default_cluster_mode("opinion") == "debate"
    assert _default_cluster_mode("prediction") == "market"
    assert _default_cluster_mode("how_to") == "workflow"
    assert _default_cluster_mode("concept") == "none"
    assert _default_cluster_mode("product") == "none"


def test_default_source_weights_prediction_bonus():
    weights = _default_source_weights("prediction", SOURCES)
    assert weights["polymarket"] > weights["github"]
    assert weights["x"] > weights["github"]


def test_default_source_weights_breaking_news_bonus():
    weights = _default_source_weights("breaking_news", SOURCES)
    assert weights["x"] > weights["github"]
    assert weights["reddit"] > weights["github"]


def test_default_source_weights_unknown_intent_no_bonus():
    weights = _default_source_weights("concept", SOURCES)
    assert weights == {s: 1.0 for s in SOURCES}


# ---------------------------------------------------------------------------
# _extract_core_subject / _has_intent_modifier
# ---------------------------------------------------------------------------


def test_extract_core_subject_strips_modifier():
    """Vendor strips "use cases"/"examples"/"tutorial" suffixes (planner.py:619-625)."""
    assert _extract_core_subject("Hermes Agent use cases in 2026") == "Hermes Agent"
    assert _extract_core_subject("Claude Code tutorial") == "Claude Code"
    assert _extract_core_subject("React examples") == "React"


def test_extract_core_subject_keeps_vs_comparison():
    # "vs" topics do not get an intent modifier stripped; "pricing" stays.
    assert _extract_core_subject("Claude vs GPT pricing") == "Claude vs GPT pricing"


def test_has_intent_modifier():
    assert _has_intent_modifier("AI agents use cases") is True
    assert _has_intent_modifier("React examples 2026") is True
    assert _has_intent_modifier("how i use Claude") is True
    assert _has_intent_modifier("Claude vs GPT") is False
    assert _has_intent_modifier("best tools") is False


# ---------------------------------------------------------------------------
# _max_subqueries
# ---------------------------------------------------------------------------


def test_max_subqueries_comparison():
    assert _max_subqueries("comparison", "Claude vs GPT") == 3  # 2 entities + 1 primary
    assert _max_subqueries("comparison", "A vs B vs C") == 4


def test_max_subqueries_prediction():
    assert _max_subqueries("prediction", "anything") == 2


def test_max_subqueries_default():
    assert _max_subqueries("concept", "anything") == 1
    assert _max_subqueries("product", "anything") == 1


# ---------------------------------------------------------------------------
# plan_query (deterministic path)
# ---------------------------------------------------------------------------


def test_plan_query_comparison_produces_entity_subqueries():
    plan = plan_query(
        topic="Claude vs GPT",
        available_sources=SOURCES,
        requested_sources=None,
        depth="default",
    )
    assert plan.intent == "comparison"
    labels = [sq.label for sq in plan.subqueries]
    assert "primary" in labels
    assert any(label.startswith("entity-") for label in labels)
    # The two entity subqueries should target Claude and GPT
    entity_queries = [sq.search_query for sq in plan.subqueries if sq.label.startswith("entity-")]
    assert "Claude" in entity_queries
    assert "GPT" in entity_queries


def test_plan_query_prediction_adds_odds_subquery():
    plan = plan_query(topic="predict 2026 election", available_sources=SOURCES, depth="default")
    assert plan.intent == "prediction"
    labels = [sq.label for sq in plan.subqueries]
    assert "odds" in labels


def test_plan_query_breaking_news_adds_reaction_subquery():
    plan = plan_query(topic="OpenAI just shipped GPT-5", available_sources=SOURCES, depth="default")
    assert plan.intent == "breaking_news"
    labels = [sq.label for sq in plan.subqueries]
    assert "reaction" in labels


def test_plan_query_use_cases_fans_out_to_modifier_subqueries():
    plan = plan_query(topic="AI agents use cases", available_sources=SOURCES, depth="default")
    assert plan.intent == "concept"
    labels = [sq.label for sq in plan.subqueries]
    assert any(label.startswith("modifier-") for label in labels)


def test_plan_query_quick_depth_skips_modifier_and_intent_fanout():
    plan = plan_query(topic="AI agents use cases", available_sources=SOURCES, depth="quick")
    assert plan.intent == "concept"
    labels = [sq.label for sq in plan.subqueries]
    # No modifier subqueries when depth=quick
    assert not any(label.startswith("modifier-") for label in labels)
    # No reaction subquery (not breaking_news anyway)


def test_plan_query_default_has_intent_field():
    plan = plan_query(topic="Claude vs GPT", available_sources=SOURCES, depth="default")
    assert plan.intent
    assert plan.freshness_mode
    assert plan.cluster_mode
    assert plan.raw_topic == "Claude vs GPT"
    assert isinstance(plan.source_weights, dict)
    assert plan.notes  # at least one note


def test_plan_query_returns_queryplan_dataclass():
    from insight_os.research.lib.schema import QueryPlan
    plan = plan_query(topic="Claude vs GPT", available_sources=SOURCES, depth="default")
    assert isinstance(plan, QueryPlan)
    # Serialization works
    d = plan.to_dict()
    assert d["intent"] == "comparison"
    assert "subqueries" in d
    assert "source_weights" in d


def test_plan_query_requested_sources_filter_subqueries():
    plan = plan_query(
        topic="Claude vs GPT",
        available_sources=SOURCES,
        requested_sources=["github", "arxiv"],
        depth="default",
    )
    for sq in plan.subqueries:
        assert set(sq.sources).issubset({"github", "arxiv"})


# ---------------------------------------------------------------------------
# LLM path (opt-in only)
# ---------------------------------------------------------------------------


class _FakeLLMClient:
    name = "fake"

    def __init__(self, response_json: dict):
        self.response_json = response_json

    def generate_text(self, model, prompt, *, tools=None, response_mime_type=None) -> str:
        import json
        return json.dumps(self.response_json)

    def generate_json(self, model, prompt, *, tools=None) -> dict:
        return self.response_json


def test_plan_query_with_provider_uses_llm_response():
    fake = _FakeLLMClient({
        "intent": "factual",
        "freshness_mode": "balanced_recent",
        "cluster_mode": "none",
        "subqueries": [
            {
                "label": "primary",
                "search_query": "GPT-5 release",
                "ranking_query": "what is GPT-5",
                "sources": ["github", "arxiv"],
                "weight": 1.0,
            }
        ],
        "source_weights": {"github": 1.5},
    })
    plan = plan_query(
        topic="GPT-5 release date",
        available_sources=SOURCES,
        depth="default",
        provider=fake,
        model="fake-model",
    )
    assert plan.intent == "factual"
    assert any(sq.label == "primary" for sq in plan.subqueries)
    assert "llm-plan" in plan.notes


def test_plan_query_llm_falls_back_on_error():
    class BrokenClient:
        name = "broken"
        def generate_text(self, *a, **kw): raise RuntimeError("network down")
        def generate_json(self, *a, **kw): raise RuntimeError("network down")

    # Non-comparison topic so the LLM is actually called.
    plan = plan_query(
        topic="best AI tools 2026",
        available_sources=SOURCES,
        depth="default",
        provider=BrokenClient(),
        model="m",
    )
    assert any("fallback" in n for n in plan.notes)


def test_plan_query_no_provider_emits_stderr_notice(capsys):
    plan = plan_query(topic="Claude vs GPT", available_sources=SOURCES, depth="default")
    # Comparison is forced-deterministic so the "no provider" notice may not print.
    # The notice DOES print for non-comparison topics.
    plan = plan_query(topic="explain transformer architecture", available_sources=SOURCES, depth="default")
    captured = capsys.readouterr()
    assert "No provider configured" in captured.err
    # Still produces a usable plan
    assert plan.intent == "concept"


def test_plan_query_internal_subrun_suppresses_notice(capsys):
    plan = plan_query(
        topic="best AI tools 2026",
        available_sources=SOURCES,
        depth="default",
        internal_subrun=True,
    )
    captured = capsys.readouterr()
    assert "No provider configured" not in captured.err
