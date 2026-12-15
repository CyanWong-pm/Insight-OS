"""Keep product launch identities separate from supporting repository evidence."""
from __future__ import annotations

from copy import deepcopy
from itertools import zip_longest
from urllib.parse import urlsplit

from .github_discovery import _repo_name


def github_repository_name(url: str | None) -> str:
    """Return owner/repo for a GitHub repository or file/release URL."""
    try:
        parts = urlsplit(url or "")
        if parts.scheme not in {"http", "https"} or parts.username or parts.password:
            return ""
        host = (parts.hostname or "").lower().rstrip(".").removeprefix("www.")
        path = parts.path.strip("/").split("/")
        if host == "api.github.com" and path[0] == "repos":
            path = path[1:]
        elif host not in {"github.com", "raw.githubusercontent.com", "codeload.github.com"}:
            return ""
        if len(path) < 2 or (host == "github.com" and path[0].lower() in {
            "about", "apps", "collections", "enterprise", "features", "issues", "marketplace",
            "notifications", "organizations", "orgs", "search", "settings", "site", "sponsors",
            "topics", "trending", "users",
        }):
            return ""
        name = path[1][:-4] if path[1].casefold().endswith(".git") else path[1]
        return _repo_name(path[0] + "/" + name)
    except (TypeError, ValueError):
        return ""


def is_product_entry(item: dict) -> bool:
    """Accept an independently discovered product; GitHub can only supply evidence."""
    source = str(item.get("source") or "").strip().lower()
    if source in {"github", "github trending"} or str(item.get("id") or "").lower().startswith("github:"):
        return False
    home = item.get("website") or item.get("url")
    origin = item.get("source_url") or item.get("url")
    return not (github_repository_name(home) or github_repository_name(origin))


def _repository_names(candidate):
    links = [candidate.get("website"), candidate.get("url"), *(candidate.get("source_urls") or [])]
    links.extend(s.get("url") for s in candidate.get("sources", []) if s.get("kind") in {"repository", "release_note"})
    return {name.casefold() for link in links if (name := github_repository_name(link))}


def select_product_candidates(source_items: dict[str, list[dict]], *, daily_product_top: bool = False) -> list[dict]:
    """Keep daily PH membership fixed. Other streams only corroborate those products."""
    from .discovery import MAX_PRODUCTS, _identity, _merge

    products, supporting = {}, []
    seen_launch_ids = set()
    for ranks in zip_longest(*source_items.values()):
        for candidate in ranks:
            if candidate is None:
                continue
            if not is_product_entry(candidate) or (daily_product_top and candidate["source"] != "producthunt"):
                supporting.append(candidate)
                continue
            if daily_product_top and (launch_id := candidate.get("source_external_id")):
                if launch_id in seen_launch_ids:
                    continue
                seen_launch_ids.add(launch_id)
            identity = _identity(candidate["website"])
            if identity in products:
                _merge(products[identity], candidate)
            elif daily_product_top or len(products) < MAX_PRODUCTS:
                products[identity] = deepcopy(candidate)

    for identity, product in products.items():
        linked_repos = _repository_names(product)
        identities = {identity}
        if daily_product_top:
            # The actual PH website is often an opaque /r/ redirect. Match
            # other streams only against the publisher's explicit URLs.
            identities.update(_identity(url) for url in product.get("source_urls", []))
        for candidate in supporting:
            if _identity(candidate["website"]) in identities or linked_repos & _repository_names(candidate):
                _merge(product, candidate)
    return list(products.values())


def discovered_repositories(source_items: dict[str, list[dict]]) -> list[dict]:
    """Keep a bounded, deduplicated sample with its real discovery provenance."""
    from .discovery import MAX_PRODUCTS

    repos = {}
    for ranks in zip_longest(*source_items.values()):
        for candidate in ranks:
            if candidate is None or is_product_entry(candidate):
                continue
            name = github_repository_name(candidate.get("website")) or github_repository_name(candidate.get("url"))
            if name:
                repos.setdefault(name.casefold(), candidate)
    return list(repos.values())[:MAX_PRODUCTS]
