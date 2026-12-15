from datetime import timezone

from insight_os.research.lib.schema import EvidenceItem, Provenance, ResearchQuery, ResearchRun, SourceResult, utc_now


def test_research_run_dedupes_by_source_identity():
    provenance = Provenance(source="github", url="https://github.com/a/b", retrieved_at=utc_now(), external_id="1")
    item = EvidenceItem(title="a/b", summary="repo", source="github", score=10, provenance=provenance)
    run = ResearchRun(
        query=ResearchQuery(topic="agents"),
        started_at=utc_now(),
        finished_at=utc_now(),
        results=[
            SourceResult(source="github", items=[item]),
            SourceResult(source="github", items=[item]),
        ],
    )

    assert len(run.items) == 1
    assert run.items[0].provenance.retrieved_at.tzinfo == timezone.utc


def test_provenance_date_confidence_default_is_low():
    """Vendor treats unknown dates as low confidence; this is the schema default."""
    p = Provenance(source="github", url="x", retrieved_at=utc_now())
    assert p.date_confidence == "low"
    assert "date_confidence" in p.to_dict()


def test_engagement_has_points_field():
    """HackerNews native source needs the points field on Engagement."""
    from insight_os.research.lib.schema import Engagement
    e = Engagement(points=42, num_comments=7)
    assert e.points == 42
    d = e.to_dict()
    assert d["points"] == 42
    # Unknown aliases land in points
    parsed = Engagement.from_dict({"points": 99, "comments": 5})
    assert parsed.points == 99
    assert parsed.num_comments == 5


def test_engagement_recognizes_compact_counts():
    from insight_os.research.lib.schema import Engagement
    metrics = Engagement.from_dict({"likes": "1.3k", "comments": "2,050", "views": "2万", "shares": "n/a"})
    assert (metrics.likes, metrics.num_comments, metrics.views, metrics.shares) == (1300, 2050, 20000, 0)
