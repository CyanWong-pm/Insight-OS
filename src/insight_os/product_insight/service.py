"""Application service joining the domain core to existing Insight OS code."""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

from insight_os.product_insight.artifacts import ArtifactPlanner, validate_artifact_plan
from insight_os.product_insight.capabilities import CapabilityRegistry, DEFAULT_CAPABILITIES
from insight_os.product_insight.insights import InsightEngine, InsightSynthesisResult, validate_claims
from insight_os.product_insight.models import (
    Artifact,
    ArtifactPlan,
    AssetRef,
    Evidence,
    EvidenceSource,
    Experiment,
    InsightClaim,
    Product,
    ProductCase,
    ResearchBudget,
    ResearchPlan,
    utc_now_iso,
)
from insight_os.product_insight.planner import DynamicResearchPlanner, validate_research_plan
from insight_os.product_insight.store import ProductInsightStore
from insight_os.research.lib.schema import EvidenceItem


class ProductInsightService:
    def __init__(
        self,
        store: ProductInsightStore | None = None,
        *,
        provider: Any | None = None,
        model: str = "",
        capabilities: CapabilityRegistry | None = None,
    ) -> None:
        self.store = store or ProductInsightStore()
        self.capabilities = capabilities or DEFAULT_CAPABILITIES
        self.planner = DynamicResearchPlanner(provider, model)
        self.insight_engine = InsightEngine(provider, model)
        self.artifact_planner = ArtifactPlanner(provider, model)

    def start_case(
        self,
        *,
        name: str,
        url: str,
        objective: str,
        tagline: str = "",
        category: str = "",
        aliases: list[str] | None = None,
        source: str = "manual",
        source_ref: str = "",
        interests: list[str] | None = None,
        budget: ResearchBudget | None = None,
        create_plan: bool = True,
    ) -> dict[str, Any]:
        slug = slugify(name)
        product = self.store.find_product(url=url, slug=slug) or Product(
            id=new_id("product"),
            name=name.strip(),
            url=url.strip(),
            slug=slug,
        )
        product.name = name.strip() or product.name
        product.url = url.strip() or product.url
        product.tagline = tagline.strip() or product.tagline
        product.category = category.strip() or product.category
        product.aliases = list(dict.fromkeys([*product.aliases, *(aliases or [])]))
        if source or source_ref:
            ref = {"source": source, "ref": source_ref or url, "captured_at": utc_now_iso()}
            if ref not in product.source_refs:
                product.source_refs.append(ref)
        product = self.store.upsert_product(product)

        case = ProductCase(
            id=new_id("case"),
            product_id=product.id,
            product_slug=product.slug,
            objective=objective.strip() or f"Determine what is genuinely new and useful about {product.name}.",
            metadata={"host_capabilities": self.capabilities.to_dict()},
        )
        self.store.create_case(case)
        plan: ResearchPlan | None = None
        if create_plan:
            related = self.store.related_products(product.id)
            plan = self.planner.create_plan(
                product,
                case.objective,
                interests=interests or [],
                related_products=related,
                capabilities=self.capabilities.names(),
                budget=budget,
            )
            self.store.save_plan(case.id, plan)
        return self.store.load_state(case.id)

    def replan(self, case_id: str, *, reason: str = "information gap review") -> ResearchPlan:
        case = self.store.load_case(case_id)
        product = self.store.get_product(case.product_id)
        current = self.store.load_plan(case_id)
        if current is None:
            plan = self.planner.create_plan(
                product,
                case.objective,
                related_products=self.store.related_products(product.id),
                capabilities=self.capabilities.names(),
            )
        else:
            plan = self.planner.replan(
                case,
                product,
                current,
                self.store.list_evidence(case_id),
                self.store.list_experiments(case_id),
                capabilities=self.capabilities.names(),
                reason=reason,
            )
        return self.store.save_plan(case_id, plan, reason="plan.replanned")

    def save_host_plan(self, case_id: str, value: dict[str, Any]) -> ResearchPlan:
        self.store.load_case(case_id)
        plan = ResearchPlan.from_dict(value)
        errors = validate_research_plan(plan)
        if errors:
            raise ValueError("invalid research plan: " + "; ".join(errors))
        plan.rationale = plan.rationale or "Plan supplied by the host agent and validated by the domain core."
        return self.store.save_plan(case_id, plan, reason="plan.host_saved")

    def checkpoint(
        self,
        case_id: str,
        *,
        task_id: str = "",
        task_status: str | None = None,
        output_refs: list[str] | None = None,
        cost: dict[str, float] | None = None,
        case_status: str | None = None,
        unresolved_questions: list[str] | None = None,
    ) -> dict[str, Any]:
        if task_status and task_status not in {"pending", "in_progress", "complete", "blocked", "skipped"}:
            raise ValueError("invalid task status")
        if case_status and case_status not in {"active", "paused", "failed"}:
            raise ValueError("invalid case status")
        if task_id:
            plan = self.store.load_plan(case_id)
            if plan is None:
                raise ValueError("case has no research plan")
            task = next((item for item in plan.tasks if item.id == task_id), None)
            if task is None:
                raise ValueError(f"unknown task: {task_id}")
            if task_status:
                task.status = task_status
            task.output_refs = list(dict.fromkeys([*task.output_refs, *(output_refs or [])]))
            task.cost.update(cost or {})
            plan.rationale = f"Checkpointed {task.id} as {task.status}; prior plan decisions were preserved."
            self.store.save_plan(case_id, plan, reason="case.checkpoint")
        case = self.store.load_case(case_id)
        changed = False
        if case_status:
            case.status = case_status
            changed = True
        if unresolved_questions is not None:
            case.unresolved_questions = list(dict.fromkeys(item for item in unresolved_questions if item.strip()))
            changed = True
        if changed:
            self.store.update_case(
                case,
                event_type="case.checkpoint",
                event={
                    "status": case.status,
                    "unresolved_questions": case.unresolved_questions,
                    "task_id": task_id or None,
                },
            )
        return self.store.load_state(case_id)

    def add_evidence(
        self,
        case_id: str,
        *,
        kind: str,
        run_id: str = "manual",
        url: str = "",
        title: str = "",
        excerpt: str = "",
        observation: str = "",
        supports: list[str] | None = None,
        contradicts: list[str] | None = None,
        reliability: float = 0.5,
        freshness: str | None = None,
        assets: list[AssetRef] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[Evidence, bool]:
        if kind not in {"fact", "observation", "experiment"}:
            raise ValueError("evidence kind must be fact, observation, or experiment")
        if not excerpt.strip() and not observation.strip():
            raise ValueError("evidence requires excerpt or observation")
        case = self.store.load_case(case_id)
        evidence = Evidence(
            id=new_id("evidence"),
            product_id=case.product_id,
            case_id=case_id,
            run_id=run_id,
            kind=kind,
            source=EvidenceSource(url=url or None, title=title or None, captured_at=utc_now_iso()),
            excerpt=excerpt.strip(),
            observation=observation.strip(),
            assets=list(assets or []),
            supports=list(supports or []),
            contradicts=list(contradicts or []),
            reliability=max(0.0, min(float(reliability), 1.0)),
            freshness=freshness,
            metadata=dict(metadata or {}),
        )
        return self.store.add_evidence(evidence)

    def ingest_research_item(self, case_id: str, item: EvidenceItem, *, run_id: str = "research") -> tuple[Evidence, bool]:
        raw = item.provenance.raw or {}
        screenshots = ((raw.get("browser") or {}).get("summary") or {}).get("screenshots") or []
        assets = [
            AssetRef(
                id=new_id("asset"),
                kind="source_screenshot",
                path=str(path),
                mime_type=_image_mime(str(path)),
            )
            for path in screenshots
        ]
        excerpt = item.summary.strip() or str(raw.get("description") or raw.get("tagline") or "").strip()
        return self.add_evidence(
            case_id,
            kind="fact",
            run_id=run_id,
            url=item.provenance.url,
            title=item.title,
            excerpt=excerpt,
            reliability=max(0.5, min(item.subscores.provenance / 100.0, 1.0)),
            freshness=item.provenance.published_at.isoformat() if item.provenance.published_at else None,
            assets=assets,
            metadata={
                "source": item.source,
                "external_id": item.provenance.external_id,
                "snapshot_id": item.provenance.snapshot_id,
                "engagement": item.engagement.to_dict(),
            },
        )

    def record_experiment(
        self,
        case_id: str,
        *,
        claim_id: str,
        task: str,
        steps: list[dict[str, Any]],
        expected: str,
        observed: str,
        result: str,
        status: str = "partial",
        duration_seconds: float | None = None,
        screenshot_refs: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[Experiment, Evidence]:
        if status not in {"passed", "failed", "partial", "blocked"}:
            raise ValueError("invalid experiment status")
        experiment = Experiment(
            id=new_id("experiment"),
            case_id=case_id,
            claim_id=claim_id,
            task=task,
            steps=steps,
            expected=expected,
            observed=observed,
            result=result,
            status=status,
            duration_seconds=duration_seconds,
            screenshot_refs=list(screenshot_refs or []),
            metadata=dict(metadata or {}),
        )
        self.store.add_experiment(experiment)
        supports = [claim_id] if status == "passed" else []
        contradicts = [claim_id] if status == "failed" else []
        evidence, _ = self.add_evidence(
            case_id,
            kind="experiment",
            run_id=experiment.id,
            title=task,
            observation=observed or result,
            supports=supports,
            contradicts=contradicts,
            reliability=0.9 if status in {"passed", "failed"} else 0.65,
            assets=[
                AssetRef(
                    id=new_id("asset"),
                    kind="experience_screenshot",
                    path=path,
                    mime_type=_image_mime(path),
                    metadata={"experiment_id": experiment.id},
                )
                for path in experiment.screenshot_refs
            ],
            metadata={"experiment_id": experiment.id, "expected": expected, "result": result},
        )
        return experiment, evidence

    def completion_gate(
        self,
        case_id: str,
        *,
        searches_used: int = 0,
        browser_minutes_used: float = 0.0,
        marginal_information_gain_low: bool = False,
    ):
        return self.planner.completion_gate(
            self.store.load_case(case_id),
            self.store.load_plan(case_id),
            self.store.list_evidence(case_id),
            self.store.list_experiments(case_id),
            searches_used=searches_used,
            browser_minutes_used=browser_minutes_used,
            marginal_information_gain_low=marginal_information_gain_low,
        )

    def synthesize(self, case_id: str) -> InsightSynthesisResult:
        result = self.insight_engine.synthesize(
            self.store.load_case(case_id),
            self.store.list_evidence(case_id),
            self.store.list_experiments(case_id),
        )
        self.store.save_insights(case_id, result.claims)
        return result

    def save_host_insights(self, case_id: str, value: list[dict[str, Any]]) -> list[InsightClaim]:
        self.store.load_case(case_id)
        claims: list[InsightClaim] = []
        for index, item in enumerate(value, start=1):
            payload = dict(item)
            payload["id"] = str(payload.get("id") or f"C{index}")
            payload["case_id"] = case_id
            claims.append(InsightClaim.from_dict(payload))
        errors = validate_claims(claims, self.store.list_evidence(case_id))
        if errors:
            raise ValueError("insight evidence gate failed: " + "; ".join(errors))
        return self.store.save_insights(case_id, claims)

    def plan_artifacts(
        self,
        case_id: str,
        *,
        channel: str = "markdown",
        available_kinds: set[str] | None = None,
    ):
        available = set(available_kinds or self.capabilities.artifact_kinds() or {"markdown"})
        plan = self.artifact_planner.plan(
            self.store.list_insights(case_id),
            self.store.list_evidence(case_id),
            self.store.list_experiments(case_id),
            channel=channel,
            available_kinds=available,
        )
        return self.store.save_artifact_plan(case_id, plan)

    def save_host_artifact_plan(
        self,
        case_id: str,
        value: dict[str, Any],
        *,
        available_kinds: set[str],
    ) -> ArtifactPlan:
        plan = ArtifactPlan.from_dict(value)
        available = set(available_kinds) | {"markdown"}
        errors = validate_artifact_plan(
            plan,
            self.store.list_evidence(case_id),
            self.store.list_experiments(case_id),
            available,
        )
        if errors:
            raise ValueError("artifact plan validation failed: " + "; ".join(errors))
        return self.store.save_artifact_plan(case_id, plan)

    def register_artifact(
        self,
        case_id: str,
        *,
        kind: str,
        purpose: str,
        file_ref: str,
        source_claim_ids: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[Artifact, bool]:
        existing = self.store.list_artifacts(case_id)
        version = 1 + max((item.version for item in existing if item.kind == kind), default=0)
        artifact = Artifact(
            id=new_id("artifact"),
            case_id=case_id,
            kind=kind,
            purpose=purpose,
            file_ref=file_ref,
            source_claim_ids=list(source_claim_ids or []),
            version=version,
            metadata=dict(metadata or {}),
        )
        return self.store.register_artifact(artifact)

    def complete_case(self, case_id: str) -> ProductCase:
        decision = self.completion_gate(case_id)
        if not decision.done:
            raise ValueError("case does not pass completion gate: " + "; ".join(decision.gaps))
        case = self.store.load_case(case_id)
        case.status = "complete"
        return self.store.update_case(
            case,
            event_type="case.completed",
            event={"completion_gate": decision.to_dict()},
        )


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", value.lower()).strip("-")
    return slug[:72] or "product"


def _image_mime(path: str) -> str | None:
    suffix = Path(path).suffix.lower()
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(suffix)
