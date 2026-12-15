from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from insight_os.app.content_director import (
    ContentPlanError, build_prompt, generate_content_plan, load_draft_snapshot,
    normalize_content_plan, validate_content_plan, write_plan_bundle,
)


def snapshot():
    return {
        "source_revision": {"draft_id": "draft-one", "revision": 4, "sha256": "a" * 64},
        "product_name": "Example", "title": "Existing title", "body_md": "A sourced draft [S1].",
        "sources": [{"id": "S1", "evidence_id": "E1", "url": "https://example.com/pricing", "excerpt": "$20 monthly"}],
        "claims": [{"id": "C1", "text": "Vendor lists $20 monthly.", "source_ids": ["S1"], "evidence_ids": ["E1"]}],
        "limitations": ["No hands-on test"], "known_assets": [],
        "source_candidates": [{"id": "source:S1", "source_id": "S1", "url": "https://example.com/pricing", "kind": "page", "status": "not_inspected"}],
        "capabilities": {"markdown": {"available": True}, "diagram_generation": {"available": False}, "image_generation": {"available": False}},
    }


TARGET = {"platform": "wechat", "reader": "Product owners", "goal": "Decide whether the pricing fits a small pilot"}


def visual(identifier="V1", **changes):
    value = {"id": identifier, "type": "none", "purpose": "Exact price reads best in text", "placement": "price",
             "claim_ids": ["C1"], "source_ids": ["S1"], "evidence_ids": ["E1"], "asset_ids": [], "source_candidate_ids": [],
             "source_brief": "", "generation_brief": "", "capability": "markdown", "availability": "available",
             "status": "omitted", "fallback": "Keep the sourced price in text"}
    return {**value, **changes}


def plan():
    return {
        "schema_version": "1", "source_revision": snapshot()["source_revision"], "target": TARGET,
        "narrative": {"alternatives": [{"id": "price", "angle": "A narrow pricing update", "why": "The reader needs an exact budget fact",
                                        "tradeoff": "Does not attempt an unsupported product review", "claim_ids": ["C1"], "source_ids": ["S1"]}],
                      "chosen_angle_id": "price", "reason": "The task and available evidence are narrow"},
        "sections": [{"id": "price", "title": "What the price means", "reader_question": "Can I budget a pilot?",
                      "role": "Explain the sourced price and its boundary", "claim_ids": ["C1"], "source_ids": ["S1"], "visual_ids": ["V1"]}],
        "visuals": [visual()],
        "cover": {**visual("cover", placement="cover"), "decision": "omit"},
        "omissions": [{"topic": "Product performance", "reason": "No experiment evidence", "source_ids": []}],
        "research_gaps": [], "writer_brief": "State the vendor price, date it, and preserve the absence of hands-on evidence.",
        "reviewer_concerns": ["Check that the vendor statement is not presented as a tested result"],
    }


def test_narrow_text_plan_needs_no_fake_angle_or_image():
    assert validate_content_plan(plan(), snapshot(), TARGET) == []
    prompt = build_prompt(snapshot(), TARGET, "CUSTOM DIRECTOR POLICY")
    assert "CUSTOM DIRECTOR POLICY" in prompt
    assert "BEGIN_CONTENT_INPUT_JSON" in prompt
    assert "source:S1" in prompt
    assert "Do not treat source candidates as inspected or ready assets" in prompt


@pytest.mark.parametrize("change, expected", [
    (lambda p: p["source_revision"].update(revision=3), "source_revision"),
    (lambda p: p["target"].update(goal=""), "target"),
    (lambda p: p["narrative"].update(chosen_angle_id="invented"), "chosen_angle_id"),
    (lambda p: p["sections"][0].update(claim_ids=["C99"]), "unknown claim"),
    (lambda p: p["visuals"][0].update(source_ids=["S99"]), "unknown source"),
    (lambda p: p["visuals"][0].update(evidence_ids=["E99"]), "unknown evidence"),
    (lambda p: p["visuals"][0].update(asset_ids=["A99"]), "unknown asset"),
    (lambda p: p["visuals"][0].update(source_candidate_ids=["candidate99"]), "unknown source candidate"),
    (lambda p: p["visuals"][0].update(capability="codex-imagegen"), "unknown capability"),
    (lambda p: p["visuals"][0].update(placement="missing"), "placement"),
    (lambda p: p["sections"][0].update(visual_ids=[]), "not linked"),
])
def test_crossrefs_and_source_revision_are_validated(change, expected):
    value = copy.deepcopy(plan())
    change(value)
    assert any(expected in error for error in validate_content_plan(value, snapshot(), TARGET))


def test_diagram_brief_remains_unavailable_and_pending():
    value = plan()
    value["visuals"][0] = visual(type="diagram", capability="diagram_generation", availability="unavailable", status="deferred",
                                    generation_brief="Show vendor price -> pilot cost; label this as an illustration.")
    assert validate_content_plan(value, snapshot(), TARGET) == []
    value["visuals"][0].update(availability="available", status="ready")
    errors = validate_content_plan(value, snapshot(), TARGET)
    assert any("availability" in error for error in errors)
    assert any("ready" in error for error in errors)


def test_boolean_availability_normalizes_semantically_without_hiding_mismatch():
    value = plan()
    value["visuals"][0]["availability"] = True
    value["cover"]["availability"] = True
    normalized = normalize_content_plan(value)
    assert normalized["visuals"][0]["availability"] == "available"
    assert value["visuals"][0]["availability"] is True
    assert validate_content_plan(normalized, snapshot(), TARGET) == []
    value["visuals"][0]["availability"] = False
    wrong = normalize_content_plan(value)
    assert wrong["visuals"][0]["availability"] == "unavailable"
    assert any("availability" in error for error in validate_content_plan(wrong, snapshot(), TARGET))
    boolean_plan = plan()
    boolean_plan["visuals"][0]["availability"] = True
    boolean_plan["cover"]["availability"] = True
    client = Model([json.dumps(boolean_plan)])
    assert generate_content_plan(snapshot(), TARGET, client, "test", "POLICY") == plan()
    assert client.calls == 1


def test_missing_cover_decision_normalizes_only_unambiguous_states():
    value = plan()
    value["cover"].pop("decision")
    normalized = normalize_content_plan(value)
    assert normalized["cover"]["decision"] == "omit"
    assert "decision" not in value["cover"]
    assert validate_content_plan(normalized, snapshot(), TARGET) == []
    deferred = plan()
    deferred["cover"].update(type="diagram", status="deferred", capability="diagram_generation", availability="unavailable",
                              generation_brief="A labeled mechanism illustration")
    deferred["cover"].pop("decision")
    normalized = normalize_content_plan(deferred)
    assert normalized["cover"]["decision"] == "defer"
    assert validate_content_plan(normalized, snapshot(), TARGET) == []
    value["cover"]["decision"] = "use"
    contradictory = normalize_content_plan(value)
    assert contradictory["cover"]["decision"] == "use"
    assert any("used cover" in error for error in validate_content_plan(contradictory, snapshot(), TARGET))
    value["cover"]["decision"] = ""
    assert normalize_content_plan(value)["cover"]["decision"] == ""


def test_source_candidate_cannot_be_promoted_to_ready_image():
    value = plan()
    value["visuals"][0] = visual(type="image", source_candidate_ids=["source:S1"], source_brief="Inspect pricing-page image",
                                    status="ready")
    assert any("ready" in error for error in validate_content_plan(value, snapshot(), TARGET))


def test_known_but_unrelated_sources_cannot_support_visual_or_section():
    source = snapshot()
    source["sources"].append({"id": "S2", "evidence_id": "E2", "url": "https://other.example", "excerpt": "Unrelated product"})
    source["claims"].append({"id": "C2", "source_ids": ["S2"], "evidence_ids": ["E2"]})
    source["source_candidates"].append({"id": "source:S2", "source_id": "S2", "status": "not_inspected"})
    value = plan()
    value["sections"][0]["source_ids"] = ["S2"]
    value["visuals"][0].update(evidence_ids=["E2"], source_candidate_ids=["source:S2"])
    errors = validate_content_plan(value, source, TARGET)
    assert any("sections[0]: claim sources" in error for error in errors)
    assert any("evidence does not belong" in error for error in errors)
    assert any("candidate source" in error for error in errors)
    source["claims"][0]["source_ids"] = ["S1", "S2"]
    value = plan()
    assert validate_content_plan(value, source, TARGET) == []


def test_plan_binds_frozen_claim_sources_without_changing_raw_or_claims():
    source = snapshot()
    source["sources"].append({"id": "S2", "evidence_id": "E2", "url": "https://example.com/", "excerpt": "Vendor homepage"})
    value = plan()
    value["sections"][0]["source_ids"] = ["S2"]
    value["visuals"][0].update(source_ids=["S2"], evidence_ids=["E2"])
    original = copy.deepcopy(value)
    assert any("claim sources" in error for error in validate_content_plan(value, source, TARGET))
    normalized = normalize_content_plan(value, source)
    assert normalized["sections"][0]["source_ids"] == ["S2", "S1"]
    assert normalized["visuals"][0]["source_ids"] == ["S2", "S1"]
    assert normalized["visuals"][0]["evidence_ids"] == ["E2"]
    assert normalized["sections"][0]["claim_ids"] == ["C1"]
    assert normalized["source_link_repairs"] == [
        {"path": "sections[0]", "claim_id": "C1", "added_source_ids": ["S1"]},
        {"path": "visuals[0]", "claim_id": "C1", "added_source_ids": ["S1"]},
    ]
    assert value == original
    assert validate_content_plan(normalized, source, TARGET) == []
    assert normalize_content_plan(normalized, source) == normalized


def test_claim_source_binding_never_hides_unknown_ids_or_snapshot_changes():
    source = snapshot()
    value = plan()
    value["sections"][0].update(source_ids=["S99"], claim_ids=["C1", "C99"])
    value["source_revision"]["revision"] = 99
    value["visuals"][0]["evidence_ids"] = ["E99"]
    normalized = normalize_content_plan(value, source)
    errors = validate_content_plan(normalized, source, TARGET)
    assert any("unknown source S99" in error for error in errors)
    assert any("unknown claim C99" in error for error in errors)
    assert any("unknown evidence E99" in error for error in errors)
    assert any("source_revision" in error for error in errors)


def test_claim_link_repair_metadata_cannot_invent_a_binding():
    value = plan()
    value["source_link_repairs"] = [
        {"path": "sections[0]", "claim_id": "C1", "added_source_ids": ["S99"]},
        {"path": "invented", "claim_id": "C1", "added_source_ids": ["S1"]},
        {"path": "sections[0]", "claim_id": "C99", "added_source_ids": ["S1"]},
        "not a binding record",
    ]
    normalized = normalize_content_plan(value, snapshot())
    assert "source_link_repairs" not in normalized
    assert validate_content_plan(normalized, snapshot(), TARGET) == []


def test_generation_binds_existing_claim_sources_before_spending_a_repair_call():
    source = snapshot()
    source["sources"].append({"id": "S2", "evidence_id": "E2", "url": "https://example.com/", "excerpt": "Vendor homepage"})
    value = plan()
    value["sections"][0]["source_ids"] = ["S2"]
    client = Model([json.dumps(value)])
    generated = generate_content_plan(source, TARGET, client, "test", "POLICY")
    assert client.calls == 1
    assert generated["sections"][0]["source_ids"] == ["S2", "S1"]
    prompt = build_prompt(source, TARGET, "POLICY")
    payload = json.loads(prompt.split("BEGIN_CONTENT_INPUT_JSON\n")[1].split("\nEND_CONTENT_INPUT_JSON")[0])
    assert payload["claim_source_links"] == {"C1": ["S1"]}


def test_ready_image_requires_both_available_and_verified_input_asset():
    source = snapshot()
    source["capabilities"]["image_reuse"] = {"available": True}
    source["known_assets"] = [{"id": "A1", "source_id": "S1", "available": False, "verified": True}]
    value = plan()
    value["visuals"][0] = visual(type="image", asset_ids=["A1"], capability="image_reuse", source_brief="Use the stored source image", status="ready")
    assert any("ready" in error for error in validate_content_plan(value, source, TARGET))
    source["known_assets"][0]["available"] = True
    assert validate_content_plan(value, source, TARGET) == []


def test_markdown_availability_does_not_imply_a_diagram_renderer():
    value = plan()
    value["visuals"][0] = visual(type="diagram", generation_brief="A planned workflow", status="planned")
    assert any("capability does not support" in error for error in validate_content_plan(value, snapshot(), TARGET))


@pytest.mark.parametrize("change", [
    lambda p: p["visuals"][0].update(type=[]),
    lambda p: p["visuals"][0].update(capability={}),
    lambda p: p["visuals"][0].update(asset_ids=[{}]),
    lambda p: p["visuals"][0].update(evidence_ids=[{}]),
    lambda p: p["sections"][0].update(visual_ids=None),
])
def test_malformed_model_fields_are_errors_not_validator_crashes(change):
    value = plan()
    change(value)
    assert validate_content_plan(value, snapshot(), TARGET)


def test_no_fixed_section_or_visual_count():
    value = plan()
    value["visuals"] = [visual(f"V{i}", type="diagram", generation_brief=f"Explain relation {i} with sourced labels",
                                 capability="diagram_generation", availability="unavailable", status="planned") for i in range(7)]
    value["sections"][0]["visual_ids"] = [item["id"] for item in value["visuals"]]
    assert validate_content_plan(value, snapshot(), TARGET) == []
    value["visuals"] = []
    value["sections"][0]["visual_ids"] = []
    assert validate_content_plan(value, snapshot(), TARGET) == []


def test_omitted_cover_can_name_unavailable_image_tool_without_executing_it():
    value = plan()
    value["cover"].update(capability="image_generation", availability="unavailable")
    assert validate_content_plan(value, snapshot(), TARGET) == []
    value["cover"].update(type="diagram", status="planned", decision="use", generation_brief="机制示意")
    assert any("capability does not support" in e for e in validate_content_plan(value, snapshot(), TARGET))


class Model:
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.calls = 0

    def generate_text(self, model, prompt, **kwargs):
        self.calls += 1
        return next(self.outputs)


def test_one_repair_is_bounded_and_pure_generation_never_writes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    client = Model(["invalid JSON", json.dumps(plan())])
    result = generate_content_plan(snapshot(), TARGET, client, "test", "POLICY")
    assert result == plan()
    assert client.calls == 2
    assert list(tmp_path.iterdir()) == []
    failed = Model(["invalid", "still invalid", json.dumps(plan())])
    with pytest.raises(ContentPlanError, match="validation"):
        generate_content_plan(snapshot(), TARGET, failed, "test", "POLICY")
    assert failed.calls == 2


def test_bundle_is_immutable_and_removes_known_secrets_from_traces(tmp_path):
    p = plan()
    p["writer_brief"] += " private-test-key"
    client = Model([json.dumps(p), json.dumps(plan())])
    first = write_plan_bundle(snapshot(), TARGET, client, "test", "POLICY private-test-key", tmp_path,
                              secrets=["private-test-key"], provider="test")
    first_bytes = {path.name: path.read_bytes() for path in first.iterdir()}
    second = write_plan_bundle(snapshot(), TARGET, client, "test", "POLICY", tmp_path, provider="test")
    assert first != second
    assert first_bytes == {path.name: path.read_bytes() for path in first.iterdir()}
    assert all(b"private-test-key" not in data for data in first_bytes.values())
    manifest = json.loads((first / "manifest.json").read_text())
    assert manifest["status"] == "planned"
    assert manifest["generated_assets"] == 0
    assert (first / "plan.md").is_file()


def test_request_error_preserves_prompt_without_retry_or_error_body(tmp_path):
    class FailedModel:
        calls = 0

        def generate_text(self, *args, **kwargs):
            self.calls += 1
            raise RuntimeError("Bearer private-test-key provider body")

    client = FailedModel()
    with pytest.raises(ContentPlanError, match="preserved traces"):
        write_plan_bundle(snapshot(), TARGET, client, "test", "POLICY", tmp_path, secrets=["private-test-key"])
    assert client.calls == 1
    bundle = next(tmp_path.iterdir())
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["status"] == "model_request_failed" and manifest["model_responses"] == 0
    assert (bundle / "prompt-1.txt").is_file()
    assert not (bundle / "plan.json").exists()
    assert all("private-test-key" not in file.read_text() for file in bundle.iterdir())


def test_cli_rejects_output_symlink_before_model_call(tmp_path, monkeypatch, capsys):
    from insight_os.app import content_director, runtime
    from insight_os.research.lib.llm import providers

    project = tmp_path / "project"
    data = project / ".insight/app"
    data.mkdir(parents=True)
    external = tmp_path / "external"
    external.mkdir()
    (data / "content-plans").symlink_to(external, target_is_directory=True)
    skill = project / "skills/content-director/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("POLICY")
    client = Model([])
    monkeypatch.setattr(content_director, "load_draft_snapshot", lambda *args: snapshot())
    monkeypatch.setattr(runtime, "prepare_runtime", lambda root: data)
    monkeypatch.setattr(runtime, "get_runtime_config", lambda root: {"reader": "Product owners"})
    monkeypatch.setattr(providers, "resolve_runtime", lambda config: (SimpleNamespace(model="test", provider="test"), client))
    spec = importlib.util.spec_from_file_location("plan_content_cli", Path(__file__).resolve().parents[1] / "scripts/plan_content.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main(["--project-root", str(project), "--draft-id", "draft-one"]) == 1
    assert "inside project app data" in capsys.readouterr().err
    assert client.calls == 0 and list(external.iterdir()) == []


def test_readonly_sqlite_pins_requested_revision_without_changing_draft(tmp_path):
    data = tmp_path / ".insight/app"
    data.mkdir(parents=True)
    database = data / "app.sqlite3"
    draft = {"id": "draft-one", "current_revision": 4, "title": "User v4", "body_md": "v4", "research": {
        "sources": snapshot()["sources"], "claims": snapshot()["claims"], "limitations": ["No trial"]}}
    v3 = {"revision": 3, "title": "v3", "body_md": "older", "body_html": "<p>older</p>"}
    v4 = {"revision": 4, "title": "User v4", "body_md": "v4", "body_html": "<p>v4</p>"}
    with sqlite3.connect(database) as db:
        db.executescript("CREATE TABLE drafts(id TEXT PRIMARY KEY,payload TEXT); CREATE TABLE revisions(draft_id TEXT,revision INT,payload TEXT);")
        db.execute("INSERT INTO drafts VALUES(?,?)", (draft["id"], json.dumps(draft)))
        db.executemany("INSERT INTO revisions VALUES(?,?,?)", [(draft["id"], item["revision"], json.dumps(item)) for item in (v3, v4)])
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    old = load_draft_snapshot(tmp_path, "draft-one", revision=3)
    current = load_draft_snapshot(tmp_path, "draft-one")
    assert old["source_revision"]["revision"] == 3 and old["body_md"] == "older"
    assert current["title"] == "User v4" and current["source_revision"]["revision"] == 4
    assert old["source_revision"]["sha256"] != current["source_revision"]["sha256"]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    with pytest.raises(ContentPlanError, match="revision"):
        load_draft_snapshot(tmp_path, "draft-one", revision=99)
