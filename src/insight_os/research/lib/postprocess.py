from __future__ import annotations

from dataclasses import replace

from insight_os.research.lib.cluster import cluster_items
from insight_os.research.lib.dedupe import dedupe_items
from insight_os.research.lib.fusion import fuse_cross_source_items
from insight_os.research.lib.schema import EvidenceItem, SourceResult
from insight_os.research.lib.scoring import ScoreWeights, rescore_item
from insight_os.research.lib.signals import annotate_stream


def postprocess_results(
    results: list[SourceResult],
    window_days: int,
    weights: ScoreWeights | None = None,
    *,
    use_signals: bool = True,
    ranking_query: str = "",
    freshness_mode: str = "balanced_recent",
    use_cluster: bool = False,
    intent: str = "general",
) -> list[SourceResult]:
    all_items: list[EvidenceItem] = []
    for result in results:
        for item in result.items:
            all_items.append(rescore_item(item, window_days=window_days, weights=weights))

    # A5: explicit 5-signal annotation per item. Runs BEFORE fuse/dedupe so
    # the signals reflect each candidate's individual quality, not the
    # post-fusion group quality.
    if use_signals and all_items:
        annotate_stream(all_items, ranking_query=ranking_query, freshness_mode=freshness_mode)

    # A6: optional cluster step (default OFF). When on, sets item.cluster_id
    # so callers can group items by event. Pure additive — does not delete
    # or re-rank items; downstream dedupe still works on the same set.
    if use_cluster and all_items:
        cluster_items(all_items, intent=intent)

    # fuse → dedupe: 先按 fusion_key 跨源聚类（用 event key 抓强相关 item，标记
    # duplicate_of 指向组内 score 最高的 representative），再过一遍同源 URL/标题
    # 去重。原来的 dedupe → fuse 顺序会导致 reddit/x/hackernews 同事件 3 条
    # 同时进入前 N。
    fused = fuse_cross_source_items(all_items)
    deduped = dedupe_items(fused)
    active_ids = {item.identity() for item in deduped}

    processed: list[SourceResult] = []
    for result in results:
        source_items = [
            item
            for item in result.items
            if item.identity() in active_ids or item.duplicate_of
        ]
        processed.append(replace(result, items=source_items))
    return processed
