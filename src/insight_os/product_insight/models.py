"""Domain contracts for the Product Insight intelligence layer.

The research collectors deliberately stay outside this module.  These models
describe the durable state exchanged by a host agent, the Product Insight
core, and capability adapters.  Keeping the contracts free of a particular
agent runtime is what makes a case resumable across Codex, OpenClaw, or
Hermes.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal


CaseStatus = Literal["active", "paused", "complete", "failed"]
HypothesisStatus = Literal["open", "supported", "contradicted", "blocked"]
TaskStatus = Literal["pending", "in_progress", "complete", "blocked", "skipped"]
EvidenceKind = Literal["fact", "observation", "experiment"]
InsightKind = Literal["fact", "inference", "verdict"]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Product:
    id: str
    name: str
    url: str
    slug: str
    aliases: list[str] = field(default_factory=list)
    source_refs: list[dict[str, Any]] = field(default_factory=list)
    category: str = ""
    company_id: str | None = None
    tagline: str = ""
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Product":
        return cls(**_pick_fields(cls, value))


@dataclass
class ResearchBudget:
    max_searches: int = 20
    max_browser_minutes: int = 25
    max_tasks: int = 12
    max_artifacts: int = 6

    def to_dict(self) -> dict[str, int]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any] | None) -> "ResearchBudget":
        return cls(**_pick_fields(cls, value or {}))


@dataclass
class Hypothesis:
    id: str
    question: str
    priority: Literal["high", "medium", "low"] = "medium"
    status: HypothesisStatus = "open"
    confidence: float = 0.0
    evidence_ids: list[str] = field(default_factory=list)
    unresolved_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Hypothesis":
        return cls(**_pick_fields(cls, value))


@dataclass
class ResearchTask:
    id: str
    type: str
    goal: str
    supports: list[str] = field(default_factory=list)
    status: TaskStatus = "pending"
    tool: str = "host"
    inputs: dict[str, Any] = field(default_factory=dict)
    output_refs: list[str] = field(default_factory=list)
    cost: dict[str, float] = field(default_factory=dict)
    priority: Literal["high", "medium", "low"] = "medium"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ResearchTask":
        return cls(**_pick_fields(cls, value))


@dataclass
class ResearchPlan:
    research_goal: str
    hypotheses: list[Hypothesis]
    tasks: list[ResearchTask]
    version: int = 1
    expected_artifacts: list[str] = field(default_factory=list)
    stop_conditions: list[str] = field(default_factory=list)
    budget: ResearchBudget = field(default_factory=ResearchBudget)
    rationale: str = ""
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["budget"] = self.budget.to_dict()
        return value

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ResearchPlan":
        data = _pick_fields(cls, value)
        data["hypotheses"] = [Hypothesis.from_dict(item) for item in value.get("hypotheses") or []]
        data["tasks"] = [ResearchTask.from_dict(item) for item in value.get("tasks") or []]
        data["budget"] = ResearchBudget.from_dict(value.get("budget"))
        return cls(**data)


@dataclass
class ProductCase:
    id: str
    product_id: str
    product_slug: str
    objective: str
    status: CaseStatus = "active"
    current_plan_version: int = 0
    started_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    completed_at: str | None = None
    unresolved_questions: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ProductCase":
        return cls(**_pick_fields(cls, value))


@dataclass
class AssetRef:
    id: str
    kind: str
    path: str | None = None
    url: str | None = None
    mime_type: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AssetRef":
        return cls(**_pick_fields(cls, value))


@dataclass
class EvidenceSource:
    captured_at: str
    url: str | None = None
    title: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "EvidenceSource":
        return cls(**_pick_fields(cls, value))


@dataclass
class Evidence:
    id: str
    product_id: str
    case_id: str
    run_id: str
    kind: EvidenceKind
    source: EvidenceSource
    excerpt: str = ""
    observation: str = ""
    assets: list[AssetRef] = field(default_factory=list)
    supports: list[str] = field(default_factory=list)
    contradicts: list[str] = field(default_factory=list)
    reliability: float = 0.5
    freshness: str | None = None
    stable_key: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["source"] = self.source.to_dict()
        value["assets"] = [asset.to_dict() for asset in self.assets]
        return value

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Evidence":
        data = _pick_fields(cls, value)
        data["source"] = EvidenceSource.from_dict(value.get("source") or {})
        data["assets"] = [AssetRef.from_dict(item) for item in value.get("assets") or []]
        return cls(**data)


@dataclass
class Experiment:
    id: str
    case_id: str
    claim_id: str
    task: str
    steps: list[dict[str, Any]]
    expected: str
    observed: str
    result: str
    duration_seconds: float | None = None
    screenshot_refs: list[str] = field(default_factory=list)
    status: Literal["passed", "failed", "partial", "blocked"] = "partial"
    created_at: str = field(default_factory=utc_now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Experiment":
        return cls(**_pick_fields(cls, value))


@dataclass
class InsightClaim:
    id: str
    case_id: str
    text: str
    kind: InsightKind
    evidence_ids: list[str]
    confidence: float
    caveats: list[str] = field(default_factory=list)
    priority: Literal["high", "medium", "low"] = "medium"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "InsightClaim":
        return cls(**_pick_fields(cls, value))


@dataclass
class ArtifactBlock:
    type: str
    purpose: str
    content: str = ""
    evidence_id: str | None = None
    experiment_id: str | None = None
    inputs: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ArtifactBlock":
        return cls(**_pick_fields(cls, value))


@dataclass
class ArtifactDeliverable:
    kind: str
    channel: str = ""
    pages: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ArtifactDeliverable":
        return cls(**_pick_fields(cls, value))


@dataclass
class ArtifactPlan:
    story_angle: str
    blocks: list[ArtifactBlock]
    deliverables: list[ArtifactDeliverable]
    rationale: str = ""
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "story_angle": self.story_angle,
            "blocks": [item.to_dict() for item in self.blocks],
            "deliverables": [item.to_dict() for item in self.deliverables],
            "rationale": self.rationale,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ArtifactPlan":
        return cls(
            story_angle=str(value.get("story_angle") or ""),
            blocks=[ArtifactBlock.from_dict(item) for item in value.get("blocks") or []],
            deliverables=[ArtifactDeliverable.from_dict(item) for item in value.get("deliverables") or []],
            rationale=str(value.get("rationale") or ""),
            created_at=str(value.get("created_at") or utc_now_iso()),
        )


@dataclass
class Artifact:
    id: str
    case_id: str
    kind: str
    purpose: str
    file_ref: str
    source_claim_ids: list[str]
    version: int = 1
    stable_key: str = ""
    created_at: str = field(default_factory=utc_now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Artifact":
        return cls(**_pick_fields(cls, value))


@dataclass
class CompletionDecision:
    done: bool
    reasons: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _pick_fields(cls: type, value: dict[str, Any]) -> dict[str, Any]:
    names = cls.__dataclass_fields__
    return {key: item for key, item in value.items() if key in names}
