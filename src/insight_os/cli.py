from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from insight_os.research.lib.config import CONFIG_FILE, ensure_config_template, get_research_config
from insight_os.research.lib.credentials import add_account, get_password, list_accounts
from insight_os.product.analyze import analyze_item
from insight_os.product.browser import enrich_items_with_walkthrough
from insight_os.product.render import render_report_markdown, render_wechat
from insight_os.product_insight.capabilities import CapabilityRegistry
from insight_os.product_insight.capture import capture_public_page
from insight_os.product_insight.evaluation import aggregate_evaluations, evaluate_case_report
from insight_os.product_insight.models import AssetRef, ResearchBudget
from insight_os.product_insight.reporting import render_case_report
from insight_os.product_insight.service import ProductInsightService, new_id, slugify
from insight_os.product_insight.store import CaseNotFoundError, ProductInsightStore
from insight_os.research.lib.diagnostics import diagnose_sources, render_diagnostics_markdown
from insight_os.research.lib.pipeline import ResearchPipeline
from insight_os.research.lib.query_type import QUERY_TYPES
from insight_os.research.lib.llm.providers import resolve_runtime
from insight_os.research.lib.render import render_daily_markdown, render_markdown
from insight_os.research.lib.schema import ResearchQuery
from insight_os.research.lib.registry import create_default_registry
from insight_os.research.lib.store import save_run


def _parse_sources(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [part.strip() for part in value.split(",") if part.strip()]


def _parse_json(value: str, *, expected: type) -> object:
    parsed = json.loads(value)
    if not isinstance(parsed, expected):
        raise ValueError(f"expected JSON {expected.__name__}")
    return parsed


def _load_json_argument(inline: str | None, file_path: str | None, *, expected: type) -> object:
    if file_path:
        value = Path(file_path).read_text(encoding="utf-8")
    else:
        value = inline or ""
    return _parse_json(value, expected=expected)


def _add_product_insight_parsers(subparsers) -> None:
    scout = subparsers.add_parser("scout", help="discover daily products and open resumable cases")
    scout.add_argument("--days", type=int, default=1)
    scout.add_argument("--limit", type=int, default=40, help="Product Hunt candidates to fetch")
    scout.add_argument("--shortlist", type=int, default=5, help="candidates to return")
    scout.add_argument("--cases", type=int, default=3, help="top candidates to open as cases")
    scout.add_argument("--capabilities", default="search,browser,markdown")
    scout.add_argument("--no-store", action="store_true", help="skip the legacy research-run JSONL")
    scout.add_argument("--data-dir")

    capture = subparsers.add_parser("capture", help="capture a public page as evidence-linked report imagery")
    capture.add_argument("case_id")
    capture.add_argument("url")
    capture.add_argument("--label", default="public-page")
    capture.add_argument("--supports", default="")
    capture.add_argument("--width", type=int, default=1440)
    capture.add_argument("--height", type=int, default=1000)
    capture.add_argument("--full-page", action="store_true")
    capture.add_argument("--focus-text", help="scroll a matching heading or text into view before capture")
    capture.add_argument("--data-dir")

    case_report = subparsers.add_parser("case-report", help="render a professional Markdown and HTML report from a case")
    case_report.add_argument("case_id")
    case_report.add_argument("--output-dir")
    case_report.add_argument("--data-dir")

    report_eval = subparsers.add_parser("report-eval", help="deterministically grade a case report")
    report_eval.add_argument("case_id")
    report_eval.add_argument("report_path")
    report_eval.add_argument("--output")
    report_eval.add_argument("--data-dir")

    benchmark = subparsers.add_parser("benchmark", help="aggregate report evaluation JSON files")
    benchmark.add_argument("reports_root")

    case = subparsers.add_parser("case", help="manage resumable Product Insight cases")
    case_subparsers = case.add_subparsers(dest="case_command", required=True)
    case_create = case_subparsers.add_parser("create", help="create a product case and its first dynamic plan")
    case_create.add_argument("name")
    case_create.add_argument("url")
    case_create.add_argument("--objective", default="")
    case_create.add_argument("--tagline", default="")
    case_create.add_argument("--category", default="")
    case_create.add_argument("--aliases", default="", help="comma-separated aliases")
    case_create.add_argument("--source", default="manual")
    case_create.add_argument("--source-ref", default="")
    case_create.add_argument("--interests", default="", help="comma-separated user interests")
    case_create.add_argument("--capabilities", default="search,browser,markdown")
    case_create.add_argument("--max-searches", type=int, default=20)
    case_create.add_argument("--max-browser-minutes", type=int, default=25)
    case_create.add_argument("--max-tasks", type=int, default=12)
    case_create.add_argument("--max-artifacts", type=int, default=6)
    case_create.add_argument("--without-plan", action="store_true")
    case_create.add_argument("--use-configured-llm", action="store_true")
    case_create.add_argument("--data-dir")

    case_show = case_subparsers.add_parser("show", help="load all durable state for a case")
    case_show.add_argument("case_id")
    case_show.add_argument("--data-dir")
    case_list = case_subparsers.add_parser("list", help="list product cases")
    case_list.add_argument("--status", choices=["active", "paused", "complete", "failed"])
    case_list.add_argument("--data-dir")
    case_replan = case_subparsers.add_parser("replan", help="re-plan from stored evidence and gaps")
    case_replan.add_argument("case_id")
    case_replan.add_argument("--reason", default="information gap review")
    case_replan.add_argument("--capabilities", default="search,browser,markdown")
    case_replan.add_argument("--use-configured-llm", action="store_true")
    case_replan.add_argument("--data-dir")
    case_plan_import = case_subparsers.add_parser("import-plan", help="validate and save a host-generated ResearchPlan")
    case_plan_import.add_argument("case_id")
    plan_input = case_plan_import.add_mutually_exclusive_group(required=True)
    plan_input.add_argument("--json", dest="plan_json")
    plan_input.add_argument("--file", dest="plan_file")
    case_plan_import.add_argument("--data-dir")
    case_checkpoint = case_subparsers.add_parser("checkpoint", help="persist task progress and resumable case state")
    case_checkpoint.add_argument("case_id")
    case_checkpoint.add_argument("--task", default="")
    case_checkpoint.add_argument(
        "--task-status",
        choices=["pending", "in_progress", "complete", "blocked", "skipped"],
    )
    case_checkpoint.add_argument("--outputs", default="", help="comma-separated evidence/artifact ids")
    case_checkpoint.add_argument("--cost", default="{}", help="JSON object, e.g. searches/tokens/minutes")
    case_checkpoint.add_argument("--case-status", choices=["active", "paused", "failed"])
    case_checkpoint.add_argument("--unresolved", default="", help="comma-separated unresolved questions")
    case_checkpoint.add_argument("--data-dir")
    case_gate = case_subparsers.add_parser("gate", help="evaluate the evidence-based completion gate")
    case_gate.add_argument("case_id")
    case_gate.add_argument("--searches-used", type=int, default=0)
    case_gate.add_argument("--browser-minutes-used", type=float, default=0.0)
    case_gate.add_argument("--low-information-gain", action="store_true")
    case_gate.add_argument("--data-dir")
    case_complete = case_subparsers.add_parser("complete", help="mark a case complete only if its gate passes")
    case_complete.add_argument("case_id")
    case_complete.add_argument("--data-dir")

    evidence = subparsers.add_parser("evidence", help="add and query Product Insight evidence")
    evidence_subparsers = evidence.add_subparsers(dest="evidence_command", required=True)
    evidence_add = evidence_subparsers.add_parser("add", help="store one fact, observation, or experiment result")
    evidence_add.add_argument("case_id")
    evidence_add.add_argument("--kind", choices=["fact", "observation", "experiment"], required=True)
    evidence_add.add_argument("--run-id", default="manual")
    evidence_add.add_argument("--url", default="")
    evidence_add.add_argument("--title", default="")
    evidence_add.add_argument("--excerpt", default="")
    evidence_add.add_argument("--observation", default="")
    evidence_add.add_argument("--supports", default="")
    evidence_add.add_argument("--contradicts", default="")
    evidence_add.add_argument("--reliability", type=float, default=0.5)
    evidence_add.add_argument("--freshness")
    evidence_add.add_argument("--data-dir")
    evidence_search = evidence_subparsers.add_parser("search", help="search stored case evidence")
    evidence_search.add_argument("case_id")
    evidence_search.add_argument("--kind", choices=["fact", "observation", "experiment"])
    evidence_search.add_argument("--text", default="")
    evidence_search.add_argument("--data-dir")

    experiment = subparsers.add_parser("experiment", help="record an observable product experiment")
    experiment_subparsers = experiment.add_subparsers(dest="experiment_command", required=True)
    experiment_add = experiment_subparsers.add_parser("add", help="record steps, result, duration, and screenshots")
    experiment_add.add_argument("case_id")
    experiment_add.add_argument("--claim", required=True, help="hypothesis or claim id")
    experiment_add.add_argument("--task", required=True)
    experiment_add.add_argument("--steps", default="[]", help="JSON array of action/result objects")
    experiment_add.add_argument("--expected", default="")
    experiment_add.add_argument("--observed", required=True)
    experiment_add.add_argument("--result", default="")
    experiment_add.add_argument("--status", choices=["passed", "failed", "partial", "blocked"], default="partial")
    experiment_add.add_argument("--duration-seconds", type=float)
    experiment_add.add_argument("--screenshots", default="", help="comma-separated local paths")
    experiment_add.add_argument("--data-dir")

    insight = subparsers.add_parser("insight", help="synthesize evidence-gated claims")
    insight_subparsers = insight.add_subparsers(dest="insight_command", required=True)
    insight_synthesize = insight_subparsers.add_parser("synthesize")
    insight_synthesize.add_argument("case_id")
    insight_synthesize.add_argument("--use-configured-llm", action="store_true")
    insight_synthesize.add_argument("--data-dir")
    insight_save = insight_subparsers.add_parser("save", help="evidence-gate and save host-generated claims")
    insight_save.add_argument("case_id")
    insight_input = insight_save.add_mutually_exclusive_group(required=True)
    insight_input.add_argument("--json", dest="insight_json", help="JSON array of InsightClaim objects")
    insight_input.add_argument("--file", dest="insight_file")
    insight_save.add_argument("--data-dir")

    artifact = subparsers.add_parser("artifact", help="plan or register case artifacts")
    artifact_subparsers = artifact.add_subparsers(dest="artifact_command", required=True)
    artifact_plan = artifact_subparsers.add_parser("plan", help="choose media after insights are known")
    artifact_plan.add_argument("case_id")
    artifact_plan.add_argument("--channel", default="markdown")
    artifact_plan.add_argument("--available", default="markdown", help="comma-separated artifact kinds")
    artifact_plan.add_argument("--use-configured-llm", action="store_true")
    artifact_plan.add_argument("--data-dir")
    artifact_plan_save = artifact_subparsers.add_parser("save-plan", help="validate and save a host-generated ArtifactPlan")
    artifact_plan_save.add_argument("case_id")
    artifact_plan_input = artifact_plan_save.add_mutually_exclusive_group(required=True)
    artifact_plan_input.add_argument("--json", dest="artifact_plan_json")
    artifact_plan_input.add_argument("--file", dest="artifact_plan_file")
    artifact_plan_save.add_argument("--available", default="markdown")
    artifact_plan_save.add_argument("--data-dir")
    artifact_register = artifact_subparsers.add_parser("register", help="register a generated artifact with claim links")
    artifact_register.add_argument("case_id")
    artifact_register.add_argument("--kind", required=True)
    artifact_register.add_argument("--purpose", required=True)
    artifact_register.add_argument("--file-ref", required=True)
    artifact_register.add_argument("--claims", default="", help="comma-separated insight claim ids")
    artifact_register.add_argument("--data-dir")


def _product_insight_service(args) -> ProductInsightService:
    provider = None
    model = ""
    if getattr(args, "use_configured_llm", False):
        runtime, provider = resolve_runtime(get_research_config())
        model = runtime.model
    capabilities = _parse_sources(getattr(args, "capabilities", "")) or ["markdown"]
    registry = CapabilityRegistry.from_mapping(
        {name: ("local" if name == "markdown" else "host") for name in capabilities}
    )
    store = ProductInsightStore(Path(args.data_dir) if getattr(args, "data_dir", None) else None)
    return ProductInsightService(store, provider=provider, model=model, capabilities=registry)


def _handle_product_insight(args) -> int:
    if args.command == "benchmark":
        print(json.dumps(aggregate_evaluations(args.reports_root), ensure_ascii=False, indent=2))
        return 0
    service = _product_insight_service(args)
    if args.command == "scout":
        query = ResearchQuery(
            topic="daily products",
            days=args.days,
            limit=args.limit,
            sources=["producthunt"],
            query_type="product",
        )
        run = ResearchPipeline(create_default_registry(), daily=True).run(query)
        stored_run = save_run(run) if not args.no_store else None
        source_run_id = stored_run.run_id if stored_run else f"scout_{run.started_at.strftime('%Y%m%dT%H%M%S')}"
        candidates = run.items[: max(args.shortlist, 0)]
        opened: list[dict] = []
        for item in candidates[: max(args.cases, 0)]:
            raw = item.provenance.raw or {}
            website = str(raw.get("website") or item.provenance.url or "")
            state = service.start_case(
                name=item.title,
                url=website,
                objective=f"Determine what is genuinely new, useful, and verifiable about {item.title}.",
                tagline=str(raw.get("tagline") or ""),
                category=", ".join(
                    str(topic.get("name") or topic.get("slug") or "")
                    for topic in raw.get("topics") or []
                    if isinstance(topic, dict)
                ),
                source=item.source,
                source_ref=item.provenance.url,
            )
            case_id = state["case"]["id"]
            seed_evidence, _ = service.ingest_research_item(case_id, item, run_id=source_run_id)
            service.store.record_run(
                f"{source_run_id}:{case_id}",
                {
                    "source_run_id": source_run_id,
                    "candidate_identity": item.identity(),
                    "candidate_score": item.score,
                    "query": run.to_dict().get("query", {}),
                },
                case_id=case_id,
            )
            opened.append(
                {
                    "case": service.store.load_case(case_id).to_dict(),
                    "seed_evidence_id": seed_evidence.id,
                    "case_dir": str(service.store.case_dir(case_id)),
                }
            )
        print(
            json.dumps(
                {
                    "source_run_id": source_run_id,
                    "candidates": [item.to_dict() for item in candidates],
                    "opened_cases": opened,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.command == "capture":
        case_dir = service.store.case_dir(args.case_id)
        destination = case_dir / "assets" / "screenshots" / f"{slugify(args.label)}.png"
        capture = capture_public_page(
            args.url,
            destination,
            width=args.width,
            height=args.height,
            full_page=args.full_page,
            focus_text=args.focus_text,
        )
        asset = AssetRef(
            id=new_id("asset"),
            kind="source_screenshot",
            path=capture.screenshot_path,
            mime_type="image/png",
            metadata={"capture": capture.to_dict()},
        )
        evidence, created = service.add_evidence(
            args.case_id,
            kind="observation",
            run_id="public-capture",
            url=args.url,
            title=capture.title,
            observation=f"公开页面截图核验：{capture.title}。页面可见内容摘要：{capture.visible_text[:500]}",
            supports=_parse_sources(args.supports) or [],
            reliability=0.8,
            assets=[asset],
            metadata={"capture": capture.to_dict(), "experience_level": "L0-public-observation"},
        )
        print(json.dumps({"created": created, "capture": capture.to_dict(), "evidence": evidence.to_dict()}, ensure_ascii=False, indent=2))
        return 0
    if args.command == "case-report":
        case = service.store.load_case(args.case_id)
        product = service.store.get_product(case.product_id)
        destination = Path(args.output_dir) if args.output_dir else Path.cwd() / "reports" / "product-insight-e2e" / product.slug
        rendered = render_case_report(service.store, args.case_id, destination)
        claim_ids = [item.id for item in service.store.list_insights(args.case_id)]
        service.register_artifact(
            args.case_id,
            kind="markdown",
            purpose="Durable evidence-linked Product Insight report",
            file_ref=rendered.markdown_path,
            source_claim_ids=claim_ids,
        )
        service.register_artifact(
            args.case_id,
            kind="html",
            purpose="Standalone visual Product Insight report",
            file_ref=rendered.html_path,
            source_claim_ids=claim_ids,
        )
        print(json.dumps(rendered.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "report-eval":
        evaluation = evaluate_case_report(
            service.store,
            args.case_id,
            args.report_path,
            output_path=args.output,
        )
        print(json.dumps(evaluation.to_dict(), ensure_ascii=False, indent=2))
        return 0 if evaluation.status in {"excellent", "pass"} else 4
    if args.command == "case":
        if args.case_command == "create":
            state = service.start_case(
                name=args.name,
                url=args.url,
                objective=args.objective,
                tagline=args.tagline,
                category=args.category,
                aliases=_parse_sources(args.aliases) or [],
                source=args.source,
                source_ref=args.source_ref,
                interests=_parse_sources(args.interests) or [],
                budget=ResearchBudget(
                    max_searches=args.max_searches,
                    max_browser_minutes=args.max_browser_minutes,
                    max_tasks=args.max_tasks,
                    max_artifacts=args.max_artifacts,
                ),
                create_plan=not args.without_plan,
            )
            print(json.dumps(state, ensure_ascii=False, indent=2))
            return 0
        if args.case_command == "show":
            print(json.dumps(service.store.load_state(args.case_id), ensure_ascii=False, indent=2))
            return 0
        if args.case_command == "list":
            cases = [item.to_dict() for item in service.store.list_cases(status=args.status)]
            print(json.dumps(cases, ensure_ascii=False, indent=2))
            return 0
        if args.case_command == "replan":
            print(json.dumps(service.replan(args.case_id, reason=args.reason).to_dict(), ensure_ascii=False, indent=2))
            return 0
        if args.case_command == "import-plan":
            value = _load_json_argument(args.plan_json, args.plan_file, expected=dict)
            plan = service.save_host_plan(args.case_id, value)
            print(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2))
            return 0
        if args.case_command == "checkpoint":
            state = service.checkpoint(
                args.case_id,
                task_id=args.task,
                task_status=args.task_status,
                output_refs=_parse_sources(args.outputs) or [],
                cost=_parse_json(args.cost, expected=dict),
                case_status=args.case_status,
                unresolved_questions=_parse_sources(args.unresolved) if args.unresolved else None,
            )
            print(json.dumps(state, ensure_ascii=False, indent=2))
            return 0
        if args.case_command == "gate":
            decision = service.completion_gate(
                args.case_id,
                searches_used=args.searches_used,
                browser_minutes_used=args.browser_minutes_used,
                marginal_information_gain_low=args.low_information_gain,
            )
            print(json.dumps(decision.to_dict(), ensure_ascii=False, indent=2))
            return 0 if decision.done else 3
        if args.case_command == "complete":
            print(json.dumps(service.complete_case(args.case_id).to_dict(), ensure_ascii=False, indent=2))
            return 0

    if args.command == "evidence":
        if args.evidence_command == "add":
            evidence, created = service.add_evidence(
                args.case_id,
                kind=args.kind,
                run_id=args.run_id,
                url=args.url,
                title=args.title,
                excerpt=args.excerpt,
                observation=args.observation,
                supports=_parse_sources(args.supports) or [],
                contradicts=_parse_sources(args.contradicts) or [],
                reliability=args.reliability,
                freshness=args.freshness,
            )
            print(json.dumps({"created": created, "evidence": evidence.to_dict()}, ensure_ascii=False, indent=2))
            return 0
        if args.evidence_command == "search":
            values = service.store.list_evidence(args.case_id, kind=args.kind, text=args.text)
            print(json.dumps([item.to_dict() for item in values], ensure_ascii=False, indent=2))
            return 0

    if args.command == "experiment" and args.experiment_command == "add":
        experiment, evidence = service.record_experiment(
            args.case_id,
            claim_id=args.claim,
            task=args.task,
            steps=_parse_json(args.steps, expected=list),
            expected=args.expected,
            observed=args.observed,
            result=args.result,
            status=args.status,
            duration_seconds=args.duration_seconds,
            screenshot_refs=_parse_sources(args.screenshots) or [],
        )
        print(
            json.dumps(
                {"experiment": experiment.to_dict(), "evidence": evidence.to_dict()},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "insight" and args.insight_command == "synthesize":
        print(json.dumps(service.synthesize(args.case_id).to_dict(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "insight" and args.insight_command == "save":
        value = _load_json_argument(args.insight_json, args.insight_file, expected=list)
        claims = service.save_host_insights(args.case_id, value)
        print(json.dumps([item.to_dict() for item in claims], ensure_ascii=False, indent=2))
        return 0

    if args.command == "artifact":
        if args.artifact_command == "plan":
            plan = service.plan_artifacts(
                args.case_id,
                channel=args.channel,
                available_kinds=set(_parse_sources(args.available) or ["markdown"]),
            )
            print(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2))
            return 0
        if args.artifact_command == "save-plan":
            value = _load_json_argument(
                args.artifact_plan_json,
                args.artifact_plan_file,
                expected=dict,
            )
            plan = service.save_host_artifact_plan(
                args.case_id,
                value,
                available_kinds=set(_parse_sources(args.available) or ["markdown"]),
            )
            print(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2))
            return 0
        if args.artifact_command == "register":
            artifact, created = service.register_artifact(
                args.case_id,
                kind=args.kind,
                purpose=args.purpose,
                file_ref=args.file_ref,
                source_claim_ids=_parse_sources(args.claims) or [],
            )
            print(json.dumps({"created": created, "artifact": artifact.to_dict()}, ensure_ascii=False, indent=2))
            return 0
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="insight")
    subparsers = parser.add_subparsers(dest="command", required=True)

    research = subparsers.add_parser("research", help="run a research query")
    research.add_argument("topic", nargs="?", default="", help="topic to research (optional with --daily)")
    research.add_argument(
        "--days",
        type=int,
        default=None,
        help="lookback window in days (default: 30, or 1 with --daily)",
    )
    research.add_argument(
        "--daily",
        action="store_true",
        help="fetch today's products suitable for deep insight (producthunt by default)",
    )
    research.add_argument("--limit", type=int, default=10, help="max items per source")
    research.add_argument("--sources", help="comma-separated source names")
    research.add_argument(
        "--query-type",
        choices=("auto",) + QUERY_TYPES,
        default="auto",
        help="query type: auto-detect from topic, or set explicitly",
    )
    research.add_argument(
        "--depth",
        choices=("quick", "default", "deep"),
        default="default",
        help="retrieval depth profile (forward-looking; native sources honor it, vendor sources keep their own defaults)",
    )
    research.add_argument(
        "--cluster",
        choices=("on", "off"),
        default="off",
        help="enable A6 event clustering (assigns cluster_id to items within the same event; default off)",
    )
    research.add_argument("--emit", choices=["json", "md"], default="md")
    research.add_argument(
        "--store-dir",
        help="directory for append-only research run JSONL (default: .insight/runs)",
    )
    research.add_argument(
        "--no-store",
        action="store_true",
        help="skip appending this research run to the local run store",
    )

    diagnose = subparsers.add_parser("diagnose", help="diagnose research source readiness")
    diagnose.add_argument("--sources", help="comma-separated source names")
    diagnose.add_argument("--emit", choices=["json", "md"], default="md")

    report = subparsers.add_parser(
        "report",
        help="generate a deep-insight report for the top daily product(s)",
    )
    report.add_argument("--days", type=int, default=1, help="lookback window in days (default 1)")
    report.add_argument("--top", type=int, default=1, help="how many top products to analyze")
    report.add_argument("--limit", type=int, default=10, help="products to fetch per source (default 10)")
    report.add_argument("--emit", choices=["json", "md", "wechat"], default="md")
    report.add_argument(
        "--browser",
        action="store_true",
        help="browse each product's website with Playwright before analyzing",
    )
    report.add_argument(
        "--browser-max-steps",
        type=int,
        default=6,
        help="max pages the browser agent may visit per product (default 6)",
    )
    report.add_argument(
        "--headed",
        action="store_true",
        help="run the browser headed (visible) instead of headless",
    )
    report.add_argument(
        "--no-store",
        action="store_true",
        help="skip appending the underlying research run to the run store",
    )

    config = subparsers.add_parser("config", help="manage Insight OS configuration")
    config_subparsers = config.add_subparsers(dest="config_command", required=True)
    config_subparsers.add_parser("init", help="create the unified Research .env template")
    config_subparsers.add_parser("path", help="print the unified Research .env path")

    account = subparsers.add_parser("account", help="manage signup credentials for product insights")
    account_subparsers = account.add_subparsers(dest="account_command", required=True)
    account_add = account_subparsers.add_parser("add", help="add or update a product signup account")
    account_add.add_argument("product", help="product name, e.g. akta.pro")
    account_add.add_argument("--link", help="signup URL")
    account_add.add_argument("--producthunt", help="ProductHunt product URL")
    account_add.add_argument("--email", help="signup email (default: local setting or INSIGHT_OS_DEFAULT_EMAIL)")
    account_add.add_argument("--password", help="password to store (generated if omitted)")
    account_add.add_argument("--notes", default="", help="free-form note")
    account_subparsers.add_parser("list", help="list stored accounts (metadata only)")
    account_password = account_subparsers.add_parser("password", help="print the decrypted password for a product")
    account_password.add_argument("product", help="product name")

    _add_product_insight_parsers(subparsers)

    args = parser.parse_args(argv)
    if args.command in {"scout", "capture", "case-report", "report-eval", "benchmark", "case", "evidence", "experiment", "insight", "artifact"}:
        try:
            return _handle_product_insight(args)
        except (CaseNotFoundError, KeyError, ValueError, json.JSONDecodeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    if args.command == "research":
        if not args.daily and not args.topic.strip():
            print("error: topic is required unless --daily is set", file=sys.stderr)
            return 2
        days = args.days if args.days is not None else (1 if args.daily else 30)
        topic = args.topic.strip() or ("daily products" if args.daily else "")
        query = ResearchQuery(
            topic=topic,
            days=days,
            limit=args.limit,
            sources=_parse_sources(args.sources) or (["producthunt"] if args.daily else None),
            query_type="product" if args.daily else args.query_type,
            depth=args.depth,
        )
        pipeline = ResearchPipeline(
            create_default_registry(),
            use_cluster=(args.cluster == "on"),
            daily=args.daily,
        )
        run = pipeline.run(query)
        if not args.no_store:
            save_run(run, Path(args.store_dir) if args.store_dir else None)
        if args.emit == "json":
            print(json.dumps(run.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(render_daily_markdown(run) if args.daily else render_markdown(run))
        return 0

    if args.command == "diagnose":
        diagnostics = diagnose_sources(create_default_registry(), _parse_sources(args.sources))
        if args.emit == "json":
            print(json.dumps([diagnostic.to_dict() for diagnostic in diagnostics], ensure_ascii=False, indent=2))
        else:
            print(render_diagnostics_markdown(diagnostics))
        return 0

    if args.command == "report":
        query = ResearchQuery(
            topic="daily products",
            days=args.days,
            limit=args.limit,
            sources=["producthunt"],
            query_type="product",
        )
        pipeline = ResearchPipeline(create_default_registry(), daily=True)
        run = pipeline.run(query)
        if not args.no_store:
            save_run(run)
        items = run.items[: args.top]
        client = None
        model = ""
        if args.browser:
            runtime, client = resolve_runtime(get_research_config())
            model = runtime.model
            enrich_items_with_walkthrough(
                items,
                client=client,
                model=model,
                max_steps=args.browser_max_steps,
                headless=not args.headed,
            )
        reports = [analyze_item(item, client=client, model=model) for item in items]
        if args.emit == "json":
            print(json.dumps([report.to_dict() for report in reports], ensure_ascii=False, indent=2))
        elif args.emit == "wechat":
            print("\n\n".join(render_wechat(report) for report in reports))
        else:
            print("\n\n".join(render_report_markdown(report) for report in reports))
        return 0

    if args.command == "config":
        if args.config_command == "init":
            path = ensure_config_template()
            print(path)
            return 0
        if args.config_command == "path":
            print(CONFIG_FILE)
            return 0

    if args.command == "account":
        if args.account_command == "add":
            record = add_account(
                args.product,
                password=args.password,
                email=args.email,
                link=args.link,
                producthunt=args.producthunt,
                notes=args.notes,
            )
            print(json.dumps(record, ensure_ascii=False, indent=2))
            if not args.password:
                print("password auto-generated; retrieve with: insight account password " + args.product)
            return 0
        if args.account_command == "list":
            for record in list_accounts():
                print(json.dumps(record, ensure_ascii=False, indent=2))
            return 0
        if args.account_command == "password":
            password = get_password(args.product)
            print(password if password else f"no account for {args.product!r}")
            return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
