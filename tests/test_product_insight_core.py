import json

from insight_os import cli
from insight_os.product_insight.artifacts import ArtifactPlanner, validate_artifact_plan
from insight_os.product_insight.capabilities import CapabilityRegistry
from insight_os.product_insight.insights import InsightEngine
from insight_os.product_insight.models import (
    AssetRef,
    Evidence,
    EvidenceSource,
    Experiment,
    InsightClaim,
    ProductCase,
    ResearchBudget,
    utc_now_iso,
)
from insight_os.product_insight.service import ProductInsightService
from insight_os.product_insight.store import ProductInsightStore
from insight_os.research.lib.intl import producthunt


def _service(tmp_path, *, capabilities=None, provider=None):
    registry = CapabilityRegistry.from_mapping(
        {name: "host" for name in (capabilities or ["search", "browser", "markdown"])}
    )
    return ProductInsightService(
        ProductInsightStore(tmp_path),
        capabilities=registry,
        provider=provider,
        model="test" if provider else "",
    )


def _case(service):
    state = service.start_case(
        name="Signal Desk",
        url="https://signal.example",
        tagline="Turn product signals into decisions",
        category="product intelligence",
        objective="Verify the claimed decision advantage.",
    )
    return state["case"]["id"]


def test_case_store_creates_resumable_layout(tmp_path):
    service = _service(tmp_path)

    case_id = _case(service)
    state = service.store.load_state(case_id)
    case_dir = service.store.case_dir(case_id)

    assert state["plan"]["version"] == 1
    assert state["plan"]["expected_artifacts"] == []
    assert (case_dir / "case.json").exists()
    assert (case_dir / "plans" / "plan-v1.json").exists()
    assert (case_dir / "trajectory.jsonl").exists()
    assert (case_dir / "assets" / "screenshots").is_dir()
    assert (tmp_path / "product-insight.sqlite3").exists()


def test_evidence_is_idempotent_and_mirrored(tmp_path):
    service = _service(tmp_path)
    case_id = _case(service)

    first, created_first = service.add_evidence(
        case_id,
        kind="fact",
        url="https://signal.example/docs",
        title="Docs",
        excerpt="The product supports evidence-linked decision records.",
        supports=["H1"],
        reliability=0.9,
    )
    second, created_second = service.add_evidence(
        case_id,
        kind="fact",
        url="https://signal.example/docs",
        title="Docs",
        excerpt="The product supports evidence-linked decision records.",
        supports=["H1"],
        reliability=0.9,
    )

    assert created_first is True
    assert created_second is False
    assert second.id == first.id
    lines = (service.store.case_dir(case_id) / "evidence.jsonl").read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["id"] == first.id


def test_evidence_update_preserves_identity_and_refreshes_mirror(tmp_path):
    service = _service(tmp_path)
    case_id = _case(service)
    evidence, _ = service.add_evidence(
        case_id,
        kind="experiment",
        observation="Initial public-path observation.",
        supports=["H1"],
        reliability=0.65,
    )

    evidence.observation = "Corrected public-path observation."
    evidence.reliability = 0.9
    service.store.update_evidence(evidence)

    loaded = next(item for item in service.store.list_evidence(case_id) if item.id == evidence.id)
    mirror = json.loads((service.store.case_dir(case_id) / "evidence.jsonl").read_text().splitlines()[0])
    assert loaded.id == evidence.id
    assert loaded.observation == "Corrected public-path observation."
    assert loaded.reliability == 0.9
    assert mirror["observation"] == "Corrected public-path observation."


def test_checkpoint_versions_plan_and_preserves_outputs(tmp_path):
    service = _service(tmp_path)
    case_id = _case(service)
    evidence, _ = service.add_evidence(
        case_id,
        kind="fact",
        excerpt="A dated official claim.",
        supports=["H1"],
        reliability=0.8,
    )

    state = service.checkpoint(
        case_id,
        task_id="T1",
        task_status="complete",
        output_refs=[evidence.id],
        cost={"searches": 2},
    )

    assert state["plan"]["version"] == 2
    task = next(item for item in state["plan"]["tasks"] if item["id"] == "T1")
    assert task["status"] == "complete"
    assert task["output_refs"] == [evidence.id]
    assert task["cost"] == {"searches": 2}


def test_experiment_is_saved_as_structured_result_and_evidence(tmp_path):
    service = _service(tmp_path)
    case_id = _case(service)

    experiment, evidence = service.record_experiment(
        case_id,
        claim_id="H1",
        task="Create a decision record from three signals",
        steps=[{"action": "upload", "result": "accepted"}],
        expected="A linked decision record",
        observed="The record was created in 42 seconds.",
        result="Claim supported",
        status="passed",
        duration_seconds=42,
        screenshot_refs=["/tmp/result.png"],
    )

    assert experiment.status == "passed"
    assert evidence.kind == "experiment"
    assert evidence.supports == ["H1"]
    assert evidence.assets[0].metadata["experiment_id"] == experiment.id
    assert len(service.store.list_experiments(case_id)) == 1


def test_completion_gate_requires_evidence_and_open_task_resolution(tmp_path):
    service = _service(tmp_path)
    case_id = _case(service)

    initial = service.completion_gate(case_id)
    assert initial.done is False
    assert any("no reliable evidence" in gap for gap in initial.gaps)

    service.add_evidence(
        case_id,
        kind="fact",
        url="https://signal.example/docs",
        excerpt="Core workflow is documented.",
        supports=["H1"],
        reliability=0.9,
    )
    service.add_evidence(
        case_id,
        kind="fact",
        url="https://independent.example/review",
        excerpt="The workflow differs from the nearest alternative.",
        supports=["H2"],
        reliability=0.8,
    )
    service.record_experiment(
        case_id,
        claim_id="H1",
        task="Time to value",
        steps=[],
        expected="Under a minute",
        observed="42 seconds",
        result="passed",
        status="passed",
    )
    for task in service.store.load_plan(case_id).tasks:
        if task.priority == "high":
            service.checkpoint(case_id, task_id=task.id, task_status="complete")

    decision = service.completion_gate(case_id, marginal_information_gain_low=True)
    assert decision.done is True
    assert decision.metrics["closed_high_priority_hypotheses"] == 2


class _FakeProvider:
    def __init__(self, response):
        self.response = response

    def generate_json(self, model, prompt, **kwargs):
        return self.response


def _evidence(case_id, evidence_id, url, *, contradicts=None):
    return Evidence(
        id=evidence_id,
        product_id="product_1",
        case_id=case_id,
        run_id="run_1",
        kind="fact",
        source=EvidenceSource(url=url, title=url, captured_at=utc_now_iso()),
        excerpt=f"Evidence {evidence_id}",
        contradicts=contradicts or [],
        reliability=0.9,
    )


def test_insight_engine_rejects_unsupported_high_priority_verdict():
    case = ProductCase(id="case_1", product_id="product_1", product_slug="p", objective="Decide")
    provider = _FakeProvider(
        {
            "claims": [
                {
                    "text": "The workflow is the moat.",
                    "kind": "verdict",
                    "evidence_ids": ["E1"],
                    "confidence": 0.9,
                    "priority": "high",
                }
            ]
        }
    )

    result = InsightEngine(provider, "test").synthesize(case, [_evidence(case.id, "E1", "https://one")], [])

    assert result.claims == []
    assert "two independent sources" in result.rejected[0]["errors"][0]


def test_two_pages_on_same_domain_are_not_independent_sources():
    case = ProductCase(id="case_1", product_id="product_1", product_slug="p", objective="Decide")
    provider = _FakeProvider(
        {
            "claims": [
                {
                    "text": "The official workflow is the moat.",
                    "kind": "verdict",
                    "evidence_ids": ["E1", "E2"],
                    "confidence": 0.9,
                    "priority": "high",
                }
            ]
        }
    )
    evidence = [
        _evidence(case.id, "E1", "https://official.example/docs"),
        _evidence(case.id, "E2", "https://official.example/pricing"),
    ]

    result = InsightEngine(provider, "test").synthesize(case, evidence, [])

    assert result.claims == []
    assert "two independent sources" in result.rejected[0]["errors"][0]


def test_insight_engine_runs_contradiction_pass():
    case = ProductCase(id="case_1", product_id="product_1", product_slug="p", objective="Decide")
    provider = _FakeProvider(
        {
            "claims": [
                {
                    "text": "The workflow is useful in every target scenario.",
                    "kind": "inference",
                    "evidence_ids": ["E1"],
                    "confidence": 0.9,
                    "priority": "medium",
                }
            ]
        }
    )
    evidence = [
        _evidence(case.id, "E1", "https://one"),
        _evidence(case.id, "E2", "https://two", contradicts=["C1"]),
    ]

    result = InsightEngine(provider, "test").synthesize(case, evidence, [])

    assert result.claims[0].confidence == 0.65
    assert result.claims[0].evidence_ids == ["E1", "E2"]
    assert "Contradictory evidence" in result.claims[0].caveats[0]


def test_artifact_planner_uses_real_screenshot_and_available_delivery():
    evidence = _evidence("case_1", "E1", "https://one")
    evidence.assets = [AssetRef(id="A1", kind="source_screenshot", path="/tmp/source.png", mime_type="image/png")]
    claims = [
        InsightClaim(
            id="C1",
            case_id="case_1",
            text="The value is the workflow, not the model.",
            kind="inference",
            evidence_ids=["E1"],
            confidence=0.7,
        )
    ]

    plan = ArtifactPlanner().plan(
        claims,
        [evidence],
        [],
        channel="executive",
        available_kinds={"source_screenshot", "generated_diagram", "pptx"},
    )

    assert any(block.type == "source_screenshot" and block.evidence_id == "E1" for block in plan.blocks)
    assert any(block.type == "generated_diagram" for block in plan.blocks)
    assert plan.deliverables[0].kind == "pptx"
    assert validate_artifact_plan(
        plan,
        [evidence],
        [],
        {"source_screenshot", "generated_diagram", "pptx", "markdown"},
    ) == []


def test_product_insight_cli_case_and_evidence_round_trip(tmp_path, capsys):
    code = cli.main(
        [
            "case",
            "create",
            "Signal Desk",
            "https://signal.example",
            "--objective",
            "Verify the claim",
            "--data-dir",
            str(tmp_path),
        ]
    )
    assert code == 0
    created = json.loads(capsys.readouterr().out)
    case_id = created["case"]["id"]

    code = cli.main(
        [
            "evidence",
            "add",
            case_id,
            "--kind",
            "fact",
            "--excerpt",
            "A dated fact",
            "--supports",
            "H1",
            "--reliability",
            "0.9",
            "--data-dir",
            str(tmp_path),
        ]
    )
    assert code == 0
    added = json.loads(capsys.readouterr().out)
    assert added["created"] is True

    code = cli.main(["case", "show", case_id, "--data-dir", str(tmp_path)])
    assert code == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["evidence"][0]["supports"] == ["H1"]


def test_cli_gate_uses_nonzero_code_for_incomplete_case(tmp_path, capsys):
    service = _service(tmp_path)
    case_id = _case(service)

    code = cli.main(["case", "gate", case_id, "--data-dir", str(tmp_path)])

    assert code == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["done"] is False


def test_host_generated_plan_and_insights_pass_domain_validation(tmp_path):
    service = _service(tmp_path)
    case_id = _case(service)
    plan = service.store.load_plan(case_id).to_dict()
    plan["research_goal"] = "A host-specific goal"

    stored = service.save_host_plan(case_id, plan)

    assert stored.version == 2
    first, _ = service.add_evidence(
        case_id,
        kind="fact",
        url="https://one.example",
        excerpt="Primary evidence",
        reliability=0.9,
    )
    second, _ = service.add_evidence(
        case_id,
        kind="observation",
        url="https://two.example",
        observation="Independent observation",
        reliability=0.8,
    )
    claims = service.save_host_insights(
        case_id,
        [
            {
                "text": "The workflow, not a feature, is the useful difference.",
                "kind": "verdict",
                "evidence_ids": [first.id, second.id],
                "confidence": 0.85,
                "priority": "high",
                "caveats": [],
            }
        ],
    )

    assert claims[0].id == "C1"
    assert service.store.list_insights(case_id)[0].evidence_ids == [first.id, second.id]


def test_insight_ids_are_scoped_to_each_case(tmp_path):
    service = _service(tmp_path)
    first_case = _case(service)
    second_case = _case(service)

    for case_id, domain in ((first_case, "first.example"), (second_case, "second.example")):
        one, _ = service.add_evidence(
            case_id,
            kind="fact",
            url=f"https://{domain}/official",
            excerpt="Official workflow evidence.",
            reliability=0.9,
        )
        two, _ = service.add_evidence(
            case_id,
            kind="fact",
            url=f"https://independent-{domain}/review",
            excerpt="Independent workflow evidence.",
            reliability=0.8,
        )
        stored = service.save_host_insights(
            case_id,
            [
                {
                    "id": "C1",
                    "text": "The workflow difference is supported.",
                    "kind": "verdict",
                    "evidence_ids": [one.id, two.id],
                    "confidence": 0.8,
                    "priority": "high",
                    "caveats": [],
                }
            ],
        )
        assert stored[0].id == "C1"

    assert service.store.list_insights(first_case)[0].id == "C1"
    assert service.store.list_insights(second_case)[0].id == "C1"


def test_daily_scout_reuses_producthunt_and_opens_cases(tmp_path, monkeypatch, capsys):
    def fake_config(key, default=""):
        return "ph-token" if key == "PRODUCTHUNT_ACCESS_TOKEN" else default

    def fake_post(url, json_data, headers=None, timeout=30):
        return {
            "data": {
                "posts": {
                    "nodes": [
                        {
                            "id": "p1",
                            "name": "Scout Alpha",
                            "tagline": "Find the signal",
                            "description": "A product intelligence tool.",
                            "url": "https://producthunt.com/posts/scout-alpha",
                            "website": "https://scout.example",
                            "votesCount": 100,
                            "commentsCount": 10,
                            "createdAt": "2026-08-26T08:00:00Z",
                            "featuredAt": "2026-08-26T08:00:00Z",
                            "dailyRank": 1,
                            "topics": {"nodes": [{"name": "Productivity", "slug": "productivity"}]},
                            "makers": [],
                            "comments": {"nodes": []},
                        }
                    ]
                }
            }
        }

    monkeypatch.setattr(producthunt, "get_config_value", fake_config)
    monkeypatch.setattr(producthunt, "post", fake_post)

    code = cli.main(
        [
            "scout",
            "--limit",
            "1",
            "--shortlist",
            "1",
            "--cases",
            "1",
            "--no-store",
            "--data-dir",
            str(tmp_path),
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["candidates"][0]["title"] == "Scout Alpha"
    assert len(payload["opened_cases"]) == 1
    case_id = payload["opened_cases"][0]["case"]["id"]
    assert ProductInsightStore(tmp_path).list_evidence(case_id)
