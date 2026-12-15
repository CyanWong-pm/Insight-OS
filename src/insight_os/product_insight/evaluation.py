"""Context-free deterministic grading for rendered Product Insight reports."""

from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from insight_os.product_insight.store import ProductInsightStore


@dataclass
class DimensionScore:
    score: float
    maximum: float
    checks: list[dict[str, object]] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {"score": self.score, "maximum": self.maximum, "checks": self.checks}


@dataclass
class ReportEvaluation:
    case_id: str
    product_name: str
    report_path: str
    score: float
    status: str
    critical_failures: list[str]
    dimensions: dict[str, DimensionScore]
    recommendations: list[str]
    evaluated_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "product_name": self.product_name,
            "report_path": self.report_path,
            "score": self.score,
            "status": self.status,
            "critical_failures": list(self.critical_failures),
            "dimensions": {name: value.to_dict() for name, value in self.dimensions.items()},
            "recommendations": list(self.recommendations),
            "evaluated_at": self.evaluated_at,
        }


def evaluate_case_report(
    store: ProductInsightStore,
    case_id: str,
    report_path: str | Path,
    *,
    output_path: str | Path | None = None,
) -> ReportEvaluation:
    report = Path(report_path)
    text = report.read_text(encoding="utf-8")
    case = store.load_case(case_id)
    product = store.get_product(case.product_id)
    evidence = store.list_evidence(case_id)
    insights = store.list_insights(case_id)
    experiments = store.list_experiments(case_id)
    known_evidence = {item.id for item in evidence}
    cited_evidence = {item for claim in insights for item in claim.evidence_ids}
    unknown = sorted(cited_evidence - known_evidence)
    image_records = _markdown_images(text, report.parent)
    broken_images = [item[1] for item in image_records if not item[2]]
    domains = {
        urlparse(item.source.url or "").hostname
        for item in evidence
        if urlparse(item.source.url or "").hostname
    }
    product_domain = urlparse(product.url).hostname
    official = any(_same_site(domain, product_domain) for domain in domains)
    independent = any(not _same_site(domain, product_domain) for domain in domains)

    dimensions: dict[str, DimensionScore] = {}
    recommendations: list[str] = []
    critical: list[str] = []

    trace_checks = [
        _check("All cited Evidence IDs exist", not unknown, 12, f"unknown={unknown}"),
        _check("Every claim cites evidence", bool(insights) and all(item.evidence_ids for item in insights), 5),
        _check("Evidence index is present", "## 证据索引" in text and all(item.id in text for item in evidence), 5),
        _check("Source URLs are rendered", all(not item.source.url or item.source.url in text for item in evidence), 3),
    ]
    dimensions["evidence_traceability"] = _dimension(25, trace_checks)
    if unknown:
        critical.append("InsightClaim cites unknown Evidence IDs: " + ", ".join(unknown))
    if not insights:
        recommendations.append("Add two to five evidence-gated insights; the report currently has no analytical claims.")

    source_checks = [
        _check("Official product domain represented", official, 5, product_domain or "no product domain"),
        _check("Independent source represented", independent, 5, ", ".join(sorted(domains))),
        _check("At least three evidence items", len(evidence) >= 3, 3, f"count={len(evidence)}"),
        _check("At least three source domains", len(domains) >= 3, 2, f"domains={len(domains)}"),
    ]
    dimensions["source_quality_diversity"] = _dimension(15, source_checks)
    if not independent:
        recommendations.append("Add an independent source; official pages alone cannot validate the product's own positioning.")
    if len(domains) < 3:
        recommendations.append("Increase source diversity to at least three domains for stronger cross-checking.")

    insight_text = " ".join(item.text.lower() for item in insights)
    comparison_signal = any(item.metadata.get("comparison") for item in evidence) or bool(
        re.search(
            r"竞品|替代|相比|相对|不同|差异|基线|对照|独家|护城河|工作流|alternative|competitor|compared|difference|workflow",
            insight_text,
            re.I,
        )
    )
    consequence_signal = bool(re.search(r"因此|意味着|适合|应该|用户|价值|why|means|user|decision|consequence", insight_text, re.I))
    caveat_signal = any(item.caveats for item in insights) or any(item.contradicts for item in evidence) or bool(case.unresolved_questions)
    lead = (
        next((item for item in insights if item.kind == "verdict" and item.priority == "high"), None)
        or next((item for item in insights if item.kind in {"verdict", "inference"}), None)
        or (insights[0] if insights else None)
    )
    lead_independent = bool(lead) and any(
        (hostname := urlparse(item.source.url or "").hostname)
        and not _same_site(hostname, product_domain)
        for item in evidence
        if lead is not None and item.id in lead.evidence_ids
    )
    insight_checks = [
        _check("Two to five insight claims", 2 <= len(insights) <= 5, 4, f"count={len(insights)}"),
        _check("Verdict present", any(item.kind == "verdict" for item in insights), 3),
        _check("Comparison or workflow mechanism present", comparison_signal, 4),
        _check("Contradiction, caveat, or unresolved item present", caveat_signal, 4),
        _check("Decision consequence is explicit", consequence_signal, 3),
        _check("Lead insight cites a non-vendor source", lead_independent, 2, product_domain or "no product domain"),
    ]
    dimensions["insight_depth"] = _dimension(20, insight_checks)
    if not lead_independent and lead is not None:
        recommendations.append("Lead insight rests on the vendor's own material; add an independent source that addresses this product directly.")
    if lead is not None and len(lead.text.strip()) > 140:
        recommendations.append("Lead summary is long and dense; split it into a one-line business result plus a separate risk/condition clause.")
    if not comparison_signal:
        recommendations.append("Explain the product against a real workflow substitute or competitor, not only its own feature set.")
    if not caveat_signal:
        recommendations.append("Add a falsifier, contradiction, or explicit limitation tied to evidence.")

    honest_disclosure = bool(re.search(r"未完成.*实验|未完成.*实测|不等同于产品实测|not.*tested|no.*experiment", text, re.I))
    experience_checks = [
        _check("Experiment completed or non-test disclosed", bool(experiments) or honest_disclosure, 6),
        _check("Structured experiment record exists", bool(experiments), 4),
    ]
    dimensions["experience_honesty"] = _dimension(10, experience_checks)
    if not experiments:
        recommendations.append("Complete one observable core-workflow experiment; public-page capture is not equivalent to product experience.")
    if not experiments and re.search(r"我们实测|亲测|实际测试|we tested|our test", text, re.I):
        critical.append("Report claims firsthand testing without an Experiment record.")

    has_image = bool(image_records)
    has_existing_image = any(item[2] for item in image_records)
    evidence_association = _images_are_associated(
        text,
        [item.source.url for item in evidence if item.source.url] + [item.source.title or "" for item in evidence],
    )
    useful_alt = any(alt.strip() and alt.strip().lower() not in {"image", "screenshot", "截图"} for alt, _, _ in image_records)
    visual_checks = [
        _check("At least one image is embedded", has_image, 4),
        _check("Embedded image files resolve", has_existing_image and not broken_images, 4, f"broken={broken_images}"),
        _check("Visual is associated with evidence/experiment", evidence_association and has_image, 4),
        _check("Image alt text is descriptive", useful_alt, 3),
    ]
    dimensions["visual_usefulness"] = _dimension(15, visual_checks)
    if broken_images:
        critical.append("Broken local report image(s): " + ", ".join(broken_images))
    if not has_image:
        recommendations.append("Add at least one evidence-linked official or experiment screenshot.")

    section_groups = [
        ("Conclusion", ["## 我看明白的几件事", "## 结论与建议", "## 执行摘要", "## 关键洞察"]),
        ("Mechanism", ["## 它到底在做什么", "## 产品如何工作", "## 关键洞察"]),
        ("Observed experience", ["## 我实际做了什么", "## 我们实际验证了什么", "## 产品体验与可验证性"]),
        ("Decision boundary", ["## 公开材料没告诉我们的", "## 决策边界", "## 决策边界与下一步", "## 反证、边界与仍待验证"]),
        ("References", ["## 参考", "## 证据索引"]),
        ("Method", ["## 这次观察怎么做的", "## 方法说明"]),
    ]
    structure_checks = [
        _check(
            f"Section present: {label}",
            any(heading in text for heading in alternatives),
            1.0,
        )
        for label, alternatives in section_groups
    ]
    duplicates = _duplicate_headings(text)
    structure_checks.append(_check("No duplicate finding headings", not duplicates, 2, f"duplicates={duplicates}"))
    structure_checks.append(_check("Decision summary present", "我的判断是" in text, 2))
    dimensions["structure_readability"] = _dimension(10, structure_checks)
    if duplicates:
        recommendations.append("Give each finding a distinct, scannable heading; duplicated labels: " + ", ".join(duplicates))
    if "我的判断是" not in text:
        recommendations.append("Add an explicit judgment paragraph stating the go/hold recommendation.")

    freshness_checks = [
        _check(
            "Report update date present",
            bool(re.search(r"(?:报告日期|更新日期|生成时间)：?\*{0,2}\s*\d{4}-\d{2}-\d{2}", text)),
            2,
        ),
        _check("Evidence capture timestamps present", bool(evidence) and all(item.source.captured_at[:10] in text for item in evidence), 3),
    ]
    dimensions["freshness_auditability"] = _dimension(5, freshness_checks)

    secret_patterns = [r"am_us_[A-Za-z0-9]+", r"sk-[A-Za-z0-9_-]{16,}", r"(?i)api[_ -]?key\s*[:=]\s*['\"]?[A-Za-z0-9_-]{16,}"]
    if any(re.search(pattern, text) for pattern in secret_patterns):
        critical.append("Potential secret found in report text.")

    score = round(sum(item.score for item in dimensions.values()), 1)
    status = "excellent" if score >= 85 else "pass" if score >= 80 else "needs_improvement" if score >= 65 else "fail"
    if critical:
        status = "critical_fail"
    result = ReportEvaluation(
        case_id=case_id,
        product_name=product.name,
        report_path=str(report.resolve()),
        score=score,
        status=status,
        critical_failures=critical,
        dimensions=dimensions,
        recommendations=list(dict.fromkeys(recommendations)),
        evaluated_at=datetime.now(timezone.utc).isoformat(),
    )
    destination = Path(output_path) if output_path else report.parent / "evaluation.json"
    destination.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def aggregate_evaluations(reports_root: str | Path) -> dict[str, object]:
    root = Path(reports_root)
    evaluations = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(root.glob("*/evaluation.json"))]
    scores = [float(item["score"]) for item in evaluations]
    dimension_names = sorted({name for item in evaluations for name in item.get("dimensions", {})})
    dimension_medians = {
        name: round(statistics.median(float(item["dimensions"][name]["score"]) for item in evaluations if name in item.get("dimensions", {})), 1)
        for name in dimension_names
    }
    recommendations: dict[str, int] = {}
    for item in evaluations:
        for recommendation in item.get("recommendations") or []:
            recommendations[recommendation] = recommendations.get(recommendation, 0) + 1
    summary: dict[str, object] = {
        "report_count": len(evaluations),
        "mean_score": round(statistics.mean(scores), 1) if scores else 0.0,
        "median_score": round(statistics.median(scores), 1) if scores else 0.0,
        "minimum_score": min(scores) if scores else 0.0,
        "maximum_score": max(scores) if scores else 0.0,
        "critical_failure_count": sum(bool(item.get("critical_failures")) for item in evaluations),
        "dimension_medians": dimension_medians,
        "recurring_recommendations": [
            {"recommendation": value, "count": count}
            for value, count in sorted(recommendations.items(), key=lambda item: (-item[1], item[0]))
        ],
        "reports": [
            {
                "product_name": item.get("product_name"),
                "case_id": item.get("case_id"),
                "score": item.get("score"),
                "status": item.get("status"),
            }
            for item in evaluations
        ],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    (root / "benchmark-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (root / "benchmark-summary.md").write_text(_summary_markdown(summary), encoding="utf-8")
    return summary


def _summary_markdown(summary: dict[str, object]) -> str:
    lines = [
        "# Product Insight 批量评测",
        "",
        f"- 报告数：{summary['report_count']}",
        f"- 平均分：{summary['mean_score']}",
        f"- 中位数：{summary['median_score']}",
        f"- 范围：{summary['minimum_score']}-{summary['maximum_score']}",
        f"- 关键失败：{summary['critical_failure_count']}",
        "",
        "## 单份结果",
        "",
        "| 产品 | Case | 分数 | 状态 |",
        "|---|---|---:|---|",
    ]
    for item in summary.get("reports") or []:
        lines.append(f"| {item['product_name']} | `{item['case_id']}` | {item['score']} | {item['status']} |")
    lines += ["", "## 维度中位数", ""]
    for name, value in (summary.get("dimension_medians") or {}).items():
        lines.append(f"- {name}: {value}")
    lines += ["", "## 高频改进项", ""]
    recurring = summary.get("recurring_recommendations") or []
    if recurring:
        for item in recurring:
            lines.append(f"- {item['recommendation']}（{item['count']} 份）")
    else:
        lines.append("- 无")
    lines += ["", f"生成时间：{summary['generated_at']}", ""]
    return "\n".join(lines)


def _markdown_images(text: str, base: Path) -> list[tuple[str, str, bool]]:
    records: list[tuple[str, str, bool]] = []
    for alt, target in re.findall(r"!\[([^\]]*)\]\(([^)]+)\)", text):
        clean_target = target.strip().strip("<>")
        if clean_target.startswith(("http://", "https://", "data:")):
            records.append((alt, clean_target, True))
            continue
        path = (base / clean_target).resolve()
        records.append((alt, clean_target, path.exists() and path.is_file() and path.stat().st_size > 0))
    return records


def _finding_headings(text: str) -> list[str]:
    """Return third-level headings inside the findings section, in order."""
    headings: list[str] = []
    in_findings = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            in_findings = stripped in {"## 结论与建议", "## 我看明白的几件事"}
            continue
        if in_findings and stripped.startswith("### "):
            headings.append(stripped[4:].strip())
    return headings


def _duplicate_headings(text: str) -> list[str]:
    headings = _finding_headings(text)
    seen: dict[str, int] = {}
    duplicates: list[str] = []
    for heading in headings:
        count = seen.get(heading, 0) + 1
        seen[heading] = count
        if count == 2:
            duplicates.append(heading)
    return duplicates


def _check(label: str, passed: bool, points: float, detail: str = "") -> dict[str, object]:
    return {"label": label, "passed": passed, "points": points if passed else 0.0, "maximum": points, "detail": detail}


def _dimension(maximum: float, checks: list[dict[str, object]]) -> DimensionScore:
    return DimensionScore(score=round(sum(float(item["points"]) for item in checks), 1), maximum=maximum, checks=checks)


def _same_site(first: str | None, second: str | None) -> bool:
    left = (first or "").lower().removeprefix("www.").rstrip(".")
    right = (second or "").lower().removeprefix("www.").rstrip(".")
    if not left or not right:
        return False
    return left == right or left.endswith("." + right) or right.endswith("." + left)


def _images_are_associated(text: str, references: list[str]) -> bool:
    """Treat a screenshot as evidence-linked when its nearby text mentions a URL or a source title.

    The editorial template drops numbered citations; the visual still needs to
    be tied to a specific evidence item via the URL host or the source title.
    """
    if not references:
        return False
    normalised = [
        urlparse(ref).hostname or ref
        for ref in references
        if ref
    ]
    seen: set[str] = set()
    for ref in normalised + [ref for ref in references if ref and "://" not in ref]:
        key = ref.lower()
        if key and key not in seen:
            seen.add(key)
    for match in re.finditer(r"!\[[^\]]*\]\([^)]+\)", text):
        nearby = text[match.start() : min(len(text), match.end() + 500)].lower()
        if any(ref in nearby for ref in seen):
            return True
    return False
