from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from insight_os.research.lib.dates import get_date_range
from insight_os.research.lib.normalize import normalize_generic_item
from insight_os.research.lib.schema import CollectionStatus, EvidenceItem, ResearchQuery, SourceResult


def query_date_range(query: ResearchQuery) -> tuple[str, str]:
    return get_date_range(query.days)


def raw_to_evidence(
    raw: dict[str, Any],
    *,
    source: str,
    module_path: str,
    engine_name: str = "native",
) -> EvidenceItem:
    payload = dict(raw)
    raw_source = payload.get("source")
    if raw_source and raw_source != source:
        payload["_collector_source"] = raw_source
    payload["source"] = source
    return normalize_generic_item(payload, source, engine_name, Path(module_path))


def raw_items_to_result(
    *,
    source: str,
    raw_items: Iterable[dict[str, Any]],
    module_path: str,
    limit: int | None = None,
    error: str | None = None,
    status: CollectionStatus | None = None,
    engine_name: str = "native",
    cache_hit: bool = False,
    fetched_at: datetime | None = None,
) -> SourceResult:
    if fetched_at is not None:
        if fetched_at.utcoffset() is None:
            raise ValueError("Source retrieval timestamp must have a time zone")
        fetched_at = fetched_at.astimezone(timezone.utc)
    elif cache_hit:
        raise ValueError("Cached source results require their original retrieval time")

    items: list[EvidenceItem] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        item = raw_to_evidence(raw, source=source, module_path=module_path, engine_name=engine_name)
        if fetched_at is not None:
            item.provenance.retrieved_at = fetched_at
        items.append(item)
        if limit is not None and len(items) >= limit:
            break
    return SourceResult(source=source, items=items, error=error, status=status,
                        cache_hit=cache_hit, fetched_at=fetched_at.isoformat() if fetched_at is not None else None)


def payload_items(payload: Any, *keys: str) -> tuple[list[dict[str, Any]], str | None]:
    if isinstance(payload, tuple) and payload:
        payload = payload[0]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)], None
    if not isinstance(payload, dict):
        return [], None
    error = str(payload.get("error")) if payload.get("error") else None
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)], error
    return [], error
