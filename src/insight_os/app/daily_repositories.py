"""Use one repository identity across Trending, launch feeds and older editions."""
from __future__ import annotations

from datetime import date, timedelta
import json

from .github_discovery import REPO_NAME
from .product_board import github_repository_name, is_product_entry

DISCOVERY_DAYS = 7
HISTORY_DAYS = 30
LABELS = {"new": "近期新发现", "baseline": "首期样本", "returning": "再次出现",
          "repeat": "近 7 天已见", "stale": "沿用旧榜"}


def repository_key(item: dict) -> str:
    """Retain old deep link IDs, but compare by owner/repo, including old release links."""
    repo = github_repository_name(item.get("url")) or github_repository_name(item.get("source_url"))
    if not repo:
        ident = str(item.get("id", "")).casefold().removeprefix("github:").removesuffix(".git")
        repo = ident if REPO_NAME.fullmatch(ident) else ""
    return "github:" + repo.casefold() if repo else str(item.get("id", "")).casefold()


def board_entries(key, board):
    """The detail API, reading notes and morning dispatch must address the same set."""
    if key == "github":
        return [*board.get("items", []), *board.get("related_repositories", [])]
    return board.get("items", [])


def attach_discovered_repositories(boards: dict) -> None:
    products = boards.get("products") or {}
    github = boards.get("github")
    if github is None:
        return
    seen = {repository_key(item) for item in github.get("items", [])}
    related = []
    if github.get("status") != "stale":
        for item in github.get("trending_supplements", []):
            key = repository_key(item)
            if key not in seen:
                seen.add(key)
                related.append(item)
    for entry in [*products.get("items", []), *products.get("discovered_repositories", [])]:
        if is_product_entry(entry):
            continue
        # Read only the candidate's own listing and destination. Links from its
        # comments or supporting material can name unrelated repositories.
        repo = github_repository_name(entry.get("source_url")) or github_repository_name(entry.get("url"))
        if not repo:
            continue
        key = "github:" + repo.casefold()
        if key in seen:
            continue
        seen.add(key)
        url = "https://github.com/" + repo
        related.append({
            "id": key, "title": repo, "url": url,
            "source": entry.get("source") or "GitHub",
            "source_url": entry.get("source_url") or url,
            "published_at": entry.get("published_at"),
            "summary": entry.get("summary") or "", "content": entry.get("content") or entry.get("summary") or "",
            "content_label": "来源介绍", "listing_kind": "discovered",
        })
    github["related_repositories"] = related


def repository_history(db, day):
    """Exclude future, same-edition and failed/rolled-over observations, even on archive reads."""
    cutoff = (date.fromisoformat(day) - timedelta(days=HISTORY_DAYS)).isoformat()
    rows = db.execute("""SELECT edition_date, json_extract(payload,'$.boards.github'),
                        json_extract(payload,'$.boards.products') FROM daily_editions
                        WHERE edition_date >= ? AND edition_date < ? ORDER BY edition_date DESC""",
                      (cutoff, day))
    seen = {}
    for stamp, github_json, products_json in rows:
        if not github_json:
            continue
        github = json.loads(github_json)
        products = json.loads(products_json or "{}")
        if products.get("status") in {"stale", "failed"} or products.get("data_date", stamp) != stamp:
            products = ({"discovered_repositories": products.get("discovered_repositories", [])}
                        if products.get("repositories_date") == stamp else {})
        # Keep the old top ten for collision checks but never count it as a fresh sample.
        observed = github.get("status") in {"ok", "partial"} and github.get("data_date", stamp) == stamp
        if not observed:
            github.pop("trending_supplements", None)
        attach_discovered_repositories({"products": products, "github": github})
        if observed:
            for item in github.get("items", []):
                seen.setdefault(repository_key(item), stamp)
        for item in github["related_repositories"]:
            seen.setdefault(repository_key(item), stamp)
    return seen


def select_supplements(board, day, history):
    """Fill up to three discovery slots from the same page without renumbering the top ten."""
    pool = board.pop("trending_pool", [])
    if not pool or board.get("status") != "ok":
        return
    cutoff = (date.fromisoformat(day) - timedelta(days=DISCOVERY_DAYS)).isoformat()
    fresh = lambda item: history.get(repository_key(item), "") < cutoff
    needed = max(0, 3 - sum(map(fresh, board["items"])))
    if needed:
        board["trending_supplements"] = [
            {**row, "listing_kind": "trending_supplement"} for row in pool if fresh(row)
        ][:needed]


def annotate_discoveries(db, day, board):
    if not board:
        return
    history = repository_history(db, day)
    cutoff = (date.fromisoformat(day) - timedelta(days=DISCOVERY_DAYS)).isoformat()
    board["discovery_window_days"] = DISCOVERY_DAYS
    board["discovery_count"] = 0
    stale = board.get("status") == "stale" or board.get("data_date", day) != day
    for item in board_entries("github", board):
        previous = history.get(repository_key(item))
        if stale and item.get("listing_kind") != "discovered":
            state = "stale"
        elif not history:
            state = "baseline"
        elif not previous:
            state = "new"
        elif previous < cutoff:
            state = "returning"
        else:
            state = "repeat"
        item.update(discovery_state=state, discovery_label=LABELS[state])
        if previous:
            item["last_seen_date"] = previous
        if state in {"new", "baseline", "returning"}:
            board["discovery_count"] += 1
