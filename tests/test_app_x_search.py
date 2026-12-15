from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from insight_os.app.api import create_app
from insight_os.app.store import AppStore, StateError
from insight_os.app.worker import AppWorker


def options(query="AI tools", translate=True, limit=10, offset=0):
    end = datetime(2026, 11, 16, 8, tzinfo=timezone.utc) + timedelta(seconds=offset)
    return {"query": query, "translate": translate, "limit": limit,
            "start_time": (end - timedelta(hours=48)).isoformat(), "end_time": end.isoformat()}


def result(status="ok", text="ORIGINAL_PUBLIC_POST"):
    return {"status": status, "posts": [{"id": "123", "text": text,
            "url": "https://x.com/example/status/123", "created_at": "2026-11-16T07:00:00Z",
            "author": {"id": "12", "username": "example"}, "public_metrics": {"like_count": 2},
            "translation": {"status": "ready", "text_zh": "公开讨论的中文译文"}}],
            "translation_status": "partial" if status == "partial" else "ready", "has_more": False,
            "limitations": ["Only the saved recent-search window is represented."]}


@pytest.fixture
def store(tmp_path):
    value = AppStore(tmp_path / "app")
    value.upsert_candidates([{"id": "alpha", "name": "Alpha", "website": "https://alpha.example"}])
    value.select_candidate("alpha")
    return value


@pytest.fixture
def app(tmp_path, monkeypatch):
    import insight_os.app.api as api

    data = tmp_path / "app"
    config = {}
    monkeypatch.setattr(api, "prepare_runtime", lambda root: data)
    monkeypatch.setattr(api, "get_runtime_config", lambda root: config)
    monkeypatch.setattr(api, "get_public_settings", lambda root: {"sources": {"x": {
        "provider": "x_official", "requires_key": True, "configured": bool(config.get("X_BEARER_TOKEN"))}}})
    value = create_app(tmp_path, start_worker=False)
    value.state.test_config = config
    return value


def finish(store, job, payload=None):
    attempt = store.claim_job()
    assert attempt["id"] == job["id"]
    return store.complete_x_search(job["id"], payload or result(), expected_attempt_id=attempt["attempt_id"])


def test_api_requires_credentials_before_any_job_or_notification(app, monkeypatch):
    notifications = []
    monkeypatch.setattr(app.state.worker, "notify", lambda: notifications.append(True))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post("/api/x/searches", json={"query": "AI tools"})
        assert response.status_code == 409 and "Bearer Token" in response.json()["detail"]
        assert app.state.store.list_jobs() == [] and notifications == []
        assert client.get("/api/x/searches").json() == []
        assert client.get("/api/settings").json()["sources"]["x"]["configured"] is False


def test_api_freezes_exact_utc_window_limit_and_keeps_candidate_state(app, monkeypatch):
    store = app.state.store
    store.upsert_candidates([{"id": "alpha", "name": "Alpha", "website": "https://alpha.example"}])
    store.select_candidate("alpha")
    before_candidates = store.list_candidates()
    before_preferences = store.state("preferences")
    app.state.test_config["X_BEARER_TOKEN"] = "fixture-secret"
    before = datetime.now(timezone.utc)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post("/api/x/searches", json={"query": "  AI tools  ", "request_key": "one-click"})
        assert response.status_code == 200
        job = response.json()
        assert job["kind"] == "x_search" and job["candidate_id"] is None
        assert job["options"]["query"] == "AI tools" and job["options"]["limit"] == 10
        assert job["options"]["translate"] is True
        start, end = (datetime.fromisoformat(job["options"][key]) for key in ("start_time", "end_time"))
        assert end - start == timedelta(hours=48)
        assert start.utcoffset() == end.utcoffset() == timedelta(0)
        assert before - timedelta(seconds=31) <= end <= datetime.now(timezone.utc) - timedelta(seconds=30)
        assert client.post("/api/x/searches", json={"query": "AI tools", "request_key": "one-click"}).json()["id"] == job["id"]
        assert client.post("/api/x/searches", json={"query": "different query", "request_key": "one-click"}).status_code == 409
    assert store.list_candidates() == before_candidates and store.state("preferences") == before_preferences
    assert store.list_drafts() == [] and store.state("source_status") is None


@pytest.mark.parametrize("body", [{"query": " "}, {"query": "a"}, {"query": "a" * 481},
                                      {"query": "valid", "limit": 100}, {"query": "valid", "candidate_id": "alpha"}])
def test_api_rejects_invalid_search_before_job_creation(app, body):
    app.state.test_config["X_BEARER_TOKEN"] = "fixture-secret"
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/x/searches", json=body).status_code == 422
    assert app.state.store.list_jobs() == []


def test_api_inherits_same_origin_and_accepts_write_only_setting_schema(app, monkeypatch):
    import insight_os.app.api as api

    written = []
    monkeypatch.setattr(api, "write_runtime_config", lambda root, values: written.append(values) or {"sources": {"x": {"configured": True}}})
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/x/searches", json={"query": "valid"}, headers={"Origin": "https://attacker.example"}).status_code == 403
        saved = client.put("/api/settings", json={"x_bearer_token": "fixture-secret"})
        assert saved.status_code == 200 and "fixture-secret" not in saved.text
        assert written == [{"x_bearer_token": "fixture-secret"}]
        assert client.put("/api/settings", json={"x_bearer_token": "a" * 4001}).status_code == 422
        assert client.get("/api/x/searches/missing").status_code == 404
    assert app.state.store.list_jobs() == []


def test_active_dedupe_matches_query_translation_limit_not_window_and_is_transactional(store):
    with ThreadPoolExecutor(max_workers=6) as pool:
        jobs = list(pool.map(lambda index: store.create_job("x_search", options=options(offset=index), request_key=f"click-{index}"), range(12)))
    assert len({job["id"] for job in jobs}) == 1
    first = jobs[0]
    different = store.create_job("x_search", options=options("other query"))
    # An unrelated newest search must not hide an older matching active job.
    assert store.create_job("x_search", options=options())["id"] == first["id"]
    assert store.create_job("x_search", options=options(translate=False))["id"] not in {first["id"], different["id"]}
    assert store.create_job("x_search", options=options(limit=9))["id"] != first["id"]
    assert store.create_job("x_search", options=options(offset=100), request_key="click-0")["id"] == first["id"]


def test_completed_search_is_not_reused_but_request_keys_remain_idempotent(store):
    first = store.create_job("x_search", options=options(), request_key="first-click")
    done = finish(store, first)
    assert done["status"] == "completed" and done["result"] == {"search_id": first["id"]}
    assert store.create_job("x_search", options=options(offset=100), request_key="first-click")["id"] == first["id"]
    fresh = store.create_job("x_search", options=options(offset=100))
    assert fresh["id"] != first["id"]
    assert fresh["options"]["end_time"] != first["options"]["end_time"]


@pytest.mark.parametrize("changed", [{"query": "different"}, {"translate": False}, {"limit": 9}])
@pytest.mark.parametrize("use_alias", [True, False])
def test_request_key_conflict_rejects_changed_search_scope_without_new_work(store, changed, use_alias):
    first = store.create_job("x_search", options=options(), request_key="one-click")
    if not use_alias:
        with store.connection(write=True) as db:
            db.execute("DELETE FROM request_keys")
    with pytest.raises(StateError, match="不同的 X 查询"):
        store.create_job("x_search", options={**options(offset=200), **changed}, request_key="one-click")
    assert len(store.list_jobs()) == 1 and store.get_job(first["id"])["options"] == first["options"]
    assert store.create_job("x_search", options=options(offset=200), request_key="one-click")["id"] == first["id"]


def test_retry_only_reuses_same_search_scope_and_preserves_frozen_window(store):
    original = store.create_job("x_search", options=options(), request_key="original")
    first = store.claim_job()
    store.update_job(first["id"], checkpoint={"raw_result": {"saved": True}}, expected_attempt_id=first["attempt_id"])
    store.cancel_job(first["id"])
    other = store.create_job("x_search", options=options("other query"))
    retry = store.retry_job(first["id"])
    assert retry["id"] == first["id"] != other["id"]
    assert retry["options"] == original["options"] and retry["checkpoint"] == {"raw_result": {"saved": True}}
    store.cancel_job(first["id"])
    same_scope = store.create_job("x_search", options=options(offset=500))
    assert store.retry_job(first["id"])["id"] == same_scope["id"]
    assert store.create_job("x_search", request_key="original", options=options())["id"] == first["id"]


@pytest.mark.parametrize("stale_outcome", ["success", "failure"])
def test_worker_cancel_retry_latches_old_attempt_and_resumes_saved_checkpoint(store, monkeypatch, stale_outcome):
    job = store.create_job("x_search", options=options())
    seen = []

    def search(**kwargs):
        seen.append(copy.deepcopy(kwargs))
        if len(seen) == 1:
            kwargs["checkpoint"]({"raw_result": result()})
            store.cancel_job(job["id"])
            store.retry_job(job["id"])
            assert kwargs["cancelled"]() is True
            kwargs["checkpoint"]({"stale": True})
            kwargs["progress"]("stale", "Must not overwrite retry")
            if stale_outcome == "failure":
                raise RuntimeError("Old request failed")
        else:
            assert kwargs["cancelled"]() is False
        return result()

    monkeypatch.setitem(sys.modules, "insight_os.app.x_search", SimpleNamespace(run_x_search=search))
    worker = AppWorker(store, lambda: {"X_BEARER_TOKEN": "fixture-secret"})
    assert worker.run_once()
    queued = store.get_job(job["id"])
    assert queued["status"] == "queued" and queued["checkpoint"] == {"raw_result": result()}
    with pytest.raises(KeyError):
        store.get_x_search(job["id"])
    reopened = AppStore(store.data_dir)
    assert AppWorker(reopened, lambda: {}).run_once()
    done = reopened.get_job(job["id"])
    assert done["status"] == "completed" and done["attempt_number"] == 2
    assert seen[0]["saved_checkpoint"] == {} and seen[1]["saved_checkpoint"] == {"raw_result": result()}
    assert seen[0]["options"] == seen[1]["options"] == job["options"]
    assert done["result"] == {"search_id": job["id"]}


def test_completion_is_atomic_attempt_guarded_and_does_not_touch_product_state(store, monkeypatch):
    candidates = store.list_candidates()
    preferences = store.state("preferences")
    job = store.create_job("x_search", options=options())
    first = store.claim_job()
    store.cancel_job(job["id"])
    store.retry_job(job["id"])
    second = store.claim_job()
    assert second["attempt_id"] != first["attempt_id"]
    store.complete_x_search(job["id"], result(), expected_attempt_id=first["attempt_id"])
    with pytest.raises(KeyError):
        store.get_x_search(job["id"])
    write_job = store._write_job
    monkeypatch.setattr(store, "_write_job", lambda *args: (_ for _ in ()).throw(RuntimeError("Commit interrupted")))
    with pytest.raises(RuntimeError):
        store.complete_x_search(job["id"], result(), expected_attempt_id=second["attempt_id"])
    with pytest.raises(KeyError):
        store.get_x_search(job["id"])
    assert store.get_job(job["id"])["status"] == "running"
    monkeypatch.setattr(store, "_write_job", write_job)
    store.complete_x_search(job["id"], result(), expected_attempt_id=second["attempt_id"])
    assert store.get_x_search(job["id"])["posts"] == result()["posts"]
    assert store.list_candidates() == candidates and store.state("preferences") == preferences
    assert store.list_drafts() == [] and store.state("source_status") is None


def test_partial_result_is_saved_and_retry_updates_same_search_record(store):
    job = store.create_job("x_search", options=options())
    partial = finish(store, job, result("partial"))
    assert partial["status"] == "failed" and partial["result"] == {"search_id": job["id"]}
    assert store.get_x_search(job["id"])["status"] == "partial"
    store.retry_job(job["id"])
    finish(store, job)
    assert len(store.list_x_searches()) == 1 and store.get_x_search(job["id"])["status"] == "ok"


def test_source_partial_and_single_page_sampling_are_completed_observations(store):
    job = store.create_job("x_search", options=options())
    payload = {**result("partial"), "translation_status": "ready", "has_more": True}
    done = finish(store, job, payload)
    assert done["status"] == "completed" and done["error"] is None
    assert "缺口" in done["message"]
    saved = store.get_x_search(job["id"])
    assert saved["status"] == "partial" and saved["has_more"] is True


def test_summary_is_capped_detail_preserves_original_and_bootstrap_stays_small(app):
    store = app.state.store
    text = "ORIGINAL_PUBLIC_POST" * 200
    for index in range(32):
        job = store.create_job("x_search", options=options(query=f"query {index}"))
        finish(store, job, result(text=text))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        summary = client.get("/api/x/searches")
        assert summary.status_code == 200 and len(summary.json()) == 30
        item = summary.json()[0]
        assert item["post_count"] == 1 and item["translation_status"] == "ready" and item["has_more"] is False
        assert item["window_start"] and item["window_end"]
        assert "ORIGINAL_PUBLIC_POST" not in summary.text and "posts" not in item
        detail = client.get(f"/api/x/searches/{item['id']}").json()
        assert detail["posts"][0]["text"] == text and detail["id"] == item["id"]
        assert detail["query"] == item["query"] and detail["created_at"] == item["created_at"]
        bootstrap = client.get("/api/bootstrap")
        assert "ORIGINAL_PUBLIC_POST" not in bootstrap.text
        assert all(job["result"] == {"search_id": job["id"]} for job in bootstrap.json()["jobs"])


def test_worker_failure_redacts_x_token_and_leaves_no_result(store, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("X failed fixture-secret Bearer fixture-secret")

    monkeypatch.setitem(sys.modules, "insight_os.app.x_search", SimpleNamespace(run_x_search=fail))
    job = store.create_job("x_search", options=options())
    assert AppWorker(store, lambda: {"X_BEARER_TOKEN": "fixture-secret"}).run_once()
    saved = store.get_job(job["id"])
    assert saved["status"] == "failed" and "fixture-secret" not in json.dumps(saved)
    assert store.list_x_searches() == []


def test_search_completion_rejects_non_search_kind_and_search_rejects_candidate(store):
    with pytest.raises(ValueError):
        store.create_job("x_search", candidate_id="alpha", options=options())
    other = store.create_job("collect")
    attempt = store.claim_job()
    with pytest.raises(StateError):
        store.complete_x_search(other["id"], result(), expected_attempt_id=attempt["attempt_id"])
    assert store.list_x_searches() == []
