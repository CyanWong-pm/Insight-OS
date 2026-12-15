from __future__ import annotations

from insight_os.research.lib.schema import ResearchQuery, SourceResult
from insight_os.research.lib.vendor_runner import VendorEngine, search_vendor_source


class VendorSource:
    def __init__(self, name: str, engine: VendorEngine) -> None:
        self.name = name
        self.engine = engine

    def search(self, query: ResearchQuery) -> SourceResult:
        return search_vendor_source(self.engine, self.name, query)
