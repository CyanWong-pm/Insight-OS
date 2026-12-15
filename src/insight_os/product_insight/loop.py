"""LoopDriver: the state machine that chains roles over one product case.

Flow (docs/agent-architecture.md §6):

    Scout -> Planner -> [plan gate] -> Executor -> Critic -fail-> (targeted rework)
                                                        |pass
                                                        v
                                                     Reporter -> report

The driver owns routing only. All model calls go through RoleRunner under
each role's contract; executor field work (browser/search/capture) is executed
by the caller-provided ``executor_impl`` callback, driven by the planner's
structured task list. Every transition is appended to the case trajectory so
the whole loop is replayable from durable state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from insight_os.product_insight.role_runner import RoleRun, RoleRunner
from insight_os.product_insight.roles import CRITIC, EXECUTOR, PLANNER, REPORTER, SCOUT, Role
from insight_os.product_insight.scout_rules import evaluate_pick
from insight_os.product_insight.store import ProductInsightStore


MAX_REWORK_ROUNDS = 2

# Roles the critic may route a rework to, in loop order.
_REWORK_TARGETS = {"scout": 0, "planner": 1, "executor": 2}


@dataclass
class LoopResult:
    case_id: str
    status: str  # "complete" | "no_pick" | "gave_up" | "error"
    rounds: int = 0
    steps: list[dict[str, Any]] = field(default_factory=list)
    report_path: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "status": self.status,
            "rounds": self.rounds,
            "steps": self.steps,
            "report_path": self.report_path,
            "notes": self.notes,
        }


@dataclass
class LoopDriver:
    runner: RoleRunner
    store: ProductInsightStore
    # Caller hook that executes planner tasks in the field (browser/search/
    # capture) and returns a list of evidence/experiment dicts already stored.
    executor_impl: Callable[[str, list[dict[str, Any]]], list[dict[str, Any]]]
    # Caller hook that persists the reporter's markdown and returns its path.
    report_impl: Callable[[str, str], str]
    # Discovered candidate record used by the pick gate's identity/signal rules.
    pick_candidate: dict[str, Any] | None = None
    max_rework_rounds: int = MAX_REWORK_ROUNDS

    def run(self, case_id: str, *, candidates_context: str = "") -> LoopResult:
        result = LoopResult(case_id=case_id, status="error")
        self._step(result, "loop.started", {})

        # --- 1. Scout + hard pick gate --------------------------------
        scout_run = self._run_role(result, SCOUT, case_id=case_id, extra_context=candidates_context)
        picked = (scout_run.output or {}).get("picked")
        if not picked:
            result.status = "no_pick"
            self._step(result, "loop.finished", {"status": result.status})
            return result
        pick_verdict = evaluate_pick(picked, candidate=self.pick_candidate)
        if not pick_verdict.ok:
            result.notes.append("pick gate: " + "; ".join(pick_verdict.reasons))
            self._step(result, "pick.gate.rejected", {"reasons": pick_verdict.reasons})
            result.status = "no_pick"
            return result
        self._step(result, "pick.gate.passed", {"score": pick_verdict.score})

        # --- 2. Planner -----------------------------------------------
        planner_run = self._run_role(result, PLANNER, case_id=case_id, handoff=scout_run.output)
        plan = self._sanitize_plan(planner_run.output)
        gate_errors = self._plan_gate(plan)
        if gate_errors:
            result.notes.append("plan gate: " + "; ".join(gate_errors))
            self._step(result, "plan.gate.failed", {"errors": gate_errors})
            result.status = "gave_up"
            return result
        self._save_plan(case_id, plan)
        self._step(result, "plan.gate.passed", {"hypotheses": [h["id"] for h in plan["hypotheses"]]})

        # --- 3/4/5. Executor -> Critic loop with targeted rework -------
        round_index = 0
        while True:
            round_index += 1
            result.rounds = round_index
            stored = self.executor_impl(case_id, plan["tasks"])
            self._step(result, "executor.finished", {"evidence_count": len(stored)})

            critic_run = self._run_role(result, CRITIC, case_id=case_id)
            verdict = (critic_run.output or {}).get("verdict")
            if verdict == "pass" and not critic_run.error:
                self._step(result, "critic.passed", {})
                break
            fix = (critic_run.output or {}).get("fix") or {}
            invalid = bool(critic_run.error) or verdict != "fail" or not isinstance(fix, dict)
            if invalid or round_index > self.max_rework_rounds:
                result.status = "error" if invalid else "gave_up"
                result.notes.append("critic returned no valid decision" if invalid else
                                    f"critic still failing after {self.max_rework_rounds} rework rounds")
                self._step(result, "critic.blocked", {"last_fix": fix, "reason": result.notes[-1]})
                self._step(result, "loop.finished", {"status": result.status})
                return result
            target = str(fix.get("target_role") or "executor")
            if target not in _REWORK_TARGETS:
                target = "executor"
            self._step(result, "critic.rework", {"target": target, "gap": fix.get("gap")})
            if target == "planner":
                # Re-plan on top of the existing evidence, then re-gate.
                planner_run = self._run_role(
                    result, PLANNER, case_id=case_id, handoff={**scout_run.output, "critic_fix": fix}
                )
                plan = self._sanitize_plan(planner_run.output)
                gate_errors = self._plan_gate(plan)
                if gate_errors:
                    result.notes.append("replan gate: " + "; ".join(gate_errors))
                    result.status = "gave_up"
                    return result
                self._save_plan(case_id, plan)
                self._step(result, "plan.gate.passed", {"hypotheses": [h["id"] for h in plan["hypotheses"]]})
            elif target == "scout":
                # Selection was wrong. Re-run the scout's justifications only
                # (the product identity stays — mid-case product swaps would
                # orphan all stored evidence) and record the corrected pick
                # rationale; execution then re-runs with tightened scope.
                recheck = self._run_role(
                    result,
                    SCOUT,
                    case_id=case_id,
                    extra_context=candidates_context + "\n批评者指出的问题：" + str(fix.get("gap") or ""),
                )
                repicked = (recheck.output or {}).get("picked")
                if repicked:
                    verdict2 = evaluate_pick(repicked, candidate=self.pick_candidate)
                    self._step(
                        result,
                        "pick.gate.rechecked",
                        {"ok": verdict2.ok, "reasons": verdict2.reasons},
                    )
                    if repicked.get("why"):
                        picked = repicked
                # target == "executor": the next loop iteration re-executes the
                # (possibly unchanged) plan.

        # --- 6. Reporter ----------------------------------------------
        reporter_run = self._run_role(result, REPORTER, case_id=case_id)
        markdown = str((reporter_run.output or {}).get("markdown") or "")
        if not markdown:
            result.notes.append("reporter returned no markdown")
            result.status = "gave_up"
            return result
        result.report_path = self.report_impl(case_id, markdown)
        result.status = "complete"
        self._step(result, "loop.finished", {"status": result.status})
        return result

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _run_role(
        self,
        result: LoopResult,
        role: Role,
        *,
        case_id: str,
        handoff: dict[str, Any] | None = None,
        extra_context: str = "",
    ) -> RoleRun:
        run = self.runner.run(role, case_id=case_id, handoff=handoff, extra_context=extra_context)
        self._step(
            result,
            f"role.{role.name}",
            {"error": run.error or None, "output_keys": sorted(run.output.keys())},
        )
        return run

    def _step(self, result: LoopResult, event: str, payload: dict[str, Any]) -> None:
        entry = {"event": event, **payload}
        result.steps.append(entry)
        self.store.append_trajectory(result.case_id, event, payload)

    @staticmethod
    def _sanitize_plan(raw: dict[str, Any]) -> dict[str, Any]:
        plan = dict(raw or {})
        plan["hypotheses"] = [
            item for item in plan.get("hypotheses") or [] if isinstance(item, dict) and item.get("question")
        ]
        plan["tasks"] = [
            item for item in plan.get("tasks") or [] if isinstance(item, dict) and item.get("goal")
        ]
        return plan

    @staticmethod
    def _plan_gate(plan: dict[str, Any]) -> list[str]:
        """Deterministic pre-execution gate: reject shallow plans cheaply."""
        errors: list[str] = []
        hypotheses = plan.get("hypotheses") or []
        tasks = plan.get("tasks") or []
        if not any(item.get("priority") == "high" for item in hypotheses):
            errors.append("no high-priority hypothesis")
        if not any(item.get("type") == "browser_experiment" for item in tasks):
            errors.append("no experience/experiment task")
        if not any(
            str(item.get("type") or "").startswith("contradiction") for item in tasks
        ):
            errors.append("no contradiction-check task")
        if not tasks:
            errors.append("no tasks")
        return errors

    def _save_plan(self, case_id: str, plan: dict[str, Any]) -> None:
        from insight_os.product_insight.models import ResearchPlan

        normalized = ResearchPlan.from_dict(
            {
                "research_goal": str(plan.get("research_goal") or ""),
                "hypotheses": plan.get("hypotheses") or [],
                "tasks": plan.get("tasks") or [],
                "rationale": str(plan.get("rationale") or ""),
                "stop_conditions": [
                    "High-priority hypotheses answered or explicitly unverifiable.",
                    "Contradictory evidence cross-checked.",
                    "Marginal information gain is low.",
                ],
            }
        )
        self.store.save_plan(case_id, normalized, reason="loop.planner")
