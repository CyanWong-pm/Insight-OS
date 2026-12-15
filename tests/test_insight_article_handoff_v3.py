from __future__ import annotations

import copy
import json
import hashlib
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from insight_os.app import pipeline, prompts, exports
from insight_os.app.store import AppStore
from insight_os.app.quotations import source_passages
from test_app_pipeline import candidate, callbacks, mock_research, EXCERPT


def frozen_inputs():
    value = candidate()
    material = {
        "id": "material-frozen", "candidate_id": value["id"],
        "candidate_public": copy.deepcopy(value), "fingerprint": "frozen-material-fingerprint",
        "sources": [{"id": "S9", "title": "Frozen official page", "url": value["website"],
            "kind": "homepage", "excerpt": EXCERPT, "fetched_at": "2026-11-16T10:00:00+00:00",
            "passages": source_passages("S9", EXCERPT), "content_sha256": "source-hash"}],
    }
    reference = {"material_snapshot_id": material["id"], "source_id": "S9", "passage_id": "S9-Q1"}
    revision = {"id": "insight-frozen", "candidate_id": value["id"], "revision": 1,
        "material_snapshot_id": material["id"], "source_fingerprint": material["fingerprint"],
        "plan": {"angle": "frozen-angle", "reader_promise": "看懂审批边界", "questions": ["哪些动作需要人确认？"]},
        "blocks": [{"id": "b1", "kind": "scenario", "title": "一次任务", "body_md": "官网说明了一个研究工作流。",
                    "source_refs": [reference]}],
        "assets": [], "adopted_asset_ids": [], "gaps": [], "reading_status": "ready", "media_status": "not_needed"}
    return revision, material


def frozen_checkpoint():
    revision, material = frozen_inputs()
    return {"product_insight_frozen": True, "product_insight_snapshot": revision,
        "product_insight_material_snapshot": material, "product_insight_candidate": material["candidate_public"],
        "product_insight_revision_id": revision["id"], "material_snapshot_id": material["id"]}


def test_frozen_insight_is_research_input_without_refetching_live_candidate(tmp_path, monkeypatch):
    model, fetched = mock_research(monkeypatch)
    live_candidate = {**candidate(), "website": "https://changed.example/", "description": "New unrelated live text"}
    kwargs, saved = callbacks()
    kwargs["saved_checkpoint"] = frozen_checkpoint()
    output = pipeline.research_product(candidate=live_candidate, job_id="frozen-v3", data_dir=tmp_path, config={}, **kwargs)
    assert fetched == [], "A frozen reading snapshot should not be replaced by live pages"
    assert output["research"]["product_insight_snapshot"]["id"] == "insight-frozen"
    assert output["research"]["product_insight_material_snapshot"]["id"] == "material-frozen"
    assert output["research"]["sources"][0]["excerpt"] == EXCERPT
    assert "frozen-angle" in model.prompts[0]
    mapping = output["research"]["insight_source_map"]
    assert {"from": {"material_snapshot_id": "material-frozen", "source_id": "S9", "passage_id": "S9-Q1"},
            "article_source_id": "S1", "article_passage_id": "S1-Q1"} in mapping
    assert saved[-1]["product_insight_snapshot"] == frozen_checkpoint()["product_insight_snapshot"]


def test_foreign_frozen_material_is_rejected_before_model_or_network(tmp_path, monkeypatch):
    model, fetched = mock_research(monkeypatch)
    checkpoint = frozen_checkpoint()
    checkpoint["product_insight_material_snapshot"]["candidate_id"] = "another-product"
    kwargs, _ = callbacks()
    kwargs["saved_checkpoint"] = checkpoint
    with pytest.raises((ValueError, pipeline.PipelineError), match="快照|候选|材料"):
        pipeline.research_product(candidate=candidate(), job_id="foreign-v3", data_dir=tmp_path, config={}, **kwargs)
    assert fetched == [] and model.calls == 0


def test_frozen_resume_ignores_later_live_candidate_dates(tmp_path, monkeypatch):
    model, fetched = mock_research(monkeypatch)
    checkpoint = frozen_checkpoint()
    checkpoint["product_insight_material_snapshot"]["candidate_public"].pop("source_date", None)
    kwargs, saved = callbacks()
    kwargs["saved_checkpoint"] = checkpoint
    first = pipeline.research_product(candidate={**candidate(), "source_date": "2026-11-15"},
        job_id="frozen-date", data_dir=tmp_path, config={}, **kwargs)
    kwargs["saved_checkpoint"] = saved[-1]
    resumed = pipeline.research_product(candidate={**candidate(), "source_date": "2026-11-16"},
        job_id="frozen-date", data_dir=tmp_path, config={}, **kwargs)
    assert resumed == first
    assert fetched == [] and model.calls == 1


def test_frozen_source_attribution_reaches_article_model(tmp_path, monkeypatch):
    model, _ = mock_research(monkeypatch)
    checkpoint = frozen_checkpoint()
    checkpoint["product_insight_material_snapshot"]["sources"][0]["attribution"] = "official_statement"
    kwargs, _ = callbacks()
    kwargs["saved_checkpoint"] = checkpoint
    output = pipeline.research_product(candidate=candidate(), job_id="frozen-attribution",
        data_dir=tmp_path, config={}, **kwargs)
    assert output["research"]["sources"][0]["attribution"] == "official_statement"
    payload = json.loads(model.prompts[0].split("BEGIN_SOURCE_DATA_JSON\n")[1].split("\nEND_SOURCE_DATA_JSON")[0])
    assert payload["sources"][0]["attribution"] == "official_statement"


def test_research_prompt_distinguishes_reading_reference_from_article_evidence():
    revision, _ = frozen_inputs()
    text = prompts.research_prompt(candidate(), [{"id": "S1", "excerpt": EXCERPT}], [], product_insight=revision)
    payload = json.loads(text.split("BEGIN_SOURCE_DATA_JSON\n")[1].split("\nEND_SOURCE_DATA_JSON")[0])
    assert payload["product_insight_reference"]["revision_id"] == "insight-frozen"
    assert payload["product_insight_reference"]["angle"] == "frozen-angle"
    assert "不是独立证据" in text


def test_selected_export_contains_frozen_reading_and_material_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "render_wewrite_variant", lambda *_: False)
    store = AppStore(tmp_path)
    store.upsert_candidates([candidate()])
    job = store.create_job("research", candidate_id="one")
    claimed = store.claim_job()
    revision, material = frozen_inputs()
    output = {"title": "冻结产品洞察", "body_html": "<p>这是一份有边界的公开阅读稿。</p>", "body_md": "这是一份有边界的公开阅读稿。",
        "research": {"sources": [], "report_md": "原始研究", "product_insight_snapshot": revision,
            "product_insight_material_snapshot": material, "insight_source_map": []}}
    completed = store.complete_research(job["id"], output, expected_attempt_id=claimed["attempt_id"])
    exported = exports.export_revision(store, completed["result"]["draft_id"], 1)
    with ZipFile(tmp_path / "exports" / exported["id"] / "publication.zip") as archive:
        assert json.loads(archive.read("product-insight.json")) == revision
        assert json.loads(archive.read("material-snapshot.json")) == material
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["product_insight"]["revision_id"] == "insight-frozen"


def verified_fixture_asset(tmp_path):
    from insight_os.app.publication_media import render_diagram
    image = render_diagram({"title": "合成验收图", "nodes": [{"title": "输入", "detail": "合成材料"},
        {"title": "输出", "detail": "用于离线测试"}], "source_ids": ["S1"], "claim_ids": []}, tmp_path)
    reference = {"material_snapshot_id": "material-frozen", "source_id": "S9", "passage_id": None}
    asset = {**image, "id": "source-asset-1", "kind": "official_image", "verification_status": "verified",
        "source_refs": [reference], "origin_page_url": "https://example.com/", "origin_asset_url": "https://example.com/synthetic.png",
        "caption_zh": "合成验收素材，用于验证官方演示图注保存。", "alt_zh": "合成输入与输出图"}
    source = {key: asset[key] for key in ("origin_page_url", "origin_asset_url", "source_refs")}
    fingerprint = hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    asset["inspection"] = {"result": "accepted", "file_sha256": image["sha256"], "source_fingerprint": fingerprint}
    return asset


@pytest.mark.parametrize("video_frame", [False, True])
def test_platform_reuses_only_the_selected_verified_source_image(tmp_path, video_frame):
    from insight_os.app.publication import finish_publication
    from insight_os.app.insight_handoff import article_source_map
    from insight_os.app.source_assets import source_fingerprint
    revision, material = frozen_inputs()
    asset = verified_fixture_asset(tmp_path)
    if video_frame:
        asset.update(kind="official_demo_capture", capture_intent={"target_kind":"video_frame", "frame_fraction":0.25},
                     capture={"target_kind":"video_frame", "video_url":"https://example.com/demo.mp4",
                              "timestamp_seconds":73.2, "duration_seconds":292.8})
        asset["inspection"]["source_fingerprint"] = source_fingerprint(asset)
        asset = AppStore._public_insight(asset)
    revision.update(assets=[asset], adopted_asset_ids=[asset["id"]])
    source = {**material["sources"][0], "id": "S1", "evidence_id": "E1"}
    research = {"sources": [source], "claims": [], "limitations": [], "case_id": "synthetic-case",
        "product_insight_snapshot": revision, "product_insight_material_snapshot": material,
        "insight_source_map": article_source_map(material, [source])}
    raw = {"title": "任务边界", "summary": "公开材料说明任务边界。", "angle": "边界", "body_md": "官网说明工作流。[S1]", "claims": [], "limitations": []}
    plan = {"sections": [{"id": "s1"}], "visuals": [{"id": "v1", "type": "image", "availability": "available", "status": "ready",
        "asset_ids": [asset["id"]], "source_ids": ["S1"], "claim_ids": [], "placement": "s1"}]}
    state = {"reader": "产品人", "model_result": raw, "content_plan": plan,
        "publication_model": {"title": "任务边界", "sections": [{"id": "s1", "title": "看清流程", "body_md": "官网说明工作流。[S1]"}], "diagrams": []}}
    output = finish_publication(output={"title": raw["title"], "body_md": raw["body_md"], "research": research},
        candidate=candidate(), job_id="synthetic-article", platform="wechat", state=state, data_dir=tmp_path,
        run_dir=tmp_path, runtime=SimpleNamespace(model="unused"), client=None, progress=lambda *_: None,
        save=lambda: None, cancelled=lambda: False)
    assert asset["url"] in output["body_html"]
    assert asset["caption_zh"] in output["body_html"]
    assert output["research"]["assets"][0]["id"] == asset["id"]
    if video_frame:
        assert "演示原视频 01:13" in output["body_html"]
        assert asset["capture"]["video_url"] + "#t=73.2" in output["body_md"]


def test_source_image_review_cannot_be_reused_for_another_source(tmp_path):
    from insight_os.app.insight_handoff import adopted_article_assets, article_source_map
    revision, material = frozen_inputs()
    asset = verified_fixture_asset(tmp_path)
    revision.update(assets=[asset], adopted_asset_ids=[asset["id"]])
    research = {"product_insight_snapshot": revision, "insight_source_map": article_source_map(material, [{**material["sources"][0], "id": "S1"}])}
    assert len(adopted_article_assets(research, tmp_path)) == 1
    asset["capture"] = {"capture_method":"browser_video_frame"}
    assert adopted_article_assets(research, tmp_path) == []
    asset.pop("capture")
    asset["origin_page_url"] = "https://changed.example/"
    assert adopted_article_assets(research, tmp_path) == []
