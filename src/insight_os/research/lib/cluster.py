"""Two-pass greedy clustering of EvidenceItem objects.

Ported from vendor/last30days-skill/skills/last30days/scripts/lib/cluster.py
(271 lines, verified) and adapted to work with insight-os EvidenceItem objects
instead of vendor's Candidate dataclass.

Algorithm:
1. First pass: greedy token-overlap clustering around high-ranked leaders.
   - threshold 0.42 (breaking_news) / 0.48 (other clusterable intents)
2. Second pass: merge small clusters (≤3 items) by entity overlap ≥ 0.45.
   - Skip when both clusters are single-source (already grouped in pass 1)
   - Polymarket clusters never merge with non-polymarket (semantic mismatch)
3. MMR representative selection (lambda=0.75, limit=3) — for now we just
   return the top-N by score (the insight-os fusion step already picks
   representatives via `duplicate_of`; this layer is purely for clustering).

The function MUTATES items by setting `item.cluster_id` and returns the
same list.
"""

from __future__ import annotations

import re
from typing import Iterable

from insight_os.research.lib.dedupe import text_key
from insight_os.research.lib.schema import EvidenceItem

# Intents where clustering is meaningful. Other intents (how_to, product,
# concept) get one-cluster-per-item.
CLUSTERABLE_INTENTS: frozenset[str] = frozenset({"breaking_news", "opinion", "comparison", "prediction"})

# Stopwords used by the entity-overlap merge pass (vendor cluster.py:12-21).
_ENTITY_STOPWORDS: frozenset[str] = frozenset({
    "the", "a", "an", "to", "for", "how", "is", "in", "of", "on", "and",
    "with", "from", "by", "at", "this", "that", "it", "what", "are", "do",
    "can", "his", "her", "he", "she", "its", "was", "has", "new", "just",
    "says", "said", "will", "about", "after", "now", "all", "been", "here",
    "not", "out", "up", "more", "also", "but", "who", "year", "first",
    "make", "being", "making", "over", "into", "than", "they", "their",
    "would", "could", "get", "got", "some", "like", "back", "going",
    "breaking", "https", "http", "www", "com",
})


def _item_text(item: EvidenceItem) -> str:
    return " ".join(
        part for part in (item.title or "", item.summary or "") if part
    ).strip()


def _tokenize_for_similarity(text: str) -> set[str]:
    """Token set for similarity comparison. Reuses insight-os's text_key."""
    cleaned = text_key(text)
    return {t for t in cleaned.split() if t}


def _token_similarity(tokens_a: set[str], tokens_b: set[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    intersection = tokens_a & tokens_b
    smaller = min(len(tokens_a), len(tokens_b))
    return len(intersection) / smaller if smaller else 0.0


def _extract_entities(text: str) -> set[str]:
    """Proper-noun / number entities used for cross-source cluster merging.

    Vendor cluster.py:28-43. We keep proper nouns, ALL-CAPS words, words
    containing digits, and words of length ≥ 4; lowercase for comparison.
    """
    words = re.sub(r"[^\w\s]", " ", text).split()
    entities: set[str] = set()
    for word in words:
        lower = word.lower()
        if lower in _ENTITY_STOPWORDS or len(word) <= 2:
            continue
        if word[0].isupper() or word.isupper() or any(c.isdigit() for c in word) or len(word) >= 4:
            entities.add(lower)
    return entities


def _entity_overlap(entities_a: set[str], entities_b: set[str]) -> float:
    """Overlap coefficient (intersection / min), per vendor cluster.py:46-55."""
    if not entities_a or not entities_b:
        return 0.0
    smaller = min(len(entities_a), len(entities_b))
    return len(entities_a & entities_b) / smaller if smaller else 0.0


def _merge_entity_clusters(
    groups: list[list[EvidenceItem]],
    item_entities: dict[str, set[str]],
) -> list[list[EvidenceItem]]:
    """Second pass: merge small clusters (≤3 items) by entity overlap.

    Vendor cluster.py:161-243. Adapted to work on lists of EvidenceItem
    (no cluster_id strings).
    """
    if len(groups) < 2:
        return groups

    merged_into: dict[int, int] = {}
    for i in range(len(groups)):
        if i in merged_into or len(groups[i]) > 3:
            continue
        for j in range(i + 1, len(groups)):
            if j in merged_into or len(groups[j]) > 3:
                continue
            sources_i = {item.source for item in groups[i]}
            sources_j = {item.source for item in groups[j]}
            # Same single source → already covered by first pass.
            if sources_i == sources_j and len(sources_i) == 1:
                continue
            # Polymarket clusters do not merge with non-polymarket.
            poly_i = "polymarket" in sources_i
            poly_j = "polymarket" in sources_j
            if poly_i != poly_j:
                continue
            overlap = _entity_overlap(item_entities[i], item_entities[j])
            if overlap >= 0.45:
                merged_into[j] = i

    if not merged_into:
        return groups

    # Apply merges (in reverse order so indices stay valid).
    result: list[list[EvidenceItem]] = []
    for i, group in enumerate(groups):
        if i in merged_into:
            continue
        # Absorb any cluster j that maps to i.
        merged_group = list(group)
        for j, target in merged_into.items():
            if target == i:
                merged_group.extend(groups[j])
        result.append(merged_group)
    return result


def cluster_items(
    items: list[EvidenceItem],
    *,
    intent: str = "breaking_news",
    clusterable_intents: Iterable[str] = CLUSTERABLE_INTENTS,
) -> list[EvidenceItem]:
    """Cluster items by topic, mutating each item's `cluster_id` field.

    Returns the same list. Items with `intent` not in ``clusterable_intents``
    (or intent that doesn't benefit from clustering) get one-cluster-per-item.
    """
    if not items:
        return items

    # Non-clusterable intent: each item in its own cluster, no merging.
    if intent not in clusterable_intents:
        for index, item in enumerate(items, start=1):
            item.cluster_id = f"cluster-{index}"
        return items

    # Build token sets for first-pass similarity.
    item_tokens: dict[str, set[str]] = {
        item.identity(): _tokenize_for_similarity(_item_text(item)) for item in items
    }

    # First pass: greedy.
    threshold = 0.42 if intent == "breaking_news" else 0.48
    groups: list[list[EvidenceItem]] = []
    for item in items:
        cand_tokens = item_tokens[item.identity()]
        assigned = False
        for group in groups:
            leader = group[0]
            similarity = _token_similarity(cand_tokens, item_tokens[leader.identity()])
            if similarity >= threshold:
                group.append(item)
                assigned = True
                break
        if not assigned:
            groups.append([item])

    # Second pass: merge by entity overlap.
    if len(groups) >= 2:
        item_entities: dict[int, set[str]] = {}
        for i, group in enumerate(groups):
            entities: set[str] = set()
            for item in group:
                entities |= _extract_entities(_item_text(item))
            item_entities[i] = entities
        groups = _merge_entity_clusters(groups, item_entities)

    # Sort groups by top score, assign cluster_ids.
    groups.sort(key=lambda g: max(item.score for item in g), reverse=True)
    for index, group in enumerate(groups, start=1):
        cluster_id = f"cluster-{index}"
        for item in group:
            item.cluster_id = cluster_id

    return items
