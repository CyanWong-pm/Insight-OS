from pathlib import Path

from insight_os.research.lib.config import LAST_RUN_DIR
from insight_os.research.lib.vendor_runner import (
    _log_vendor_failure,
    items_from_payload,
    resolve_engine_python,
    search_vendor_source,
)
from insight_os.research.lib.schema import ResearchQuery
def test_vendor_payload_normalizes_items():
    items = items_from_payload(
        {
            "weibo": [
                {
                    "source": "weibo",
                    "title": "topic",
                    "summary": "summary",
                    "url": "https://weibo.com/1",
                    "score": 2,
                    "id": "1",
                    "author": "alice",
                }
            ]
        },
        "weibo",
        "last30days-cn",
        Path("/tmp/fake.py"),
    )

    assert len(items) == 1
    assert items[0].source == "weibo"
    assert items[0].provenance.external_id == "1"


def test_vendor_payload_extracts_source_arrays():
    items = items_from_payload(
        {
            "xiaohongshu": [
                {
                    "title": "AI 产品",
                    "desc": "讨论 AI 产品",
                    "url": "https://xiaohongshu.com/explore/1",
                    "engagement": {"likes": 10, "collects": 2},
                }
            ]
        },
        "xiaohongshu",
        "last30days-cn",
        Path("/tmp/fake.py"),
    )

    assert len(items) == 1
    assert items[0].source == "xiaohongshu"
    assert items[0].engagement.likes == 10


def test_vendor_payload_extracts_items_by_source():
    items = items_from_payload(
        {
            "items_by_source": {
                "reddit": [
                    {
                        "item_id": "r1",
                        "source": "reddit",
                        "title": "Agent discussion",
                        "body": "Useful field report",
                        "url": "https://reddit.com/r/LocalLLaMA/1",
                        "published_at": "2026-06-01T00:00:00+00:00",
                        "relevance_hint": 0.8,
                        "local_rank_score": 72.5,
                    }
                ]
            }
        },
        "reddit",
        "last30days",
        Path("/tmp/fake.py"),
    )

    assert len(items) == 1
    assert items[0].source == "reddit"
    assert items[0].summary == "Useful field report"
    assert items[0].provenance.external_id == "r1"


def test_vendor_payload_extracts_ranked_candidate_source_items():
    items = items_from_payload(
        {
            "ranked_candidates": [
                {
                    "candidate_id": "c1",
                    "source": "reddit",
                    "source_items": [
                        {
                            "item_id": "hn1",
                            "source": "hackernews",
                            "title": "HN item",
                            "body": "HN body",
                            "url": "https://news.ycombinator.com/item?id=1",
                        }
                    ],
                }
            ]
        },
        "hackernews",
        "last30days",
        Path("/tmp/fake.py"),
    )

    assert len(items) == 1
    assert items[0].source == "hackernews"
    assert items[0].provenance.external_id == "hn1"


def test_vendor_payload_accepts_web_grounding_alias():
    items = items_from_payload(
        {
            "items_by_source": {
                "grounding": [
                    {
                        "item_id": "g1",
                        "source": "grounding",
                        "title": "Web result",
                        "body": "Grounded web evidence",
                        "url": "https://example.com",
                    }
                ]
            }
        },
        "web",
        "last30days",
        Path("/tmp/fake.py"),
    )

    assert len(items) == 1
    assert items[0].source == "web"
    assert items[0].provenance.external_id == "g1"
    assert items[0].provenance.raw["payload"]["_vendor"]["source"] == "grounding"


def test_external_engine_python_resolves_compatible_interpreter():
    assert resolve_engine_python()


def test_cn_engine_extracts_top_level_source_list():
    """CN engine Report.to_dict() emits per-source top-level keys
    (weibo/xiaohongshu/...), not items_by_source. Verify our CN adapter path."""
    items = items_from_payload(
        {
            "weibo": [
                {
                    "text": "测试",
                    "date": "2026-06-10",
                    "engagement": {"reposts": 5, "comments": 1, "likes": 10},
                    "relevance": 0.7,
                }
            ]
        },
        "weibo",
        "last30days-cn",
        Path("/tmp/fake.py"),
    )

    assert len(items) == 1
    assert items[0].source == "weibo"
    assert items[0].title == "测试"


def test_cn_engine_xhs_alias_resolves_to_xiaohongshu_key():
    items = items_from_payload(
        {
            "xiaohongshu": [
                {
                    "id": "XHS1",
                    "title": "AI 产品",
                    "desc": "讨论 AI 产品",
                    "url": "https://xiaohongshu.com/explore/1",
                    "engagement": {"likes": 10, "collects": 2},
                    "relevance_hint": 0.6,
                }
            ]
        },
        "xhs",
        "last30days-cn",
        Path("/tmp/fake.py"),
    )

    assert len(items) == 1
    assert items[0].source == "xhs"
    assert items[0].provenance.external_id == "XHS1"
    assert items[0].engagement.likes == 10


def test_vendor_json_failure_returns_error_not_fake_item(tmp_path, monkeypatch):
    """When the vendor subprocess returns non-JSON stdout, we must surface it
    as SourceResult.error and not construct a synthetic 'report' item."""
    # Redirect LAST_RUN_DIR to a temp dir so the failure log doesn't pollute
    # the user's real config dir.
    import insight_os.research.lib.vendor_runner as vr

    monkeypatch.setattr(vr, "LAST_RUN_DIR", tmp_path)

    # Build a fake engine pointing at a script that prints non-JSON.
    fake_script = tmp_path / "fake_vendor.py"
    fake_script.write_text("print('not json at all')\n", encoding="utf-8")
    fake_engine = type("E", (), {"name": "fake", "script_path": fake_script})()

    result = search_vendor_source(fake_engine, "reddit", ResearchQuery(topic="x", days=7, limit=5))

    assert result.items == []
    assert result.error
    assert "invalid JSON" in result.error

    # The failure log was written.
    logs = list(tmp_path.glob("fake_reddit_*.log"))
    assert logs, "expected a failure log under LAST_RUN_DIR"
    body = logs[0].read_text(encoding="utf-8")
    assert "not json at all" in body


def test_normalize_prefers_vendor_relevance_hint_field():
    """Vendor normalizes the field to relevance_hint; we must read it first."""
    items = items_from_payload(
        {
            "items_by_source": {
                "reddit": [
                    {
                        "item_id": "r1",
                        "source": "reddit",
                        "title": "t",
                        "body": "b",
                        "url": "https://reddit.com/r/foo/1",
                        "relevance_hint": 0.42,
                        "relevance": 0.99,  # raw leftover; should NOT win
                    }
                ]
            }
        },
        "reddit",
        "last30days",
        Path("/tmp/fake.py"),
    )

    assert len(items) == 1
    assert abs(items[0].relevance - 0.42) < 1e-6


def test_normalize_preserves_date_confidence_high():
    items = items_from_payload(
        {
            "items_by_source": {
                "reddit": [
                    {
                        "item_id": "r1",
                        "source": "reddit",
                        "title": "t",
                        "body": "b",
                        "url": "https://reddit.com/r/foo/1",
                        "published_at": "2026-06-01",
                        "date_confidence": "high",
                        "relevance_hint": 0.5,
                    }
                ]
            }
        },
        "reddit",
        "last30days",
        Path("/tmp/fake.py"),
    )

    assert items[0].provenance.date_confidence == "high"


def test_log_vendor_failure_is_best_effort(tmp_path):
    """A failure log must be created, but any I/O error must not raise."""
    import insight_os.research.lib.vendor_runner as vr

    monkeypatch_target = vr.LAST_RUN_DIR
    # Set LAST_RUN_DIR to a writable tmp dir.
    vr.LAST_RUN_DIR = tmp_path
    try:
        _log_vendor_failure("intl", "reddit", "stdout-bytes", "stderr-bytes", ValueError("bad json"))
    finally:
        vr.LAST_RUN_DIR = monkeypatch_target
    logs = list(tmp_path.glob("intl_reddit_*.log"))
    assert logs
    body = logs[0].read_text(encoding="utf-8")
    assert "stdout-bytes" in body and "stderr-bytes" in body and "bad json" in body
