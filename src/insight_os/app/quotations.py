"""Stable IDs for literal source passages, avoiding lossy LLM retyping."""
from __future__ import annotations

import copy
from typing import Any


def source_passages(source_id: str, excerpt: str) -> list[dict[str, str]]:
    passages = []
    start = 0
    while start < len(excerpt):
        end = min(start + 140, len(excerpt))
        if end < len(excerpt):
            boundary = max(excerpt.rfind("\n", start + 50, end), excerpt.rfind(". ", start + 50, end))
            if boundary > start:
                end = boundary + 1
        if 0 < len(excerpt) - end < 12:
            end = len(excerpt)
        text = excerpt[start:end].strip()
        if text:
            passages.append({"id": f"{source_id}-Q{len(passages) + 1}", "text": text})
        start = end
    return passages


def bind_source_quotes(value: Any, sources: list[dict]) -> Any:
    """Resolve explicit valid IDs; never guess evidence for a claim.

    Legacy exact source_quotes remain supported. When IDs are provided, resolve
    only from that exact source. Invalid IDs fail the existing quote validator.
    """
    if not isinstance(value, dict):
        return value
    result = copy.deepcopy(value)
    catalog = {source["id"]: {passage["id"]: passage["text"] for passage in source_passages(source["id"], source["excerpt"])} for source in sources}
    claims = result.get("claims")
    if not isinstance(claims, list):
        return result
    for claim in claims:
        if not isinstance(claim, dict) or "source_quote_ids" not in claim:
            continue
        chosen = claim["source_quote_ids"]
        claim["source_quotes"] = {}
        source_ids = claim.get("source_ids")
        if not isinstance(chosen, dict) or not isinstance(source_ids, list) or any(not isinstance(sid, str) for sid in source_ids):
            continue
        if set(chosen) != set(source_ids):
            continue
        for source_id, passage_id in chosen.items():
            if isinstance(source_id, str) and isinstance(passage_id, str):
                quote = catalog.get(source_id, {}).get(passage_id)
                if quote:
                    claim["source_quotes"][source_id] = quote
    return result
