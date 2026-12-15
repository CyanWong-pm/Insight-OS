"""CLI research source using the configured xAI search account."""

from __future__ import annotations

from insight_os.research.lib.config import get_research_config
from insight_os.research.lib.http import HTTPError
from insight_os.research.lib.intl import xai_x
from insight_os.research.lib.schema import ResearchQuery, SourceResult
from insight_os.research.lib.source_adapter import query_date_range, raw_items_to_result


class XSource:
    name = "x"

    def search(self, query: ResearchQuery) -> SourceResult:
        config = get_research_config()
        key = config.get("XAI_API_KEY", "").strip()
        if not key:
            return SourceResult(source=self.name, status="not_configured", error="XAI_API_KEY is required for X search")
        model = config.get("LAST30DAYS_X_MODEL") or config.get("XAI_MODEL_PIN") or "grok-4.7"
        start, end = query_date_range(query)
        try:
            response = xai_x.search_x(
                api_key=key, model=model, topic=query.topic, from_date=start, to_date=end, depth=query.depth
            )
            if response.get("error"):
                return SourceResult(source=self.name, error="xAI returned an error during X search")
            posts = xai_x.parse_x_response(response)
        except HTTPError as exc:
            if exc.status_code == 429:
                return SourceResult(source=self.name, status="rate_limited", error="xAI rate limit reached")
            return SourceResult(source=self.name, error="xAI search failed or returned unreadable results")
        except (TypeError, ValueError, AttributeError, OverflowError):
            return SourceResult(source=self.name, error="Invalid xAI search response")

        # The parser assigns local position labels such as X1. Use post URLs
        # as identities so entries from different searches cannot collide.
        for post in posts:
            post.pop("id", None)
        return raw_items_to_result(
            source=self.name, raw_items=posts, module_path=__file__, limit=query.limit, engine_name="xai"
        )
