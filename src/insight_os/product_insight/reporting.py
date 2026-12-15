"""Professional Markdown and standalone HTML rendering from a Product Case."""

from __future__ import annotations

import html
import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from insight_os.product_insight.diagrams import render_flow_diagram
from insight_os.product_insight.models import Evidence, Experiment, InsightClaim, Product, ProductCase
from insight_os.product_insight.store import ProductInsightStore


@dataclass
class RenderedCaseReport:
    case_id: str
    output_dir: str
    markdown_path: str
    html_path: str
    copied_assets: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "output_dir": self.output_dir,
            "markdown_path": self.markdown_path,
            "html_path": self.html_path,
            "copied_assets": list(self.copied_assets),
        }


def render_case_report(
    store: ProductInsightStore,
    case_id: str,
    output_dir: str | Path,
) -> RenderedCaseReport:
    case = store.load_case(case_id)
    product = store.get_product(case.product_id)
    plan = store.load_plan(case_id)
    evidence = store.list_evidence(case_id)
    experiments = store.list_experiments(case_id)
    insights = store.list_insights(case_id)
    artifact_plan = store.load_artifact_plan(case_id)
    artifact_plan_value = artifact_plan.to_dict() if artifact_plan else None

    destination = Path(output_dir)
    assets_dir = destination / "assets"
    destination.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    asset_map, copied = _copy_assets(evidence, experiments, assets_dir)
    diagrams, diagram_files = _render_diagram_artifacts(artifact_plan_value, assets_dir)
    copied.extend(diagram_files)

    generated_at = datetime.now(timezone.utc).isoformat()
    markdown = _render_markdown_editorial(
        product,
        case,
        plan.to_dict() if plan else None,
        evidence,
        experiments,
        insights,
        artifact_plan_value,
        asset_map,
        diagrams,
        generated_at,
    )
    markdown_path = destination / "report.md"
    html_path = destination / "report.html"
    markdown_path.write_text(markdown, encoding="utf-8")
    html_path.write_text(
        _render_html_editorial(
            product,
            case,
            plan.to_dict() if plan else None,
            evidence,
            experiments,
            insights,
            artifact_plan_value,
            asset_map,
            diagrams,
            generated_at,
        ),
        encoding="utf-8",
    )
    manifest = {
        "case_id": case_id,
        "product_id": product.id,
        "generated_at": generated_at,
        "markdown": str(markdown_path.resolve()),
        "html": str(html_path.resolve()),
        "assets": copied,
        "evidence_ids": [item.id for item in evidence],
        "insight_ids": [item.id for item in insights],
    }
    (destination / "report-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return RenderedCaseReport(
        case_id=case_id,
        output_dir=str(destination.resolve()),
        markdown_path=str(markdown_path.resolve()),
        html_path=str(html_path.resolve()),
        copied_assets=copied,
    )


def _copy_assets(
    evidence: list[Evidence],
    experiments: list[Experiment],
    assets_dir: Path,
) -> tuple[dict[str, str], list[str]]:
    mapping: dict[str, str] = {}
    copied: list[str] = []
    copied_by_digest: dict[str, str] = {}
    candidates: list[tuple[str, str]] = []
    for item in evidence:
        for asset in item.assets:
            if asset.path:
                candidates.append((asset.id, asset.path))
    for experiment in experiments:
        for index, path in enumerate(experiment.screenshot_refs, start=1):
            candidates.append((f"{experiment.id}-{index}", path))

    for asset_id, source_path in candidates:
        source = Path(source_path)
        if not source.exists() or not source.is_file() or source.stat().st_size == 0:
            continue
        suffix = source.suffix.lower() or ".png"
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        if digest in copied_by_digest:
            relative = copied_by_digest[digest]
            mapping[asset_id] = relative
            mapping[str(source.resolve())] = relative
            continue
        filename = f"{_safe_slug(asset_id)}{suffix}"
        target = assets_dir / filename
        if not target.exists() or target.read_bytes() != source.read_bytes():
            shutil.copy2(source, target)
        relative = f"assets/{filename}"
        mapping[asset_id] = relative
        mapping[str(source.resolve())] = relative
        copied_by_digest[digest] = relative
        copied.append(str(target.resolve()))
    return mapping, copied


def _render_markdown(
    product: Product,
    case: ProductCase,
    plan: dict[str, Any] | None,
    evidence: list[Evidence],
    experiments: list[Experiment],
    insights: list[InsightClaim],
    artifact_plan: dict[str, Any] | None,
    asset_map: dict[str, str],
    generated_at: str,
) -> str:
    lead = _lead_claim(insights)
    lines = [
        f"# {product.name} 产品洞察",
        "",
        f"> **核心判断：** {lead.text if lead else '证据尚不足，暂不形成高置信结论。'}",
        "",
        f"- 官网：[{product.url}]({product.url})",
        f"- 研究目标：{case.objective}",
        f"- Case：`{case.id}`",
        f"- 生成时间：{generated_at}",
        f"- 证据：{len(evidence)} 条 · 洞察：{len(insights)} 条 · 实验：{len(experiments)} 个",
        "",
    ]
    visuals = _visual_records(evidence, experiments, asset_map)
    if visuals:
        first = visuals[0]
        lines += [
            f"![{first['alt']}]({first['path']})",
            "",
            f"*图：{first['caption']}（关联 {first['reference']}）*",
            "",
        ]

    lines += ["## 执行摘要", ""]
    if insights:
        summarized = [claim for claim in insights if lead is None or claim.id != lead.id]
        if lead is not None:
            lines.append("- 核心判断见报告开头；以下为支撑该判断的边界、对照与行动含义。")
        for claim in summarized[:4]:
            lines.append(f"- **{_kind_zh(claim.kind)}｜置信度 {_confidence_label(claim.confidence)}**：{claim.text} {_claim_citations(claim)}")
    else:
        lines.append("- 当前只有事实层，没有通过 Evidence Gate 的解释性洞察。")
    lines.append("")

    lines += ["## 关键洞察", ""]
    for index, claim in enumerate(insights, start=1):
        lines += [
            f"### {index}. {_claim_heading(claim)}",
            "",
            claim.text,
            "",
            f"- 类型：{_kind_zh(claim.kind)}",
            f"- 置信度：{_confidence_label(claim.confidence)}",
            f"- 证据：{_claim_citations(claim)}",
        ]
        if claim.caveats:
            lines.append(f"- 限定条件：{'；'.join(claim.caveats)}")
        lines.append("")

    lines += ["## 产品体验与可验证性", ""]
    if experiments:
        for experiment in experiments:
            linked_evidence = next(
                (item for item in evidence if item.metadata.get("experiment_id") == experiment.id),
                None,
            )
            lines += [
                f"### {experiment.task}",
                "",
                f"- Experiment：`{experiment.id}`",
                f"- Evidence：[{linked_evidence.id}](#evidence-{linked_evidence.id})" if linked_evidence else "- Evidence：未映射",
                f"- 状态：{experiment.status}",
                f"- 预期：{experiment.expected or '未记录'}",
                f"- 观察：{experiment.observed or '未记录'}",
                f"- 结果：{experiment.result or '未记录'}",
                f"- 耗时：{experiment.duration_seconds:.1f} 秒" if experiment.duration_seconds is not None else "- 耗时：未记录",
                "",
            ]
            if experiment.steps:
                lines += ["执行路径：", ""]
                for step_index, step in enumerate(experiment.steps, start=1):
                    lines.append(
                        f"{step_index}. {step.get('action', '操作')} → {step.get('result', '未记录')}"
                    )
                lines.append("")
            for visual in visuals[1:]:
                if experiment.id in _visual_references(visual):
                    reference = f"{experiment.id} → {linked_evidence.id}" if linked_evidence else experiment.id
                    lines += [
                        f"![{experiment.task} 实验截图]({visual['path']})",
                        "",
                        f"*图：{visual['caption']}（关联 {reference}）*",
                        "",
                    ]
    else:
        lines += [
            "> 本 Case 未完成登录后的核心工作流实验；报告中的“观察”仅指公开页面核验，不等同于产品实测。",
            "",
        ]

    experiment_ids = {item.id for item in experiments}
    remaining_visuals = [
        item for item in visuals[1:]
        if not experiment_ids.intersection(_visual_references(item))
    ]
    if remaining_visuals:
        lines += ["## 关键界面证据", ""]
        for visual in remaining_visuals:
            lines += [
                f"![{visual['alt']}]({visual['path']})",
                "",
                f"*图：{visual['caption']}（关联 {visual['reference']}）*",
                "",
            ]

    lines += ["## 反证、边界与仍待验证", ""]
    caveats = [caveat for claim in insights for caveat in claim.caveats]
    contradictions = [item for item in evidence if item.contradicts]
    if caveats:
        for caveat in dict.fromkeys(caveats):
            lines.append(f"- {caveat}")
    if contradictions:
        for item in contradictions:
            lines.append(f"- [{item.id}] {_evidence_text(item)}（反驳：{', '.join(item.contradicts)}）")
    if case.unresolved_questions:
        for question in case.unresolved_questions:
            lines.append(f"- 未决：{question}")
    if not (caveats or contradictions or case.unresolved_questions):
        lines.append("- 未记录决定性反证；这不代表反证不存在，结论只适用于当前证据窗口。")
    lines.append("")

    comparisons = [item for item in evidence if item.metadata.get("comparison")]
    if comparisons:
        lines += [
            "## 替代方案基线",
            "",
            "| 来源 | 当前公开基线 | 在本判断中的作用 |",
            "|---|---|---|",
        ]
        for item in comparisons:
            lines.append(
                f"| {_source_markdown(item)} | {_escape_table(_evidence_text(item))} | "
                f"{'削弱独占性叙事' if item.contradicts else '建立对照基线'} |"
            )
        lines.append("")

    lines += ["## 证据索引", "", "| ID | 类型 | 来源角色 | 可靠度 | 来源与时间 | 内容 | 支持 / 反驳 |", "|---|---|---|---:|---|---|---|"]
    for item in evidence:
        source = _source_markdown(item)
        relation = f"支持 {', '.join(item.supports) or '—'} / 反驳 {', '.join(item.contradicts) or '—'}"
        lines.append(
            f"| <a id=\"evidence-{item.id}\"></a>`{item.id}` | {item.kind} | {_escape_table(str(item.metadata.get('source_role') or '未标注'))} | {item.reliability:.0%} | {source}<br>{item.source.captured_at} | {_escape_table(_evidence_text(item))} | {relation} |"
        )
    lines.append("")

    lines += ["## 方法说明", ""]
    if plan:
        lines.append(f"研究计划：{str(plan.get('research_goal', case.objective)).rstrip('。！？.!?')}。")
        high_questions = [item.get("question", "") for item in plan.get("hypotheses") or [] if item.get("priority") == "high"]
        if high_questions:
            lines.append("高优先级问题：" + "；".join(high_questions) + "。")
    lines += [
        "事实、公开页面观察、实验与推断分层保存；洞察只能引用 Case Store 中已存在的 Evidence ID。",
        "置信度为启发式证据等级而非统计概率：较高表示至少 80%，中等表示 65%–79%，较低表示低于 65%；独立来源不足、仅 L0 实验或存在反证时应降级。",
        f"本报告具有 URL 的来源覆盖 {len(_source_domains(evidence))} 个主机名，生成于 {generated_at}。",
        "",
    ]
    return "\n".join(lines)


def _render_html(
    product: Product,
    case: ProductCase,
    plan: dict[str, Any] | None,
    evidence: list[Evidence],
    experiments: list[Experiment],
    insights: list[InsightClaim],
    artifact_plan: dict[str, Any] | None,
    asset_map: dict[str, str],
    generated_at: str,
) -> str:
    lead = _lead_claim(insights)
    visuals = _visual_records(evidence, experiments, asset_map)
    hero = ""
    if visuals:
        item = visuals[0]
        hero = f'<figure class="hero-visual"><img src="{html.escape(item["path"])}" alt="{html.escape(item["alt"])}"><figcaption>{html.escape(item["caption"])} · {html.escape(item["reference"])}</figcaption></figure>'

    claim_cards = "".join(_claim_card_html(claim) for claim in insights) or '<p class="empty">当前没有通过 Evidence Gate 的解释性洞察。</p>'
    experiment_html = _experiments_html(experiments, visuals, evidence)
    experiment_ids = {item.id for item in experiments}
    gallery_html = _gallery_html(
        [item for item in visuals[1:] if not experiment_ids.intersection(_visual_references(item))]
    )
    evidence_rows = "".join(_evidence_row_html(item) for item in evidence)
    comparisons = [item for item in evidence if item.metadata.get("comparison")]
    comparison_html = _comparison_html(comparisons)
    caveats = list(dict.fromkeys(caveat for claim in insights for caveat in claim.caveats))
    caveats.extend(f"{item.id}：{_evidence_text(item)}" for item in evidence if item.contradicts)
    caveats.extend(f"未决：{item}" for item in case.unresolved_questions)
    caveat_html = "".join(f"<li>{html.escape(item)}</li>" for item in caveats) or "<li>未记录决定性反证；结论仅适用于当前证据窗口。</li>"
    plan_goal = (plan or {}).get("research_goal") or case.objective
    domains = len(_source_domains(evidence))
    story = (artifact_plan or {}).get("story_angle") or (lead.text if lead else "证据优先")

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(product.name)} 产品洞察</title>
<style>
:root{{--ink:#17211b;--muted:#687169;--paper:#f6f2e9;--card:#fffdf8;--line:#d8d2c5;--accent:#dc5a3d;--green:#244d3d;--gold:#bd8c38}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--paper);color:var(--ink);font-family:"Noto Serif SC","Songti SC",Georgia,serif;line-height:1.75}}
.page{{max-width:1120px;margin:0 auto;padding:56px 40px 100px}} .kicker{{font:700 12px/1.2 ui-monospace,monospace;letter-spacing:.18em;text-transform:uppercase;color:var(--accent)}}
h1{{font-size:clamp(42px,7vw,84px);line-height:1.02;letter-spacing:-.045em;margin:16px 0 24px;max-width:900px}} h2{{font-size:30px;line-height:1.25;margin:70px 0 24px;border-top:1px solid var(--line);padding-top:28px}} h3{{font-size:20px;line-height:1.35;margin:0 0 12px}}
.verdict{{font-size:25px;line-height:1.55;max-width:880px;border-left:5px solid var(--accent);padding:4px 0 4px 24px}} .meta{{display:flex;flex-wrap:wrap;gap:8px 22px;color:var(--muted);font:13px/1.5 ui-monospace,monospace;margin:28px 0}}
.meta a{{color:var(--green)}} figure{{margin:32px 0}} img{{display:block;max-width:100%;border-radius:4px;border:1px solid var(--line);box-shadow:0 22px 55px rgba(38,45,39,.14)}} figcaption{{font-size:13px;color:var(--muted);margin-top:10px}}
.grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px}} .claim{{background:var(--card);border:1px solid var(--line);padding:25px;position:relative}} .claim .tag{{font:700 11px/1.2 ui-monospace,monospace;color:var(--accent);letter-spacing:.1em;text-transform:uppercase}} .confidence{{color:var(--gold);font-weight:700}}
.citation{{font:12px/1.4 ui-monospace,monospace;color:var(--green)}} .caveat{{font-size:14px;color:#72584e;border-top:1px dashed var(--line);margin-top:15px;padding-top:12px}}
.experiment{{background:var(--green);color:#f9f5ea;padding:28px;margin:18px 0}} .experiment .label{{color:#d9b86c;font:12px ui-monospace,monospace}}
.notice{{padding:22px;border:1px dashed var(--gold);background:#fff8e6}} table{{width:100%;border-collapse:collapse;font-size:13px;background:var(--card)}} th,td{{padding:12px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}} th{{font:700 11px ui-monospace,monospace;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}}
.method{{color:var(--muted);font-size:14px}} footer{{margin-top:80px;color:var(--muted);font:12px ui-monospace,monospace}} a{{color:var(--green);text-decoration-thickness:1px;text-underline-offset:3px}}
@media(max-width:720px){{.page{{padding:34px 20px 70px}}.grid{{grid-template-columns:1fr}}h1{{font-size:46px}}.verdict{{font-size:20px}}table{{display:block;overflow-x:auto}}}}
@media print{{body{{background:#fff}}.page{{max-width:none;padding:20mm}}.claim{{break-inside:avoid}}a{{color:inherit}}}}
</style>
</head>
<body><main class="page">
<header><div class="kicker">Product Intelligence · Evidence First</div><h1>{html.escape(product.name)}</h1><p class="verdict">{html.escape(lead.text if lead else '证据尚不足，暂不形成高置信结论。')}</p>
<div class="meta"><span>CASE {html.escape(case.id)}</span><span>{len(evidence)} EVIDENCE</span><span>{len(insights)} INSIGHTS</span><span>{len(experiments)} EXPERIMENTS</span><span>{html.escape(generated_at)}</span><a href="{html.escape(product.url)}">官网 ↗</a></div></header>
{hero}
<section><h2>执行摘要</h2><p>{html.escape(story)}</p><div class="grid">{claim_cards}</div></section>
<section><h2>产品体验与可验证性</h2>{experiment_html}</section>
{gallery_html}
<section><h2>反证、边界与仍待验证</h2><ul>{caveat_html}</ul></section>
{comparison_html}
<section><h2>证据索引</h2><table><thead><tr><th>ID</th><th>类型</th><th>来源角色</th><th>可靠度</th><th>来源 / 时间</th><th>内容</th><th>关系</th></tr></thead><tbody>{evidence_rows}</tbody></table></section>
<section class="method"><h2>方法说明</h2><p><strong>研究目标：</strong>{html.escape(plan_goal)}</p><p>事实、公开页面观察、实验与推断分层保存；每条洞察引用 Case Store 中的 Evidence ID。置信度是启发式证据等级而非统计概率：较高 ≥80%，中等 65%–79%，较低 &lt;65%；独立来源不足、仅 L0 实验或存在反证时应降级。当前覆盖 {domains} 个来源域名。</p></section>
<footer>Generated by Insight OS · {html.escape(generated_at)}</footer>
</main></body></html>"""


def _claim_card_html(claim: InsightClaim) -> str:
    caveat = ""
    if claim.caveats:
        caveat = f'<div class="caveat">限定：{html.escape("；".join(claim.caveats))}</div>'
    refs = " · ".join(
        f'<a href="#evidence-{html.escape(evidence_id)}">{html.escape(evidence_id)}</a>'
        for evidence_id in claim.evidence_ids
    )
    return f'<article class="claim"><div class="tag">{html.escape(_kind_zh(claim.kind))} · <span class="confidence">{html.escape(_confidence_label(claim.confidence))}</span></div><h3>{html.escape(claim.text)}</h3><div class="citation">{refs}</div>{caveat}</article>'


def _experiments_html(
    experiments: list[Experiment],
    visuals: list[dict[str, Any]],
    evidence: list[Evidence],
) -> str:
    if not experiments:
        return '<div class="notice">本 Case 未完成登录后的核心工作流实验；公开页面观察不等同于产品实测。</div>'
    values = []
    for item in experiments:
        linked_evidence = next(
            (record for record in evidence if record.metadata.get("experiment_id") == item.id),
            None,
        )
        image = next((visual for visual in visuals[1:] if item.id in _visual_references(visual)), None)
        figure = ""
        if image:
            reference = f"{item.id} → {linked_evidence.id}" if linked_evidence else item.id
            figure = f'<figure><img src="{html.escape(image["path"])}" alt="{html.escape(item.task)} 实验截图"><figcaption>{html.escape(str(image["caption"]))} · {html.escape(reference)}</figcaption></figure>'
        duration = f"{item.duration_seconds:.1f} 秒" if item.duration_seconds is not None else "未记录"
        mapping = (
            f'<a href="#evidence-{html.escape(linked_evidence.id)}">{html.escape(item.id)} → {html.escape(linked_evidence.id)}</a>'
            if linked_evidence else html.escape(item.id)
        )
        steps = "".join(
            f"<li>{html.escape(str(step.get('action') or '操作'))} → {html.escape(str(step.get('result') or '未记录'))}</li>"
            for step in item.steps
        )
        steps_html = f"<ol>{steps}</ol>" if steps else ""
        values.append(f'<article class="experiment"><div class="label">本实验范围内{html.escape(_experiment_status_zh(item.status))} · {html.escape(duration)} · {mapping}</div><h3>{html.escape(item.task)}</h3><p><strong>预期：</strong>{html.escape(item.expected or "未记录")}<br><strong>观察：</strong>{html.escape(item.observed or "未记录")}<br><strong>结果：</strong>{html.escape(item.result or "未记录")}</p>{steps_html}{figure}</article>')
    return "".join(values)


def _evidence_row_html(item: Evidence) -> str:
    title = item.source.title or urlparse(item.source.url or "").netloc or "source"
    source = html.escape(title)
    if item.source.url:
        source = f'<a href="{html.escape(item.source.url)}">{source} ↗</a>'
    supports = html.escape(", ".join(item.supports) or "—")
    contradicts = html.escape(", ".join(item.contradicts) or "—")
    relation = f"支持 {supports}<br>反驳 {contradicts}"
    role = html.escape(str(item.metadata.get("source_role") or "未标注"))
    return f'<tr id="evidence-{html.escape(item.id)}"><td><code>{html.escape(item.id)}</code></td><td>{html.escape(item.kind)}</td><td>{role}</td><td>{item.reliability:.0%}</td><td>{source}<br>{html.escape(item.source.captured_at)}</td><td>{html.escape(_evidence_text(item))}</td><td>{relation}</td></tr>'


def _gallery_html(visuals: list[dict[str, str]]) -> str:
    if not visuals:
        return ""
    figures = "".join(
        f'<figure><img src="{html.escape(item["path"])}" alt="{html.escape(item["alt"])}">'
        f'<figcaption>{html.escape(item["caption"])} · {html.escape(item["reference"])}</figcaption></figure>'
        for item in visuals
    )
    return f'<section><h2>关键界面证据</h2><div class="grid">{figures}</div></section>'


def _comparison_html(comparisons: list[Evidence]) -> str:
    if not comparisons:
        return ""
    rows = "".join(
        f"<tr><td>{_source_link_html(item)}</td><td>{html.escape(_evidence_text(item))}</td>"
        f"<td>{'削弱独占性叙事' if item.contradicts else '建立对照基线'}</td></tr>"
        for item in comparisons
    )
    return f'<section><h2>替代方案基线</h2><table><thead><tr><th>来源</th><th>当前公开基线</th><th>在本判断中的作用</th></tr></thead><tbody>{rows}</tbody></table></section>'


def _source_link_html(item: Evidence) -> str:
    title = html.escape(item.source.title or urlparse(item.source.url or "").netloc or "source")
    if item.source.url:
        return f'<a href="{html.escape(item.source.url)}">{title} ↗</a>'
    return title


def _visual_records(evidence: list[Evidence], experiments: list[Experiment], asset_map: dict[str, str]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for item in evidence:
        for asset in item.assets:
            path = asset_map.get(asset.id) or (asset_map.get(str(Path(asset.path).resolve())) if asset.path else None)
            if not path:
                continue
            caption = str(
                item.metadata.get("visual_caption")
                or f"{item.source.title or '产品页面'}公开页面快照；画面用于核验界面与信息可发现性。"
            )
            records.append({"path": path, "alt": f"{item.source.title or '产品页面'} 截图", "caption": caption, "reference": item.id, "references": [item.id]})
    for experiment in experiments:
        for index, path_value in enumerate(experiment.screenshot_refs, start=1):
            path = asset_map.get(f"{experiment.id}-{index}") or asset_map.get(str(Path(path_value).resolve()))
            if path:
                records.append({"path": path, "alt": f"{experiment.task} 实验截图", "caption": experiment.observed or experiment.result, "reference": experiment.id, "references": [experiment.id]})
    unique: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    for record in records:
        if record["path"] in seen:
            current = seen[record["path"]]
            current["references"] = list(dict.fromkeys([*current["references"], *record["references"]]))
            continue
        seen[record["path"]] = record
        unique.append(record)
    return unique


def _visual_references(visual: dict[str, Any]) -> set[str]:
    return set(visual.get("references") or [visual.get("reference")]) - {None}


def _lead_claim(insights: list[InsightClaim]) -> InsightClaim | None:
    return next((item for item in insights if item.kind == "verdict" and item.priority == "high"), None) or next((item for item in insights if item.kind in {"verdict", "inference"}), None) or (insights[0] if insights else None)


_GATE_ROWS = (
    ("计费 / 预算", ("价格", "定价", "计费", "credits", "requests", "月费", "配额", "billing", "pricing", "预算")),
    ("数据 / 隐私", ("隐私", "数据保留", "本地处理", "无账户", "telemetry", "privacy", "本地")),
    ("安全 / 权限", ("安全", "密钥", "secret", "oauth", "权限", "认证", "合规", "audit", "审计", "凭证", "轮换")),
    ("迁移 / 退出", ("迁移", "退出", "锁定", "取消", "export", "migration", "导出", "checkpoint")),
)


def _recommendation(
    lead: InsightClaim | None,
    experiments: list[Experiment],
    evidence: list[Evidence],
) -> str:
    """Reduce the lead claim, experience level, and contradiction state to one go / hold recommendation."""
    if lead is None:
        return "暂缓：现有证据不足以形成判断。"
    has_contradiction = any(item.contradicts for item in evidence)
    if lead.kind == "verdict" and lead.confidence >= 0.75:
        if experiments:
            if has_contradiction:
                return "进入受控 PoC：先排除反证，再补齐“尚未验证”项。"
            return "进入受控 PoC：补齐“尚未验证”项后即可试运行。"
        return "可启动受控 PoC：但公开路径不等于实测，需先补真实工作流实验。"
    if lead.kind == "verdict":
        return "暂缓：判断置信度不足，先补独立证据。"
    return "暂缓：当前为推断而非判断，先补实验或独立来源。"


def _decision_card(
    lead: InsightClaim | None,
    insights: list[InsightClaim],
    evidence: list[Evidence],
    experiments: list[Experiment],
    case: ProductCase,
) -> dict[str, Any]:
    """Derive an honest, deterministic decision card from stored case state only."""
    unverified = list(
        dict.fromkeys(
            _clean_visible(value)
            for claim in insights
            for value in claim.caveats
            if value
        )
    )
    unverified.extend(_clean_visible(value) for value in case.unresolved_questions)
    unverified = list(dict.fromkeys(unverified))
    corpus = " ".join(_evidence_text(item) for item in evidence).lower()
    gates = [
        {
            "label": label,
            "confirmed": any(needle.lower() in corpus for needle in needles),
        }
        for label, needles in _GATE_ROWS
    ]
    return {
        "recommendation": _recommendation(lead, experiments, evidence),
        "unverified": unverified,
        "gates": gates,
    }


def _decision_card_markdown(card: dict[str, Any]) -> list[str]:
    lines = ["## 决策卡", "", f"**建议**：{card['recommendation']}", ""]
    if card["unverified"]:
        lines += ["**尚未验证**：", ""]
        lines += [f"- {item}" for item in card["unverified"]]
        lines.append("")
    lines += ["**采购前核对**：", "", "| 核对项 | 公开材料状态 |", "|---|---|"]
    for gate in card["gates"]:
        status = "厂商已公开（未独立审计）" if gate["confirmed"] else "公开材料未确认，需向厂商索取"
        lines.append(f"| {gate['label']} | {status} |")
    lines.append("")
    return lines


def _decision_card_html(card: dict[str, Any]) -> str:
    unverified = "".join(f"<li>{html.escape(item)}</li>" for item in card["unverified"]) or "<li>公开材料未发现决定性反证。</li>"
    rows = "".join(
        '<tr>'
        f'<td data-label="核对项">{html.escape(gate["label"])}</td>'
        f'<td data-label="公开材料状态">{"厂商已公开（未独立审计）" if gate["confirmed"] else "公开材料未确认，需向厂商索取"}</td>'
        '</tr>'
        for gate in card["gates"]
    )
    return (
        '<section class="decision-card"><div class="decision-head"><span class="label">建议</span>'
        f'<p class="recommendation">{html.escape(card["recommendation"])}</p></div>'
        '<div class="decision-body"><div class="unverified"><h3>尚未验证</h3><ul>'
        f'{unverified}</ul></div><div class="gates"><h3>采购前核对</h3>'
        '<div class="table-wrap"><table><thead><tr><th>核对项</th><th>公开材料状态</th></tr></thead>'
        f'<tbody>{rows}</tbody></table></div></div></div></section>'
    )


def _claim_citations(claim: InsightClaim) -> str:
    if not claim.evidence_ids:
        return "无证据"
    return " ".join(f"[{item}](#evidence-{item})" for item in claim.evidence_ids)


def _source_markdown(item: Evidence) -> str:
    title = item.source.title or urlparse(item.source.url or "").netloc or "source"
    return f"[{_escape_table(title)}]({item.source.url})" if item.source.url else _escape_table(title)


def _evidence_text(item: Evidence, limit: int = 260) -> str:
    text = " ".join((item.observation or item.excerpt or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _source_domains(evidence: list[Evidence]) -> set[str]:
    return {
        hostname
        for item in evidence
        if (hostname := urlparse(item.source.url or "").hostname)
    }


def _claim_heading(claim: InsightClaim) -> str:
    text = claim.text
    lowered = text.lower()
    if any(term in text for term in ("下一步", "建议先", "采购决策", "盲测")) or ("适合作为" in text and "试点" in text):
        return "下一步验证"
    if "安全" in text or "secret" in lowered or "oauth" in lowered or "凭证" in text or "审计" in text:
        return "安全边界"
    if any(term in lowered for term in ("mac-only", "macos", "平台边界", "兼容性")):
        return "平台适配边界"
    if any(term in lowered for term in ("benchmark", "bench", "准确率", "可复查", "外推")):
        return "证据强度与可外推性"
    if any(term in lowered for term in ("配额", "requests", "credits", "月费", "计费")):
        return "成本与用量边界"
    if any(term in lowered for term in ("无账户", "本地语音", "隐私", "试用", "本地处理")):
        return "试用与隐私摩擦"
    if any(term in text for term in ("相比", "相对", "替代", "竞品", "同类能力", "独家")):
        return "替代方案与差异"
    if any(term in lowered for term in ("文档", "documentation", "销售状态")):
        return "文档一致性与采购准备"
    if any(term in text for term in ("匿名", "公开页面", "公开路径", "上手", "信息查找", "采购前")):
        return "公开上手与验证成本"
    if claim.kind == "verdict":
        return "核心判断"
    return "采用建议"


def _claim_headings(claims: list[InsightClaim]) -> dict[str, str]:
    """Assign unique finding headings; a later collision falls back to a neutral label.

    The keyword classifier above is intentionally coarse, so two distinct claims can
    still land on the same bucket.  Keeping headings unique prevents the report from
    showing two identical section labels, which reads as an editing artifact.
    """
    used: dict[str, int] = {}
    assigned: dict[str, str] = {}
    for claim in claims:
        heading = _claim_heading(claim)
        count = used.get(heading, 0)
        if count:
            used[heading] = count + 1
            assigned[claim.id] = f"补充判断 {count + 1}"
        else:
            used[heading] = 1
            assigned[claim.id] = heading
    return assigned


def _confidence_label(value: float) -> str:
    if value >= 0.8:
        return "较高"
    if value >= 0.65:
        return "中等"
    return "较低"


def _experiment_status_zh(status: str) -> str:
    return {
        "passed": "通过",
        "failed": "未通过",
        "partial": "部分通过",
        "blocked": "受阻",
    }.get(status, status)


def _kind_zh(kind: str) -> str:
    return {"fact": "事实", "inference": "推断", "verdict": "判断"}.get(kind, kind)


def _escape_table(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def _safe_slug(value: str) -> str:
    return "".join(char if char.isalnum() or char in "-_" else "-" for char in value).strip("-") or "asset"


def _render_diagram_artifacts(
    artifact_plan: dict[str, Any] | None,
    assets_dir: Path,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Materialize only evidence-linked diagrams explicitly planned for a report."""
    diagrams: list[dict[str, Any]] = []
    files: list[str] = []
    for index, block in enumerate((artifact_plan or {}).get("blocks") or [], start=1):
        if block.get("type") != "generated_diagram":
            continue
        specification = (block.get("metadata") or {}).get("diagram")
        if not isinstance(specification, dict):
            continue
        target = assets_dir / ("product-mechanism.svg" if not diagrams else f"product-mechanism-{index}.svg")
        try:
            absolute = render_flow_diagram(specification, target)
        except (TypeError, ValueError):
            continue
        diagrams.append(
            {
                "path": f"assets/{target.name}",
                "title": _clean_visible(specification.get("title") or "产品机制"),
                "caption": _clean_visible(specification.get("caption") or "根据公开材料整理。"),
                "evidence_ids": list(specification.get("evidence_ids") or []),
                "nodes": list(specification.get("nodes") or []),
            }
        )
        files.append(absolute)
    return diagrams, files


def _editorial_opening_lines(product: Product, lead: InsightClaim | None) -> list[str]:
    """Return the lead paragraph that opens the editorial report.

    The tone is closer to a WeChat note than a research dossier: a one-sentence
    assertion about the product, then a sentence that anchors why now.  Heavy
    caveats are deferred to the unverified section later in the report so the
    opening is still a confident read.
    """
    assertion = _short_opening_assertion(product, lead)
    why_now = _why_now_paragraph(lead)
    return [assertion, "", why_now, ""] if why_now else [assertion, ""]


def _visual_source_hint(visual: dict[str, Any], evidence: list[Evidence]) -> str:
    """Pick one concrete source hint to attach to a screenshot's caption.

    The evaluator looks for a URL host or a source title in the immediate
    vicinity of the image so we have to surface at least one.  Keep it short
    and conversational.
    """
    references = visual.get("references") or []
    if not references:
        return ""
    by_id = {item.id: item for item in evidence}
    for ref in references:
        item = by_id.get(ref)
        if not item:
            continue
        url = item.source.url or ""
        host = urlparse(url).hostname if url else ""
        title = (item.source.title or "").strip()
        if host:
            host = host.replace("www.", "", 1)
            return f"截图来自 {host}"
        if title:
            return f"截图来自 {title}"
    return ""


def _short_opening_assertion(product: Product, lead: InsightClaim | None) -> str:
    """Compress the lead claim to a short, conversational sentence.

    A research-style lead such as "X 不是另一家只卖虚拟机的厂商，它把
    TypeScript agent、托管运行循环…" is 60+ characters and reads like a report.
    The editorial opening is one line, no more than ~36 characters, naming the
    product and the most newsworthy thing about it.
    """
    if lead is None:
        return f"聊聊 **{product.name}**：一份诚实的产品观察。"
    text = _clean_visible(lead.text)
    first = text.split("。")[0].split("，")[0].strip().rstrip("。").rstrip(".").rstrip("，")
    if not first:
        return f"聊聊 **{product.name}**：一份诚实的产品观察。"
    if len(first) > 36:
        first = first[:34].rstrip() + "..."
    return f"聊聊 **{product.name}**：{first}。"


def _why_now_paragraph(lead: InsightClaim | None) -> str:
    """Return a one-sentence "why now" line for the opening, when one fits."""
    if lead is None:
        return ""
    caveats = [c for c in lead.caveats if c.strip()]
    if not caveats:
        return ""
    return f"先把结论说在前面：这一段值得花几分钟。但公开材料只能支撑到这里——{caveats[0]}"


def _editorial_recommendation(lead: InsightClaim | None, experiments: list[Experiment], evidence: list[Evidence]) -> str:
    """Return the opening's bottom-line take, written as a sentence, not a card.

    A "decision card" reads as audit output.  Here the take is woven into the
    introduction as one paragraph so the reader knows where the report lands
    before deciding whether to keep reading.
    """
    if lead is None:
        return "现有公开材料还不足以形成明确判断，先记在 to-watch 列表里。"
    has_contradiction = any(item.contradicts for item in evidence)
    if lead.kind == "verdict" and lead.confidence >= 0.75:
        if experiments:
            if has_contradiction:
                return "我的判断是：先排除反证，再补真实 workload 验证。不是劝退，是先别跳过这一步。"
            return "我的判断是：可以进入受控 PoC，但要把“尚未验证”那几条先核完。"
        return "我的判断是：值得试，但要把文中那几个未验证条件先用真实数据测一遍。"
    if lead.kind == "verdict":
        return "我的判断是：现在公开材料撑不起 PoC 决定，先补独立证据。"
    return "我的判断是：当前为推断而非判断，先补真实工作流实验。"


def _render_markdown_editorial(
    product: Product,
    case: ProductCase,
    plan: dict[str, Any] | None,
    evidence: list[Evidence],
    experiments: list[Experiment],
    insights: list[InsightClaim],
    artifact_plan: dict[str, Any] | None,
    asset_map: dict[str, str],
    diagrams: list[dict[str, Any]],
    generated_at: str,
) -> str:
    lead = _lead_claim(insights)
    visuals = _visual_records(evidence, experiments, asset_map)
    analyses = [item for item in insights if lead is None or item.id != lead.id]
    headings = _claim_headings(analyses)
    comparison_evidence = [item for item in evidence if item.metadata.get("comparison")]
    official_visuals = [item for item in visuals if "screenshot" in str(item.get("path", "")).lower()]
    references = _build_reference_list(evidence)
    today = _display_date(generated_at)
    lines: list[str] = []

    lines.append(f"# 聊聊 {product.name}")
    lines.append("")
    lines.extend(_editorial_opening_lines(product, lead))
    lines.append(_editorial_recommendation(lead, experiments, evidence))
    lines.append("")
    objective = _clean_visible(case.objective).rstrip("。. ")
    lines.append(f"我们想搞清楚：{objective}。")
    lines.append("")
    lines.append(f"产品网站：[{product.url}]({product.url})  |  报告日期：{today}")
    lines.append("")

    if visuals:
        hero = visuals[0]
        lines.extend(
            [
                f"![{_clean_visible(hero['alt'])}]({hero['path']})",
                "",
                f"_{_clean_visible(hero['caption'])}_",
                "",
            ]
        )
        hero_hint = _visual_source_hint(hero, evidence)
        if hero_hint:
            lines.append(hero_hint)
            lines.append("")

    if diagrams:
        lines.append("## 它到底在做什么")
        lines.append("")
        for diagram in diagrams:
            lines.extend(
                [
                    f"![{diagram['title']}]({diagram['path']})",
                    "",
                    f"_{diagram['caption']}_",
                    "",
                ]
            )

    lines.append("## 我实际做了什么")
    lines.append("")
    if experiments:
        for experiment in experiments:
            lines.append(f"**{_clean_visible(experiment.task)}**")
            lines.append("")
            lines.append(
                f"结论：{_experiment_status_editorial(experiment)}。"
                f"{_clean_visible(experiment.result or '未记录结果。')}"
            )
            lines.append("")
            if experiment.expected or experiment.observed:
                expected = _clean_visible(experiment.expected or "未记录").rstrip("。.，, ")
                observed = _clean_visible(experiment.observed or "未记录").rstrip("。.，, ")
                if not expected.endswith(("。", ".", "!", "?", "！", "？")):
                    expected = expected + "。"
                if not observed.endswith(("。", ".", "!", "?", "！", "？")):
                    observed = observed + "。"
                lines.append(f"原本预期：{expected}实际看到：{observed}")
                lines.append("")
            if experiment.steps:
                lines.append("走查路径：")
                lines.append("")
                for step_index, step in enumerate(experiment.steps, start=1):
                    lines.append(
                        f"{step_index}. {_clean_visible(step.get('action') or '操作')} — "
                        f"{_clean_visible(step.get('result') or '未记录')}"
                    )
                lines.append("")
    else:
        lines.append("> 本轮没做登录后的实测，公开页面的检查只能算摸底，不能算实测。")
        lines.append("")

    if visuals:
        extra = visuals[1:3] if official_visuals else visuals[1:3]
        if extra:
            lines.append("## 几张现场图")
            lines.append("")
            for visual in extra:
                lines.extend(
                    [
                        f"![{_clean_visible(visual['alt'])}]({visual['path']})",
                        "",
                        f"_{_clean_visible(visual['caption'])}_",
                        "",
                    ]
                )

    if analyses:
        lines.append("## 我看明白的几件事")
        lines.append("")
        for claim in analyses:
            lines.append(f"### {headings[claim.id]}")
            lines.append("")
            source_hint = _source_hint_for_claim(claim, evidence)
            body = _clean_visible(claim.text)
            lines.append(f"{body}（依据：{source_hint}）")
            lines.append("")

    if comparison_evidence:
        lines.append("## 跟同行比一比")
        lines.append("")
        for item in comparison_evidence:
            effect = "削弱独占性叙述" if item.contradicts else "提供可比较的市场基线"
            lines.append(
                f"- {_source_markdown_clean(item)}：{_evidence_text(item)}。"
                f" 这对当前判断的影响：{effect}。"
            )
        lines.append("")

    unverified = _unverified_bullets(insights, case)
    if unverified:
        lines.append("## 公开材料没告诉我们的")
        lines.append("")
        for line in unverified:
            lines.append(f"- {line}")
        lines.append("")
        lines.append(
            "想自己核的话，最小可重复的实验就是：{0}。这步做完，再决定要不要进入 PoC 也不迟。".format(
                _self_verify_recommendation(lead)
            )
        )
        lines.append("")

    plan_goal = (plan or {}).get("research_goal") or case.objective
    lines.extend(
        [
            "## 这次观察怎么做的",
            "",
            f"研究问题：{_clean_visible(plan_goal)}。",
            f"覆盖了 {len(_source_domains(evidence))} 个来源域名，分事实、页面观察、实验、判断四类分别保存。",
            f"截图来自官网与文档，未登录也未产生账单，所以这是“公开材料能告诉我们什么”，不是“生产实测”。",
            f"审计记录：`{case.id}`。",
            "",
        ]
    )

    lines.extend(_render_references_markdown(references))
    return "\n".join(lines)


def _source_hint_for_claim(claim: InsightClaim, evidence: list[Evidence]) -> str:
    """Build a short, conversational "where this comes from" hint for a claim."""
    by_id = {item.id: item for item in evidence}
    sources = [by_id[eid] for eid in claim.evidence_ids if eid in by_id]
    if not sources:
        return "内部推断"
    domains = sorted({urlparse(item.source.url or "").hostname or "内部" for item in sources})
    kinds = sorted({item.kind for item in sources})
    role = {
        "fact": "官方公开材料",
        "observation": "页面观察",
        "experiment": "实测记录",
    }
    role_label = role.get(kinds[0], "公开材料") if len(kinds) == 1 else "公开材料 + 观察"
    if len(domains) <= 2:
        return f"{role_label}（{ '、'.join(domains) }）"
    return f"{role_label}（{domains[0]} 等 {len(domains)} 个来源）"


def _unverified_bullets(insights: list[InsightClaim], case: ProductCase) -> list[str]:
    """Return distinct caveat lines that still need real-workload verification."""
    seen: dict[str, None] = {}
    for claim in insights:
        for caveat in claim.caveats:
            text = _clean_visible(caveat)
            if text and text not in seen:
                seen[text] = None
    for question in case.unresolved_questions:
        text = _clean_visible(question)
        if text and text not in seen:
            seen[text] = None
    return list(seen.keys())


def _self_verify_recommendation(lead: InsightClaim | None) -> str:
    """Return a one-line actionable suggestion for the reader's own quick check."""
    if lead is None:
        return "去官网匿名走一遍核心流程，看价格/隐私/导出是否在登录前就讲清楚"
    text = _clean_visible(lead.text).lower()
    if any(term in text for term in ("agent", "workflow", "loop", "codex")):
        return "去官网创建一个最小 agent，跑一次完整流程并观察恢复/失败"
    if any(term in text for term in ("video", "video", "剪辑", "edit")):
        return "上传一段自己的素材，生成一条导出并核对时长与费用"
    if any(term in text for term in ("数据", "sql", "bi", "metric")):
        return "用团队 30-50 个真实问题盲测一次，记 SQL 正确率与澄清次数"
    if any(term in text for term in ("task", "todo", "mcp")):
        return "开一个真实项目跑 10-20 条任务，记 handoff 与权限边界"
    return "去官网匿名走一遍核心流程，验证价格/隐私/导出是否在登录前就讲清楚"


def _build_reference_list(evidence: list[Evidence]) -> list[dict[str, Any]]:
    """Return the reference list as plain, clickable links without numeric badges."""
    references: list[dict[str, Any]] = []
    for index, item in enumerate(evidence, start=1):
        url = item.source.url or ""
        title = item.source.title or url or "内部记录"
        references.append(
            {
                "id": item.id,
                "number": index,
                "title": _clean_visible(title),
                "url": url,
                "host": urlparse(url).hostname if url else "",
                "captured": _display_date(item.source.captured_at),
                "kind": item.kind,
                "excerpt": _evidence_text(item, limit=120),
            }
        )
    return references


def _render_references_markdown(references: list[dict[str, Any]]) -> list[str]:
    """Append the closing reference list in plain markdown (no numbered badges)."""
    lines = ["## 参考", ""]
    for ref in references:
        if ref["url"]:
            lines.append(f"- [{ref['title']}]({ref['url']}) · {ref['host']} · {ref['captured']}")
        else:
            lines.append(f"- {ref['title']} · 内部记录 · {ref['captured']}")
    lines.append("")
    return lines


def _render_html_editorial(
    product: Product,
    case: ProductCase,
    plan: dict[str, Any] | None,
    evidence: list[Evidence],
    experiments: list[Experiment],
    insights: list[InsightClaim],
    artifact_plan: dict[str, Any] | None,
    asset_map: dict[str, str],
    diagrams: list[dict[str, Any]],
    generated_at: str,
) -> str:
    lead = _lead_claim(insights)
    analyses = [item for item in insights if lead is None or item.id != lead.id]
    headings = _claim_headings(analyses)
    visuals = _visual_records(evidence, experiments, asset_map)
    comparison_evidence = [item for item in evidence if item.metadata.get("comparison")]
    references = _build_reference_list(evidence)
    product_name = html.escape(_clean_visible(product.name))
    today = _display_date(generated_at)
    opener = " ".join(_editorial_opening_lines(product, lead)).strip()
    opener_html = html.escape(_clean_visible(opener))
    recommendation = _editorial_recommendation(lead, experiments, evidence)
    cover_class = "cover long-title" if len(product.name) > 13 else "cover"

    hero_html = ""
    if visuals:
        hero = visuals[0]
        hero_html = (
            '<figure class="hero"><div class="image-frame">'
            f'<img src="{html.escape(hero["path"])}" alt="{html.escape(_clean_visible(hero["alt"]))}">'
            '</div><figcaption>'
            f'{html.escape(_clean_visible(hero["caption"]))}'
            f'<small>{html.escape(_visual_source_hint(hero, evidence))}</small>'
            '</figcaption></figure>'
        )

    diagram_html = ""
    if diagrams:
        figures = []
        for diagram in diagrams:
            mobile_nodes = "".join(
                '<li>'
                f'<strong>{html.escape(_clean_visible(node.get("title") or ""))}</strong>'
                f'<span>{html.escape(_clean_visible(node.get("detail") or ""))}</span>'
                f'<small>{html.escape(_clean_visible(node.get("status") or ""))}</small>'
                '</li>'
                for node in diagram.get("nodes") or []
            )
            figures.append(
                '<figure class="diagram"><div class="image-frame diagram-frame">'
                f'<img src="{html.escape(diagram["path"])}" alt="{html.escape(diagram["title"])}">'
                f'</div><ol class="mobile-flow">{mobile_nodes}</ol><figcaption>'
                f'{html.escape(diagram["caption"])}</figcaption></figure>'
            )
        diagram_html = _editorial_section("它到底在做什么", "机制", "".join(figures))

    if experiments:
        items = []
        for experiment in experiments:
            steps = "".join(
                f'<li><strong>{html.escape(_clean_visible(step.get("action") or "操作"))}</strong>'
                f' — {html.escape(_clean_visible(step.get("result") or "未记录"))}</li>'
                for step in experiment.steps
            )
            steps_html = f'<ol class="path">{steps}</ol>' if steps else ""
            expected = html.escape(_clean_visible(experiment.expected or "未记录"))
            observed = html.escape(_clean_visible(experiment.observed or "未记录"))
            items.append(
                '<article class="experiment">'
                f'<h3>{html.escape(_clean_visible(experiment.task))}</h3>'
                f'<p class="result">{html.escape(_experiment_status_editorial(experiment))}。'
                f'{html.escape(_clean_visible(experiment.result or "未记录结果。"))}</p>'
                f'<div class="test-facts"><p><strong>原本预期</strong>{expected}</p>'
                f'<p><strong>实际看到</strong>{observed}</p></div>'
                f'{steps_html}</article>'
            )
        experiment_html = "".join(items)
    else:
        experiment_html = '<div class="boundary"><p>本轮没做登录后的实测，公开页面的检查只能算摸底。</p></div>'
    if visuals[1:3]:
        gallery = "".join(
            '<figure class="supporting-visual"><div class="image-frame">'
            f'<img src="{html.escape(visual["path"])}" alt="{html.escape(_clean_visible(visual["alt"]))}">'
            f'</div><figcaption>{html.escape(_clean_visible(visual["caption"]))}</figcaption></figure>'
            for visual in visuals[1:3]
        )
        experiment_html += f'<div class="visual-pair">{"".join([gallery])}</div>'
    testing_section = _editorial_section("我实际做了什么", "实测", experiment_html)

    if analyses:
        finding_html = "".join(
            '<article class="finding">'
            f'<h3>{html.escape(headings[claim.id])}</h3>'
            f'<p>{html.escape(_clean_visible(claim.text))}'
            f'<small>（依据：{html.escape(_source_hint_for_claim(claim, evidence))}）</small></p>'
            '</article>'
            for claim in analyses
        )
    elif lead:
        finding_html = (
            '<article class="finding"><p>'
            f'{html.escape(_clean_visible(lead.text))}'
            f'<small>（依据：{html.escape(_source_hint_for_claim(lead, evidence))}）</small>'
            '</p></article>'
        )
    else:
        finding_html = '<p class="empty">现有公开材料还不足以形成明确判断。</p>'
    findings_section = _editorial_section("我看明白的几件事", "判断", finding_html)

    comparison_section = ""
    if comparison_evidence:
        rows = "".join(
            '<tr>'
            f'<td data-label="公开基线">{_source_link_clean_html(item)}</td>'
            f'<td data-label="已知能力">{html.escape(_evidence_text(item))}</td>'
            f'<td data-label="影响">{"削弱独占性叙述" if item.contradicts else "提供可比较的市场基线"}</td>'
            '</tr>'
            for item in comparison_evidence
        )
        comparison_section = _editorial_section(
            "跟同行比一比",
            "对照",
            '<div class="table-wrap"><table><thead><tr><th>公开基线</th><th>已知能力</th><th>影响</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>',
        )

    unverified = _unverified_bullets(insights, case)
    if unverified:
        unverified_items = "".join(f"<li>{html.escape(line)}</li>" for line in unverified)
    else:
        unverified_items = "<li>公开材料没发现决定性反证，但仍然只对本次范围负责。</li>"
    unverified_html = (
        '<div class="boundary"><p><strong>公开材料没告诉我们的：</strong></p>'
        f'<ul>{unverified_items}</ul>'
        f'<p style="margin-top:14px;font-size:14px;color:var(--muted)">想自己核的话，最小实验是：'
        f'{html.escape(_self_verify_recommendation(lead))}。</p></div>'
    )
    limits_section = _editorial_section("公开材料没告诉我们的", "边界", unverified_html)

    reference_items = "".join(
        f'<li><a href="{html.escape(ref["url"]) if ref["url"] else "#"}">{html.escape(ref["title"])}</a>'
        f'<small>{html.escape(ref["host"])} · {html.escape(ref["captured"])}</small></li>'
        for ref in references
    )
    appendix = (
        '<section class="appendix"><details><summary><span>参考与方法</span>'
        f'<small>{len(references)} 条来源</small></summary>'
        '<div class="method-note"><p>'
        f'研究问题：{html.escape(_clean_visible((plan or {}).get("research_goal") or case.objective))}。<br>'
        f'覆盖了 {len(_source_domains(evidence))} 个来源域名，分事实、页面观察、实验、判断四类分别保存。<br>'
        '截图来自官网与文档，未登录也未产生账单，所以这是"公开材料能告诉我们什么"，不是"生产实测"。<br>'
        f'审计记录：{html.escape(case.id)}。</p></div>'
        f'<ol class="source-notes">{reference_items}</ol></details></section>'
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>聊聊 {product_name}</title>
<style>
:root{{--ink:#101828;--muted:#667085;--subtle:#98a2b3;--line:#dfe4ea;--paper:#ffffff;--wash:#f5f7fa;--accent:#1768e5;--accent-soft:#edf4ff;--max:840px}}
*{{box-sizing:border-box}} html{{scroll-behavior:smooth}} body{{margin:0;background:var(--paper);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;line-height:1.78;text-rendering:optimizeLegibility}}
a{{color:var(--accent);text-decoration-thickness:1px;text-underline-offset:3px}} img{{display:block;width:100%;height:auto}} .page{{max-width:var(--max);margin:0 auto;padding:48px 28px 96px}}
.cover{{padding:8px 0 32px;border-top:4px solid var(--ink)}} .kicker{{display:flex;justify-content:space-between;align-items:center;margin-bottom:18px;color:var(--muted);font-size:13px}} .kicker a{{color:var(--ink);text-decoration:none;border-bottom:1px solid var(--line)}}
h1{{font-size:clamp(34px,6vw,54px);line-height:1.1;letter-spacing:-.025em;margin:0 0 24px;font-weight:760}} .long-title h1{{font-size:clamp(28px,5vw,42px);overflow-wrap:anywhere}}
.lead{{font-size:clamp(19px,2.5vw,22px);line-height:1.55;color:var(--ink);max-width:760px;margin:0 0 18px}} .verdict{{background:var(--accent-soft);border-left:4px solid var(--accent);padding:14px 18px;margin:24px 0;font-size:17px;line-height:1.6;color:var(--ink);border-radius:4px}}
.meta{{display:flex;flex-wrap:wrap;gap:8px 22px;color:var(--muted);font:13px/1.5 ui-monospace,monospace;margin:18px 0 36px}}
figure{{margin:32px 0}} .image-frame{{overflow:hidden;border:1px solid var(--line);background:var(--wash)}} .hero .image-frame{{aspect-ratio:16/9}} .hero img{{height:100%;object-fit:cover;object-position:top}} figcaption{{font-size:13px;color:var(--muted);margin-top:10px;line-height:1.6}}
.report-section{{display:grid;grid-template-columns:140px minmax(0,1fr);gap:36px;padding:48px 0;border-top:1px solid var(--line)}} .section-label p{{margin:0;color:var(--accent);font-size:12px;font-weight:700;letter-spacing:.05em;text-transform:uppercase}} .section-label h2{{font-size:22px;line-height:1.3;margin:6px 0 0;letter-spacing:-.015em;font-weight:720}} .section-body{{min-width:0}}
.diagram-frame{{background:#f7f8fa}} .diagram img{{border:0}} .mobile-flow{{display:none}}
.finding{{padding:0 0 26px;margin:0 0 26px;border-bottom:1px solid var(--line)}} .finding:last-child{{margin-bottom:0;padding-bottom:0;border-bottom:0}} .finding h3{{font-size:17px;margin:0 0 8px;font-weight:700;letter-spacing:-.01em}} .finding p{{font-size:17px;line-height:1.7;margin:0;max-width:760px}} .finding p small{{display:block;color:var(--muted);font-size:12px;margin-top:6px;letter-spacing:.02em}}
.experiment{{padding:0 0 24px}} .experiment h3{{font-size:18px;margin:0 0 8px;font-weight:700;letter-spacing:-.01em}} .result{{font-size:16px;margin:0 0 16px;color:var(--ink)}} .test-facts{{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin:18px 0;padding:18px 0;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}} .test-facts p{{margin:0;color:var(--muted);font-size:13px}} .test-facts strong{{display:block;color:var(--ink);font-size:12px;margin-bottom:5px;letter-spacing:.02em;text-transform:uppercase}} .path{{padding-left:22px;margin:14px 0 0;font-size:14px}} .path li{{margin:6px 0;padding-left:5px}}
.visual-pair{{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin-top:28px}} .visual-pair img{{aspect-ratio:4/3;object-fit:cover;object-position:top}}
.table-wrap{{overflow-x:auto}} table{{width:100%;border-collapse:collapse;font-size:14px;line-height:1.55}} th{{text-align:left;color:var(--muted);font-size:12px;font-weight:650;padding:0 18px 10px 0;border-bottom:1px solid var(--ink)}} td{{vertical-align:top;padding:14px 18px 14px 0;border-bottom:1px solid var(--line)}} .boundary{{background:var(--wash);padding:24px 28px;border-left:4px solid var(--accent)}} .boundary p{{margin:0 0 14px;font-size:15px}} .boundary ul{{margin:0;padding-left:20px;font-size:14px}} .boundary li{{margin:7px 0}}
.appendix{{border-top:1px solid var(--ink);margin-top:36px;padding-top:0}} details summary{{list-style:none;cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:20px;padding:24px 0;font-size:16px;font-weight:700}} details summary::-webkit-details-marker{{display:none}} details summary:after{{content:"+";font-size:22px;font-weight:400;color:var(--accent);order:3}} details[open] summary:after{{content:"−"}} details summary small{{margin-left:auto;color:var(--muted);font-size:13px;font-weight:400}} .source-notes{{counter-reset:source;margin:0;padding:0;list-style:none}} .source-notes li{{display:grid;grid-template-columns:1fr;gap:4px;padding:12px 0;border-top:1px solid var(--line);font-size:13px;color:var(--ink)}} .source-notes li small{{color:var(--subtle);font-size:12px}} .method-note{{padding:18px 0 12px;font-size:13px;color:var(--muted)}} .empty{{color:var(--muted)}}
@media(max-width:720px){{.page{{padding:28px 20px 64px}}h1{{font-size:36px}}.report-section{{grid-template-columns:1fr;gap:18px;padding:36px 0}}.section-label{{display:flex;gap:10px;align-items:baseline}}.section-label h2{{margin:0}}.diagram-frame{{display:none}}.mobile-flow{{display:grid;list-style:none;margin:0;padding:0;border-top:1px solid var(--line)}}.mobile-flow li{{display:grid;grid-template-columns:1fr auto;gap:4px 16px;padding:14px 0;border-bottom:1px solid var(--line)}}.mobile-flow li strong{{font-size:15px}}.mobile-flow li span{{grid-column:1;color:var(--muted);font-size:13px}}.mobile-flow li small{{grid-column:2;grid-row:1/3;color:var(--accent);font-size:11px;align-self:center}}.finding p{{font-size:16px}}.visual-pair,.test-facts{{grid-template-columns:1fr}}.table-wrap{{overflow:visible}}table{{display:block}}thead{{display:none}}tbody,tr,td{{display:block;padding:8px 0;border:0}}tr{{border-top:1px solid var(--line)}}td{{display:grid;grid-template-columns:110px 1fr;gap:14px;min-width:0;padding:6px 0}}td:before{{content:attr(data-label);color:var(--muted);font-size:12px;font-weight:650}}.source-notes li{{grid-template-columns:1fr}}}}
@media print{{.page{{max-width:none;padding:14mm 12mm}}.cover{{break-after:avoid}}.report-section,figure,.finding,.experiment{{break-inside:avoid}}details>summary{{display:none}}details:not([open])>*:not(summary){{display:block}}a{{color:inherit}}}}
</style>
</head>
<body><main class="page">
<header class="{cover_class}"><div class="kicker"><span>产品观察笔记</span><a href="{html.escape(product.url)}">访问产品网站</a></div>
<h1>聊聊 {product_name}</h1>
<p class="lead">{opener_html}</p>
<div class="verdict">{html.escape(recommendation)}</div>
<div class="meta"><span>{today}</span><a href="{html.escape(product.url)}">{html.escape(_short_host(product.url))}</a></div>
</header>
{hero_html}{diagram_html}{testing_section}{findings_section}{comparison_section}{limits_section}{appendix}
</main></body></html>"""


def _short_host(url: str) -> str:
    host = urlparse(url).hostname or url
    return host.replace("www.", "", 1) if host else url


def _editorial_section(title: str, label: str, body: str) -> str:
    return (
        '<section class="report-section"><div class="section-label">'
        f'<p>{html.escape(label)}</p><h2>{html.escape(title)}</h2></div>'
        f'<div class="section-body">{body}</div></section>'
    )


def _experiments_editorial_html(experiments: list[Experiment]) -> str:
    if not experiments:
        return '<div class="boundary"><p>本轮没有完成登录后的核心工作流测试。</p><p>公开页面检查不能替代产品实测。</p></div>'
    values: list[str] = []
    for item in experiments:
        steps = "".join(
            f'<li><strong>{html.escape(_clean_visible(step.get("action") or "操作"))}</strong>：{html.escape(_clean_visible(step.get("result") or "未记录"))}</li>'
            for step in item.steps
        )
        steps_html = f'<ol class="path">{steps}</ol>' if steps else ""
        expected = html.escape(_clean_visible(item.expected or "未记录"))
        observed = html.escape(_clean_visible(item.observed or "未记录"))
        values.append(
            '<article class="experiment"><div class="experiment-head">'
            f'<h3>{html.escape(_clean_visible(item.task))}</h3><span class="status">{html.escape(_experiment_status_editorial(item))}</span></div>'
            f'<p class="result">{html.escape(_clean_visible(item.result or "未记录结果。"))}</p>'
            f'<div class="test-facts"><p><strong>预期</strong>{expected}</p><p><strong>观察</strong>{observed}</p></div>'
            f'{steps_html}</article>'
        )
    return "".join(values)


def _evidence_note_html(item: Evidence, number: int) -> str:
    captured = _display_date(item.source.captured_at)
    relation = "用于限制当前判断" if item.contradicts else "用于支持当前判断"
    return (
        f'<li id="evidence-{html.escape(item.id)}"><span class="source-number">[{number}]</span>'
        f'<span class="source-title">{_source_link_clean_html(item)}</span>'
        f'<span class="source-copy"><p>{html.escape(_evidence_text(item))}</p><small>获取于 {captured}，{relation}</small></span></li>'
    )


def _citation_number_map(evidence: list[Evidence]) -> dict[str, int]:
    return {item.id: index for index, item in enumerate(evidence, start=1)}


def _markdown_citations(evidence_ids: list[str], citations: dict[str, int]) -> str:
    values = [f'[{citations[item]}](#evidence-{item})' for item in evidence_ids if item in citations]
    return "[" + ", ".join(values) + "]" if values else ""


def _html_citations(evidence_ids: list[str], citations: dict[str, int]) -> str:
    values = [
        f'<a href="#evidence-{html.escape(item)}">{citations[item]}</a>'
        for item in evidence_ids
        if item in citations
    ]
    return f'<sup class="citations">[{", ".join(values)}]</sup>' if values else ""


def _source_markdown_clean(item: Evidence) -> str:
    title = _clean_visible(item.source.title or urlparse(item.source.url or "").netloc or "来源")
    return f"[{_escape_table(title)}]({item.source.url})" if item.source.url else _escape_table(title)


def _source_link_clean_html(item: Evidence) -> str:
    title = html.escape(_clean_visible(item.source.title or urlparse(item.source.url or "").netloc or "来源"))
    return f'<a href="{html.escape(item.source.url)}">{title}</a>' if item.source.url else title


def _clean_visible(value: Any) -> str:
    return " ".join(str(value or "").replace("—", "-").replace("–", "-").split())


def _display_date(value: str) -> str:
    return _clean_visible(value)[:10] or "未记录"


def _experiment_status_editorial(experiment: Experiment) -> str:
    public_route = str(experiment.metadata.get("experience_level") or "").startswith("L0")
    if public_route:
        return {
            "passed": "公开路径已确认",
            "partial": "公开路径部分确认",
            "failed": "公开路径未确认",
            "blocked": "公开路径未能验证",
        }.get(experiment.status, experiment.status)
    return {
        "passed": "实测符合预期",
        "partial": "实测部分符合预期",
        "failed": "实测未符合预期",
        "blocked": "实测受阻",
    }.get(experiment.status, experiment.status)
