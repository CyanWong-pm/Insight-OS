from __future__ import annotations

from typing import Protocol

from insight_os.research.lib.schema import ResearchQuery, SourceResult


class ResearchSource(Protocol):
    name: str

    def search(self, query: ResearchQuery) -> SourceResult:
        """Search a source and return normalized evidence."""
