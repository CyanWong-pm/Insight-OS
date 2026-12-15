"""Dynamic research planning, re-planning, and the completion gate."""

from __future__ import annotations

import json
from typing import Any

from insight_os.product_insight.models import (
    CompletionDecision,
    Evidence,
    Experiment,
    Hypothesis,
    Product,
    ProductCase,
    ResearchBudget,
    ResearchPlan,
    ResearchTask,
)


class DynamicResearchPlanner:
    """Plan product research around hypotheses instead of a report template."""

    def __init__(self, provider: Any | None = None, model: str = "") -> None:
        self.provider = provider
        self.model = model

    def create_plan(
        self,
        product: Product,
        objective: str,
        *,
        interests: list[str] | None = None,
        related_products: list[dict[str, Any]] | None = None,
        capabilities: set[str] | None = None,
        budget: ResearchBudget | None = None,
    ) -> ResearchPlan:
        capabilities = set(capabilities or {"search", "browser"})
        budget = budget or ResearchBudget()
        if self.provider is not None and self.model:
            try:
                raw = self.provider.generate_json(
                    self.model,
                    self._create_prompt(
                        product,
                        objective,
                        interests or [],
                        related_products or [],
                        capabilities,
                        budget,
                    ),
                )
                return self._sanitize_plan(raw, product, objective, capabilities, budget)
            except Exception:
                pass
        return self._fallback_plan(product, objective, capabilities, budget, interests or [])

    def replan(
        self,
        case: ProductCase,
        product: Product,
        plan: ResearchPlan,
        evidence: list[Evidence],
        experiments: list[Experiment],
        *,
        capabilities: set[str] | None = None,
        reason: str = "information gap review",
    ) -> ResearchPlan:
        capabilities = set(capabilities or {"search", "browser"})
        updated = ResearchPlan.from_dict(plan.to_dict())
        self._update_hypotheses(updated, evidence)
        self._update_tasks(updated, evidence, experiments)

        if self.provider is not None and self.model:
            try:
                raw = self.provider.generate_json(
                    self.model,
                    self._replan_prompt(case, product, updated, evidence, experiments, capabilities, reason),
                )
                replanned = self._sanitize_plan(raw, product, case.objective, capabilities, updated.budget)
                self._merge_progress(updated, replanned)
                replanned.rationale = str(raw.get("rationale") or reason)
                return replanned
            except Exception:
                pass

        self._add_gap_tasks(updated, capabilities)
        updated.rationale = f"Re-planned after {reason}; preserved completed work and targeted remaining evidence gaps."
        return updated

    @staticmethod
    def completion_gate(
        case: ProductCase,
        plan: ResearchPlan | None,
        evidence: list[Evidence],
        experiments: list[Experiment],
        *,
        searches_used: int = 0,
        browser_minutes_used: float = 0.0,
        marginal_information_gain_low: bool = False,
    ) -> CompletionDecision:
        if plan is None:
            return CompletionDecision(done=False, gaps=["No research plan has been checkpointed."])

        gaps: list[str] = []
        reasons: list[str] = []
        evidence_by_id = {item.id: item for item in evidence}
        high = [item for item in plan.hypotheses if item.priority == "high"]
        closed = 0
        for hypothesis in high:
            supporting = [
                item
                for item in evidence
                if hypothesis.id in item.supports and item.reliability >= 0.65
            ]
            contradicting = [
                item
                for item in evidence
                if hypothesis.id in item.contradicts and item.reliability >= 0.65
            ]
            if hypothesis.status == "blocked" and hypothesis.unresolved_reason:
                closed += 1
                reasons.append(f"{hypothesis.id} is explicitly unresolved: {hypothesis.unresolved_reason}")
                continue
            if not supporting and not contradicting:
                gaps.append(f"{hypothesis.id} has no reliable evidence: {hypothesis.question}")
                continue
            closed += 1
            sources = {
                item.source.url or item.source.title or item.id
                for item in supporting + contradicting
            }
            if supporting and contradicting and len(sources) < 2:
                gaps.append(f"{hypothesis.id} has conflicting evidence without an independent cross-check.")

        if not high:
            gaps.append("The plan has no high-priority hypothesis.")

        completed_experiments = [item for item in experiments if item.status in {"passed", "failed", "partial"}]
        browser_tasks = [item for item in plan.tasks if item.type == "browser_experiment"]
        if browser_tasks and not completed_experiments:
            blocked = all(item.status in {"blocked", "skipped"} for item in browser_tasks)
            if not blocked:
                gaps.append("The plan calls for product experience, but no experiment result is stored.")

        dangling_refs = sorted(
            {
                evidence_id
                for hypothesis in plan.hypotheses
                for evidence_id in hypothesis.evidence_ids
                if evidence_id not in evidence_by_id
            }
        )
        if dangling_refs:
            gaps.append(f"Plan references missing evidence: {', '.join(dangling_refs)}")

        pending_high_tasks = [
            task
            for task in plan.tasks
            if task.priority == "high" and task.status in {"pending", "in_progress"}
        ]
        if pending_high_tasks:
            gaps.append(f"{len(pending_high_tasks)} high-priority task(s) remain open.")

        budget_exhausted = (
            searches_used >= plan.budget.max_searches
            or browser_minutes_used >= plan.budget.max_browser_minutes
        )
        if marginal_information_gain_low:
            reasons.append("Marginal information gain is low.")
        if budget_exhausted:
            reasons.append("The configured research budget is exhausted.")
        if not gaps and high and closed == len(high):
            reasons.append("Every high-priority hypothesis is supported, contradicted, or explicitly unresolved.")

        significant_unresolved = [item for item in case.unresolved_questions if item.strip()]
        if significant_unresolved:
            gaps.extend(f"Unresolved: {item}" for item in significant_unresolved)

        done = not gaps and bool(high) and closed == len(high)
        return CompletionDecision(
            done=done,
            reasons=reasons,
            gaps=gaps,
            metrics={
                "high_priority_hypotheses": len(high),
                "closed_high_priority_hypotheses": closed,
                "evidence_count": len(evidence),
                "experiment_count": len(completed_experiments),
                "searches_used": searches_used,
                "browser_minutes_used": browser_minutes_used,
                "budget_exhausted": budget_exhausted,
            },
        )

    def _fallback_plan(
        self,
        product: Product,
        objective: str,
        capabilities: set[str],
        budget: ResearchBudget,
        interests: list[str],
    ) -> ResearchPlan:
        proposition = product.tagline.strip() or f"{product.name}'s primary value proposition"
        hypotheses = [
            Hypothesis(
                id="H1",
                question=f"Can the product measurably deliver its core claim: {proposition}?",
                priority="high",
            ),
            Hypothesis(
                id="H2",
                question=f"What mechanism makes {product.name} meaningfully different from the closest alternative?",
                priority="high",
            ),
            Hypothesis(
                id="H3",
                question="Where do onboarding, editing, export, pricing, or policy boundaries reduce the promised value?",
                priority="medium",
            ),
        ]
        if interests:
            hypotheses.append(
                Hypothesis(
                    id="H4",
                    question=f"How does the product matter for the user's focus: {', '.join(interests)}?",
                    priority="medium",
                )
            )

        tasks: list[ResearchTask] = []
        if "search" in capabilities:
            tasks.extend(
                [
                    ResearchTask(
                        id="T1",
                        type="web_research",
                        goal="Capture official claims, docs, pricing, company context, and dates as separate facts.",
                        supports=["H1", "H3"],
                        priority="high",
                        inputs={"url": product.url},
                    ),
                    ResearchTask(
                        id="T2",
                        type="comparison_research",
                        goal="Identify the closest alternative and collect evidence for the actual workflow difference.",
                        supports=["H2"],
                        priority="high",
                    ),
                    ResearchTask(
                        id="T3",
                        type="contradiction_search",
                        goal="Actively seek evidence that weakens the leading interpretation.",
                        supports=["H1", "H2", "H3"],
                        priority="medium",
                    ),
                ]
            )
        if "browser" in capabilities:
            tasks.append(
                ResearchTask(
                    id=f"T{len(tasks) + 1}",
                    type="browser_experiment",
                    goal="Test time-to-value and the core claim with an observable task; record steps, result, duration, and screenshots.",
                    supports=["H1", "H3"],
                    priority="high",
                    inputs={"url": product.url, "safety_level": "L0-L2"},
                )
            )
        elif "search" in capabilities:
            tasks.append(
                ResearchTask(
                    id=f"T{len(tasks) + 1}",
                    type="experience_alternative",
                    goal="Use official demo, docs, or a dated walkthrough as alternative evidence because browser execution is unavailable.",
                    supports=["H1", "H3"],
                    priority="high",
                )
            )

        return ResearchPlan(
            research_goal=objective or f"Determine what is genuinely new and useful about {product.name}.",
            hypotheses=hypotheses,
            tasks=tasks[: budget.max_tasks],
            expected_artifacts=[],
            stop_conditions=[
                "Every high-priority hypothesis is answered or explicitly marked unverifiable.",
                "High-value contradictory evidence has been checked.",
                "Further work has low expected information gain or the budget is exhausted.",
            ],
            budget=budget,
            rationale="Conservative host-neutral plan; the artifact mix is intentionally deferred until insights exist.",
        )

    @staticmethod
    def _update_hypotheses(plan: ResearchPlan, evidence: list[Evidence]) -> None:
        for hypothesis in plan.hypotheses:
            supporting = [item for item in evidence if hypothesis.id in item.supports]
            contradicting = [item for item in evidence if hypothesis.id in item.contradicts]
            hypothesis.evidence_ids = list(dict.fromkeys(item.id for item in supporting + contradicting))
            strongest_support = max((item.reliability for item in supporting), default=0.0)
            strongest_contradiction = max((item.reliability for item in contradicting), default=0.0)
            hypothesis.confidence = round(max(strongest_support, strongest_contradiction), 3)
            if strongest_contradiction >= max(0.65, strongest_support):
                hypothesis.status = "contradicted"
            elif strongest_support >= 0.65:
                hypothesis.status = "supported"
            elif hypothesis.status not in {"blocked"}:
                hypothesis.status = "open"

    @staticmethod
    def _update_tasks(plan: ResearchPlan, evidence: list[Evidence], experiments: list[Experiment]) -> None:
        evidence_ids = {item.id for item in evidence}
        experiment_claims = {item.claim_id for item in experiments}
        for task in plan.tasks:
            if any(ref in evidence_ids for ref in task.output_refs):
                task.status = "complete"
            elif task.type == "browser_experiment" and any(hypothesis in experiment_claims for hypothesis in task.supports):
                task.status = "complete"

    @staticmethod
    def _add_gap_tasks(plan: ResearchPlan, capabilities: set[str]) -> None:
        next_number = len(plan.tasks) + 1
        existing_supports = {
            support
            for task in plan.tasks
            if task.status in {"pending", "in_progress"}
            for support in task.supports
        }
        for hypothesis in plan.hypotheses:
            if hypothesis.status != "open" or hypothesis.id in existing_supports:
                continue
            task_type = "web_research" if "search" in capabilities else "host_research"
            plan.tasks.append(
                ResearchTask(
                    id=f"T{next_number}",
                    type=task_type,
                    goal=f"Resolve the remaining evidence gap: {hypothesis.question}",
                    supports=[hypothesis.id],
                    priority=hypothesis.priority,
                )
            )
            next_number += 1
            if len(plan.tasks) >= plan.budget.max_tasks:
                break

    @staticmethod
    def _merge_progress(previous: ResearchPlan, replanned: ResearchPlan) -> None:
        hypotheses_by_question = {item.question.strip().lower(): item for item in previous.hypotheses}
        for hypothesis in replanned.hypotheses:
            prior = hypotheses_by_question.get(hypothesis.question.strip().lower())
            if prior is None:
                continue
            hypothesis.status = prior.status
            hypothesis.confidence = prior.confidence
            hypothesis.evidence_ids = list(prior.evidence_ids)
            hypothesis.unresolved_reason = prior.unresolved_reason
        tasks_by_goal = {item.goal.strip().lower(): item for item in previous.tasks}
        for task in replanned.tasks:
            prior = tasks_by_goal.get(task.goal.strip().lower())
            if prior is None:
                continue
            task.status = prior.status
            task.output_refs = list(prior.output_refs)
            task.cost = dict(prior.cost)

    def _sanitize_plan(
        self,
        raw: dict[str, Any],
        product: Product,
        objective: str,
        capabilities: set[str],
        budget: ResearchBudget,
    ) -> ResearchPlan:
        if not isinstance(raw, dict):
            raise ValueError("planner output must be an object")
        hypotheses: list[Hypothesis] = []
        for index, item in enumerate(raw.get("hypotheses") or [], start=1):
            if not isinstance(item, dict) or not str(item.get("question") or "").strip():
                continue
            priority = str(item.get("priority") or "medium")
            hypotheses.append(
                Hypothesis(
                    id=f"H{index}",
                    question=str(item["question"]).strip(),
                    priority=priority if priority in {"high", "medium", "low"} else "medium",
                )
            )
        if not hypotheses or not any(item.priority == "high" for item in hypotheses):
            raise ValueError("planner must return at least one high-priority hypothesis")
        hypothesis_ids = {item.id for item in hypotheses}
        tasks: list[ResearchTask] = []
        for index, item in enumerate(raw.get("tasks") or [], start=1):
            if not isinstance(item, dict) or not str(item.get("goal") or "").strip():
                continue
            task_type = str(item.get("type") or "web_research")
            if task_type == "browser_experiment" and "browser" not in capabilities:
                task_type = "experience_alternative"
            supports = [str(value) for value in item.get("supports") or [] if str(value) in hypothesis_ids]
            priority = str(item.get("priority") or "medium")
            tasks.append(
                ResearchTask(
                    id=f"T{index}",
                    type=task_type,
                    goal=str(item["goal"]).strip(),
                    supports=supports,
                    tool=str(item.get("tool") or "host"),
                    inputs=dict(item.get("inputs") or {}),
                    priority=priority if priority in {"high", "medium", "low"} else "medium",
                )
            )
        if not tasks:
            return self._fallback_plan(product, objective, capabilities, budget, [])
        return ResearchPlan(
            research_goal=str(raw.get("research_goal") or objective).strip(),
            hypotheses=hypotheses,
            tasks=tasks[: budget.max_tasks],
            expected_artifacts=[str(item) for item in raw.get("expected_artifacts") or []],
            stop_conditions=[str(item) for item in raw.get("stop_conditions") or []],
            budget=budget,
            rationale=str(raw.get("rationale") or "LLM-generated dynamic research plan"),
        )

    @staticmethod
    def _create_prompt(
        product: Product,
        objective: str,
        interests: list[str],
        related_products: list[dict[str, Any]],
        capabilities: set[str],
        budget: ResearchBudget,
    ) -> str:
        payload = {
            "product": product.to_dict(),
            "objective": objective,
            "interests": interests,
            "related_products": related_products,
            "available_capabilities": sorted(capabilities),
            "budget": budget.to_dict(),
        }
        return f"""You are a Product Analyst planning evidence-first research, not filling a report template.
Ask what is uniquely worth verifying for this product. Return strict JSON with:
research_goal, hypotheses[question, priority], tasks[type, goal, supports, tool, inputs, priority],
expected_artifacts (normally empty before insights), stop_conditions, rationale.
Use only available capabilities. Browser work must test an observable product claim, not browse randomly.
Plan a contradiction check. Do not plan payment, public posting, CAPTCHA bypass, or destructive actions.

INPUT:
{json.dumps(payload, ensure_ascii=False, sort_keys=True)}
"""

    @staticmethod
    def _replan_prompt(
        case: ProductCase,
        product: Product,
        plan: ResearchPlan,
        evidence: list[Evidence],
        experiments: list[Experiment],
        capabilities: set[str],
        reason: str,
    ) -> str:
        state = {
            "case": case.to_dict(),
            "product": product.to_dict(),
            "current_plan": plan.to_dict(),
            "evidence": [item.to_dict() for item in evidence],
            "experiments": [item.to_dict() for item in experiments],
            "available_capabilities": sorted(capabilities),
            "replan_reason": reason,
        }
        return f"""Re-plan an evidence-first product research case after observing new information.
Preserve resolved questions, remove low-value work, and target only gaps that could change the verdict.
Return the same strict JSON contract as the original plan. Never invent evidence.

STATE:
{json.dumps(state, ensure_ascii=False, sort_keys=True)}
"""


def validate_research_plan(plan: ResearchPlan) -> list[str]:
    errors: list[str] = []
    if not plan.research_goal.strip():
        errors.append("research_goal is required")
    if not plan.hypotheses:
        errors.append("at least one hypothesis is required")
    if not any(item.priority == "high" for item in plan.hypotheses):
        errors.append("at least one high-priority hypothesis is required")
    hypothesis_ids = [item.id for item in plan.hypotheses]
    if len(hypothesis_ids) != len(set(hypothesis_ids)):
        errors.append("hypothesis ids must be unique")
    task_ids = [item.id for item in plan.tasks]
    if len(task_ids) != len(set(task_ids)):
        errors.append("task ids must be unique")
    known = set(hypothesis_ids)
    for task in plan.tasks:
        unknown = [item for item in task.supports if item not in known]
        if unknown:
            errors.append(f"{task.id} supports unknown hypotheses: {', '.join(unknown)}")
    if len(plan.tasks) > plan.budget.max_tasks:
        errors.append("task count exceeds plan budget")
    return errors
