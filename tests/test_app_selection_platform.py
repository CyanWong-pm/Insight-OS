from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import sqlite3
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from insight_os.app.api import create_app
from insight_os.app.store import AppStore, ConflictError, StateError, dump, now
from insight_os.app.worker import AppWorker


@pytest.fixture
def store(tmp_path):
    value = AppStore(tmp_path / "app")
    value.upsert_candidates([
        {"id": "alpha", "name": "Alpha", "website": "https://alpha.example", "source": "producthunt"},
        {"id": "beta", "name": "Beta", "website": "https://beta.example", "source": "reddit"},
    ])
    return value


def result(platform="wechat", text="Generated body"):
    return {"platform": platform, "title": f"{platform} title", "body_html": f"<p>{text}</p>", "body_md": text,
            "research": {"summary": "Public evidence", "sources": [], "limitations": []},
            "content_plan": {"platform": platform, "thesis": "A supported judgment"},
            **({"xhs_pages": [{"id": "page-1", "kind": "cover", "title": "Cover", "body": text, "source_ids": []}]} if platform == "xiaohongshu" else {})}


def finish(store, job, platform="wechat"):
    attempt = store.claim_job()
    assert attempt["id"] == job["id"]
    return store.complete_research(job["id"], result(platform), expected_attempt_id=attempt["attempt_id"])


def make_app(tmp_path, monkeypatch):
    import insight_os.app.api as api

    data = tmp_path / ".insight" / "app"
    data.mkdir(parents=True)
    monkeypatch.setattr(api, "prepare_runtime", lambda project: data)
    monkeypatch.setattr(api, "get_runtime_config", lambda project: {})
    monkeypatch.setattr(api, "get_public_settings", lambda project: {"source": {}, "model": {}})
    app = create_app(tmp_path, start_worker=False)
    app.state.store.upsert_candidates([{"id": "alpha", "name": "Alpha", "website": "https://alpha.example"},
                                       {"id": "beta", "name": "Beta", "website": "https://beta.example"}])
    return app


def test_selection_is_durable_and_creates_no_job_or_draft(store):
    first = store.select_candidate("alpha")
    assert first["selected"] is True and first["selected_at"]
    assert store.list_jobs() == [] and store.list_drafts() == []
    assert store.state("preferences")["active_candidate_id"] == "alpha"
    second = store.select_candidate("beta")
    assert second["selected"] is True
    assert store.get_candidate("alpha")["selected"] is False
    assert store.get_candidate("alpha")["selected_at"] == first["selected_at"]
    reopened = AppStore(store.data_dir)
    assert reopened.selected_candidate()["id"] == "beta"
    assert reopened.state("preferences")["selected_candidate_id"] == "beta"
    assert reopened.list_jobs() == []
    with pytest.raises(KeyError):
        reopened.select_candidate("missing")
    assert reopened.selected_candidate()["id"] == "beta"


def test_platform_dedupe_and_request_aliases_never_cross_formats(store):
    with ThreadPoolExecutor(max_workers=6) as pool:
        jobs = list(pool.map(lambda index: store.create_job("research", candidate_id="alpha", request_key="same-click",
                                                          options={"platform": "wechat" if index % 2 else "xiaohongshu"}), range(16)))
    assert len({job["id"] for job in jobs}) == 2
    by_platform = {job["options"]["platform"]: job for job in jobs}
    for platform, job in by_platform.items():
        assert store.create_job("research", candidate_id="alpha", regenerate=True, request_key="alias-click", options={"platform": platform})["id"] == job["id"]
    for _ in range(2):
        active = store.claim_job()
        store.complete_research(active["id"], result(active["options"]["platform"]), expected_attempt_id=active["attempt_id"])
    for platform, job in by_platform.items():
        assert store.create_job("research", candidate_id="alpha", options={"platform": platform})["id"] == job["id"]
        assert store.create_job("research", candidate_id="alpha", regenerate=True, request_key="alias-click", options={"platform": platform})["id"] == job["id"]
    assert store.create_job("research", candidate_id="alpha")["options"]["platform"] == "wechat"
    assert len(store.list_jobs()) == 2


def test_retry_only_reuses_same_platform_and_preserves_checkpoint_and_attempt_guards(store):
    wechat = store.create_job("research", candidate_id="alpha")
    first = store.claim_job()
    store.update_job(wechat["id"], checkpoint={"pages_complete": True}, expected_attempt_id=first["attempt_id"])
    store.cancel_job(wechat["id"])
    xhs = store.create_job("research", candidate_id="alpha", options={"platform": "xiaohongshu"})
    retried = store.retry_job(wechat["id"])
    assert retried["id"] == wechat["id"] and retried["id"] != xhs["id"]
    assert retried["checkpoint"] == {"pages_complete": True}
    next_attempt = store.claim_job()
    assert next_attempt["id"] == wechat["id"]
    assert not store.is_attempt_active(wechat["id"], first["attempt_id"])
    store.fail_job(wechat["id"], "Stale failure", expected_attempt_id=first["attempt_id"])
    assert store.get_job(wechat["id"])["status"] == "running"
    store.fail_job(wechat["id"], "Real failure", expected_attempt_id=next_attempt["attempt_id"])
    other_wechat = store.create_job("research", candidate_id="alpha", regenerate=True)
    assert store.retry_job(wechat["id"])["id"] == other_wechat["id"]
    assert store.get_job(xhs["id"])["status"] == "queued"


def test_platform_metadata_edits_history_and_regeneration_stay_separate(store):
    wechat = store.create_job("research", candidate_id="alpha")
    completed = finish(store, wechat)
    wechat_id = completed["result"]["draft_id"]
    edited = store.save_draft(wechat_id, base_revision=1, title="Author title", body_html="<p>Author edits</p>", body_md="Author edits")
    xhs = store.create_job("research", candidate_id="alpha", options={"platform": "xiaohongshu"})
    xhs_done = finish(store, xhs, "xiaohongshu")
    xhs_id = xhs_done["result"]["draft_id"]
    xhs_draft = store.get_draft(xhs_id)
    assert xhs_draft["platform"] == "xiaohongshu"
    assert xhs_draft["content_plan"] == result("xiaohongshu")["content_plan"]
    saved = store.save_draft(xhs_id, base_revision=1, title="Edited XHS", body_html="<h2>Page edited</h2>", body_md="## Page edited")
    assert saved["content_plan"] == xhs_draft["content_plan"] and saved["xhs_pages"] == xhs_draft["xhs_pages"]
    assert store.get_revision(xhs_id, 2)["xhs_pages"] == xhs_draft["xhs_pages"]
    with pytest.raises(ConflictError):
        store.save_draft(xhs_id, base_revision=1, title="Stale", body_html="", body_md="")
    restored = store.restore_draft(xhs_id, revision=1, base_revision=2)
    assert restored["platform"] == "xiaohongshu" and restored["body_html"] == xhs_draft["body_html"]
    assert restored["current_revision"] == 3
    latest = store.get_candidate("alpha")["latest_draft_ids"]
    assert latest == {"wechat": wechat_id, "xiaohongshu": xhs_id}
    assert store.get_draft(wechat_id)["body_html"] == edited["body_html"]
    assert {draft["platform"] for draft in store.list_drafts()} == {"wechat", "xiaohongshu"}
    regenerated = store.create_job("research", candidate_id="alpha", regenerate=True)
    regenerated_done = finish(store, regenerated)
    assert regenerated_done["result"]["draft_id"] != wechat_id
    assert store.get_draft(wechat_id)["body_html"] == "<p>Author edits</p>"
    store.upsert_candidates([{"id": "alpha", "name": "Alpha renamed", "website": "https://alpha.example"}])
    assert store.get_candidate("alpha")["latest_draft_ids"]["xiaohongshu"] == xhs_id


def test_wrong_platform_result_cannot_create_a_wrong_format_draft(store):
    job = store.create_job("research", candidate_id="alpha", options={"platform": "xiaohongshu"})
    attempt = store.claim_job()
    with pytest.raises(StateError):
        store.complete_research(job["id"], result("wechat"), expected_attempt_id=attempt["attempt_id"])
    assert store.list_drafts() == []


def test_legacy_schema_request_keys_and_drafts_default_to_wechat(tmp_path):
    data = tmp_path / "legacy"
    data.mkdir()
    timestamp = now()
    old = {"id": "old-job", "kind": "research", "candidate_id": "alpha", "status": "completed", "options": {},
           "checkpoint": {}, "events": [], "phase": "completed", "message": "Done", "error": None,
           "result": {"draft_id": "old-draft"}, "created_at": timestamp, "updated_at": timestamp}
    with sqlite3.connect(data / "app.sqlite3") as db:
        db.executescript("CREATE TABLE jobs(id TEXT PRIMARY KEY,kind TEXT,candidate_id TEXT,status TEXT,request_key TEXT,created_at TEXT,payload TEXT);"
                         "CREATE UNIQUE INDEX job_request_key ON jobs(kind,candidate_id,request_key) WHERE request_key IS NOT NULL;"
                         "CREATE TABLE request_keys(kind TEXT,candidate_id TEXT,request_key TEXT,job_id TEXT,PRIMARY KEY(kind,candidate_id,request_key));")
        db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?)", (old["id"], "research", "alpha", "completed", "click", timestamp, dump(old)))
        db.execute("INSERT INTO request_keys VALUES(?,?,?,?)", ("research", "alpha", "alias", old["id"]))
    store = AppStore(data)
    store.upsert_candidates([{"id": "alpha", "name": "Alpha", "latest_draft_id": "old-draft"}])
    assert store.get_job("old-job")["options"]["platform"] == "wechat"
    assert store.create_job("research", candidate_id="alpha", regenerate=True, request_key="alias")["id"] == "old-job"
    xhs = store.create_job("research", candidate_id="alpha", request_key="click", options={"platform": "xiaohongshu"})
    assert xhs["id"] != "old-job"
    assert store.get_candidate("alpha")["latest_draft_ids"] == {"wechat": "old-draft"}
    legacy_draft = {"id": "old-draft", "candidate_id": "alpha", "product_name": "Alpha", "title": "Legacy", "body_html": "<p>Old</p>", "body_md": "Old",
                    "current_revision": 1, "review_status": "needs_review", "research": {}, "created_at": timestamp, "updated_at": timestamp}
    with store.connection(write=True) as db:
        db.execute("INSERT INTO drafts VALUES(?,?,?)", ("old-draft", "alpha", dump(legacy_draft)))
        db.execute("INSERT INTO revisions VALUES(?,?,?)", ("old-draft", 1, dump({"revision": 1, "title": "Legacy", "body_html": "<p>Old</p>", "body_md": "Old", "review_status": "needs_review", "created_at": timestamp, "reason": "generated"})))
    assert store.get_draft("old-draft")["platform"] == "wechat"
    assert store.get_revision("old-draft", 1)["platform"] == "wechat"
    assert store.list_drafts()[0]["platform"] == "wechat"
    assert AppStore(data).get_job(xhs["id"])["options"]["platform"] == "xiaohongshu"


def test_selection_api_requires_an_explicit_later_generation_and_bootstrap_restores_it(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch)
    notifications = []
    monkeypatch.setattr(app.state.worker, "notify", lambda: notifications.append(True))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/bootstrap").json()["selected_candidate"] is None
        selected = client.post("/api/candidates/alpha/select")
        assert selected.status_code == 200 and selected.json()["selected_at"]
        bootstrap = client.get("/api/bootstrap").json()
        assert bootstrap["selected_candidate"]["id"] == "alpha"
        assert bootstrap["preferences"]["active_candidate_id"] == "alpha"
        assert bootstrap["jobs"] == [] and bootstrap["drafts"] == [] and notifications == []
        wechat = client.post("/api/candidates/alpha/research", json={"platform": "wechat", "request_key": "same-click"}).json()
        xhs = client.post("/api/candidates/alpha/research", json={"platform": "xiaohongshu", "request_key": "same-click"}).json()
        assert wechat["id"] != xhs["id"]
        assert xhs["options"]["platform"] == "xiaohongshu"
        assert client.post("/api/candidates/alpha/research", json={}).json()["id"] == wechat["id"]
        assert client.post("/api/candidates/alpha/research", json={"platform": "unsupported"}).status_code == 422
        assert client.post("/api/candidates/missing/select").status_code == 404
        assert client.post("/api/candidates/beta/select", headers={"Origin": "https://attacker.example"}).status_code == 403
    assert AppStore(app.state.store.data_dir).selected_candidate()["id"] == "alpha"


def test_worker_passes_platform_and_keeps_saved_metadata(store, monkeypatch):
    observed = []

    def research(**kwargs):
        observed.append(kwargs["platform"])
        return result(kwargs["platform"])

    monkeypatch.setitem(sys.modules, "insight_os.app.pipeline", SimpleNamespace(research_product=research))
    job = store.create_job("research", candidate_id="alpha", options={"platform": "xiaohongshu"})
    assert AppWorker(store, lambda: {}).run_once()
    completed = store.get_job(job["id"])
    assert observed == ["xiaohongshu"] and completed["status"] == "completed"
    assert store.get_draft(completed["result"]["draft_id"])["xhs_pages"]


def test_registered_assets_and_platform_preview_use_current_edited_body(tmp_path, monkeypatch):
    from base64 import b64decode
    from bs4 import BeautifulSoup
    from PIL import Image

    app = make_app(tmp_path, monkeypatch)
    store = app.state.store
    image = io.BytesIO()
    Image.new("RGB", (1, 1), "#2868b4").save(image, format="PNG")
    png = image.getvalue()
    filename = f"a_{hashlib.sha256(png + b'null').hexdigest()}.png"
    assets = store.data_dir / "assets"
    assets.mkdir()
    (assets / filename).write_bytes(png)
    (assets / filename.replace(".png", ".json")).write_text(json.dumps({"filename": filename, "sha256": hashlib.sha256(png).hexdigest(), "spec": None}))
    job = store.create_job("research", candidate_id="alpha", options={"platform": "xiaohongshu"})
    done = finish(store, job, "xiaohongshu")
    draft_id = done["result"]["draft_id"]
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get(f"/api/assets/{filename}")
        assert response.status_code == 200 and response.content == png
        assert response.headers["content-type"] == "image/png"
        assert client.get("/api/assets/not-registered.png").status_code == 404
        assert client.get(f"/api/assets/a_{'0' * 64}.png").status_code == 404
        body = f'<h2>Edited cover</h2><p>Author edited body</p><img src="/api/assets/{filename}" alt="Editorial diagram">'
        saved = client.put(f"/api/drafts/{draft_id}", json={"base_revision": 1, "title": "Edited XHS", "body_html": body})
        assert saved.status_code == 200
        assert f"/api/assets/{filename}" in saved.json()["body_html"]
        assert saved.json()["xhs_pages"] == result("xiaohongshu")["xhs_pages"]
        preview = client.get(f"/api/drafts/{draft_id}/preview?revision=2")
        assert preview.status_code == 200
        document = BeautifulSoup(preview.text, "html.parser")
        card = document.select_one("section.card[data-page='1']")
        assert card is not None and "Author edited body" in card.get_text()
        assert "Edited cover" in card.get_text()
        embedded = card.select_one("img")
        assert embedded is not None and embedded["src"].startswith("data:image/png;base64,")
        assert b64decode(embedded["src"].split(",", 1)[1], validate=True) == png
        assert not document.select("script, img[src^='http'], img[src^='/api/']")
        policy = preview.headers["content-security-policy"]
        directives = {parts[0]: parts[1:] for directive in policy.split(";") if (parts := directive.split())}
        assert directives["img-src"] == ["data:"]
        assert directives["font-src"] == ["data:"]
        assert directives["default-src"] == ["'none'"]
        assert "script-src" not in directives and "allow-scripts" not in policy
        first = client.get(f"/api/drafts/{draft_id}/preview?revision=1")
        assert first.status_code == 200
        first_document = BeautifulSoup(first.text, "html.parser")
        assert "Generated body" in first_document.select_one(".card-content").get_text()
        assert "Author edited body" not in first.text and "Edited cover" not in first.text
        assert not first_document.select("img")


def test_partial_collection_preserves_independent_source_failures_window_selection_and_cached_success(store):
    store.select_candidate("beta")
    store.patch_candidate("beta", {"disposition": "later", "note": "Read tomorrow"})
    first = store.create_job("collect")
    store.claim_job()
    store.complete_collect(first["id"], {"candidates": [{"id": "beta", "name": "Beta", "website": "https://beta.example", "source": "reddit"}],
        "source_status": {"producthunt": {"status": "empty", "last_success_at": "2026-11-13T09:00:00Z"},
                          "reddit": {"status": "ok", "last_success_at": "2026-11-13T09:00:00Z", "snapshot_id": "reddit-old"}},
        "window_start": "2026-11-11T09:00:00Z", "window_end": "2026-11-13T09:00:00Z"})
    children = [job for job in store.list_jobs() if job['kind'] == 'product_insight']
    assert not children
    later = store.create_job("collect")
    store.claim_job()
    store.complete_collect(later["id"], {"candidates": [{"id": "alpha", "name": "Alpha new", "website": "https://alpha.example", "source": "producthunt",
                                                        "breakdown": {"positioning": "Actual public positioning"}, "commercialization": {"status": "unverified"}}],
        "source_status": {"producthunt": {"status": "ok", "last_success_at": "2026-11-14T09:00:00Z", "snapshot_id": "ph-new"},
                          "reddit": {"status": "failed", "message": "Reddit timed out"},
                          "breakdown": {"status": "failed", "message": "Pricing unavailable"}},
        "window_start": "2026-11-12T09:00:00Z", "window_end": "2026-11-14T09:00:00Z"})
    status = store.state("source_status")
    assert status["status"] == "partial"
    assert status["producthunt"]["status"] == "ok" and status["reddit"]["status"] == "failed"
    assert status["breakdown"]["status"] == "failed"
    assert status["reddit"]["last_success_at"] == "2026-11-13T09:00:00Z" and status["reddit"]["snapshot_id"] == "reddit-old"
    assert status["window_start"] == "2026-11-12T09:00:00Z" and status["window_end"] == "2026-11-14T09:00:00Z"
    cached = store.get_candidate("beta")
    assert cached["current_batch"] is False and cached["stale"] is True and cached["stale_sources"] == ["reddit"]
    assert cached["selected"] and cached["selected_at"] and cached["disposition"] == "later" and cached["note"] == "Read tomorrow"
    assert status["cached_candidate_ids"] == ["beta"]
    assert store.get_candidate("alpha")["current_batch"] is True
    assert store.get_candidate("alpha")["breakdown"]["positioning"] == "Actual public positioning"
    assert store.get_candidate("alpha")["commercialization"]["status"] == "unverified"


def test_total_failure_reads_each_checkpoint_source_status_without_faking_producthunt_failure(store):
    job = store.create_job("collect")
    attempt = store.claim_job()
    statuses = {"producthunt": {"status": "unconfigured", "message": "No configured token"},
                "reddit": {"status": "failed", "message": "Reddit timeout"}}
    store.update_job(job["id"], checkpoint={"source_status": statuses, "window_start": "2026-11-12T09:00:00Z", "window_end": "2026-11-14T09:00:00Z"}, expected_attempt_id=attempt["attempt_id"])
    store.fail_job(job["id"], "No discovery source completed", expected_attempt_id=attempt["attempt_id"])
    status = store.state("source_status")
    assert status["status"] == "failed"
    assert status["producthunt"]["status"] == "unconfigured" and status["reddit"]["status"] == "failed"
    assert status["window_end"] == "2026-11-14T09:00:00Z"
    assert len(store.list_candidates()) == 2
