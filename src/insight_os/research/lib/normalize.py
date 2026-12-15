from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Literal

from insight_os.research.lib.schema import Engagement, EvidenceItem, Provenance, utc_now


Normalizer = Callable[[Dict[str, Any], str, str, Path], EvidenceItem]


def normalize_vendor_item(
    item: dict[str, Any],
    source_filter: str,
    engine_name: str,
    script_path: Path,
) -> EvidenceItem:
    normalizer = NORMALIZERS.get(str(item.get("source") or source_filter), normalize_generic_item)
    return normalizer(item, source_filter, engine_name, script_path)


def normalize_generic_item(
    item: dict[str, Any],
    source_filter: str,
    engine_name: str,
    script_path: Path,
) -> EvidenceItem:
    source = str(item.get("source") or source_filter)
    url = str(item.get("url") or item.get("link") or item.get("href") or f"file://{script_path}")
    published_at = parse_datetime(
        item.get("published_at")
        or item.get("published")
        or item.get("created_at")
        or item.get("updated_at")
        or item.get("date")
    )
    engagement = Engagement.from_dict(item.get("engagement") or item.get("stats") or item.get("metrics") or {})
    # vendor 标准化后的 wire format 把 raw collector 阶段的 `relevance` 重命名为
    # `relevance_hint`; 0-1 浮点。优先读 vendor 的标准字段，回退到 raw `relevance`。
    relevance = (
        item.get("relevance_hint")
        or item.get("relevance")
        or item.get("local_relevance")
        or 0.5
    )
    title = str(item.get("title") or item.get("name") or item.get("text") or f"{source} item")[:220]
    summary = str(
        item.get("summary")
        or item.get("desc")
        or item.get("excerpt")
        or item.get("description")
        or item.get("body")
        or item.get("text")
        or item.get("content")
        or item.get("snippet")
        or ""
    )[:1000]
    raw_score = item.get("score")
    if raw_score is None:
        raw_score = item.get("final_score") or item.get("local_rank_score") or 1.0
    date_confidence = str(item.get("date_confidence") or "low")
    if date_confidence not in {"high", "med", "low"}:
        date_confidence = "low"
    return EvidenceItem(
        title=title,
        summary=summary,
        source=source,
        score=float(raw_score),
        tags=list(item.get("hashtags") or item.get("tags") or []),
        engagement=engagement,
        relevance=float(relevance),
        provenance=Provenance(
            source=source,
            url=url,
            retrieved_at=utc_now(),
            published_at=published_at,
            external_id=_first_string(item, ("id", "item_id", "candidate_id")),
            author=str(item.get("author") or item.get("author_name") or item.get("author_handle") or "")
            or None,
            date_confidence=date_confidence,  # type: ignore[arg-type]
            raw={"engine": engine_name, "payload": item},
        ),
    )


def parse_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def infer_date_confidence(published_at: datetime | None) -> Literal["high", "med", "low"]:
    """Map a parsed publication timestamp to vendor's three-tier confidence.

    Native sources feed in ISO 8601 / Unix timestamps that we have parsed ourselves,
    so we treat successful parses as "high". Anything we couldn't parse is "low".
    Vendor items usually carry date_confidence directly in the wire payload and
    should be preserved verbatim; this helper is only for the native path.
    """
    return "high" if published_at is not None else "low"


def _first_string(item: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        if item.get(key) is not None:
            return str(item[key])
    return None


NORMALIZERS: dict[str, Normalizer] = {}
