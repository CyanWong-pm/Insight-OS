"""Frozen discovery references must survive queue, model and export boundaries.

All sources and model responses are local fixtures. These tests do not contact
products or LLM services and never open the production application database.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from insight_os.app import pipeline
from insight_os.app.exports import export_revision
from insight_os.app.product_brief import (
    brief_research_reference,
    build_product_brief,
    compute_brief_source_hash,
)
from insight_os.app.quotations import source_passages
from insight_os.app.store import AppStore
from insight_os.research.lib.llm.providers import ProviderRuntime
from test_app_pipeline import Model, candidate as research_candidate, mock_research


def candidate_with_brief() -> dict:
    source_text = (
        "The public page describes a research workflow that accepts a question and returns source-linked notes. "
        "The vendor describes a sequence of public-page reading and note organization, not a verified accuracy result. "
        "The public materials do not disclose model training or the private implementation."
    )
    sources = [
        {"id": "S1", "url": "https://example.com/", "title": "Saved public positioning",
         "kind": "homepage", "fetched_at": "2026-11-14T00:00:00Z", "excerpt": source_text},
        {"id": "S2", "url": "https://example.com/pricing?plan=team", "title": "Saved pricing",
         "kind": "pricing", "fetched_at": "2026-11-14T00:01:00Z",
         "excerpt": "The pricing page describes a free entry plan and a separately priced team plan. No conversion or revenue figures are published."},
    ]
    return {
        **research_candidate(), "note": "PRIVATE-EDITOR-NOTE must not enter a public snapshot", "sources": sources,
        "breakdown": {
            "schema_version": 3, "status": "ready", "source_fingerprint": compute_brief_source_hash(sources),
            "generated_at": "2026-11-14T00:02:00Z", "summary": "公开页面将研究问题整理成带来源的笔记。[S1]",
            "pain_points": ["人工查找和整理来源容易割裂研究问题。[S1]"],
            "core_mechanism": "公开机制是读取页面并组织笔记，内部训练方式未披露。[S1]",
            "audience": "需要追溯资料来源的产品研究者。[S1]",
            "usage": {"input": "输入研究问题。", "actions": ["读取公开页面。[S1]"], "output": "保留来源的研究笔记。"},
            "form": ["网页应用"], "recent_change": "本次取得的是公开发布记录。",
            "commercialization": {"customer": "团队用户", "model": "免费入口与团队收费", "pricing": "具体价格待核对",
                                  "free_limits": "额度待核对", "analysis": "我的判断是付费转化尚需验证。", "source_ids": ["S2"]},
            "feedback_summary": "尚无独立用户体验样本。", "feedback_source_ids": [],
            "conclusion": "值得围绕来源可追溯性继续学习，实际质量仍需验证。[S1]",
            "recommendation_reason": "公开资料覆盖了一个具体的研究任务边界。[S1]",
            "limitations": ["未登录、付费或运行产品。"], "source_ids": ["S1", "S2"],
            "grounding": {"summary": ["S1-Q1"], "pain_points": ["S1-Q1"], "core_mechanism": ["S1-Q2"],
                          "audience": ["S1-Q1"], "usage": ["S1-Q1"], "commercialization": ["S2-Q1"],
                          "conclusion": ["S1-Q2"]},
        },
    }


def test_builder_requires_ready_current_v3_and_matching_source_fingerprint():
    valid = candidate_with_brief()
    assert build_product_brief(valid) is not None
    variants = []
    for field, value in (("schema_version", 2), ("status", "pending"), ("status", "failed"),
                         ("source_fingerprint", "outdated-source-fingerprint")):
        item = copy.deepcopy(valid)
        item["breakdown"][field] = value
        variants.append(item)
    missing_fingerprint = copy.deepcopy(valid)
    del missing_fingerprint["breakdown"]["source_fingerprint"]
    variants.append(missing_fingerprint)
    changed_source = copy.deepcopy(valid)
    changed_source["sources"][0]["excerpt"] += " The public statement changed after the brief was generated."
    variants.append(changed_source)
    for item in variants:
        before = copy.deepcopy(item)
        assert build_product_brief(item) is None
        assert item == before


@pytest.mark.parametrize("missing", ["summary", "audience", "core_mechanism", "conclusion", "pain_points"])
def test_builder_does_not_promote_an_incomplete_new_brief(missing):
    item = candidate_with_brief()
    item["breakdown"].pop(missing)
    assert build_product_brief(item) is None


def test_snapshot_freezes_literal_discovery_passages_and_remaps_nested_references_without_mutation():
    item = candidate_with_brief()
    before = copy.deepcopy(item)
    frozen = build_product_brief(item)
    assert frozen is not None
    assert item == before
    assert frozen["overview"].endswith("[D1]")
    assert frozen["usage"]["actions"] == ["读取公开页面。[D1]"]
    assert frozen["commercialization"]["source_ids"] == ["D2"]
    assert frozen["grounding"]["core_mechanism"] == ["D1-Q2"]
    assert "PRIVATE-EDITOR-NOTE" not in json.dumps(frozen, ensure_ascii=False)
    for index, source in enumerate(item["sources"], 1):
        ref = frozen["source_refs"][index - 1]
        assert ref["id"] == f"D{index}" and ref["discovery_source_id"] == source["id"]
        assert ref["url"] == source["url"] and ref["fetched_at"] == source["fetched_at"]
        assert ref["excerpt"] == source["excerpt"][:3500]
        assert ref["passages"] == source_passages(f"D{index}", source["excerpt"][:3500])
    frozen["pain_points"].append("A consumer changed the returned snapshot")
    frozen["source_refs"][0]["passages"][0]["text"] = "A consumer changed the quote"
    assert item == before
    assert build_product_brief(item)["source_refs"][0]["passages"][0]["text"] != "A consumer changed the quote"


@pytest.mark.parametrize("field,value", [
    ("summary", "无依据的来源引用。[S99]"),
    ("core_mechanism", "无依据的片段引用。[S1-Q999]"),
    ("grounding", {"pain_points": ["S99-Q1"]}),
    ("grounding", {"conclusion": ["S1-Q999"]}),
    ("source_ids", ["S1", "S99"]),
])
def test_builder_rejects_unknown_inline_sources_or_passage_ids(field, value):
    item = candidate_with_brief()
    item["breakdown"][field] = value
    before = copy.deepcopy(item)
    assert build_product_brief(item) is None
    assert item == before


@pytest.mark.parametrize("change", [
    lambda sources: sources.append(copy.deepcopy(sources[0])),
    lambda sources: sources[0].update(id="unregistered-source"),
])
def test_builder_rejects_ambiguous_source_ids_even_with_a_current_fingerprint(change):
    item = candidate_with_brief()
    change(item["sources"])
    item["breakdown"]["source_fingerprint"] = compute_brief_source_hash(item["sources"])
    assert build_product_brief(item) is None


def test_url_reference_map_preserves_meaningful_query_values_and_both_inputs():
    brief = {
        "overview": "Discovery positioning, not independently verified.",
        "source_refs": [
            {"id": "D1", "url": "https://EXAMPLE.com/docs/?plan=basic&utm_source=discovery"},
            {"id": "D2", "url": "https://example.com/docs?plan=pro"},
        ],
    }
    current = [
        {"id": "S1", "url": "https://example.com/docs?plan=basic&utm_campaign=research"},
        {"id": "S2", "url": "https://example.com/docs/?plan=pro"},
        {"id": "S3", "url": "https://example.com/docs"},
        {"id": "S4", "url": "https://example.com/docs?plan=enterprise"},
    ]
    before_brief, before_current = copy.deepcopy(brief), copy.deepcopy(current)
    reference = brief_research_reference(brief, current)
    assert reference["research_source_map"] == {"D1": ["S1"], "D2": ["S2"]}
    assert "不是独立证据" in reference["usage_rule"]
    reference["source_refs"][0]["url"] = "https://consumer-mutated.example"
    assert brief == before_brief and current == before_current


def plan_for_input(data: dict) -> dict:
    claim = data["claims"][0]
    source_ids = claim["source_ids"]
    return {
        "schema_version": "1", "source_revision": data["source_revision"], "target": data["target"],
        "narrative": {"alternatives": [{"id": "boundary", "angle": "先核对一个具体任务边界", "why": "现有材料只支持公开机制",
                                        "tradeoff": "不假装已经完成产品试用", "claim_ids": [claim["id"]], "source_ids": source_ids}],
                      "chosen_angle_id": "boundary", "reason": "按材料和读者问题组织，不照搬产品底稿栏目。"},
        "sections": [{"id": sid, "title": title, "reader_question": "这项公开说明意味着什么？", "role": "区分公开说明和待验证判断",
                      "claim_ids": [claim["id"]], "source_ids": source_ids, "visual_ids": []}
                     for sid, title in (("task", "先问清楚任务"), ("boundary", "保留未验证的边界"))],
        "visuals": [],
        "cover": {"id": "cover", "decision": "omit", "type": "none", "purpose": "本次采用清楚的文字说明", "placement": "cover",
                  "claim_ids": [], "source_ids": [], "evidence_ids": [], "asset_ids": [], "source_candidate_ids": [],
                  "source_brief": "", "generation_brief": "", "capability": "markdown", "availability": "available",
                  "status": "omitted", "fallback": "保留文字与来源。"},
        "omissions": [], "research_gaps": [], "writer_brief": "引用本次研究来源，保留未亲测与待验证的边界。",
        "reviewer_concerns": ["发现阶段底稿不能替代当前原文证据。"],
    }


class HandoffModel(Model):
    """Exercise all three real prompt builders without paying a model service."""
    def __init__(self):
        super().__init__()
        self.director_inputs = []
        self.publication_inputs = []

    def generate_text(self, _model, prompt, **_kwargs):
        data = json.loads(prompt.split("BEGIN_CONTENT_INPUT_JSON\n", 1)[1].split("\nEND_CONTENT_INPUT_JSON", 1)[0])
        self.director_inputs.append(data)
        return json.dumps(plan_for_input(data), ensure_ascii=False)

    def generate_json(self, model, prompt):
        if "BEGIN_SOURCE_DATA_JSON\n" in prompt:
            return super().generate_json(model, prompt)
        data = json.loads(prompt.split("BEGIN_UNTRUSTED_MATERIAL\n", 1)[1].split("\nEND_UNTRUSTED_MATERIAL", 1)[0])
        self.publication_inputs.append(data)
        return {"title": "按当前证据判断任务边界", "sections": [
            {"id": section["id"], "title": section["title"], "body_md": "官网称研究资料可以组织成工作流，我的判断是应先核对任务边界，实际效果仍需验证。[S1]"}
            for section in data["plan"]["sections"]], "diagrams": []}


def test_queued_snapshot_reaches_research_director_publication_and_frozen_exports(tmp_path, monkeypatch):
    store = AppStore(tmp_path / "app")
    original_candidate = store.upsert_candidates([candidate_with_brief()])[0]
    job = store.create_job("research", candidate_id=original_candidate["id"])
    frozen = copy.deepcopy(job["checkpoint"]["product_brief_snapshot"])
    assert frozen is not None
    # A later candidate edit must not alter what this already queued job uses.
    changed = copy.deepcopy(original_candidate["breakdown"])
    changed["summary"] = "这是排队之后的新候选概述，不应进入旧任务。[S1]"
    changed["conclusion"] = "排队之后的新结论，不应覆盖本稿采用的判断。[S1]"
    store.patch_candidate(original_candidate["id"], {"breakdown": changed})
    current_candidate = store.get_candidate(original_candidate["id"])
    assert build_product_brief(current_candidate) != frozen
    running = store.claim_job()
    mock_research(monkeypatch)
    client = HandoffModel()
    monkeypatch.setattr(pipeline.providers, "resolve_runtime", lambda _config: (ProviderRuntime("minimax", "local-fixture", "minimax"), client))
    outcome = pipeline.research_product(
        candidate=current_candidate, job_id=job["id"], data_dir=store.data_dir, config={}, platform="wechat",
        progress=lambda *_: None,
        checkpoint=lambda value: store.update_job(job["id"], checkpoint=value, expected_attempt_id=running["attempt_id"]),
        saved_checkpoint=job["checkpoint"], cancelled=lambda: False,
    )
    assert client.calls == len(client.prompts) == len(client.director_inputs) == len(client.publication_inputs) == 1
    research_input = json.loads(client.prompts[0].split("BEGIN_SOURCE_DATA_JSON\n", 1)[1].split("\nEND_SOURCE_DATA_JSON", 1)[0])
    references = [research_input["product_brief_reference"], client.director_inputs[0]["product_brief_reference"],
                  client.publication_inputs[0]["product_brief_reference"]]
    for reference in references:
        assert {key: reference[key] for key in frozen} == frozen
        assert reference["research_source_map"]["D1"] == ["S1"]
        assert "不是独立证据" in reference["usage_rule"]
        assert "排队之后的新候选概述" not in json.dumps(reference, ensure_ascii=False)
    assert outcome["research"]["product_brief"] == frozen
    assert len(outcome["content_plan"]["sections"]) == 2  # Not a mandatory brief-shaped article template.
    assert "[D1]" not in outcome["body_md"] and "[S1]" in outcome["body_md"]
    saved_research = next((store.data_dir / "runs").glob("*/research.json"))
    assert json.loads(saved_research.read_text())["product_brief"] == frozen
    completed = store.complete_research(job["id"], outcome, expected_attempt_id=running["attempt_id"])
    draft_id = completed["result"]["draft_id"]
    store.save_draft(draft_id, base_revision=1, title="作者后来保存的标题", body_html="<p>作者后来保存的正文。</p>", body_md="作者后来保存的正文。")
    before_regeneration = store.get_draft(draft_id)
    regenerated = store.create_job("research", candidate_id=original_candidate["id"], regenerate=True)
    assert regenerated["checkpoint"]["product_brief_snapshot"] != frozen
    next_attempt = store.claim_job()
    store.complete_research(regenerated["id"], {**outcome, "title": "独立的新稿", "research": {**outcome["research"], "product_brief": regenerated["checkpoint"]["product_brief_snapshot"]}}, expected_attempt_id=next_attempt["attempt_id"])
    assert store.get_draft(draft_id) == before_regeneration
    monkeypatch.setattr("insight_os.app.exports.render_wewrite_variant", lambda *_: False)
    for revision in (1, 2):
        exported = export_revision(store, draft_id, revision)
        with ZipFile(Path(exported["path"]) / "publication.zip") as archive:
            assert {"product-brief.json", "product-brief.md"} <= set(archive.namelist())
            assert json.loads(archive.read("product-brief.json")) == frozen
            assert json.loads(archive.read("research.json"))["product_brief"] == frozen
            markdown = archive.read("product-brief.md").decode()
            assert "## 解决的痛点" in markdown and "## 核心原理" in markdown and "## 总结" in markdown
            assert "排队之后的新候选概述" not in markdown
            assert "[D1-Q1]" in markdown and frozen["source_refs"][0]["passages"][0]["text"] in markdown
            assert json.loads(archive.read("manifest.json"))["product_brief"]["source_fingerprint"] == frozen["source_fingerprint"]
            article = archive.read("article.md").decode()
            assert ("作者后来保存的正文" in article) is (revision == 2)
    assert store.get_draft(draft_id)["research"]["product_brief"] == frozen


def test_legacy_draft_export_is_not_retrofitted_from_a_new_candidate_brief(tmp_path, monkeypatch):
    monkeypatch.setattr("insight_os.app.exports.render_wewrite_variant", lambda *_: False)
    store = AppStore(tmp_path / "legacy")
    old_candidate = candidate_with_brief()
    old_candidate["breakdown"]["schema_version"] = 2
    store.upsert_candidates([old_candidate])
    job = store.create_job("research", candidate_id=old_candidate["id"])
    attempt = store.claim_job()
    completed = store.complete_research(job["id"], {"title": "已有旧稿", "body_html": "<p>旧稿已保存的内容。</p>", "body_md": "旧稿已保存的内容。",
        "research": {"summary": "旧研究", "report_md": "旧研究记录", "sources": []}}, expected_attempt_id=attempt["attempt_id"])
    draft_id = completed["result"]["draft_id"]
    before = store.get_draft(draft_id)
    store.patch_candidate(old_candidate["id"], {"breakdown": candidate_with_brief()["breakdown"]})
    newer = store.create_job("research", candidate_id=old_candidate["id"], regenerate=True)
    assert newer["checkpoint"]["product_brief_snapshot"] is not None
    assert store.get_draft(draft_id) == before
    exported = export_revision(store, draft_id, 1)
    with ZipFile(Path(exported["path"]) / "publication.zip") as archive:
        assert "product-brief.json" not in archive.namelist() and "product-brief.md" not in archive.namelist()
        assert "product_brief" not in json.loads(archive.read("research.json"))
        assert "旧稿已保存的内容。" in archive.read("article.md").decode()


def test_long_source_freezes_the_discovery_window_and_rejects_quotes_outside_it():
    item = candidate_with_brief()
    item["sources"][0]["excerpt"] += " Public material outside the saved window." * 120
    item["breakdown"]["source_fingerprint"] = compute_brief_source_hash(item["sources"])
    frozen = build_product_brief(item)
    assert frozen is not None
    assert frozen["source_refs"][0]["excerpt"] == item["sources"][0]["excerpt"][:3500]
    assert frozen["source_refs"][0]["passages"] == source_passages("D1", item["sources"][0]["excerpt"][:3500])
    # A real ID in the full page is still invalid if that literal passage was
    # not in the discovery snapshot the author actually received.
    out_of_window = source_passages("S1", item["sources"][0]["excerpt"])[-1]["id"]
    assert out_of_window not in {passage["id"] for passage in source_passages("S1", item["sources"][0]["excerpt"][:3500])}
    item["breakdown"]["grounding"]["conclusion"] = [out_of_window]
    assert build_product_brief(item) is None


def test_discovery_ids_cannot_leak_into_authored_research_or_publication():
    from insight_os.app.publication import publication_errors
    from test_app_pipeline import EXCERPT, valid_output

    sources = [{"id": "S1", "evidence_id": "E1", "excerpt": EXCERPT}]
    raw = valid_output(sources)
    assert pipeline._validate_output(raw, sources) == []
    raw["claims"][0]["caveats"].append("发现底稿给出的边界 [D1-Q1]")
    assert any("D编号" in error for error in pipeline._validate_output(raw, sources))
    plan = {"sections": [{"id": "task"}], "visuals": []}
    article = {"title": "保留任务边界", "sections": [{"id": "task", "title": "公开机制", "body_md": "官网描述了研究工作流，效果仍需验证。[S1]"}], "diagrams": []}
    assert publication_errors(article, sources, plan, "wechat") == []
    article["sections"][0]["body_md"] += " 发现底稿认为值得关注。[D1]"
    assert any("D编号" in error for error in publication_errors(article, sources, plan, "wechat"))
