import json
from datetime import datetime
from pathlib import Path

import pytest

from insight_os.research.lib.config import ensure_config_template
from insight_os.research.lib.diagnostics import diagnose_source
from insight_os.research.lib.pipeline import ResearchPipeline
from insight_os.research.lib.postprocess import postprocess_results
from insight_os.research.lib.render import render_markdown
from insight_os.research.lib.schema import ResearchQuery, ResearchRun, SourceResult, utc_now
from insight_os.research.lib.source_adapter import raw_items_to_result
from insight_os.research.lib.store import build_run_record


@pytest.mark.parametrize("items", [
    [],
    [{"id": "1", "title": "笔记", "url": "https://www.xiaohongshu.com/explore/1", "content_kind": "search_card"}],
    [{"id": "2", "title": "笔记", "url": "https://www.xiaohongshu.com/explore/2", "content_kind": "detail", "desc": "正文"}],
])
@pytest.mark.parametrize("cache_hit", [True, False])
def test_record_retains_original_source_fetch_time(tmp_path, monkeypatch, items, cache_hit):
    fetched = datetime.fromisoformat("2026-01-02T14:00:00+08:00")
    expected = "2026-01-02T06:00:00+00:00"

    class Snapshot:
        name = "xiaohongshu"

        def search(self, _query):
            return raw_items_to_result(
                source=self.name, raw_items=items, module_path=__file__,
                cache_hit=cache_hit, fetched_at=fetched,
            )

    calls = []
    def unexpected_request(*args, **kwargs):
        calls.append(1)
        raise AssertionError("Snapshotting attempted to fetch a second copy of a note")
    monkeypatch.setattr("insight_os.research.lib.snapshot._read_url_bytes", unexpected_request)
    monkeypatch.setenv("INSIGHT_OS_SNAPSHOT_DIR", str(tmp_path))
    run = ResearchPipeline({"xiaohongshu": Snapshot()}).run(ResearchQuery("产品", sources=["xiaohongshu"]))
    record = build_run_record(run)
    result = record["results"][0]
    assert result["cache_hit"] is cache_hit and result["fetched_at"] == expected
    assert result["status"] == ("ok" if items else "empty")
    if items:
        assert result["items"][0]["provenance"]["retrieved_at"] == expected
        assert record["items"][0]["provenance"]["retrieved_at"] == expected
        ref = record["items"][0]["provenance"]["raw"]["snapshot"]
        snapshot = json.loads(Path(ref["path"]).read_text())
        assert snapshot["fetched_at"] == expected
        assert snapshot["metadata"]["content_kind"] == items[0]["content_kind"]
        assert snapshot["status"] == ("ok" if items[0]["content_kind"] == "detail" else "partial")
    assert not calls
    assert (f"cached from {expected}" in render_markdown(run)) is cache_hit


def test_legacy_and_invalid_source_timestamps():
    assert SourceResult("legacy").to_dict()["cache_hit"] is False
    assert SourceResult("legacy").to_dict()["fetched_at"] is None
    with pytest.raises(ValueError, match="retrieval time"):
        raw_items_to_result(source="xiaohongshu", raw_items=[], module_path=__file__, cache_hit=True)
    with pytest.raises(ValueError, match="time zone"):
        raw_items_to_result(source="xiaohongshu", raw_items=[], module_path=__file__, fetched_at=datetime(2026, 1, 1))


def test_source_status_survives_normalization_postprocess_json_and_markdown():
    warning = "笔记详情没有读取成功"
    result = raw_items_to_result(
        source="xiaohongshu",
        raw_items=[{"title": "笔记", "url": "https://www.xiaohongshu.com/explore/1"}],
        module_path=__file__, error=warning, status="partial",
    )
    empty = SourceResult("weibo")
    failed = SourceResult("douyin", error="重新授权", status="login_required")
    assert SourceResult("legacy", error="请求失败").status == "failed"
    processed = postprocess_results([result, empty, failed], 30)
    now = utc_now()
    run = ResearchRun(ResearchQuery("测试"), now, now, processed)
    assert [r["status"] for r in run.to_dict()["results"]] == ["partial", "empty", "login_required"]
    assert run.results[0].error == warning and len(run.items) == 1
    assert "douyin (login_required)" in render_markdown(run)


@pytest.mark.parametrize(("source", "configured", "missing"), [
    ("douyin", {"DOUYIN_API_KEY": "local-only-example"}, "TIKHUB_API_KEY"),
    ("xiaohongshu", {}, "XIAOHONGSHU_API_BASE"),
])
def test_offline_diagnostics_differentiate_configuration_and_online_check(source, configured, missing):
    diagnostic = diagnose_source(source, object(), configured)
    assert diagnostic.status == "degraded"
    assert diagnostic.missing_config == [missing]
    assert "local-only-example" not in str(diagnostic.to_dict())
    diagnostic = diagnose_source(source, object(), {missing: "local-only-example"})
    assert diagnostic.status == "ok"
    assert "not been checked" in diagnostic.message


def test_config_template_leaves_mcp_and_vendor_opt_in(tmp_path):
    config = ensure_config_template(tmp_path / "research.env").read_text()
    assert "XIAOHONGSHU_API_BASE=" in config.splitlines()
    assert "TIKHUB_API_KEY=" in config.splitlines()
    assert not any(line.startswith("DOUYIN_API_KEY=") for line in config.splitlines())
