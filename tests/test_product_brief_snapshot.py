"""Pure persistence tests; the public brief builder is a separate domain unit."""
from __future__ import annotations

import copy
import json
import sys
from types import SimpleNamespace

import pytest

from insight_os.app.store import AppStore


def brief(label="Original public positioning"):
    return {"schema_version": 3, "product_name": "Alpha", "summary": label,
            "mechanism": {"input": "A public input", "output": "A public output"},
            "sources": [{"id": "S1", "url": "https://alpha.example/docs", "kind": "docs"}]}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    calls = []

    def build(candidate):
        calls.append(copy.deepcopy(candidate))
        # Builder validation/provenance is tested in its own module. This
        # fixture isolates persistence of its dict-or-None return contract.
        return copy.deepcopy(candidate.get("test_public_brief"))

    monkeypatch.setitem(sys.modules, "insight_os.app.product_brief", SimpleNamespace(build_product_brief=build))
    store = AppStore(tmp_path / "app")
    store.upsert_candidates([{"id": "alpha", "name": "Alpha", "website": "https://alpha.example", "test_public_brief": brief(), "note": "Private personal note"}])
    return store, calls


def generated(snapshot):
    return {"title": "A preserved article", "body_html": "<p>Generated public article.</p>", "body_md": "Generated public article.",
            "research": {"summary": "Public research", "sources": [], "product_brief": copy.deepcopy(snapshot)}}


def test_new_queued_research_freezes_public_brief_before_processing_and_candidate_changes(setup):
    store, calls = setup
    job = store.create_job("research", candidate_id="alpha")
    expected = {"product_brief_snapshot": brief(), "product_brief_frozen": True,
                "product_insight_snapshot": None, "product_insight_material_snapshot": None,
                "product_insight_candidate": None, "product_insight_frozen": True,
                "product_insight_revision_id": None, "material_snapshot_id": None, "adopted_asset_ids": []}
    assert job["status"] == "queued" and job["attempt_number"] == 0
    assert job["checkpoint"] == expected
    assert len(calls) == 1
    assert "Private personal note" not in json.dumps(job["checkpoint"])
    store.patch_candidate("alpha", {"test_public_brief": brief("Patched public positioning"), "note": "New private note"})
    assert store.get_job(job["id"])["checkpoint"] == expected
    store.upsert_candidates([{"id": "alpha", "name": "Alpha recollected", "website": "https://alpha.example", "test_public_brief": brief("Recollected positioning")}])
    assert store.get_job(job["id"])["checkpoint"] == expected
    assert AppStore(store.data_dir).get_job(job["id"])["checkpoint"] == expected


def test_deduped_research_never_rebuilds_brief_but_new_platform_uses_current_snapshot(setup):
    store, calls = setup
    first = store.create_job("research", candidate_id="alpha", request_key="first")
    store.patch_candidate("alpha", {"test_public_brief": brief("Later public positioning")})
    assert store.create_job("research", candidate_id="alpha")["id"] == first["id"]
    assert store.create_job("research", candidate_id="alpha", regenerate=True, request_key="joined-click")["id"] == first["id"]
    assert len(calls) == 1
    attempt = store.claim_job()
    store.complete_research(first["id"], generated(first["checkpoint"]["product_brief_snapshot"]), expected_attempt_id=attempt["attempt_id"])
    assert store.create_job("research", candidate_id="alpha", regenerate=True, request_key="joined-click")["id"] == first["id"]
    assert store.create_job("research", candidate_id="alpha")["id"] == first["id"]
    assert len(calls) == 1
    other_platform = store.create_job("research", candidate_id="alpha", options={"platform": "xiaohongshu"})
    assert other_platform["id"] != first["id"]
    assert other_platform["checkpoint"]["product_brief_snapshot"] == brief("Later public positioning")
    assert len(calls) == 2


def test_retry_and_restart_keep_frozen_snapshot_and_stale_attempt_cannot_replace_it(setup):
    store, _ = setup
    job = store.create_job("research", candidate_id="alpha")
    initial = copy.deepcopy(job["checkpoint"])
    old = store.claim_job()
    store.patch_candidate("alpha", {"test_public_brief": brief("Changed after attempt started")})
    store.cancel_job(job["id"])
    store.retry_job(job["id"])
    assert store.get_job(job["id"])["checkpoint"] == initial
    new = store.claim_job()
    store.update_job(job["id"], checkpoint={"product_brief_snapshot": brief("Stale overwrite")}, expected_attempt_id=old["attempt_id"])
    assert store.get_job(job["id"])["checkpoint"] == initial
    assert new["attempt_id"] != old["attempt_id"]
    reopened = AppStore(store.data_dir)
    assert reopened.recover_jobs() == 1
    assert reopened.get_job(job["id"])["checkpoint"] == initial
    assert reopened.get_job(job["id"])["attempt_id"] is None


def test_new_brief_snapshot_does_not_modify_a_previously_edited_draft_or_research(setup):
    store, _ = setup
    original = store.create_job("research", candidate_id="alpha")
    attempt = store.claim_job()
    completed = store.complete_research(original["id"], generated(brief()), expected_attempt_id=attempt["attempt_id"])
    draft_id = completed["result"]["draft_id"]
    store.save_draft(draft_id, base_revision=1, title="Author's saved title", body_html="<p>Author's durable edits.</p>", body_md="Author's durable edits.")
    before = store.get_draft(draft_id)
    store.patch_candidate("alpha", {"test_public_brief": brief("New analysis after recollection")})
    regenerated = store.create_job("research", candidate_id="alpha", regenerate=True)
    assert regenerated["checkpoint"]["product_brief_snapshot"] == brief("New analysis after recollection")
    assert store.get_draft(draft_id) == before
    next_attempt = store.claim_job()
    store.complete_research(regenerated["id"], generated(regenerated["checkpoint"]["product_brief_snapshot"]), expected_attempt_id=next_attempt["attempt_id"])
    assert store.get_draft(draft_id) == before
    assert store.get_draft(draft_id)["research"]["product_brief"] == brief()
    assert len(store.list_drafts()) == 2


@pytest.mark.parametrize("breakdown", [{"schema_version": 2, "status": "ready"}, {"status": "unknown"}])
def test_builder_declined_v2_or_unknown_brief_stays_frozen_as_none(setup, breakdown):
    store, _ = setup
    store.patch_candidate("alpha", {"test_public_brief": None, "breakdown": breakdown})
    job = store.create_job("research", candidate_id="alpha")
    expected = {"product_brief_snapshot": None, "product_brief_frozen": True,
                "product_insight_snapshot": None, "product_insight_material_snapshot": None,
                "product_insight_candidate": None, "product_insight_frozen": True,
                "product_insight_revision_id": None, "material_snapshot_id": None, "adopted_asset_ids": []}
    assert job["checkpoint"] == expected
    store.patch_candidate("alpha", {"test_public_brief": brief("Now known")})
    store.cancel_job(job["id"])
    assert store.retry_job(job["id"])["checkpoint"] == expected


def test_nonresearch_jobs_do_not_build_or_snapshot_brief(setup):
    store, calls = setup
    collect = store.create_job("collect")
    translate = store.create_job("translate_feedback", candidate_id="alpha", regenerate=True)
    assert collect["checkpoint"] == translate["checkpoint"] == {}
    assert calls == [] and store.list_drafts() == []
