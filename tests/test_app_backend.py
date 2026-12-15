from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from insight_os.app.api import create_app
from insight_os.app.exports import canonical_content, export_revision, registered_export_file
from insight_os.app.store import AppStore, ConflictError
from insight_os.app.worker import AppWorker


@pytest.fixture
def store(tmp_path):
    return AppStore(tmp_path / ".insight" / "app")


def candidate(store, name="Alpha"):
    return store.upsert_candidates([{"id": name.lower(), "name": name, "website": f"https://{name.lower()}.example/", "source_date": "2026-11-13"}])[0]


def research_result(body="<p>Original <strong>fact</strong> <a href=\"https://alpha.example/\">[S1]</a>.</p>"):
    html, md = canonical_content(body)
    return {"title": "An evidence-based draft", "body_html": html, "body_md": md,
            "research": {"summary": "Verified public documentation", "angle": "Tradeoffs", "report_md": "# Research\n\nPublic evidence, no hands-on trial.",
                         "sources": [{"id": "S1", "url": "https://alpha.example/", "title": "Official documentation", "excerpt": "A documented claim", "kind": "official", "fetched_at": "2026-11-13"}],
                         "limitations": ["No hands-on trial"]}}


def drafted(store):
    item = candidate(store)
    job = store.create_job("research", candidate_id=item["id"])
    store.claim_job()
    completed = store.complete_research(job["id"], research_result())
    return store.get_draft(completed["result"]["draft_id"])


def test_recollection_preserves_personal_state_and_identity(store):
    item = candidate(store)
    store.patch_candidate(item["id"], {"read": True, "disposition": "later", "note": "Keep this"})
    store.create_job("research", candidate_id=item["id"])
    updated = store.upsert_candidates([{"id": "new-feed-id", "name": "Alpha renamed", "website": "https://alpha.example/?ref=new", "source_date": "2026-11-14"}])[0]
    assert updated["id"] == item["id"]
    assert updated["name"] == "Alpha renamed"
    assert updated["read"] and updated["selected"]
    assert updated["disposition"] == "later" and updated["note"] == "Keep this"
    assert AppStore(store.data_dir).list_candidates() == [updated]


def test_recollection_preserves_corrected_website_and_supplemental_links(store):
    item = candidate(store)
    store.patch_candidate(item["id"], {"website": "https://docs.alpha.example/overview", "source_urls": ["https://alpha.example/blog"]})
    recollected = candidate(store)
    assert recollected["website"] == "https://docs.alpha.example/overview"
    assert recollected["source_urls"] == ["https://alpha.example/blog"]


def test_concurrent_research_and_collection_are_idempotent(store):
    item = candidate(store)
    with ThreadPoolExecutor(max_workers=6) as executor:
        jobs = list(executor.map(lambda _: store.create_job("research", candidate_id=item["id"]), range(12)))
    assert len({job["id"] for job in jobs}) == 1
    assert len({store.create_job("collect")["id"] for _ in range(3)}) == 1
    store.claim_job()
    complete = store.complete_research(jobs[0]["id"], research_result())
    assert store.create_job("research", candidate_id=item["id"])["id"] == complete["id"]
    regenerated = store.create_job("research", candidate_id=item["id"], regenerate=True, request_key="button-click")
    assert regenerated["id"] != complete["id"]
    assert store.create_job("research", candidate_id=item["id"], regenerate=True, request_key="button-click")["id"] == regenerated["id"]
    beta = candidate(store, "Beta")
    store.create_job("research", candidate_id=beta["id"])
    store.create_job("research", candidate_id=item["id"])
    assert store.get_candidate(item["id"])["selected"] is True
    assert store.get_candidate(beta["id"])["selected"] is False


def test_save_conflict_and_restore_keep_every_revision(store):
    draft = drafted(store)
    new_html, new_md = canonical_content("<p>Author edited.</p>")
    saved = store.save_draft(draft["id"], base_revision=1, title="Changed", body_html=new_html, body_md=new_md)
    with pytest.raises(ConflictError) as failure:
        store.save_draft(draft["id"], base_revision=1, title="Stale tab", body_html="<p>Stale</p>", body_md="Stale")
    assert failure.value.current_revision == 2
    restored = store.restore_draft(draft["id"], revision=1, base_revision=2)
    assert restored["current_revision"] == 3
    assert restored["body_html"] == draft["body_html"]
    assert len(restored["revisions"]) == 3
    assert store.get_revision(draft["id"], 2)["body_html"] == saved["body_html"]
    assert restored["revisions"][0]["reason"] == "restored:1"


def test_regenerate_request_key_stays_idempotent_when_joining_an_active_job(store):
    item = candidate(store)
    first = store.create_job("research", candidate_id=item["id"], request_key="original-click")
    duplicate = store.create_job("research", candidate_id=item["id"], regenerate=True, request_key="second-click")
    assert duplicate["id"] == first["id"]
    store.claim_job()
    store.complete_research(first["id"], research_result())
    retried_request = store.create_job("research", candidate_id=item["id"], regenerate=True, request_key="second-click")
    assert retried_request["id"] == first["id"]
    assert len(store.list_jobs()) == 1


def test_actual_process_exit_resumes_saved_checkpoint(tmp_path, monkeypatch):
    data_dir = tmp_path / "state"
    script = """
import os, sys
from pathlib import Path
from insight_os.app.store import AppStore
store = AppStore(Path(sys.argv[1]))
store.upsert_candidates([{'id':'alpha','name':'Alpha','website':'https://alpha.example'}])
job = store.create_job('research', candidate_id='alpha')
attempt = store.claim_job()
store.update_job(job['id'], phase='reading', message='Read official page', checkpoint={'pages': ['official.html'], 'phase':'reading'}, expected_attempt_id=attempt['attempt_id'])
os._exit(0)
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    subprocess.run([sys.executable, "-c", script, str(data_dir)], check=True, env=env)
    restarted = AppStore(data_dir)
    job = restarted.list_jobs()[0]
    assert job["status"] == "running"
    old_attempt_id = job["attempt_id"]
    assert restarted.recover_jobs() == 1
    assert restarted.get_job(job["id"])["attempt_id"] is None
    observed = []

    def research(**kwargs):
        observed.append(kwargs["saved_checkpoint"])
        return research_result()

    monkeypatch.setitem(sys.modules, "insight_os.app.pipeline", SimpleNamespace(research_product=research))
    assert AppWorker(restarted, lambda: {}).run_once()
    resumed = restarted.get_job(job["id"])
    assert resumed["status"] == "completed"
    assert resumed["attempt_number"] == 2 and resumed["attempt_id"] != old_attempt_id
    assert observed == [{"pages": ["official.html"], "phase": "reading"}]
    assert any(event["phase"] == "resuming" for event in resumed["events"])
    assert len(restarted.list_drafts()) == 1


def test_collection_failure_keeps_candidates_and_retry_checkpoint(store, monkeypatch):
    old = candidate(store)
    job = store.create_job("collect")
    attempts = []

    def collect(**kwargs):
        attempts.append(kwargs["saved_checkpoint"])
        kwargs["progress"]("fetching", "Authorization Bearer private-token")
        kwargs["checkpoint"]({"fetched": ["page-1"]})
        if len(attempts) == 1:
            raise RuntimeError("Provider rejected private-token")
        return {"candidates": [{"id": "beta", "name": "Beta", "website": "https://beta.example"}], "source_status": {"provider": "producthunt"}}

    monkeypatch.setattr("insight_os.app.pipeline.collect_products", collect)
    worker = AppWorker(store, lambda: {"OPENAI_API_KEY": "private-token"})
    assert worker.run_once()
    failed = store.get_job(job["id"])
    assert failed["status"] == "failed" and "private-token" not in json.dumps(failed)
    assert store.get_candidate(old["id"])["name"] == "Alpha"
    assert store.state("source_status")["status"] == "failed"
    assert store.retry_job(job["id"])["status"] == "queued"
    assert worker.run_once()
    assert attempts == [{}, {"fetched": ["page-1"]}]
    assert store.get_job(job["id"])["status"] == "completed"
    assert store.state("source_status")["last_success_at"]


def test_new_collection_moves_old_products_to_history_and_failure_marks_stale_source(store):
    old = store.upsert_candidates([{"id": "alpha", "name": "Alpha", "website": "https://alpha.example", "recommended": True, "source_date": None}])[0]
    store.patch_candidate(old["id"], {"disposition": "later"})
    job = store.create_job("collect")
    store.claim_job()
    store.complete_collect(job["id"], {"candidates": [{"id": "beta", "name": "Beta", "website": "https://beta.example", "recommended": True}],
                                           "source_status": {"producthunt": {"status": "ok", "snapshot_id": "batch-2", "last_success_at": "2026-11-13"}}})
    assert store.get_candidate(old["id"])["current_batch"] is False
    assert store.get_candidate(old["id"])["recommended"] is False
    assert store.get_candidate(old["id"])["disposition"] == "later"
    assert store.get_candidate("beta")["current_batch"] is True
    assert len(store.list_candidates()) == 2
    children = [entry for entry in store.list_jobs() if entry['kind'] == 'product_insight']
    assert not children
    retry_collect = store.create_job("collect")
    store.claim_job()
    store.fail_job(retry_collect["id"], "Network unavailable")
    status = store.state("source_status")
    assert status["status"] == status["producthunt"]["status"] == "failed"
    assert status["last_success_at"] == "2026-11-13"
    assert status["snapshot_id"] == "batch-2"


def test_retry_reads_corrected_candidate_links(store, monkeypatch):
    item = candidate(store)
    job = store.create_job("research", candidate_id=item["id"])
    store.claim_job()
    store.fail_job(job["id"], "Add a usable public page")
    store.patch_candidate(item["id"], {"website": "https://docs.alpha.example/overview", "source_urls": ["https://alpha.example/blog"]})
    store.retry_job(job["id"])
    observed = []

    def research(**kwargs):
        observed.append(kwargs["candidate"])
        return research_result()

    monkeypatch.setitem(sys.modules, "insight_os.app.pipeline", SimpleNamespace(research_product=research))
    AppWorker(store, lambda: {}).run_once()
    assert observed[0]["website"] == "https://docs.alpha.example/overview"
    assert observed[0]["source_urls"] == ["https://alpha.example/blog"]


def test_cancelled_pipeline_cannot_write_a_draft(store, monkeypatch):
    item = candidate(store)
    job = store.create_job("research", candidate_id=item["id"])

    def research(**kwargs):
        kwargs["checkpoint"]({"pages": ["read.html"]})
        store.cancel_job(job["id"])
        assert kwargs["cancelled"]()
        return research_result()

    monkeypatch.setitem(sys.modules, "insight_os.app.pipeline", SimpleNamespace(research_product=research))
    assert AppWorker(store, lambda: {}).run_once()
    assert store.get_job(job["id"])["status"] == "cancelled"
    assert not store.list_drafts()
    assert store.retry_job(job["id"])["checkpoint"] == {"pages": ["read.html"]}


@pytest.mark.parametrize("kind", ["research", "collect"])
@pytest.mark.parametrize("old_outcome", ["success", "failure"])
def test_inflight_cancel_retry_latches_old_attempt_and_resumes_once(store, monkeypatch, kind, old_outcome):
    item = candidate(store)
    job = store.create_job(kind, candidate_id=item["id"] if kind == "research" else None)
    calls = []
    cancellation_observations = []
    checkpoint = {"pages": ["official-before-cancel.html"], "stage": "read"}

    def process(**kwargs):
        calls.append(kwargs["saved_checkpoint"])
        if len(calls) == 1:
            kwargs["checkpoint"](checkpoint)
            store.cancel_job(job["id"])
            queued = store.retry_job(job["id"])
            assert queued["status"] == "queued"
            # The old invocation must stay cancelled even though its job ID
            # now names a queued retry. All later callbacks are stale.
            cancellation_observations.append(kwargs["cancelled"]())
            kwargs["progress"]("stale", "Old invocation still returning")
            kwargs["checkpoint"]({"stale": "must not replace durable checkpoint"})
            if old_outcome == "failure":
                raise RuntimeError("Old invocation failed after retry was queued")
            if kind == "research":
                return research_result("<p>Cancelled invocation result</p>")
            return {"candidates": [{"id": "stale", "name": "Stale", "website": "https://stale.example"}], "source_status": {}}
        cancellation_observations.append(kwargs["cancelled"]())
        if kind == "research":
            return research_result("<p>New invocation result</p>")
        return {"candidates": [{"id": "fresh", "name": "Fresh", "website": "https://fresh.example"}], "source_status": {}}

    monkeypatch.setitem(sys.modules, "insight_os.app.pipeline", SimpleNamespace(research_product=process, collect_products=process))
    assert AppWorker(store, lambda: {}).run_once()
    waiting = store.get_job(job["id"])
    assert waiting["status"] == "queued" and waiting["error"] is None
    assert cancellation_observations == [True]
    assert waiting["checkpoint"] == checkpoint
    assert waiting["attempt_id"] is None and waiting["attempt_number"] == 1
    assert not any(event["phase"] == "stale" for event in waiting["events"])
    assert store.list_drafts() == []
    assert {entry["id"] for entry in store.list_candidates()} == {item["id"]}
    assert store.state("source_status") is None

    # Reopening the persistent queue between attempts retains the same good
    # checkpoint and produces exactly one result from the second invocation.
    restarted = AppStore(store.data_dir)
    worker = AppWorker(restarted, lambda: {})
    assert worker.run_once()
    if kind == 'collect':
        children = [entry for entry in restarted.list_jobs() if entry['kind'] == 'product_insight']
        assert not children
    assert worker.run_once() is False
    completed = restarted.get_job(job["id"])
    assert completed["status"] == "completed" and completed["attempt_number"] == 2
    assert calls == [job["checkpoint"], checkpoint]
    assert cancellation_observations == [True, False]
    assert sum(event["phase"] == "completed" for event in completed["events"]) == 1
    if kind == "research":
        assert len(restarted.list_drafts()) == 1
        assert "New invocation result" in restarted.get_draft(completed["result"]["draft_id"])["body_html"]
    else:
        assert {entry["id"] for entry in restarted.list_candidates()} == {item["id"], "fresh"}


@pytest.mark.parametrize("kind", ["research", "collect"])
def test_stale_attempt_cannot_mutate_a_new_running_attempt(store, kind):
    item = candidate(store)
    job = store.create_job(kind, candidate_id=item["id"] if kind == "research" else None)
    old = store.claim_job()
    store.update_job(job["id"], checkpoint={"saved": True}, expected_attempt_id=old["attempt_id"])
    store.cancel_job(job["id"])
    store.retry_job(job["id"])
    new = store.claim_job()
    assert new["attempt_id"] != old["attempt_id"]
    assert store.is_attempt_active(job["id"], old["attempt_id"]) is False
    assert store.is_attempt_active(job["id"], new["attempt_id"]) is True
    before = store.get_job(job["id"])
    store.update_job(job["id"], phase="stale", message="Late callback", checkpoint={"stale": True}, expected_attempt_id=old["attempt_id"])
    store.fail_job(job["id"], "Late failure", expected_attempt_id=old["attempt_id"])
    result = research_result() if kind == "research" else {"candidates": [], "source_status": {}}
    complete = store.complete_research if kind == "research" else store.complete_collect
    complete(job["id"], result, expected_attempt_id=old["attempt_id"])
    assert store.get_job(job["id"]) == before
    assert not store.list_drafts()
    completed = complete(job["id"], result, expected_attempt_id=new["attempt_id"])
    assert completed["status"] == "completed"
    complete(job["id"], result, expected_attempt_id=new["attempt_id"])
    assert len(store.list_drafts()) == (1 if kind == "research" else 0)


def test_export_uses_requested_revision_and_registered_files_only(store):
    draft = drafted(store)
    html, md = canonical_content("<p>Later author changes.</p>")
    store.save_draft(draft["id"], base_revision=1, title="Later title", body_html=html, body_md=md)
    exported = export_revision(store, draft["id"], 1)
    root = Path(exported["path"])
    assert root.is_relative_to(store.data_dir)
    assert "Original **fact**" in (root / "article.md").read_text()
    assert "Later author changes" not in (root / "article.html").read_text()
    assert json.loads((root / "manifest.json").read_text())["revision"] == 1
    with ZipFile(root / "publication.zip") as archive:
        assert archive.read("article.md").decode() == (root / "article.md").read_text()
        assert "sources.json" in archive.namelist()
    assert registered_export_file(store, exported["id"], "article.md") == root / "article.md"
    with pytest.raises(KeyError):
        registered_export_file(store, exported["id"], "../../app.sqlite3")
    assert store.get_draft(draft["id"])["exports"][0]["revision"] == 1


def test_export_failure_leaves_no_registered_or_partial_package(store, monkeypatch):
    draft = drafted(store)

    def fail_registration(*args):
        raise OSError("Database write failed")

    monkeypatch.setattr(store, "record_export", fail_registration)
    with pytest.raises(OSError):
        export_revision(store, draft["id"], 1)
    assert list((store.data_dir / "exports").iterdir()) == []
    assert store.get_draft(draft["id"])["exports"] == []


def test_only_one_background_worker_owns_the_project(store):
    first = AppWorker(store, lambda: {})
    second = AppWorker(AppStore(store.data_dir), lambda: {})
    try:
        assert first.start() is True
        assert second.start() is False
        first.stop()
        assert second.start() is True
    finally:
        first.stop()
        second.stop()


def test_api_export_errors_are_json_and_redact_secrets(tmp_path, monkeypatch):
    import insight_os.app.api as api

    app = create_app(tmp_path, start_worker=False)
    draft = drafted(app.state.store)

    def fail(*args):
        raise OSError("Export write failed: private-token")

    monkeypatch.setattr(api, "get_runtime_config", lambda root: {"OPENAI_API_KEY": "private-token"})
    monkeypatch.setattr(api, "export_revision", fail)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post(f"/api/drafts/{draft['id']}/export", json={"revision": 1})
        assert response.status_code == 500
        assert isinstance(response.json()["detail"], str)
        assert "private-token" not in response.text
        assert "[已隐藏]" in response.text


def test_legacy_daily_writing_dns_error_is_readable_without_changing_saved_job(tmp_path):
    app = create_app(tmp_path, start_worker=False)
    store = app.state.store
    job = store.create_job("research", candidate_id="daily_carry",
                           options={"daily_origin": {"board": "products"}}, daily_entry={"title": "Carry"})
    job_id = job["id"]
    raw = "<urlopen error [Errno 8] nodename nor servname provided, or not known>"
    store.claim_job()
    store.update_job(job_id, phase="planning", message="正在策划")
    store.fail_job(job_id, raw)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        view = client.get(f"/api/jobs/{job_id}").json()
        assert "策划文章大纲" in view["error"] and "解析" in view["error"]
        assert view["message"] == view["events"][-1]["message"] == view["error"]
        assert client.get("/api/bootstrap").json()["jobs"][0]["error"] == view["error"]
        assert store.get_job(job_id)["error"] == raw

        store.retry_job(job_id)
        store.claim_job()
        store.update_job(job_id, phase="reading", message="正在核对来源")
        store.fail_job(job_id, raw)
        later = client.get(f"/api/jobs/{job_id}").json()
        assert later["error"] == later["events"][-1]["message"] == raw
        assert view["error"] in [event["message"] for event in later["events"]]


def test_job_materials_reads_saved_public_sources_before_draft_without_checkpoint_internals(tmp_path):
    app = create_app(tmp_path, start_worker=False)
    store = app.state.store
    item = store.upsert_candidates([{"id": "alpha", "name": "Alpha", "tagline": "Actual launch description",
                                     "url": "https://www.producthunt.com/posts/alpha", "website": "https://alpha.example/", "source": "producthunt"}])[0]
    job = store.create_job("research", candidate_id=item["id"])
    attempt = store.claim_job()
    page = {"url": "https://alpha.example/docs", "title": "Alpha official documentation", "excerpt": "An actual saved public paragraph.",
            "kind": "docs", "fetched_at": "2026-11-13T08:00:00Z", "truncated": True,
            "links": ["https://alpha.example/pricing"], "redirects": ["https://alpha.example/old"], "unexpected_private_field": "DO_NOT_RETURN"}
    checkpoint = {"pages": [page], "pages_complete": True, "page_limitations": ["Pricing page unavailable"], "case_id": "case_actual",
                  "prompt": "NEVER_RETURN_PROMPT", "model_result": {"article": "NEVER_RETURN_MODEL"}, "config": {"api_key": "NEVER_RETURN_KEY"}}
    store.update_job(job["id"], phase="writing", message="Reading complete", checkpoint=checkpoint, expected_attempt_id=attempt["attempt_id"])
    store.fail_job(job["id"], "Model balance is insufficient", expected_attempt_id=attempt["attempt_id"])
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get(f"/api/jobs/{job['id']}/materials")
        assert response.status_code == 200
        snapshot = response.json()
        assert snapshot["status"] == snapshot["phase"] == "failed"
        assert snapshot["case_id"] == "case_actual"
        assert snapshot["limitations"] == ["Pricing page unavailable"]
        assert snapshot["sources"][0] == {"id": "S1", **{key: page[key] for key in ("title", "url", "excerpt", "kind", "fetched_at", "truncated")}}
        assert snapshot["sources"][1]["kind"] == "launch_record"
        assert "Actual launch description" in snapshot["sources"][1]["excerpt"]
        for private in ("DO_NOT_RETURN", "NEVER_RETURN_PROMPT", "NEVER_RETURN_MODEL", "NEVER_RETURN_KEY", "redirects", "links"):
            assert private not in response.text
        assert not store.list_drafts()
        assert "An actual saved public paragraph" not in client.get("/api/bootstrap").text
        assert client.get("/api/jobs/missing/materials").status_code == 404

        store.retry_job(job["id"])
        new_attempt = store.claim_job()
        checkpoint["sources"] = [{**page, "id": "S7", "evidence_id": "evidence_actual", "extra_model_output": "NEVER_RETURN_MODEL"},
                                 {**page, "id": "BAD", "url": "http://127.0.0.1/private"}]
        store.update_job(job["id"], checkpoint=checkpoint, expected_attempt_id=new_attempt["attempt_id"])
        source_snapshot = client.get(f"/api/jobs/{job['id']}/materials").json()
        assert len(source_snapshot["sources"]) == 1
        assert source_snapshot["sources"][0]["id"] == "S7"
        assert source_snapshot["sources"][0]["evidence_id"] == "evidence_actual"
        assert "extra_model_output" not in source_snapshot["sources"][0]
    assert store.get_job(job["id"])["checkpoint"] == checkpoint


def test_api_sanitization_conflicts_same_origin_and_spa(tmp_path):
    dist = tmp_path / "web" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<html>Insight workbench</html>")
    app = create_app(tmp_path, start_worker=False)
    draft = drafted(app.state.store)
    recovery_job = app.state.store.create_job("collect")
    app.state.store.claim_job()
    app.state.store.update_job(recovery_job["id"], checkpoint={"pages": [{"text": "Private raw page body"}], "model_result": {"article": "Long raw model response"}})
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        assert client.get("/api/health").json() == {"ok": True}
        assert client.get("/workbench/nested").status_code == 200
        assert client.get("/api/not-real").status_code == 404
        assert client.get("/api/health", headers={"Host": "attacker.example"}).status_code == 403
        assert client.post("/api/collect", json={}, headers={"Origin": "https://attacker.example"}).status_code == 403
        assert client.post("/api/collect", json={}, headers={"Origin": "null"}).status_code == 403
        assert client.post("/api/collect", json={}, headers={"Origin": "http://127.0.0.1:8000"}).status_code == 200
        response = client.put(f"/api/drafts/{draft['id']}", json={"base_revision": 1, "title": "Edited", "body_html": '<p onclick="bad()">Visible <a href="javascript:bad()">link</a></p><script>secret attack</script><img src="x" onerror="bad()">'})
        assert response.status_code == 200
        saved = response.json()
        assert "script" not in saved["body_html"] and "onclick" not in saved["body_html"]
        assert "javascript" not in saved["body_html"] and "onerror" not in saved["body_html"]
        conflict = client.put(f"/api/drafts/{draft['id']}", json={"base_revision": 1, "title": "Stale", "body_html": "<p>Stale</p>"})
        assert conflict.status_code == 409 and conflict.json()["current_revision"] == 2
        restored = client.post(f"/api/drafts/{draft['id']}/restore", json={"revision": 1, "base_revision": 2})
        assert restored.json()["current_revision"] == 3
        preview = client.get(f"/api/drafts/{draft['id']}/preview?revision=2")
        assert "sandbox" in preview.headers["content-security-policy"]
        assert "secret attack" not in preview.text
        invalid = client.put(f"/api/drafts/{draft['id']}", json={"title": "x"})
        assert invalid.status_code == 422 and isinstance(invalid.json()["detail"], str)
        preferences = client.patch("/api/preferences", json={"active_draft_id": draft["id"], "editor_tab": "draft", "candidate_scroll": 152, "candidate_scroll_filter": "inbox"})
        assert preferences.status_code == 200
        assert client.patch("/api/preferences", json={"OPENAI_API_KEY": "leak"}).status_code == 422
        bootstrap = client.get("/api/bootstrap").json()
        assert bootstrap["preferences"]["active_draft_id"] == draft["id"]
        assert bootstrap["source_status"]["status"] == "never_collected"
        public_job = client.get(f"/api/jobs/{recovery_job['id']}").json()
        assert public_job["checkpoint"] == {"saved_stages": ["model_result", "pages"]}
        assert "Private raw page body" not in json.dumps(bootstrap)
        assert app.state.store.get_job(recovery_job["id"])["checkpoint"]["pages"]
        assert client.get(f"/api/files/missing/article.md").status_code == 404
        assert client.patch("/api/candidates/alpha", json={"website": "file:///etc/passwd"}).status_code == 422
        assert client.patch("/api/candidates/alpha", json={"source_urls": ["https://alpha.example/blog"]}).status_code == 200
    restarted = create_app(tmp_path, start_worker=False)
    assert restarted.state.store.get_draft(draft["id"])["current_revision"] == 3


@pytest.mark.parametrize("scheduled", [False, True])
def test_background_collection_is_opt_in(tmp_path, monkeypatch, scheduled):
    from insight_os.app import api
    events = []
    for component in (api.AppWorker, api.DailyScheduler, api.InsightClock):
        for method in ("start", "stop"):
            def record(self, name=component.__name__, action=method):
                events.append((name, action))
            monkeypatch.setattr(component, method, record)
    app = create_app(tmp_path, **({"schedule_daily": True} if scheduled else {}))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/health").json() == {"ok": True}
        assert client.get("/api/daily/latest").status_code == 200
    for component in (api.DailyScheduler, api.InsightClock):
        actions = [action for name, action in events if name == component.__name__]
        assert actions == (["start", "stop"] if scheduled else [])
