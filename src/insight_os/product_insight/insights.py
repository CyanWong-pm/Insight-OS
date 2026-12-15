"""Evidence-gated insight synthesis with an explicit contradiction pass."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from insight_os.product_insight.models import Evidence, Experiment, InsightClaim, ProductCase


@dataclass
class InsightSynthesisResult:
    claims: list[InsightClaim]
    rejected: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "claims": [claim.to_dict() for claim in self.claims],
            "rejected": list(self.rejected),
            "warnings": list(self.warnings),
        }


class InsightEngine:
    def __init__(self, provider: Any | None = None, model: str = "") -> None:
        self.provider = provider
        self.model = model

    def synthesize(
        self,
        case: ProductCase,
        evidence: list[Evidence],
        experiments: list[Experiment],
    ) -> InsightSynthesisResult:
        if self.provider is not None and self.model and evidence:
            try:
                raw = self.provider.generate_json(self.model, self._prompt(case, evidence, experiments))
                candidates = self._parse_claims(case.id, raw)
                if not candidates:
                    candidates = self._facts_only(case.id, evidence)
            except Exception:
                candidates = self._facts_only(case.id, evidence)
        else:
            candidates = self._facts_only(case.id, evidence)

        self._contradiction_pass(candidates, evidence)
        accepted: list[InsightClaim] = []
        rejected: list[dict[str, Any]] = []
        warnings: list[str] = []
        for claim in candidates:
            errors = validate_claim(claim, evidence)
            if errors:
                rejected.append({"claim": claim.to_dict(), "errors": errors})
                continue
            if claim.kind in {"inference", "verdict"} and len(_independent_sources(claim, evidence)) == 1:
                warnings.append(f"{claim.id} is based on a single independent source.")
            accepted.append(claim)
        return InsightSynthesisResult(claims=accepted, rejected=rejected, warnings=warnings)

    @staticmethod
    def _facts_only(case_id: str, evidence: list[Evidence]) -> list[InsightClaim]:
        claims: list[InsightClaim] = []
        ranked = sorted(evidence, key=lambda item: (-item.reliability, item.id))
        for item in ranked:
            text = (item.observation or item.excerpt).strip()
            if not text:
                continue
            claims.append(
                InsightClaim(
                    id=f"C{len(claims) + 1}",
                    case_id=case_id,
                    text=text,
                    kind="fact",
                    evidence_ids=[item.id],
                    confidence=item.reliability,
                    priority="medium",
                )
            )
            if len(claims) >= 5:
                break
        return claims

    @staticmethod
    def _parse_claims(case_id: str, raw: dict[str, Any]) -> list[InsightClaim]:
        if not isinstance(raw, dict):
            return []
        claims: list[InsightClaim] = []
        for index, item in enumerate(raw.get("claims") or [], start=1):
            if not isinstance(item, dict) or not str(item.get("text") or "").strip():
                continue
            kind = str(item.get("kind") or "inference").lower()
            if kind not in {"fact", "inference", "verdict"}:
                kind = "inference"
            priority = str(item.get("priority") or "medium").lower()
            if priority not in {"high", "medium", "low"}:
                priority = "medium"
            try:
                confidence = max(0.0, min(float(item.get("confidence", 0.5)), 1.0))
            except (TypeError, ValueError):
                confidence = 0.5
            claims.append(
                InsightClaim(
                    id=f"C{index}",
                    case_id=case_id,
                    text=str(item["text"]).strip(),
                    kind=kind,
                    evidence_ids=[str(value) for value in item.get("evidence_ids") or []],
                    confidence=confidence,
                    caveats=[str(value) for value in item.get("caveats") or [] if str(value).strip()],
                    priority=priority,
                )
            )
        return claims

    @staticmethod
    def _contradiction_pass(claims: list[InsightClaim], evidence: list[Evidence]) -> None:
        for claim in claims:
            contradictory = [item for item in evidence if claim.id in item.contradicts]
            if not contradictory:
                continue
            for item in contradictory:
                if item.id not in claim.evidence_ids:
                    claim.evidence_ids.append(item.id)
            claim.confidence = round(min(claim.confidence, 0.65), 3)
            caveat = "Contradictory evidence exists; the claim is qualified rather than presented as settled."
            if caveat not in claim.caveats:
                claim.caveats.append(caveat)

    @staticmethod
    def _prompt(case: ProductCase, evidence: list[Evidence], experiments: list[Experiment]) -> str:
        state = {
            "objective": case.objective,
            "evidence": [item.to_dict() for item in evidence],
            "experiments": [item.to_dict() for item in experiments],
        }
        return f"""Synthesize only high-information product insights from the stored evidence.
Return strict JSON: {{"claims":[{{"text":"...","kind":"fact|inference|verdict",
"evidence_ids":["E..."],"confidence":0..1,"caveats":[],"priority":"high|medium|low"}}]}}.

Rules:
- A fact repeats what a source or experiment directly establishes.
- An inference explains evidence and must never masquerade as an official fact.
- A verdict answers the research objective and should connect evidence, context, comparison, and reasoning.
- Every claim cites only supplied evidence IDs. Numbers must retain their dated source.
- Include evidence that weakens the leading interpretation and state caveats.
- Prefer 2-5 useful claims over field completeness or a feature list.

CASE STATE:
{json.dumps(state, ensure_ascii=False, sort_keys=True)}
"""


def validate_claim(claim: InsightClaim, evidence: list[Evidence]) -> list[str]:
    evidence_by_id = {item.id: item for item in evidence}
    errors: list[str] = []
    if not claim.evidence_ids:
        errors.append("claim has no evidence")
        return errors
    unknown = [item for item in claim.evidence_ids if item not in evidence_by_id]
    if unknown:
        errors.append(f"unknown evidence ids: {', '.join(unknown)}")
        return errors
    referenced = [evidence_by_id[item] for item in claim.evidence_ids]
    if claim.confidence >= 0.8 and max(item.reliability for item in referenced) < 0.65:
        errors.append("high-confidence claim lacks reliable evidence")
    if claim.kind == "verdict" and claim.priority == "high" and len(_independent_sources(claim, evidence)) < 2:
        errors.append("high-priority verdict requires two independent sources")
    return errors


def validate_claims(claims: list[InsightClaim], evidence: list[Evidence]) -> list[str]:
    errors: list[str] = []
    for claim in claims:
        errors.extend(f"{claim.id}: {error}" for error in validate_claim(claim, evidence))
    return errors


def _independent_sources(claim: InsightClaim, evidence: list[Evidence]) -> set[str]:
    evidence_by_id = {item.id: item for item in evidence}
    sources: set[str] = set()
    for evidence_id in claim.evidence_ids:
        if evidence_id not in evidence_by_id:
            continue
        item = evidence_by_id[evidence_id]
        url = item.source.url or ""
        hostname = urlparse(url).hostname if url else None
        sources.add(hostname or item.source.title or item.run_id or item.id)
    return sources
