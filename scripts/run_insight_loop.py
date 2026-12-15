#!/usr/bin/env python3
"""Run the full Insight OS role loop against one real product.

    .venv/bin/python scripts/run_insight_loop.py \
        --name "OpenComputer" --url "https://opencomputer.dev/" \
        --candidates "Product Hunt 今日候选：..." \
        [--data-dir .insight/agent-loop] [--max-rework 2]

Flow: Scout -> Planner -> [gate] -> Executor(Playwright) -> Critic -> (rework)
-> Reporter(MiniMax, fresh context) -> narrative-report.md

Uses the MiniMax provider resolved from ~/.config/insight-os/research/.env.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from insight_os.product_insight.executor import execute_tasks
from insight_os.product_insight.loop import LoopDriver
from insight_os.product_insight.report_writer import write_narrative_report
from insight_os.product_insight.role_runner import RoleRunner
from insight_os.product_insight.service import ProductInsightService
from insight_os.product_insight.store import ProductInsightStore


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="", help="pre-selected product name (skips Product Hunt fetch when --url given)")
    parser.add_argument("--url", default="", help="pre-selected product URL")
    parser.add_argument("--objective", default="")
    parser.add_argument("--candidates", default="", help="manual candidate summary; overrides Product Hunt fetch")
    parser.add_argument("--from-producthunt", action="store_true", help="fetch today's candidates from Product Hunt for the scout")
    parser.add_argument("--ph-limit", type=int, default=8)
    parser.add_argument("--data-dir", default=".insight/agent-loop")
    parser.add_argument("--max-rework", type=int, default=2)
    args = parser.parse_args()

    from insight_os.research.lib.config import get_research_config
    from insight_os.research.lib.llm.providers import resolve_runtime

    config = get_research_config()
    config.setdefault("LAST30DAYS_REASONING_PROVIDER", "minimax")
    runtime, client = resolve_runtime(config)
    if client is None:
        print("error: no LLM client resolved; check MINIMAX_API_KEY in config", file=sys.stderr)
        return 2
    print(f"[loop] provider={runtime.provider} model={runtime.model}")

    candidates_context = args.candidates
    pick_candidate: dict | None = None
    if args.from_producthunt:
        candidates_context, pick_candidate = fetch_producthunt_candidates(args.ph_limit)
        if not candidates_context:
            print("error: Product Hunt fetch returned nothing", file=sys.stderr)
            return 2
        print(f"[loop] producthunt candidates: {candidates_context.count(')-') + 1}")
    elif args.url and args.name:
        pick_candidate = {"name": args.name, "url": args.url, "votes": 10**6, "comments": 0}
        if not candidates_context:
            candidates_context = f"预选产品：{args.name} ({args.url})"

    service = ProductInsightService(ProductInsightStore(Path(args.data_dir)))
    if args.url and args.name:
        state = service.start_case(
            name=args.name,
            url=args.url,
            objective=args.objective or f"判断 {args.name} 的真实差异、商业模式与适用边界。",
            create_plan=False,
        )
    elif pick_candidate:
        state = service.start_case(
            name=pick_candidate["name"],
            url=pick_candidate["url"],
            objective=args.objective or f"判断 {pick_candidate['name']} 的真实差异、商业模式与适用边界。",
            create_plan=False,
        )
    else:
        print("error: need --name/--url, --candidates, or --from-producthunt", file=sys.stderr)
        return 2
    case_id = state["case"]["id"]
    print(f"[loop] case_id={case_id}")

    runner = RoleRunner(client, runtime.model, service.store)
    driver = LoopDriver(
        runner=runner,
        store=service.store,
        executor_impl=lambda cid, tasks: execute_tasks(service, cid, tasks),
        report_impl=lambda cid, markdown: write_narrative_report(service.store, cid, markdown),
        pick_candidate=pick_candidate,
        max_rework_rounds=args.max_rework,
    )
    result = driver.run(case_id, candidates_context=candidates_context)

    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    if result.report_path:
        print(f"\n[report] {result.report_path}")
    return 0 if result.status == "complete" else 1


def fetch_producthunt_candidates(limit: int) -> tuple[str, dict | None]:
    """Pull today's Product Hunt posts as scout-visible candidates."""
    from insight_os.research.lib.registry import create_default_registry
    from insight_os.research.lib.schema import ResearchQuery
    from insight_os.research.lib.pipeline import ResearchPipeline

    pipeline = ResearchPipeline(create_default_registry(), daily=True)
    run = pipeline.run(
        ResearchQuery(topic="daily products", days=1, limit=limit, sources=["producthunt"], query_type="product")
    )
    lines: list[str] = []
    top: dict | None = None
    for item in run.items[:limit]:
        raw = item.provenance.raw or {}
        website = str(raw.get("website") or item.provenance.url or "")
        if not website.startswith("http"):
            continue
        entry = {
            "name": item.title,
            "url": website,
            "votes": int(raw.get("votesCount") or 0),
            "comments": int(raw.get("commentsCount") or 0),
            "tagline": str(raw.get("tagline") or ""),
        }
        lines.append(
            f"- {entry['name']}（{entry['url']}）votes={entry['votes']} comments={entry['comments']} —— {entry['tagline']}"
        )
        if top is None or entry["votes"] > top.get("votes", 0):
            top = entry
    return ("\n".join(lines), top)


if __name__ == "__main__":
    raise SystemExit(main())
