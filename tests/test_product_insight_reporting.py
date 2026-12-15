import base64
import json

from insight_os.product_insight.evaluation import aggregate_evaluations, evaluate_case_report
from insight_os.product_insight.diagrams import render_flow_diagram
from insight_os.product_insight.models import AssetRef, InsightClaim
from insight_os.product_insight.reporting import _claim_headings, render_case_report
from insight_os.product_insight.service import ProductInsightService
from insight_os.product_insight.store import ProductInsightStore


_ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _report_case(tmp_path):
    service = ProductInsightService(ProductInsightStore(tmp_path / "data"))
    state = service.start_case(
        name="Signal Desk",
        url="https://www.signal.example",
        objective="Determine whether the workflow improves a product decision.",
    )
    case_id = state["case"]["id"]
    screenshot = tmp_path / "source.png"
    screenshot.write_bytes(_ONE_PIXEL_PNG)
    official, _ = service.add_evidence(
        case_id,
        kind="fact",
        url="https://docs.signal.example/workflow",
        title="Official workflow",
        excerpt="The workflow links signals to a decision record.",
        supports=["H1"],
        reliability=0.95,
        assets=[AssetRef(id="asset-official", kind="source_screenshot", path=str(screenshot), mime_type="image/png")],
    )
    independent, _ = service.add_evidence(
        case_id,
        kind="fact",
        url="https://review.example/signal-desk",
        title="Independent review",
        excerpt="The review found the linked workflow clearer than a spreadsheet alternative.",
        supports=["H1", "H2"],
        reliability=0.85,
    )
    comparison, _ = service.add_evidence(
        case_id,
        kind="fact",
        url="https://market.example/product-ops",
        title="Workflow comparison",
        excerpt="Teams otherwise assemble the same record across spreadsheets and documents.",
        supports=["H2"],
        reliability=0.8,
    )
    experiment, experiment_evidence = service.record_experiment(
        case_id,
        claim_id="H1",
        task="Create one evidence-linked decision record",
        steps=[{"action": "create", "result": "record created"}],
        expected="A traceable record in under one minute",
        observed="The public demo created a linked record in 42 seconds.",
        result="The narrow workflow claim was supported.",
        status="passed",
        duration_seconds=42,
        screenshot_refs=[str(screenshot)],
    )
    service.save_host_insights(
        case_id,
        [
            {
                "id": "C1",
                "text": "The useful difference is the evidence-to-decision workflow; compared with a spreadsheet alternative, users gain a traceable decision record.",
                "kind": "verdict",
                "evidence_ids": [official.id, independent.id, experiment_evidence.id],
                "confidence": 0.88,
                "priority": "high",
                "caveats": ["The experiment covered one narrow public-demo path, not team-scale adoption."],
            },
            {
                "id": "C2",
                "text": "This means the product is best suited to users whose current workflow fragments evidence across spreadsheets and documents.",
                "kind": "inference",
                "evidence_ids": [independent.id, comparison.id],
                "confidence": 0.78,
                "priority": "medium",
                "caveats": ["No longitudinal retention evidence was available."],
            },
        ],
    )
    return service, case_id, experiment


def test_report_renderer_copies_assets_and_passes_deterministic_eval(tmp_path):
    service, case_id, experiment = _report_case(tmp_path)
    output = tmp_path / "reports" / "signal-desk"

    rendered = render_case_report(service.store, case_id, output)
    markdown = (output / "report.md").read_text(encoding="utf-8")
    html = (output / "report.html").read_text(encoding="utf-8")
    evaluation = evaluate_case_report(service.store, case_id, rendered.markdown_path)

    assert "## 参考" in markdown
    assert "## 我看明白的几件事" in markdown
    assert "置信度：" not in markdown
    assert "## 证据索引" not in markdown
    assert "## 结论与建议" not in markdown
    assert "## 表达策略" not in markdown
    assert experiment.id not in markdown
    assert "聊聊" in html
    assert "产品观察笔记" in html
    assert 'class="decision-card"' not in html
    assert "Evidence First" not in html
    assert (output / "assets" / "asset-official.png").exists()
    assert evaluation.score >= 85
    assert evaluation.status == "excellent"
    assert evaluation.critical_failures == []


def test_report_eval_flags_broken_visual_and_batch_aggregates(tmp_path):
    service, case_id, _ = _report_case(tmp_path)
    first = tmp_path / "reports" / "first"
    rendered = render_case_report(service.store, case_id, first)
    report = first / "report.md"
    report.write_text(report.read_text(encoding="utf-8") + "\n![Broken evidence](assets/missing.png)\n", encoding="utf-8")

    evaluation = evaluate_case_report(service.store, case_id, rendered.markdown_path)
    assert evaluation.status == "critical_fail"
    assert any("Broken local report image" in item for item in evaluation.critical_failures)

    second = tmp_path / "reports" / "second"
    second.mkdir(parents=True)
    (second / "evaluation.json").write_text(json.dumps(evaluation.to_dict()), encoding="utf-8")
    summary = aggregate_evaluations(tmp_path / "reports")
    assert summary["report_count"] == 2
    assert (tmp_path / "reports" / "benchmark-summary.md").exists()


def _claim(cid, text, kind="inference"):
    return InsightClaim(id=cid, case_id="case_1", text=text, kind=kind, evidence_ids=["E1"], confidence=0.7)


def test_claim_headings_are_unique():
    claims = [
        _claim("C1", "安全方面需要审计、撤销和密钥轮换。"),
        _claim("C2", "文档存在漂移和销售状态不一致。"),
    ]
    headings = _claim_headings(claims)
    values = list(headings.values())
    assert len(values) == len(set(values))


def test_decision_card_renders_in_markdown_and_html(tmp_path):
    service, case_id, _ = _report_case(tmp_path)
    output = tmp_path / "reports" / "signal-desk"
    render_case_report(service.store, case_id, output)
    markdown = (output / "report.md").read_text(encoding="utf-8")
    html = (output / "report.html").read_text(encoding="utf-8")
    assert "## 公开材料没告诉我们的" in markdown
    assert "我的判断是" in markdown
    assert "## 这次观察怎么做的" in markdown


def test_eval_flags_duplicate_finding_headings(tmp_path):
    service, case_id, _ = _report_case(tmp_path)
    output = tmp_path / "reports" / "signal-desk"
    rendered = render_case_report(service.store, case_id, output)
    report = output / "report.md"
    text = report.read_text(encoding="utf-8")
    report.write_text(text.replace("### 采用建议", "### 采用建议\n\n### 采用建议"), encoding="utf-8")

    evaluation = evaluate_case_report(service.store, case_id, rendered.markdown_path)
    duplicate_check = next(
        check for check in evaluation.dimensions["structure_readability"].checks
        if check["label"] == "No duplicate finding headings"
    )
    assert duplicate_check["passed"] is False


def test_flow_diagram_is_deterministic_and_contains_accessible_text(tmp_path):
    target = tmp_path / "mechanism.svg"
    spec = {
        "title": "From input to outcome",
        "subtitle": "Based on public product documentation",
        "caption": "A narrow, evidence-linked mechanism map.",
        "nodes": [
            {"title": "Input", "detail": "User request", "status": "Observed"},
            {"title": "Runtime", "detail": "Managed execution", "status": "Documented"},
            {"title": "Outcome", "detail": "Editable result", "status": "Not tested"},
        ],
    }

    first = render_flow_diagram(spec, target)
    original = target.read_text(encoding="utf-8")
    second = render_flow_diagram(spec, target)

    assert first == second
    assert original == target.read_text(encoding="utf-8")
    assert '<title id="title">From input to outcome</title>' in original
    assert "Managed execution" in original
