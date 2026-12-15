from datetime import datetime, timezone

from insight_os.product.analyze import analyze_item, build_prompt, sanitize
from insight_os.product.schema import Claim, EvidenceRef, from_evidence_item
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
        "comments": [{"id": "c1", "body": "Great product.", "url": "https://example.com/c1", "user": {"username": "u"}}],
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


class FakeClient:
    name = "fake"

    def __init__(self, data):
        self._data = data
        self.captured_prompt = None
        self.captured_model = None

    def generate_json(self, model, prompt, **kwargs):
        self.captured_model = model
        self.captured_prompt = prompt
        return self._data


def test_analyze_item_falls_back_to_facts_only_without_provider():
    report = analyze_item(_item(), config={})

    assert report.thesis == ""
    assert report.takeaways == []
    assert report.traction["votes"] == 122
    assert report.evidence  # fact layer still filled


def test_analyze_item_applies_llm_output():
    real_slot = from_evidence_item(_item()).evidence[0].slot
    client = FakeClient(
        {
            "thesis": "not another video tool",
            "what_it_is_zh": "一个把提问变成讲解视频的工具",
            "target_user": "developers learning a new concept",
            "traction_read": "word-of-mouth product, not viral",
            "takeaways": [{"claim": "focus on speed", "evidence": [real_slot]}],
            "contrarian": {"claim": "moat is education, not the model", "evidence": [real_slot]},
            "risk": "hard to replicate",
            "who_should_read": "product people",
            "action_items": ["pick one word and own it"],
        }
    )

    report = analyze_item(_item(), client=client, model="m")

    assert report.thesis == "not another video tool"
    assert report.what_it_is_zh == "一个把提问变成讲解视频的工具"
    assert report.target_user == "developers learning a new concept"
    assert report.takeaways[0].claim == "focus on speed"
    assert report.takeaways[0].evidence[0].slot == real_slot
    assert report.contrarian.claim == "moat is education, not the model"
    assert report.action_items == ["pick one word and own it"]
    assert client.captured_model == "m"
    assert "[E1]" in client.captured_prompt


def test_analyze_item_never_raises_on_llm_error():
    class Boom(FakeClient):
        def generate_json(self, model, prompt, **kwargs):
            raise RuntimeError("boom")

    report = analyze_item(_item(), client=Boom({}), model="m")

    assert report.thesis == ""
    assert report.traction["votes"] == 122


def test_sanitize_strips_invented_slots():
    report = from_evidence_item(_item())
    real = report.evidence[0].slot
    report.takeaways = [
        Claim(
            claim="x",
            evidence=[
                EvidenceRef(slot=real, kind="metric", label=""),
                EvidenceRef(slot="E999", kind="metric", label=""),
            ],
        )
    ]

    sanitize(report)

    assert [ref.slot for ref in report.takeaways[0].evidence] == [real]


def test_build_prompt_contains_evidence_context():
    report = from_evidence_item(_item())

    prompt = build_prompt(report)

    assert "【证据】" in prompt
    assert "rating = 4.94" in prompt
