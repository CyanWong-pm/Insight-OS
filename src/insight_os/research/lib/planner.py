"""Deterministic query planner.

Ported from vendor/last30days-skill/skills/last30days/scripts/lib/planner.py
(738 lines, verified) and reduced to the deterministic path. The LLM-driven
path is wired through the `provider` parameter but is OFF by default — the
caller (ResearchPipeline) calls `plan_query(provider=None)` unless an LLM
provider has been explicitly configured AND passed in.

Public surface:
    plan_query(*, topic, available_sources, requested_sources=None,
               depth="default", provider=None, model="", context="",
               internal_subrun=False) -> QueryPlan

Heuristics ported from vendor:
    - _infer_intent: 9-intent classification (comparison / prediction /
      how_to / factual / opinion / breaking_news / product / concept /
      breaking_news fallback)
    - _comparison_entities: extract A, B from "A vs B" topics
    - _default_freshness / _default_cluster_mode / _default_source_weights:
      per-intent biases
    - _fallback_plan: build a 1-5 subquery plan with intent-aware fan-out
      (entity-per-subquery for comparison, odds for prediction, reaction
      for breaking_news)
"""

from __future__ import annotations

import re
from typing import Any

from insight_os.research.lib.llm.providers import ReasoningClient
from insight_os.research.lib.schema import QueryPlan, SubQuery

# Per-intent metadata tables, ported verbatim from vendor/planner.py:496-535.
_FRESHNESS_BY_INTENT: dict[str, str] = {
    "breaking_news": "strict_recent",
    "prediction":    "strict_recent",
    "concept":       "evergreen_ok",
    "how_to":        "evergreen_ok",
}

_CLUSTER_MODE_BY_INTENT: dict[str, str] = {
    "breaking_news": "story",
    "comparison":    "debate",
    "opinion":       "debate",
    "prediction":    "market",
    "how_to":        "workflow",
    "factual":       "none",
    "product":       "none",
    "concept":       "none",
}

_SOURCE_BONUSES_BY_INTENT: dict[str, dict[str, float]] = {
    "prediction":    {"polymarket": 2.5, "x": 1.3},
    "breaking_news": {"x": 1.5, "reddit": 1.3, "hackernews": 0.8, "producthunt": 0.4},
    "how_to":        {"youtube": 2.0, "hackernews": 0.8},
    "product":       {"producthunt": 1.5, "github": 0.8, "hackernews": 0.5},
    "factual":       {"reddit": 0.8, "x": 0.5},
}

# Intent-modifier phrases (vendor/planner.py:606-612). When a topic contains
# one of these, the deterministic planner fans out to 2-3 paraphrase subqueries
# rather than echoing the literal phrase.
_INTENT_MODIFIER_PATTERNS: tuple[str, ...] = (
    "use cases", "use case", "workflows", "workflow",
    "examples", "example", "tutorial", "tutorials",
    "review", "reviews", "applications",
    "in practice", "production use", "production",
    "how i use",
)

# Strip trailing context from comparison entity parts.
_TRAILING_CONTEXT = re.compile(
    r"\s+(?:for|in|on|at|by|with|during|vs\.?|versus|and|or|to)\s+.*$",
    re.I,
)


def _infer_intent(topic: str) -> str:
    """Classify a topic into one of 9 intents using regex (no LLM)."""
    text = topic.lower().strip()
    if re.search(r"\b(vs|versus|compare|compared to|difference between)\b", text):
        return "comparison"
    # Slash-separated proper nouns: "React/Vue/Svelte"
    if not re.search(r"https?://", topic) and re.search(r"\b[A-Z][a-z]{2,}(?:/[A-Z][a-z]{2,})+\b", topic):
        return "comparison"
    if re.search(r"\b(odds|predict|prediction|forecast|chance|probability|will .* win)\b", text):
        return "prediction"
    if re.search(r"\b(how to|tutorial|guide|setup|step by step|deploy|install)\b", text):
        return "how_to"
    if re.search(r"\b(what is|what are|who is|who acquired|when did|parameter count|release date)\b", text):
        return "factual"
    if re.search(r"\b(thoughts on|worth it|should i|opinion|review)\b", text):
        return "opinion"
    if re.search(r"\b(latest|news|announced|just shipped|launched|released|update)\b", text):
        return "breaking_news"
    if re.search(r"\b(pricing|feature|features|best .* for|top .* for)\b", text):
        return "product"
    if re.search(r"\b(explain|concept|protocol|architecture|what does)\b", text):
        return "concept"
    if re.search(
        r"\b(tournament|championship|playoffs|march madness|world cup|olympics|super bowl|"
        r"final four|ceremony|awards|keynote)\b",
        text,
    ):
        return "breaking_news"
    if re.search(r"\b(trending|this week|right now|today|this month)\b", text):
        return "breaking_news"
    return "concept"


def _comparison_entities(topic: str) -> list[str]:
    """Extract comparison entities from "A vs B" / "A and B" / "A/B/C" topics."""
    # "difference between X and Y" -> normalize
    normalized = re.sub(
        r"\bdifference between\s+(.+?)\s+and\s+",
        r"\1 vs ",
        topic,
        flags=re.I,
    )
    normalized = re.sub(r"\b(compared to)\b", " vs ", normalized, flags=re.I)
    parts = [
        p.strip(" \t\r\n?.,:;!()[]{}\"'")
        for p in re.split(r"\bvs\.?\b|\bversus\b|/", normalized, flags=re.I)
        if p.strip(" \t\r\n?.,:;!()[]{}\"'")
    ]
    if len(parts) >= 2:
        cleaned = []
        for p in parts:
            short = _TRAILING_CONTEXT.sub("", p).strip() or p
            if short and short not in cleaned:
                cleaned.append(short)
        # Cap at 5 to match _max_subqueries("comparison")'s upper bound.
        # (Calling _max_subqueries here without `topic` would recurse forever.)
        return cleaned[:5]
    return []


def _should_force_deterministic_plan(topic: str) -> bool:
    return _infer_intent(topic) == "comparison" and len(_comparison_entities(topic)) >= 2


def _max_subqueries(intent: str, topic: str | None = None) -> int:
    if intent == "comparison" and topic and _comparison_entities(topic):
        return min(5, max(2, len(_comparison_entities(topic)) + 1))
    if intent == "prediction":
        return 2
    if intent == "breaking_news":
        return 2  # primary + reaction
    # Concept / how_to / opinion / product / factual with intent modifiers
    # get 1 primary + 2 paraphrase subqueries (vendor fan-out).
    if topic and _has_intent_modifier(topic):
        return 3
    return 1


def _default_source_weights(intent: str, sources: list[str]) -> dict[str, float]:
    base = {source: 1.0 for source in sources}
    for source, bonus in _SOURCE_BONUSES_BY_INTENT.get(intent, {}).items():
        if source in base:
            base[source] += bonus
    return base


def _default_freshness(intent: str) -> str:
    if intent in _FRESHNESS_BY_INTENT:
        return _FRESHNESS_BY_INTENT[intent]
    return "balanced_recent"


def _default_cluster_mode(intent: str) -> str:
    return _CLUSTER_MODE_BY_INTENT.get(intent, "none")


def _keyword_query(topic: str, core: str) -> str:
    """Build a search_query string for the deterministic fallback.

    Quote ONLY title-cased multi-word proper nouns (e.g. "Hermes Agent",
    "Claude Code") so platform search engines preserve the phrase. Bare
    keywords and hyphenated compounds are left unquoted to broaden
    retrieval.
    """
    compounds = _extract_compound_terms(topic)
    title_cased = [
        term for term in compounds
        if re.match(r"^(?:[A-Z][a-z]+\s+){1,}[A-Z][a-z]+$", term)
    ]
    quoted = " ".join(f'"{term}"' for term in title_cased[:2])
    keywords = [quoted.strip(), core.strip() or topic.strip()]
    return " ".join(part for part in keywords if part).strip()


def _extract_compound_terms(topic: str) -> list[str]:
    """Pull likely multi-word proper-noun compounds from a topic string.

    Greedy: take any 1+ consecutive title-cased words as a candidate.
    Vendor uses `query.extract_compound_terms` which has additional stopword
    handling; this is a faithful but simpler approximation.
    """
    return re.findall(r"(?:[A-Z][a-z]+\s+){1,}[A-Z][a-z]+", topic)


def _ranking_query(topic: str, core: str) -> str:
    """Build a ranking_query for the deterministic fallback.

    The ranking_query is the LLM-style "what makes an item relevant" string
    the vendor would otherwise generate. For the deterministic path we use
    a templated phrasing.
    """
    subject = core.strip() or topic.strip()
    return (
        f"What recent (last 30 days) evidence, opinions, or announcements about "
        f"'{subject}' is most relevant to the user's research intent?"
    )


def _has_intent_modifier(topic: str) -> bool:
    lowered = topic.lower()
    return any(phrase in lowered for phrase in _INTENT_MODIFIER_PATTERNS)


def _intent_modifier_subqueries(
    topic: str,
    core: str,
    base_search: str,
    source_weights: dict[str, float],
) -> list[SubQuery]:
    """Generate 2-3 paraphrase subqueries when an intent modifier is detected.

    Mirrors the vendor fan-out: instead of literal "X use cases", ask about
    production deployments, examples, and tutorials.
    """
    subject = core.strip() or topic.strip()
    sources = list(source_weights)
    paraphrases = [
        (f"{base_search} production examples", f"How is {subject} being used in production right now?"),
        (f"{base_search} real-world deployment", f"What real-world deployments of {subject} exist?"),
        (f"{base_search} practical workflow", f"What are practitioners' workflows for {subject}?"),
    ]
    return [
        SubQuery(
            label=f"modifier-{i + 1}",
            search_query=sq,
            ranking_query=rq,
            sources=sources,
            weight=0.6,
        )
        for i, (sq, rq) in enumerate(paraphrases[:2])  # cap at 2 extras
    ]


def _fallback_plan(
    topic: str,
    available_sources: list[str],
    requested_sources: list[str] | None,
    depth: str,
    note: str = "deterministic-fallback",
) -> QueryPlan:
    intent = _infer_intent(topic)
    allowed_sources = requested_sources or available_sources
    source_weights = _default_source_weights(intent, allowed_sources)
    core = _extract_core_subject(topic, max_words=6, strip_suffixes=True)
    base_search = _keyword_query(topic, core)
    base_ranking = _ranking_query(topic, core)

    subqueries: list[SubQuery] = [
        SubQuery(
            label="primary",
            search_query=base_search,
            ranking_query=base_ranking,
            sources=list(source_weights),
            weight=1.0,
        )
    ]

    if depth != "quick" and intent == "comparison":
        entities = _comparison_entities(topic)
        for index, entity in enumerate(entities, start=1):
            subqueries.append(
                SubQuery(
                    label=f"entity-{index}",
                    search_query=entity,
                    ranking_query=f"What recent evidence from the last 30 days is most relevant to {entity} in the comparison '{topic}'?",
                    sources=list(source_weights),
                    weight=0.65,
                )
            )
    elif depth != "quick" and intent == "prediction":
        subqueries.append(
            SubQuery(
                label="odds",
                search_query=f"{base_search} odds forecast",
                ranking_query=f"What are the current odds, forecasts, or market signals about {topic}?",
                sources=[s for s in source_weights if s in {"polymarket", "web", "x", "reddit"}] or list(source_weights),
                weight=0.7,
            )
        )
    elif depth != "quick" and intent == "breaking_news":
        subqueries.append(
            SubQuery(
                label="reaction",
                search_query=f"{base_search} reaction update",
                ranking_query=f"What new reactions or follow-up reporting from the last 30 days matter for {topic}?",
                sources=[s for s in source_weights if s in {"x", "reddit", "web", "hackernews"}] or list(source_weights),
                weight=0.7,
            )
        )

    if depth != "quick" and intent not in {"comparison", "prediction"} and _has_intent_modifier(topic):
        subqueries.extend(
            _intent_modifier_subqueries(topic, core, base_search, source_weights)
        )

    return QueryPlan(
        intent=intent,
        freshness_mode=_default_freshness(intent),
        cluster_mode=_default_cluster_mode(intent),
        raw_topic=topic,
        subqueries=subqueries[:_max_subqueries(intent, topic)],
        source_weights=dict(source_weights),
        notes=[note],
    )


def _extract_core_subject(topic: str, max_words: int = 6, strip_suffixes: bool = True) -> str:
    """Pull the core subject out of a topic, dropping intent modifiers.

    For "Hermes Agent use cases in 2026" → "Hermes Agent".
    For "Claude vs GPT pricing comparison" → "Claude vs GPT".
    """
    text = topic.strip()
    if strip_suffixes:
        for pattern in _INTENT_MODIFIER_PATTERNS:
            idx = text.lower().find(pattern)
            if idx > 0:
                text = text[:idx].strip(" \t\r\n?.,:;!")
                break
    words = text.split()
    return " ".join(words[:max_words]) if words else text


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def plan_query(
    *,
    topic: str,
    available_sources: list[str],
    requested_sources: list[str] | None = None,
    depth: str = "default",
    provider: ReasoningClient | None = None,
    model: str = "",
    context: str = "",
    internal_subrun: bool = False,
) -> QueryPlan:
    """Create a query plan. Comparison queries with extractable entities use a
    deterministic plan; other intents prefer the configured reasoning provider.

    When ``provider`` is None (the default for Insight OS's pipeline), the
    deterministic fallback is returned. Set ``provider`` to a
    ``ReasoningClient`` and ``model`` to a non-empty string to opt into the
    LLM path; failures fall back deterministically.
    """
    if _should_force_deterministic_plan(topic):
        return _fallback_plan(
            topic,
            available_sources,
            requested_sources,
            depth,
            note="deterministic-comparison-plan",
        )

    if provider and model:
        try:
            return _llm_plan(
                provider=provider,
                model=model,
                topic=topic,
                available_sources=available_sources,
                requested_sources=requested_sources,
                depth=depth,
                context=context,
            )
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            import sys
            print(f"[Planner] LLM planning failed, using deterministic fallback: {type(exc).__name__}: {exc}", file=sys.stderr)
            return _fallback_plan(
                topic,
                available_sources,
                requested_sources,
                depth,
                note=f"fallback-plan (LLM error: {type(exc).__name__})",
            )

    if not internal_subrun:
        import sys
        print(
            "[Planner] No provider configured; using deterministic fallback. "
            "Pass provider=... to opt into the LLM path.",
            file=sys.stderr,
        )
    return _fallback_plan(topic, available_sources, requested_sources, depth)


def _llm_plan(
    *,
    provider: ReasoningClient,
    model: str,
    topic: str,
    available_sources: list[str],
    requested_sources: list[str] | None,
    depth: str,
    context: str,
) -> QueryPlan:
    """LLM-driven plan: ask the provider to emit a JSON plan, sanitize it,
    fall back to deterministic on any error.

    Vendor's prompt is ported verbatim (planner.py:148-200).
    """
    prompt = _build_prompt(topic, available_sources, requested_sources, depth)
    if context:
        prompt += f"\n\nCurrent context (from web search): {context}"
    raw = provider.generate_json(model, prompt)
    return _sanitize_plan(raw, topic, available_sources, requested_sources, depth)


def _build_prompt(
    topic: str,
    available_sources: list[str],
    requested_sources: list[str] | None,
    depth: str,
) -> str:
    requested = ", ".join(requested_sources or ["auto"])
    available = ", ".join(available_sources)
    return f"""You are planning a research query. Decompose the user's topic
into 1-5 subqueries that together cover the user's intent.

Available sources: {available}
Requested sources: {requested}
Depth: {depth}

Return a JSON object with this exact shape:
{{
  "intent": "comparison" | "prediction" | "how_to" | "factual" |
             "opinion" | "breaking_news" | "product" | "concept",
  "freshness_mode": "strict_recent" | "balanced_recent" | "evergreen_ok",
  "cluster_mode":   "story" | "debate" | "market" | "workflow" | "none",
  "subqueries": [
    {{
      "label": "primary" | "entity-2" | "modifier-1" | ...,
      "search_query": "exact keywords for the platform search box",
      "ranking_query": "what makes an item relevant to the user",
      "sources": ["x", "reddit", ...],
      "weight": 0.5..1.0
    }}
  ],
  "source_weights": {{"x": 1.5, "reddit": 1.3, ...}}
}}

Rules:
- One subquery per entity for comparison topics (entity-1, entity-2, ...)
- 2-3 subqueries for "use cases" / "examples" / "tutorial" / "review" topics
- 1 subquery for everything else
- source_weights: per-intent bonuses. prediction: polymarket=2.5, x=1.3.
  breaking_news: x=1.5, reddit=1.3, hackernews=0.8.

User topic: {topic!r}
"""


def _sanitize_plan(
    raw: dict[str, Any],
    topic: str,
    available_sources: list[str],
    requested_sources: list[str] | None,
    depth: str,
) -> QueryPlan:
    """Validate and normalize an LLM-emitted plan; fall back to deterministic
    if it doesn't yield at least one valid subquery."""
    intent = str(raw.get("intent") or _infer_intent(topic))
    subqueries: list[SubQuery] = []
    for sq in raw.get("subqueries") or []:
        if not isinstance(sq, dict):
            continue
        try:
            label = str(sq.get("label") or f"sub-{len(subqueries) + 1}")
            search_query = str(sq.get("search_query") or "").strip() or topic
            ranking_query = str(sq.get("ranking_query") or "").strip() or _ranking_query(topic, topic)
            sources = [s for s in (sq.get("sources") or available_sources) if s in available_sources]
            if not sources:
                sources = list(available_sources)
            weight = float(sq.get("weight") or 1.0)
        except (TypeError, ValueError):
            continue
        subqueries.append(
            SubQuery(
                label=label,
                search_query=search_query,
                ranking_query=ranking_query,
                sources=sources,
                weight=weight,
            )
        )

    if not subqueries:
        return _fallback_plan(topic, available_sources, requested_sources, depth)

    return QueryPlan(
        intent=intent,
        freshness_mode=str(raw.get("freshness_mode") or _default_freshness(intent)),
        cluster_mode=str(raw.get("cluster_mode") or _default_cluster_mode(intent)),
        raw_topic=topic,
        subqueries=subqueries[:_max_subqueries(intent, topic)],
        source_weights={**(raw.get("source_weights") or {}), **_default_source_weights(intent, available_sources)},
        notes=["llm-plan"],
    )
