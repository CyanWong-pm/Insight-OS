from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

from insight_os.research.lib.entity_extract import extract_entities
from insight_os.research.lib.llm.resolve import resolve_runtime
from insight_os.research.lib.planner import plan_query
from insight_os.research.lib.postprocess import postprocess_results
from insight_os.research.lib.query_type import detect_query_type
from insight_os.research.lib.scoring import score_product_insight, weights_for_query_type
from insight_os.research.lib.schema import ResearchQuery, ResearchRun, SourceResult, utc_now
from insight_os.research.lib.source import ResearchSource
from insight_os.research.lib.snapshot import enrich_results_with_snapshots


class ResearchPipeline:
    def __init__(
        self,
        sources: dict[str, ResearchSource],
        *,
        llm_config: dict[str, str] | None = None,
        use_cluster: bool = False,
        daily: bool = False,
    ) -> None:
        self.sources = sources
        self.use_cluster = use_cluster
        self.daily = daily
        # Resolve LLM provider from config. By default this returns (local, None)
        # and the planner falls back to deterministic.
        runtime, client = resolve_runtime(llm_config or {})
        self._llm_runtime = runtime
        self._llm_client = client

    def run(self, query: ResearchQuery) -> ResearchRun:
        started_at = utc_now()
        # Step 1 (A2): deterministic planner. The LLM client is wired in but
        # is None unless LAST30DAYS_REASONING_PROVIDER is configured.
        plan = plan_query(
            topic=query.topic,
            available_sources=list(self.sources.keys()),
            requested_sources=list(query.sources) if query.sources else None,
            depth=query.depth,
            provider=self._llm_client,
            model=self._llm_runtime.model,
            internal_subrun=True,
        )

        # Step 2 (A4): resolve auto query_type from topic text.
        resolved_query_type = query.query_type if query.query_type != "auto" else detect_query_type(query.topic)
        weights = weights_for_query_type(resolved_query_type)

        # Step 3: source fan-out. The plan doesn't change which sources we run
        # today (subqueries are a future integration point), but we surface
        # plan.intent in the JSON output.
        source_names = query.sources or list(self.sources.keys())
        active_sources = [self.sources[name] for name in source_names if name in self.sources]
        missing = [name for name in source_names if name not in self.sources]

        results: list[SourceResult] = [
            SourceResult(source=name, error=f"unknown source: {name}") for name in missing
        ]

        # Build the effective query (resolved query_type surfaced to JSON output)
        effective_query = ResearchQuery(
            topic=query.topic,
            days=query.days,
            limit=query.limit,
            sources=list(source_names),
            query_type=resolved_query_type,
            depth=query.depth,
        )

        with ThreadPoolExecutor(max_workers=max(len(active_sources), 1)) as executor:
            futures = {executor.submit(source.search, effective_query): source.name for source in active_sources}
            for future in as_completed(futures):
                source_name = futures[future]
                try:
                    results.append(future.result())
                except Exception as exc:
                    results.append(SourceResult(source=source_name, error=f"{type(exc).__name__}: {exc}"))

        # Step 4 (A3): entity extract on Phase 1 results.
        if not query.entities:
            reddit_items = [item for r in results for item in r.items if r.source == "reddit"]
            x_items = [item for r in results for item in r.items if r.source == "x"]
            entities = extract_entities(reddit_items, x_items)
        else:
            entities = query.entities

        effective_query = ResearchQuery(
            topic=effective_query.topic,
            days=effective_query.days,
            limit=effective_query.limit,
            sources=effective_query.sources,
            query_type=effective_query.query_type,
            depth=effective_query.depth,
            entities=entities,
        )

        processed_results = postprocess_results(
            sorted(results, key=lambda result: result.source),
            query.days,
            weights=weights,
            use_cluster=self.use_cluster,
            intent=plan.intent,
        )
        if self.daily:
            processed_results = _apply_daily_insight(processed_results, query.limit)
        enrich_results_with_snapshots(processed_results)

        return ResearchRun(
            query=effective_query,
            started_at=started_at,
            finished_at=utc_now(),
            results=processed_results,
            plan=plan,
        )


def _apply_daily_insight(results: list[SourceResult], limit: int) -> list[SourceResult]:
    """Daily mode: re-score producthunt items by insight worthiness and re-rank.

    Keyword relevance is meaningless for a no-topic daily feed (every item gets
    the same neutral relevance), so the final ranking comes from the insight
    signal instead of the blended relevance score.
    """
    for result in results:
        if result.source != "producthunt":
            continue
        for item in result.items:
            score_product_insight(item)
        result.items.sort(key=lambda item: item.score, reverse=True)
        if limit is not None:
            result.items = result.items[:limit]
    return results
