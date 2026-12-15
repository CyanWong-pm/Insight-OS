"""Legacy paid responses must not acquire a later discovery brief on resume."""
from __future__ import annotations

import copy
import json

import pytest

from insight_os.app import pipeline
from insight_os.app.product_brief import build_product_brief, compute_brief_source_hash
from insight_os.research.lib.llm.providers import ProviderRuntime
from test_app_pipeline import EXCERPT, callbacks, candidate, mock_research


def candidate_with_later_brief():
    value = candidate()
    value["sources"] = [{"id": "S1", "url": "https://example.com/", "title": "后来的公开介绍",
                         "excerpt": EXCERPT, "kind": "homepage", "fetched_at": "2026-11-14T10:00:00Z"}]
    value["breakdown"] = {
        "schema_version": 3, "status": "ready", "source_fingerprint": compute_brief_source_hash(value["sources"]),
        "summary": "后来生成的产品概述。[S1]", "pain_points": ["后来识别的整理资料痛点。"],
        "core_mechanism": "公开说明介绍文档输入与简报输出。", "audience": "处理研究材料的产品团队。",
        "conclusion": "建议核对引用后再决定是否使用。", "grounding": {"summary": ["S1-Q1"]},
    }
    assert build_product_brief(value) is not None
    return value


def test_legacy_paid_response_recovers_without_attaching_a_later_brief(tmp_path, monkeypatch):
    model, fetched = mock_research(monkeypatch)
    kwargs, saved = callbacks()
    job_id = "legacy-paid-before-brief-freeze"
    original = pipeline.research_product(candidate=candidate(), job_id=job_id, data_dir=tmp_path, config={}, **kwargs)
    assert model.calls == 1

    # Represent a pre-freeze checkpoint interrupted after the paid response
    # file was written, before its repaired valid text reached the checkpoint.
    legacy = copy.deepcopy(saved[-1])
    for key in ("product_brief_snapshot", "product_brief_frozen", "model_result", "research_result", "model"):
        legacy.pop(key, None)
    legacy["validation_errors"] = ["Earlier output needed a validation repair"]
    run_dir = tmp_path / "runs" / pipeline._digest(job_id)
    (run_dir / "checkpoint.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    assert (run_dir / "model-response-1.json").is_file()
    assert legacy["model_attempt_count"] == 1

    class NoNewPaidCall:
        def generate_json(self, *_args, **_kwargs):
            pytest.fail("A durable valid response should resume without a new model call")

    monkeypatch.setattr(pipeline.providers, "resolve_runtime",
                        lambda _config: (ProviderRuntime("test", "test-model", "test"), NoNewPaidCall()))
    fetches_before = list(fetched)
    kwargs["saved_checkpoint"] = legacy
    resumed = pipeline.research_product(candidate=candidate_with_later_brief(), job_id=job_id,
                                        data_dir=tmp_path, config={}, **kwargs)

    assert resumed["title"] == original["title"]
    assert resumed["body_html"] == original["body_html"]
    assert "product_brief" not in resumed["research"]
    assert saved[-1]["product_brief_frozen"] is True
    assert saved[-1]["product_brief_snapshot"] is None
    assert saved[-1]["model"]["recovered_response"] == "model-response-1.json"
    assert fetched == fetches_before
    assert model.calls == 1


@pytest.mark.parametrize("paid_marker", ["attempt_counter", "durable_response"])
def test_legacy_paid_markers_prevent_current_brief_freezing_before_resume(
    tmp_path, monkeypatch, paid_marker,
):
    job_id = "legacy-" + paid_marker
    checkpoint = {}
    if paid_marker == "attempt_counter":
        checkpoint["model_attempt_count"] = 1
    else:
        run_dir = tmp_path / "runs" / pipeline._digest(job_id)
        run_dir.mkdir(parents=True)
        (run_dir / "model-response-4.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(pipeline.providers, "resolve_runtime",
                        lambda _config: (ProviderRuntime("local", "", "local"), None))
    kwargs, saved = callbacks()
    kwargs["saved_checkpoint"] = checkpoint

    with pytest.raises(pipeline.PipelineError, match="未配置可调用"):
        pipeline.research_product(candidate=candidate_with_later_brief(), job_id=job_id,
                                  data_dir=tmp_path, config={}, **kwargs)

    assert saved[-1]["product_brief_frozen"] is True
    assert saved[-1]["product_brief_snapshot"] is None
