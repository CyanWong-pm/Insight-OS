from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

from insight_os.research.lib.config import get_config_value
from insight_os.research.lib.normalize import infer_date_confidence
from insight_os.research.lib.scoring import score_github_repository
from insight_os.research.lib.schema import Engagement, EvidenceItem, Provenance, ResearchQuery, SourceResult, utc_now
from insight_os.research.lib.http import get_json


class GitHubSource:
    name = "github"

    def search(self, query: ResearchQuery) -> SourceResult:
        since = (datetime.now(timezone.utc) - timedelta(days=query.days)).date().isoformat()
        q = quote_plus(f"{query.topic} pushed:>={since}")
        url = f"https://api.github.com/search/repositories?q={q}&sort=stars&order=desc&per_page={query.limit}"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "Insight-OS/0.1",
        }
        if token := (os.getenv("GITHUB_TOKEN") or get_config_value("GITHUB_TOKEN")):
            headers["Authorization"] = f"Bearer {token}"

        data = get_json(url, headers=headers)
        retrieved_at = utc_now()
        items = []
        for repo in data.get("items", []):
            pushed_at = _parse_datetime(repo.get("pushed_at"))
            score = score_github_repository(
                stars=repo.get("stargazers_count"),
                forks=repo.get("forks_count"),
                open_issues=repo.get("open_issues_count"),
                pushed_at=pushed_at,
            )
            items.append(
                EvidenceItem(
                    title=repo.get("full_name") or repo.get("name") or "GitHub repository",
                    summary=repo.get("description") or "No repository description provided.",
                    source=self.name,
                    score=score,
                    tags=[repo.get("language")] if repo.get("language") else [],
                    engagement=Engagement(
                        stars=repo.get("stargazers_count"),
                        forks=repo.get("forks_count"),
                        open_issues=repo.get("open_issues_count"),
                    ),
                    relevance=0.75,
                    provenance=Provenance(
                        source=self.name,
                        url=repo.get("html_url") or "",
                        retrieved_at=retrieved_at,
                        published_at=pushed_at,
                        external_id=str(repo.get("id")) if repo.get("id") is not None else None,
                        author=(repo.get("owner") or {}).get("login"),
                        date_confidence=infer_date_confidence(pushed_at),
                        raw={
                            "stars": repo.get("stargazers_count"),
                            "forks": repo.get("forks_count"),
                            "open_issues": repo.get("open_issues_count"),
                            "api_url": repo.get("url"),
                        },
                    ),
                )
            )
        return SourceResult(source=self.name, items=items)


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))
