"""Dynamic artifact planning after insights have been locked."""

from __future__ import annotations

import json
from typing import Any

from insight_os.product_insight.capabilities import ARTIFACT_KINDS
from insight_os.product_insight.models import (
    ArtifactBlock,
    ArtifactDeliverable,
    ArtifactPlan,
    Evidence,
    Experiment,
    InsightClaim,
)


class ArtifactPlanner:
    def __init__(self, provider: Any | None = None, model: str = "") -> None:
        self.provider = provider
        self.model = model

    def plan(
        self,
        insights: list[InsightClaim],
        evidence: list[Evidence],
        experiments: list[Experiment],
        *,
        channel: str = "markdown",
        available_kinds: set[str] | None = None,
    ) -> ArtifactPlan:
        available = (set(available_kinds or {"markdown"}) | {"markdown"}) & ARTIFACT_KINDS
        if self.provider is not None and self.model:
            try:
                raw = self.provider.generate_json(
                    self.model,
                    self._prompt(insights, evidence, experiments, channel, available),
                )
                plan = self._sanitize(raw, insights, evidence, experiments, channel, available)
                errors = validate_artifact_plan(plan, evidence, experiments, available)
                if not errors:
                    return plan
            except Exception:
                pass
        return self._fallback(insights, evidence, experiments, channel, available)

    @staticmethod
    def _fallback(
        insights: list[InsightClaim],
        evidence: list[Evidence],
        experiments: list[Experiment],
        channel: str,
        available: set[str],
    ) -> ArtifactPlan:
        lead = next((item for item in insights if item.kind in {"verdict", "inference"}), None)
        lead = lead or (insights[0] if insights else None)
        story_angle = lead.text if lead else "Evidence-first product research; no unsupported verdict is available yet."
        blocks = [ArtifactBlock(type="hero", purpose="Lead with the strongest supported conclusion", content=story_angle)]

        screenshot_added = False
        for item in evidence:
            screenshots = [asset for asset in item.assets if "screenshot" in asset.kind or (asset.mime_type or "").startswith("image/")]
            if not screenshots:
                continue
            block_type = "experience_screenshot" if item.kind in {"observation", "experiment"} else "source_screenshot"
            if block_type not in available:
                continue
            blocks.append(
                ArtifactBlock(
                    type=block_type,
                    purpose="Show the factual interface or observed result directly",
                    evidence_id=item.id,
                    inputs=[asset.id for asset in screenshots[:2]],
                )
            )
            screenshot_added = True
            break

        if not screenshot_added and "experience_screenshot" in available:
            experiment = next((item for item in experiments if item.screenshot_refs), None)
            if experiment:
                blocks.append(
                    ArtifactBlock(
                        type="experience_screenshot",
                        purpose="Show the stored experiment result",
                        experiment_id=experiment.id,
                        inputs=experiment.screenshot_refs[:2],
                    )
                )

        comparison_inputs = [
            item.id
            for item in evidence
            if item.metadata.get("competitor") or item.metadata.get("comparison")
        ]
        if len(comparison_inputs) >= 2 and "comparison_table" in available:
            blocks.append(
                ArtifactBlock(
                    type="comparison_table",
                    purpose="Compare alternatives on evidence-backed dimensions",
                    inputs=comparison_inputs,
                )
            )

        inference_ids = [item.id for item in insights if item.kind in {"inference", "verdict"}]
        if inference_ids and "generated_diagram" in available:
            blocks.append(
                ArtifactBlock(
                    type="generated_diagram",
                    purpose="Explain an abstract mechanism without replacing a factual UI screenshot",
                    inputs=inference_ids[:2],
                )
            )

        deliverables = _deliverables_for_channel(channel, available)
        return ArtifactPlan(
            story_angle=story_angle,
            blocks=blocks,
            deliverables=deliverables,
            rationale="Selected only media supported by stored evidence and currently available host capabilities.",
        )

    @staticmethod
    def _sanitize(
        raw: dict[str, Any],
        insights: list[InsightClaim],
        evidence: list[Evidence],
        experiments: list[Experiment],
        channel: str,
        available: set[str],
    ) -> ArtifactPlan:
        if not isinstance(raw, dict):
            raise ValueError("artifact plan must be an object")
        evidence_ids = {item.id for item in evidence}
        experiment_ids = {item.id for item in experiments}
        claim_ids = {item.id for item in insights}
        blocks: list[ArtifactBlock] = []
        for item in raw.get("blocks") or []:
            if not isinstance(item, dict):
                continue
            block_type = str(item.get("type") or "")
            if block_type != "hero" and block_type not in available:
                continue
            evidence_id = str(item.get("evidence_id") or "") or None
            experiment_id = str(item.get("experiment_id") or "") or None
            if evidence_id and evidence_id not in evidence_ids:
                continue
            if experiment_id and experiment_id not in experiment_ids:
                continue
            inputs = [
                str(value)
                for value in item.get("inputs") or []
                if str(value) in evidence_ids | experiment_ids | claim_ids or block_type in {"hero", "generated_diagram"}
            ]
            blocks.append(
                ArtifactBlock(
                    type=block_type,
                    purpose=str(item.get("purpose") or "").strip(),
                    content=str(item.get("content") or "").strip(),
                    evidence_id=evidence_id,
                    experiment_id=experiment_id,
                    inputs=inputs,
                    metadata=dict(item.get("metadata") or {}),
                )
            )
        if not blocks:
            raise ValueError("artifact plan has no usable blocks")
        deliverables = [
            ArtifactDeliverable.from_dict(item)
            for item in raw.get("deliverables") or []
            if isinstance(item, dict) and str(item.get("kind") or "") in available
        ]
        if not deliverables:
            deliverables = _deliverables_for_channel(channel, available)
        return ArtifactPlan(
            story_angle=str(raw.get("story_angle") or blocks[0].content or "Evidence-led product insight"),
            blocks=blocks,
            deliverables=deliverables,
            rationale=str(raw.get("rationale") or "Dynamic artifact plan"),
        )

    @staticmethod
    def _prompt(
        insights: list[InsightClaim],
        evidence: list[Evidence],
        experiments: list[Experiment],
        channel: str,
        available: set[str],
    ) -> str:
        state = {
            "channel": channel,
            "available_artifact_kinds": sorted(available),
            "insights": [item.to_dict() for item in insights],
            "evidence": [item.to_dict() for item in evidence],
            "experiments": [item.to_dict() for item in experiments],
        }
        return f"""Plan how to express completed product insights. Research is finished; do not add claims.
Return strict JSON: story_angle, blocks[type,purpose,content,evidence_id,experiment_id,inputs,metadata],
deliverables[kind,channel,pages,metadata], rationale.

Rules:
- Use a real source/experience screenshot for factual UI claims; generated images cannot replace it.
- Use tables for multi-product or package comparisons, diagrams for abstract mechanisms, PPT for executive summary.
- Every factual visual must point to stored evidence or an experiment.
- Select only available artifact kinds and use the smallest useful media mix.

STATE:
{json.dumps(state, ensure_ascii=False, sort_keys=True)}
"""


def validate_artifact_plan(
    plan: ArtifactPlan,
    evidence: list[Evidence],
    experiments: list[Experiment],
    available_kinds: set[str],
) -> list[str]:
    evidence_by_id = {item.id: item for item in evidence}
    experiment_by_id = {item.id: item for item in experiments}
    evidence_ids = set(evidence_by_id)
    experiment_ids = set(experiment_by_id)
    errors: list[str] = []
    for index, block in enumerate(plan.blocks, start=1):
        if block.type != "hero" and block.type not in available_kinds:
            errors.append(f"block {index} requests unavailable kind {block.type}")
        if block.evidence_id and block.evidence_id not in evidence_ids:
            errors.append(f"block {index} references unknown evidence {block.evidence_id}")
        if block.experiment_id and block.experiment_id not in experiment_ids:
            errors.append(f"block {index} references unknown experiment {block.experiment_id}")
        if block.type in {"source_screenshot", "experience_screenshot"} and not (
            block.evidence_id or block.experiment_id
        ):
            errors.append(f"block {index} screenshot has no evidence or experiment reference")
        if block.type in {"source_screenshot", "experience_screenshot"} and block.evidence_id in evidence_by_id:
            assets = evidence_by_id[block.evidence_id].assets
            if not any("screenshot" in asset.kind or (asset.mime_type or "").startswith("image/") for asset in assets):
                errors.append(f"block {index} references evidence without a screenshot asset")
        if block.type == "experience_screenshot" and block.experiment_id in experiment_by_id:
            if not experiment_by_id[block.experiment_id].screenshot_refs:
                errors.append(f"block {index} references an experiment without screenshots")
    for deliverable in plan.deliverables:
        if deliverable.kind not in available_kinds:
            errors.append(f"deliverable requests unavailable kind {deliverable.kind}")
    return errors


def _deliverables_for_channel(channel: str, available: set[str]) -> list[ArtifactDeliverable]:
    normalized = channel.lower().strip()
    preferences: list[str]
    if normalized in {"feishu", "wechat", "x", "xiaohongshu", "social", "daily"}:
        preferences = ["social_post", "markdown"]
    elif normalized in {"ppt", "presentation", "executive"}:
        preferences = ["pptx", "pdf", "markdown"]
    elif normalized in {"docx", "document", "deep_report", "report"}:
        preferences = ["docx", "pdf", "markdown"]
    else:
        preferences = [normalized, "markdown"]
    selected: list[ArtifactDeliverable] = []
    for kind in preferences:
        if kind in available and kind not in {item.kind for item in selected}:
            selected.append(ArtifactDeliverable(kind=kind, channel=channel, pages=1 if kind == "pptx" else None))
        if selected:
            break
    return selected or [ArtifactDeliverable(kind="markdown", channel=channel)]
