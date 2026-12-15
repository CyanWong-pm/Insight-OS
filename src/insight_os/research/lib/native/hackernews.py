from __future__ import annotations

import urllib.parse
from datetime import datetime, timezone

from insight_os.research.lib.http import get_json
from insight_os.research.lib.normalize import infer_date_confidence, parse_datetime
from insight_os.research.lib.schema import (
    Engagement,
    EvidenceItem,
    Provenance,
    ResearchQuery,
    SourceResult,
    utc_now,
)


class HackerNewsSource:
    name = "hackernews"

    def search(self, query: ResearchQuery) -> SourceResult:
        # HN Algolia search endpoint (keyless). Vendor uses numericFilters to bound
        # results to the lookback window and to filter trivial stories.
        now_ts = int(datetime.now(timezone.utc).timestamp())
        from_ts = now_ts - query.days * 86400
        params = {
            "query": query.topic,
            "tags": "story",
            "numericFilters": f"created_at_i>{from_ts},created_at_i<{now_ts}",
            "hitsPerPage": str(max(query.limit * 3, query.limit)),
        }
        url = "https://hn.algolia.com/api/v1/search?" + urllib.parse.urlencode(params)

        data = get_json(url, headers={"User-Agent": "Insight-OS/0.1"})
        retrieved_at = utc_now()
        items: list[EvidenceItem] = []
        for hit in data.get("hits", []):
            object_id = hit.get("objectID")
            title = (hit.get("title") or hit.get("story_title") or "Hacker News story").strip()
            url_field = hit.get("url") or (f"https://news.ycombinator.com/item?id={object_id}" if object_id else "")
            hn_url = f"https://news.ycombinator.com/item?id={object_id}" if object_id else ""
            author = hit.get("author") or None
            published = _parse_unix(hit.get("created_at_i"))
            points = _as_int(hit.get("points"))
            num_comments = _as_int(hit.get("num_comments"))
            if points is not None and points <= 2:
                continue
            items.append(
                EvidenceItem(
                    title=title,
                    summary=hn_url,
                    source=self.name,
                    score=0.0,  # rescore_item 计算最终分
                    tags=[],
                    engagement=Engagement(
                        points=points,
                        num_comments=num_comments,
                    ),
                    relevance=0.7,
                    provenance=Provenance(
                        source=self.name,
                        url=url_field,
                        retrieved_at=retrieved_at,
                        published_at=published,
                        external_id=object_id,
                        author=author,
                        date_confidence=infer_date_confidence(published),
                        raw={
                            "hn_url": hn_url,
                            "points": points,
                            "num_comments": num_comments,
                            "story_text": hit.get("story_text"),
                        },
                    ),
                )
            )
            if len(items) >= query.limit:
                break
        return SourceResult(source=self.name, items=items)


def _parse_unix(value: object) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None


def _as_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
