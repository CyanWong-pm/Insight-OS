from insight_os.research.lib.pipeline import ResearchPipeline
from insight_os.research.lib.schema import EvidenceItem, Provenance, ResearchQuery, SourceResult, utc_now


class FakeSource:
    name = "fake"

    def search(self, query: ResearchQuery) -> SourceResult:
        return SourceResult(
            source=self.name,
            items=[
                EvidenceItem(
                    title=query.topic,
                    summary="ok",
                    source=self.name,
                    score=1,
                    provenance=Provenance(source=self.name, url="https://example.com", retrieved_at=utc_now()),
                )
            ],
        )


def test_pipeline_reports_unknown_sources():
    run = ResearchPipeline({"fake": FakeSource()}).run(ResearchQuery(topic="agents", sources=["fake", "missing"]))

    assert any(result.source == "fake" and result.items for result in run.results)
    assert any(result.source == "missing" and result.error for result in run.results)
