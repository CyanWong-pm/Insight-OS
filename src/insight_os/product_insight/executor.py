"""Field execution of planner tasks: browser, capture, and evidence storage.

``execute_tasks`` is the ``executor_impl`` hook consumed by LoopDriver. It
walks the planner's structured task list and, per task type:

- ``browser_experiment`` / ``web_research``: capture the target public page
  with Playwright (screenshot + visible text) when a URL is derivable, and
  store an evidence item carrying the screenshot as an asset;
- ``comparison_research`` / ``contradiction_search``: these need external
  search; without a search capability wired in this module stores a
  placeholder observation so the loop keeps running and the critic can flag
  the gap honestly (better an explicit thin spot than a fake thick one).

Safety: public pages only, no login bypass, no form fills — the same rules as
``capture_public_page``.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from insight_os.product_insight.capture import capture_public_page
from insight_os.product_insight.models import AssetRef
from insight_os.product_insight.service import ProductInsightService, new_id
from insight_os.product_insight.web_search import web_search

_URL_IN_GOAL = re.compile(r"https?://[^\s，。；)）\"'\]]+")


def execute_tasks(service: ProductInsightService, case_id: str, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stored: list[dict[str, Any]] = []
    product = service.store.get_product(service.store.load_case(case_id).product_id)
    for task in tasks:
        task_type = str(task.get("type") or "")
        goal = str(task.get("goal") or "")
        supports = [str(item) for item in task.get("supports") or []]
        if task_type in {"browser_experiment", "web_research", "experience_alternative"}:
            stored.extend(_capture_task(service, case_id, product.url, task, goal, supports))
        elif task_type in {"comparison_research", "contradiction_search", "benchmark_review"}:
            stored.extend(_search_task(service, case_id, product.name, product.url, task, goal, supports))
        else:
            stored.append(_unsearched_note(service, case_id, task, goal, supports))
    return stored


def _search_task(
    service: ProductInsightService,
    case_id: str,
    product_name: str,
    product_url: str,
    task: dict[str, Any],
    goal: str,
    supports: list[str],
) -> list[dict[str, Any]]:
    """Run a real keyless web search and store each result as evidence.

    Results are entity-filtered: hosts that only match the product NAME but
    not its domain are dropped when a same-name-different-thing (the
    Minecraft-mod problem) is detectable — the product host itself and
    well-known developer platforms always pass.
    """
    queries = _search_queries(goal, product_name, task)
    product_host = urlparse(product_url).hostname or ""
    stored: list[dict[str, Any]] = []
    for query in queries:
        results = web_search(query, limit=6)
        filtered = [item for item in results if _same_entity(item["url"], item["title"], product_name, product_host)]
        dropped = len(results) - len(filtered)
        for index, item in enumerate(filtered[:3], start=1):
            evidence, created = service.add_evidence(
                case_id,
                kind="fact",
                run_id=f"executor:{_slug(task.get('id') or goal[:24] or 'search')}",
                url=item["url"],
                title=item["title"],
                excerpt=f"{query} → {item['snippet'] or item['title']}",
                supports=supports if task.get("type") != "contradiction_search" else [],
                contradicts=supports if task.get("type") == "contradiction_search" and index == 1 else [],
                reliability=0.5,
                metadata={
                    "task_id": task.get("id"),
                    "task_type": task.get("type"),
                    "search_query": query,
                    "status": "searched",
                    "comparison": task.get("type") == "comparison_research",
                },
            )
            if created:
                stored.append({"evidence_id": evidence.id, "kind": "searched", "url": item["url"]})
        if dropped:
            evidence, _ = service.add_evidence(
                case_id,
                kind="observation",
                run_id=f"executor:{_slug(task.get('id') or goal[:24] or 'search')}",
                title=f"过滤 {dropped} 条同名异实体结果：{query}",
                observation=(
                    f"查询「{query}」返回的 {len(results)} 条结果中有 {dropped} 条与目标产品"
                    f"（{product_name}, {product_host}）不是同一实体（同名模组/词典/无关站点），已丢弃。"
                ),
                supports=[],
                reliability=0.4,
                metadata={
                    "task_id": task.get("id"),
                    "task_type": task.get("type"),
                    "status": "entity_filtered",
                    "dropped": dropped,
                },
            )
            stored.append({"evidence_id": evidence.id, "kind": "entity_filtered"})
        if not results:
            evidence, _ = service.add_evidence(
                case_id,
                kind="observation",
                run_id=f"executor:{_slug(task.get('id') or goal[:24] or 'search')}",
                title=f"搜索 0 结果：{query}",
                observation=f"查询「{query}」未返回可用第三方来源，反证缺口保持显式。",
                supports=[],
                reliability=0.2,
                metadata={"task_id": task.get("id"), "task_type": task.get("type"), "status": "search_empty"},
            )
            stored.append({"evidence_id": evidence.id, "kind": "search_empty"})
    return stored


_TRUSTED_PLATFORMS = (
    "github.com",
    "news.ycombinator.com",
    "reddit.com",
    "producthunt.com",
    "x.com",
    "twitter.com",
    "e2b.dev",
    "modal.com",
)


def _same_entity(url: str, title: str, product_name: str, product_host: str) -> bool:
    """Entity check: keep results that reference the product host or trusted
    dev platforms; drop obvious same-name-different-thing noise."""
    host = urlparse(url).hostname or ""
    if not host:
        return False
    if product_host and (host == product_host or host.endswith("." + product_host) or product_host.endswith(host)):
        return True
    if any(platform in host for platform in _TRUSTED_PLATFORMS):
        # On a trusted platform the title must still mention the product.
        return product_name.lower().split()[0] in title.lower()
    # Elsewhere, require the product name AND at least partial host token
    # overlap (catches docs.<brand>.dev style mirrors), else treat as noise.
    name_token = product_name.lower().split()[0] if product_name else ""
    host_token = product_host.lower().split(".")[0] if product_host else ""
    return bool(name_token and name_token in title.lower() and host_token and host_token in host)


def _search_queries(goal: str, product_name: str, task: dict[str, Any]) -> list[str]:
    task_type = str(task.get("type") or "")
    if task_type == "contradiction_search":
        return [
            f'"{product_name}" limitations OR problems',
            f'"{product_name}" review',
        ]
    if task_type == "comparison_research":
        return [f'"{product_name}" vs alternatives', f"{goal} comparison docs"]
    return [f'"{product_name}" {goal}'][:1]


def _capture_task(
    service: ProductInsightService,
    case_id: str,
    fallback_url: str,
    task: dict[str, Any],
    goal: str,
    supports: list[str],
) -> list[dict[str, Any]]:
    url = _first_url(task.get("inputs") or {}) or _URL_IN_GOAL.search(goal) or None
    target = url.group(0).rstrip(".,;") if hasattr(url, "group") else url
    if not target:
        # Differentiate tasks by goal intent instead of hammering the homepage
        # four times: docs-flavored goals try the docs subdomain first.
        target = _intent_url(fallback_url, goal, task)
    label = _slug(task.get("id") or goal[:24] or "page")
    destination = service.store.case_dir(case_id) / "assets" / "screenshots" / f"{label}.png"
    capture = None
    failure = ""
    for candidate_url in _capture_candidates(target, fallback_url):
        try:
            capture = capture_public_page(candidate_url, destination)
            target = candidate_url
            break
        except Exception as exc:  # noqa: BLE001 — blocked pages are evidence too
            failure = str(exc)
    if capture is None:
        evidence, _ = service.add_evidence(
            case_id,
            kind="observation",
            run_id=f"executor:{label}",
            url=target,
            title=f"受阻：{goal[:80]}",
            observation=f"公开页面抓取受阻：{failure}。该任务未完成，需要人工或带搜索能力的重试。",
            supports=[],
            reliability=0.3,
            metadata={"task_id": task.get("id"), "task_type": task.get("type"), "status": "blocked"},
        )
        return [{"evidence_id": evidence.id, "kind": "blocked"}]

    assets = [
        AssetRef(
            id=new_id("asset"),
            kind="source_screenshot",
            path=capture.screenshot_path,
            mime_type="image/png",
            metadata={"task_id": task.get("id")},
        )
    ]
    evidence, _ = service.add_evidence(
        case_id,
        kind="observation",
        run_id=f"executor:{label}",
        url=target,
        title=capture.title,
        observation=f"{goal} —— 页面可见内容：{capture.visible_text[:800]}",
        supports=supports,
        reliability=0.75,
        assets=assets,
        metadata={
            "task_id": task.get("id"),
            "task_type": task.get("type"),
            "status": "captured",
            "screenshot": capture.screenshot_path,
        },
    )
    return [{"evidence_id": evidence.id, "kind": "captured", "url": target}]


def _unsearched_note(
    service: ProductInsightService,
    case_id: str,
    task: dict[str, Any],
    goal: str,
    supports: list[str],
) -> dict[str, Any]:
    evidence, _ = service.add_evidence(
        case_id,
        kind="observation",
        run_id=f"executor:{_slug(task.get('id') or goal[:24] or 'note')}",
        title=f"待外部检索：{goal[:80]}",
        observation=(
            f"该任务（{goal}）需要外部搜索能力；当前执行器未接入搜索，"
            "此处仅记录任务意图，等待带搜索的执行或人工补充。"
        ),
        supports=supports,
        reliability=0.2,
        metadata={"task_id": task.get("id"), "task_type": task.get("type"), "status": "needs_search"},
    )
    return {"evidence_id": evidence.id, "kind": "needs_search"}


def _first_url(inputs: dict[str, Any]) -> str | None:
    for value in inputs.values():
        text = str(value or "")
        match = _URL_IN_GOAL.search(text)
        if match:
            return match.group(0).rstrip(".,;")
    return None


def _intent_url(product_url: str, goal: str, task: dict[str, Any]) -> str:
    """Pick a landing target from the task's intent instead of the homepage.

    Docs-flavored goals try ``docs.<host>``; pricing-flavored goals try the
    ``#pricing`` anchor; everything else falls back to the product homepage.
    """
    text = f"{goal} {task.get('inputs') or ''}".lower()
    host = urlparse(product_url).hostname or ""
    if host and any(word in text for word in ("文档", "docs", "documentation", "架构", "api")):
        return f"https://docs.{host.removeprefix('www.')}/"
    if host and any(word in text for word in ("定价", "价格", "pricing", "计费")):
        return f"{product_url.rstrip('/')}#pricing"
    return product_url


def _capture_candidates(target: str, fallback_url: str) -> list[str]:
    """Ordered capture attempts: the target, its docs subdomain, the homepage."""
    seen: list[str] = []
    for url in (target, _docs_alternative(target), _docs_alternative(fallback_url), fallback_url):
        if url and url not in seen:
            seen.append(url)
    return seen


def _docs_alternative(url: str) -> str | None:
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    host = parsed.hostname or ""
    if not host or host.startswith("docs."):
        return None
    return f"https://docs.{host.removeprefix('www.')}/"


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(value)).strip("-")
    return cleaned[:48] or "page"
