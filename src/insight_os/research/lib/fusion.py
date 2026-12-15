from __future__ import annotations

from collections import defaultdict

from insight_os.research.lib.dedupe import text_key
from insight_os.research.lib.schema import EvidenceItem


def fuse_cross_source_items(items: list[EvidenceItem]) -> list[EvidenceItem]:
    groups: dict[str, list[EvidenceItem]] = defaultdict(list)
    for item in items:
        key = _event_key(item)
        item.fusion_key = key
        groups[key].append(item)

    fused: list[EvidenceItem] = []
    for group_items in groups.values():
        group_items.sort(key=lambda item: item.score, reverse=True)
        representative = group_items[0]
        if len(group_items) > 1:
            representative.cross_refs = sorted(
                {
                    ref.provenance.url
                    for ref in group_items[1:]
                    if ref.provenance.url
                }
            )
            representative.provenance.raw.setdefault("fused_sources", sorted({item.source for item in group_items}))
            representative.score = round(min(100.0, representative.score + min(len(group_items) - 1, 5) * 2), 2)
            for duplicate in group_items[1:]:
                duplicate.duplicate_of = representative.identity()
        fused.append(representative)
    return sorted(fused, key=lambda item: item.score, reverse=True)


def _event_key(item: EvidenceItem) -> str:
    normalized = text_key(item.title)
    tokens = [token for token in normalized.split() if len(token) > 1]
    if not tokens:
        return normalized[:80]
    return " ".join(tokens[:10])
