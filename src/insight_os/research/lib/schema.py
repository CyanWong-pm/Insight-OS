from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def isoformat(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@dataclass(frozen=True)
class ResearchQuery:
    topic: str
    days: int = 30
    limit: int = 10
    sources: list[str] | None = None
    query_type: str = "auto"
    depth: str = "default"
    entities: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class Engagement:
    score: float | None = None
    num_comments: int | None = None
    upvote_ratio: float | None = None
    likes: int | None = None
    reposts: int | None = None
    replies: int | None = None
    quotes: int | None = None
    views: int | None = None
    shares: int | None = None
    collects: int | None = None
    danmaku: int | None = None
    voteups: int | None = None
    reads: int | None = None
    hot_value: float | None = None
    favorites: int | None = None
    forks: int | None = None
    stars: int | None = None
    open_issues: int | None = None
    authors: int | None = None
    categories: int | None = None
    points: int | None = None

    @classmethod
    def from_dict(cls, value: dict[str, Any] | None) -> "Engagement":
        if not value:
            return cls()
        aliases = {
            "comments": "num_comments",
            "comment_count": "num_comments",
            "digg_count": "likes",
            "play_count": "views",
            "liked_count": "likes",
            "collected_count": "collects",
        }
        fields = cls.__dataclass_fields__
        data: dict[str, Any] = {}
        for key, raw in value.items():
            target = aliases.get(key, key)
            if target in fields and raw is not None:
                data[target] = _coerce_number(raw)
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in self.__dict__.items()
            if value is not None
        }


@dataclass
class SubScores:
    relevance: float = 0.0
    recency: float = 0.0
    engagement: float = 0.0
    authority: float = 0.0
    provenance: float = 0.0

    def to_dict(self) -> dict[str, float]:
        return {
            "relevance": round(self.relevance, 2),
            "recency": round(self.recency, 2),
            "engagement": round(self.engagement, 2),
            "authority": round(self.authority, 2),
            "provenance": round(self.provenance, 2),
        }


@dataclass
class Provenance:
    source: str
    url: str
    retrieved_at: datetime
    published_at: datetime | None = None
    external_id: str | None = None
    author: str | None = None
    snapshot_id: str | None = None
    date_confidence: Literal["high", "med", "low"] = "low"
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "url": self.url,
            "retrieved_at": isoformat(self.retrieved_at),
            "published_at": isoformat(self.published_at),
            "external_id": self.external_id,
            "author": self.author,
            "snapshot_id": self.snapshot_id,
            "date_confidence": self.date_confidence,
            "raw": self.raw,
        }


# --- Planner dataclasses (port from vendor/last30days-skill/.../lib/schema.py:42-69) ---


@dataclass(frozen=True)
class SubQuery:
    """Planner-emitted retrieval unit."""

    label: str
    search_query: str
    ranking_query: str
    sources: list[str]
    weight: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "search_query": self.search_query,
            "ranking_query": self.ranking_query,
            "sources": list(self.sources),
            "weight": self.weight,
        }


@dataclass(frozen=True)
class QueryPlan:
    """Planner output: an intent-typed plan with 1-5 subqueries and per-source weights."""

    intent: str
    freshness_mode: str
    cluster_mode: str
    raw_topic: str
    subqueries: list[SubQuery]
    source_weights: dict[str, float]
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "freshness_mode": self.freshness_mode,
            "cluster_mode": self.cluster_mode,
            "raw_topic": self.raw_topic,
            "subqueries": [sq.to_dict() for sq in self.subqueries],
            "source_weights": dict(self.source_weights),
            "notes": list(self.notes),
        }


@dataclass
class EvidenceItem:
    title: str
    summary: str
    source: str
    score: float
    provenance: Provenance
    tags: list[str] = field(default_factory=list)
    engagement: Engagement = field(default_factory=Engagement)
    relevance: float = 0.5
    subscores: SubScores = field(default_factory=SubScores)
    fusion_key: str | None = None
    duplicate_of: str | None = None
    cross_refs: list[str] = field(default_factory=list)
    cluster_id: str | None = None
    # A5: explicit 5-signal annotation, populated by signals.annotate_stream.
    # Mirrors the 5 subscores but at a more granular level (raw + normalized).
    signals: dict[str, Any] = field(default_factory=dict)

    def identity(self) -> str:
        external_id = self.provenance.external_id or self.provenance.url
        return f"{self.source}:{external_id}".lower()

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "summary": self.summary,
            "source": self.source,
            "score": self.score,
            "tags": self.tags,
            "engagement": self.engagement.to_dict(),
            "relevance": self.relevance,
            "subscores": self.subscores.to_dict(),
            "signals": dict(self.signals),
            "fusion_key": self.fusion_key,
            "duplicate_of": self.duplicate_of,
            "cross_refs": self.cross_refs,
            "cluster_id": self.cluster_id,
            "provenance": self.provenance.to_dict(),
        }


CollectionStatus = Literal["ok", "empty", "partial", "not_configured", "login_required", "rate_limited", "failed"]


@dataclass
class SourceResult:
    source: str
    items: list[EvidenceItem] = field(default_factory=list)
    error: str | None = None
    status: CollectionStatus | None = None
    cache_hit: bool = False
    fetched_at: str | None = None

    def __post_init__(self) -> None:
        if self.status is None:
            if self.error:
                self.status = "partial" if self.items else "failed"
            else:
                self.status = "ok" if self.items else "empty"

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "items": [item.to_dict() for item in self.items],
            "error": self.error,
            "status": self.status,
            "cache_hit": self.cache_hit,
            "fetched_at": self.fetched_at,
        }


@dataclass
class ResearchRun:
    query: ResearchQuery
    started_at: datetime
    finished_at: datetime
    results: list[SourceResult]
    plan: QueryPlan | None = None

    @property
    def items(self) -> list[EvidenceItem]:
        seen: set[str] = set()
        items: list[EvidenceItem] = []
        for result in self.results:
            for item in result.items:
                if item.duplicate_of:
                    continue
                identity = item.identity()
                if identity in seen:
                    continue
                seen.add(identity)
                items.append(item)
        return sorted(items, key=lambda item: item.score, reverse=True)

    @property
    def all_items(self) -> list[EvidenceItem]:
        seen: set[str] = set()
        items: list[EvidenceItem] = []
        for result in self.results:
            for item in result.items:
                identity = item.identity()
                if identity in seen:
                    continue
                seen.add(identity)
                items.append(item)
        return sorted(items, key=lambda item: item.score, reverse=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": {
                "topic": self.query.topic,
                "days": self.query.days,
                "limit": self.query.limit,
                "sources": self.query.sources,
                "query_type": self.query.query_type,
                "depth": self.query.depth,
                "entities": self.query.entities,
            },
            "started_at": isoformat(self.started_at),
            "finished_at": isoformat(self.finished_at),
            "plan": self.plan.to_dict() if self.plan else None,
            "results": [result.to_dict() for result in self.results],
            "items": [item.to_dict() for item in self.items],
        }


def _coerce_number(value: Any) -> int | float:
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        text = value.strip().lower().replace(",", "")
        multiplier = 1
        units = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000, "万": 10_000, "亿": 100_000_000}
        if text and text[-1] in units:
            multiplier = units[text[-1]]
            text = text[:-1]
        try:
            number = float(text) * multiplier
        except ValueError:
            return 0
        if not (float("-inf") < number < float("inf")):
            return 0
        return int(number) if number.is_integer() else number
    return 0
