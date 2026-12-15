"""Tests for the role loop: state machine, plan gate, targeted rework."""

from __future__ import annotations

import json
import pytest

from insight_os.product_insight.loop import LoopDriver
from insight_os.product_insight.role_runner import RoleRunner
from insight_os.product_insight.roles import CRITIC, PLANNER, REPORTER, SCOUT
from insight_os.product_insight.service import ProductInsightService
from insight_os.product_insight.store import ProductInsightStore


class ScriptedLLM:
    """Returns queued outputs per role name; records prompts for assertions."""

    def __init__(self, script: dict[str, list[dict]]) -> None:
        self.script = {name: list(queue) for name, queue in script.items()}
        self.prompts: list[str] = []

    def generate_text(self, model: str, prompt: str, **kwargs) -> str:
        self.prompts.append(prompt)
        # Identify the role from its persona header in the prompt.
        for name in self.script:
            if prompt.startswith(_persona_head(name)) and self.script[name]:
                return json.dumps(self.script[name].pop(0), ensure_ascii=False)
        raise AssertionError(f"unexpected prompt for roles {list(self.script)}")


_PERSONA_HEADS = {
    "scout": SCOUT.persona[:12],
    "planner": PLANNER.persona[:12],
    "critic": CRITIC.persona[:12],
    "reporter": REPORTER.persona[:12],
}


def _persona_head(name: str) -> str:
    return _PERSONA_HEADS[name]


def _good_plan() -> dict:
    return {
        "research_goal": "Verify the claimed decision advantage.",
        "hypotheses": [{"id": "H1", "question": "Does the core claim hold?", "priority": "high"}],
        "tasks": [
            {"id": "T1", "type": "web_research", "goal": "Official claims", "supports": ["H1"]},
            {"id": "T2", "type": "browser_experiment", "goal": "Walk the public path", "supports": ["H1"]},
            {"id": "T3", "type": "contradiction_search", "goal": "Find counter-evidence", "supports": ["H1"]},
        ],
        "rationale": "test",
    }


def _service(tmp_path):
    return ProductInsightService(ProductInsightStore(tmp_path / "data"))


def _driver(tmp_path, script, *, max_rework_rounds=2):
    service = _service(tmp_path)
    state = service.start_case(
        name="Signal Desk",
        url="https://signal.example",
        objective="Verify the claim.",
        create_plan=False,
    )
    case_id = state["case"]["id"]
    llm = ScriptedLLM(script)
    runner = RoleRunner(llm, "test-model", service.store)
    driver = LoopDriver(
        runner=runner,
        store=service.store,
        executor_impl=lambda cid, tasks: [{"evidence": f"e{i}"} for i, _ in enumerate(tasks)],
        report_impl=lambda cid, md: f"/tmp/{cid}-report.md",
        max_rework_rounds=max_rework_rounds,
    )
    return driver, case_id, llm, service


def test_loop_completes_on_first_pass(tmp_path):
    script = {
        "scout": [{"picked": {"name": "Signal Desk", "url": "https://signal.example", "why": ["novel"]}}],
        "planner": [_good_plan()],
        "critic": [{"verdict": "pass", "reason": "enough"}],
        "reporter": [{"markdown": "# 这是啥\n...\n## 总结\n判断。"}],
    }
    driver, case_id, llm, service = _driver(tmp_path, script)

    result = driver.run(case_id, candidates_context="candidate list")

    assert result.status == "complete"
    assert result.rounds == 1
    assert result.report_path == f"/tmp/{case_id}-report.md"
    plan = service.store.load_plan(case_id)
    assert plan is not None and plan.research_goal.startswith("Verify")


def test_loop_no_pick_is_legal(tmp_path):
    script = {
        "scout": [{"picked": None, "why": "今天没有值得深挖的"}],
    }
    driver, case_id, _, _ = _driver(tmp_path, script)

    result = driver.run(case_id)

    assert result.status == "no_pick"


def test_plan_gate_rejects_shallow_plan(tmp_path):
    shallow = _good_plan()
    shallow["hypotheses"][0]["priority"] = "medium"
    shallow["tasks"] = [shallow["tasks"][0]]  # drop experiment + contradiction tasks
    script = {
        "scout": [{"picked": {"name": "X", "url": "https://x.example", "why": ["y"]}}],
        "planner": [shallow],
    }
    driver, case_id, _, _ = _driver(tmp_path, script)

    result = driver.run(case_id)

    assert result.status == "gave_up"
    assert any("no high-priority hypothesis" in note for note in result.notes)
    assert any("no experience/experiment task" in note for note in result.notes)


def test_critic_fail_routes_to_replan_then_pass(tmp_path):
    script = {
        "scout": [{"picked": {"name": "X", "url": "https://x.example", "why": ["y"]}}],
        "planner": [
            _good_plan(),
            _good_plan(),  # replan output after critic routes to planner
        ],
        "critic": [
            {
                "verdict": "fail",
                "reason": "evidence thin",
                "fix": {"target_role": "planner", "gap": "缺少对比基线", "instruction": "加对比任务"},
            },
            {"verdict": "pass", "reason": "ok now"},
        ],
        "reporter": [{"markdown": "# report"}],
    }
    driver, case_id, llm, service = _driver(tmp_path, script)

    result = driver.run(case_id)

    assert result.status == "complete"
    assert result.rounds == 2
    events = [step["event"] for step in result.steps]
    assert events.count("critic.rework") == 1
    assert events.count("executor.finished") == 2
    assert events.count("plan.gate.passed") == 2


def test_critic_stops_without_release_after_max_rounds(tmp_path):
    failing = {
        "verdict": "fail",
        "reason": "never enough",
        "fix": {"target_role": "executor", "gap": "more", "instruction": "more"},
    }
    script = {
        "scout": [{"picked": {"name": "X", "url": "https://x.example", "why": ["y"]}}],
        "planner": [_good_plan()],
        "critic": [failing] * 3,
        "reporter": [{"markdown": "# report"}],
    }
    driver, case_id, _, _ = _driver(tmp_path, script, max_rework_rounds=1)

    result = driver.run(case_id)

    assert result.status == "gave_up"
    assert result.rounds == 2
    assert result.report_path is None
    assert [s["event"] for s in result.steps[-2:]] == ["critic.blocked", "loop.finished"]
    assert not any(s["event"] == "role.reporter" for s in result.steps)


@pytest.mark.parametrize("reply", [{}, {"verdict": "maybe"}, {"verdict": "fail", "fix": "retry"}])
def test_invalid_critic_decision_cannot_run_reporter(tmp_path, reply):
    script = {
        "scout": [{"picked": {"name": "X", "url": "https://x.example", "why": ["y"]}}],
        "planner": [_good_plan()],
        "critic": [reply, {"verdict": "pass"}],
        "reporter": [{"markdown": "# report"}],
    }
    driver, case_id, _, _ = _driver(tmp_path, script)
    result = driver.run(case_id)
    assert result.status == "error" and result.rounds == 1 and result.report_path is None


def test_fresh_roles_never_receive_upstream_handoff(tmp_path):
    script = {
        "scout": [{"picked": {"name": "X", "url": "https://x.example", "why": ["SECRET-SCOUT"]}}],
        "planner": [_good_plan()],
        "critic": [{"verdict": "pass", "reason": "ok"}],
        "reporter": [{"markdown": "# report"}],
    }
    driver, case_id, llm, _ = _driver(tmp_path, script)

    driver.run(case_id)

    critic_prompt = llm.prompts[2]
    reporter_prompt = llm.prompts[3]
    assert "SECRET-SCOUT" not in critic_prompt
    assert "SECRET-SCOUT" not in reporter_prompt
    planner_prompt = llm.prompts[1]
    assert "SECRET-SCOUT" in planner_prompt  # inherit role does receive it


def test_reporter_never_receives_raw_layer(tmp_path):
    script = {
        "scout": [{"picked": {"name": "X", "url": "https://x.example", "why": ["y"]}}],
        "planner": [_good_plan()],
        "critic": [{"verdict": "pass", "reason": "ok"}],
        "reporter": [{"markdown": "# report"}],
    }
    driver, case_id, llm, _ = _driver(tmp_path, script)

    driver.run(case_id)

    reporter_prompt = llm.prompts[3]
    assert '"raw"' not in reporter_prompt
    assert "研究计划" not in reporter_prompt
