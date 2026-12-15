from datetime import datetime, timezone

from insight_os.product.schema import (
    Claim,
    EvidenceRef,
    from_evidence_item,
    render_evidence_context,
    validate,
)
from insight_os.research.lib.schema import Engagement, EvidenceItem, Provenance, utc_now


def _item():
    raw = {
        "tagline": "Ask any question, get a video back",
        "description": "Generate a narrated video tutorial about almost anything.",
        "votes_count": 122,
        "comments_count": 14,
        "reviews_count": 78,
        "reviews_rating": 4.94,
        "daily_rank": 4,
        "topics": [{"name": "Productivity", "slug": "productivity"}],
        "makers": [{"name": "Per"}],
        "comments": [
            {
                "id": "c1",
                "body": "Great product.",
                "url": "https://example.com/c1",
                "user": {"username": "u"},
            }
        ],
    }
    return EvidenceItem(
        title="Scrimba Explain",
        summary="",
        source="producthunt",
        score=0.0,
        engagement=Engagement(score=122, num_comments=14),
        provenance=Provenance(
            source="producthunt",
            url="https://www.producthunt.com/posts/scrimba",
            retrieved_at=utc_now(),
            published_at=datetime.now(timezone.utc),
            external_id="123",
            date_confidence="high",
            raw=raw,
        ),
    )


def test_from_evidence_item_fills_facts():
    report = from_evidence_item(_item())

    assert report.meta["name"] == "Scrimba Explain"
    assert report.meta["external_id"] == "123"
    assert "Ask any question" in report.what_it_is
    assert report.traction["votes"] == 122
    assert report.traction["rating"] == 4.94
    # Opinion/analysis fields are left for the engine to fill.
    assert report.thesis == ""
    assert report.takeaways == []


def test_evidence_slots_are_enumerated():
    report = from_evidence_item(_item())

    slots = [ref.slot for ref in report.evidence]
    assert slots == [f"E{i}" for i in range(1, len(slots) + 1)]
    kinds = {ref.kind for ref in report.evidence}
    assert "metric" in kinds
    assert "comment" in kinds
    assert "field" in kinds


def test_render_evidence_context():
    report = from_evidence_item(_item())

    context = render_evidence_context(report)

    assert "[E1]" in context
    assert "rating = 4.94" in context


def test_validate_flags_invented_slots():
    report = from_evidence_item(_item())
    real_slot = report.evidence[0].slot

    report.takeaways = [Claim(claim="real", evidence=[EvidenceRef(slot=real_slot, kind="metric", label="")])]
    assert validate(report) == []

    report.takeaways = [Claim(claim="invented", evidence=[EvidenceRef(slot="E999", kind="metric", label="")])]
    errors = validate(report)
    assert errors and "E999" in errors[0]


def test_to_dict_round_trips():
    report = from_evidence_item(_item())
    report.thesis = "not another video tool"

    data = report.to_dict()

    assert data["meta"]["name"] == "Scrimba Explain"
    assert data["thesis"] == "not another video tool"
    assert data["traction"]["votes"] == 122
    assert isinstance(data["evidence"], list)
