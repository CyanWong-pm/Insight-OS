from __future__ import annotations

import copy

from fastapi.testclient import TestClient
import pytest

from insight_os.app.api import create_app
from insight_os.app.feedback_translation import feedback_hash, translated_feedback_ready
from insight_os.app.store import AppStore, dump
from insight_os.app.worker import AppWorker


def comment(text="I found the setup useful.", suffix="one"):
    return {"source": "reddit", "url": f"https://www.reddit.com/comments/public/{suffix}", "text": text,
            "kind": "community_comment", "author_role": "unknown"}


def ready(item):
    return {**copy.deepcopy(item), "translation": {"status": "ready", "text_zh": "我觉得设置过程很实用。",
             "source_hash": feedback_hash(item), "provider": "test", "model": "test-model", "translated_at": "2026-11-14T10:00:00Z"}}


@pytest.fixture
def store(tmp_path):
    value = AppStore(tmp_path / "app")
    value.upsert_candidates([{"id": "alpha", "name": "Alpha", "website": "https://alpha.example", "feedback": []},
                             {"id": "beta", "name": "Beta", "website": "https://beta.example", "feedback": [comment()]}])
    value.select_candidate("alpha")
    value.patch_candidate("beta", {"note": "Keep my note", "disposition": "later"})
    return value


def test_translation_api_dedupes_only_active_jobs_and_never_changes_selection(tmp_path, monkeypatch):
    import insight_os.app.api as api

    data = tmp_path / ".insight" / "app"
    data.mkdir(parents=True)
    monkeypatch.setattr(api, "prepare_runtime", lambda root: data)
    monkeypatch.setattr(api, "get_runtime_config", lambda root: {})
    monkeypatch.setattr(api, "get_public_settings", lambda root: {"source": {}, "model": {}})
    app = create_app(tmp_path, start_worker=False)
    store = app.state.store
    store.upsert_candidates([{"id": "alpha", "name": "Alpha", "website": "https://alpha.example"},
                             {"id": "beta", "name": "Beta", "website": "https://beta.example", "feedback": [comment()]}])
    store.select_candidate("alpha")
    selected_before = store.get_candidate("alpha")
    preferences_before = store.state("preferences")
    notifications = []
    monkeypatch.setattr(app.state.worker, "notify", lambda: notifications.append(True))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        first = client.post("/api/candidates/beta/translate-feedback")
        assert first.status_code == 200
        job = first.json()
        assert job["kind"] == "translate_feedback" and job["status"] == "queued"
        assert client.post("/api/candidates/beta/translate-feedback").json()["id"] == job["id"]
        assert len(notifications) == 2
        assert store.get_candidate("alpha") == selected_before
        assert store.state("preferences") == preferences_before
        assert store.get_candidate("beta")["selected"] is False
        attempt = store.claim_job()
        done = store.complete_feedback_translation(job["id"], {"feedback": [ready(comment())]}, expected_attempt_id=attempt["attempt_id"])
        assert done["status"] == "completed"
        later = client.post("/api/candidates/beta/translate-feedback").json()
        assert later["id"] != job["id"]
        bootstrap = client.get("/api/bootstrap").json()
        beta = next(item for item in bootstrap["candidates"] if item["id"] == "beta")
        assert translated_feedback_ready(beta["feedback"][0])
        assert beta["feedback"][0]["text"] == comment()["text"]
        assert client.post("/api/candidates/missing/translate-feedback").status_code == 404
        assert client.post("/api/candidates/beta/translate-feedback", headers={"Origin": "https://attacker.example"}).status_code == 403
        assert store.list_drafts() == [] and store.state("source_status") is None


def test_translation_completion_ignores_changed_comment_and_preserves_current_candidate_fields(store):
    job = store.create_job("translate_feedback", candidate_id="beta", regenerate=True)
    attempt = store.claim_job()
    old_feedback = store.get_candidate("beta")["feedback"]
    store.upsert_candidates([{"id": "beta", "name": "Beta updated", "website": "https://beta.example",
                              "feedback": [comment("The author edited this comment.")], "commercialization": {"pricing": "Current observation"}}])
    store.patch_candidate("beta", {"note": "New note while translating"})
    before = store.get_candidate("beta")
    source_status = {"status": "partial", "reddit": {"status": "failed", "last_success_at": "2026-11-14T09:00:00Z"}}
    with store.connection(write=True) as db:
        store._put_state(db, "source_status", source_status)
    completed = store.complete_feedback_translation(job["id"], {"feedback": [ready(item) for item in old_feedback]}, expected_attempt_id=attempt["attempt_id"])
    after = store.get_candidate("beta")
    assert after == before
    assert after["name"] == "Beta updated" and after["note"] == "New note while translating"
    assert not translated_feedback_ready(after["feedback"][0])
    assert completed["status"] == "failed" and completed["result"]["remaining_count"] == 1
    assert "其余可重试" in completed["message"]
    assert store.state("source_status") == source_status
    assert store.selected_candidate()["id"] == "alpha" and store.list_drafts() == []


@pytest.mark.parametrize("old_outcome", ["success", "failure"])
def test_translation_cancel_retry_attempt_is_latched_and_resumes_checkpoint(store, monkeypatch, old_outcome):
    import insight_os.app.feedback_translation as translation

    job = store.create_job("translate_feedback", candidate_id="beta", regenerate=True)
    calls = []
    cancelled = []

    def translate(**kwargs):
        calls.append(copy.deepcopy(kwargs["saved_checkpoint"]))
        if len(calls) == 1:
            kwargs["checkpoint"]({"translated": {"saved": True}})
            store.cancel_job(job["id"])
            store.retry_job(job["id"])
            cancelled.append(kwargs["cancelled"]())
            kwargs["checkpoint"]({"stale": "must be ignored"})
            if old_outcome == "failure":
                raise RuntimeError("Old translation invocation failed")
        else:
            cancelled.append(kwargs["cancelled"]())
        return {"feedback": [ready(item) for item in kwargs["candidate"]["feedback"]]}

    monkeypatch.setattr(translation, "translate_feedback", translate)
    worker = AppWorker(store, lambda: {})
    assert worker.run_once()
    queued = store.get_job(job["id"])
    assert queued["status"] == "queued" and queued["checkpoint"] == {"translated": {"saved": True}}
    assert not translated_feedback_ready(store.get_candidate("beta")["feedback"][0])
    assert cancelled == [True]
    restarted = AppStore(store.data_dir)
    assert AppWorker(restarted, lambda: {}).run_once()
    completed = restarted.get_job(job["id"])
    assert completed["status"] == "completed" and completed["attempt_number"] == 2
    assert calls == [{}, {"translated": {"saved": True}}] and cancelled == [True, False]
    assert translated_feedback_ready(restarted.get_candidate("beta")["feedback"][0])
    assert restarted.selected_candidate()["id"] == "alpha"
    assert restarted.list_drafts() == [] and restarted.state("source_status") is None


def test_recollect_preserves_unchanged_translation_drops_changed_and_read_sanitizes_old_ready(store):
    original = comment()
    second = comment("Another real comment.", "two")
    store.patch_candidate("beta", {"feedback": [ready(original), ready(second)]})
    changed = {**second, "text": "A newly edited comment."}
    store.upsert_candidates([{"id": "beta", "name": "Beta", "website": "https://beta.example", "feedback": [original, changed]}])
    current = store.get_candidate("beta")
    assert translated_feedback_ready(current["feedback"][0])
    assert not translated_feedback_ready(current["feedback"][1])
    assert current["feedback"][1]["text"] == changed["text"]
    assert current["note"] == "Keep my note" and current["disposition"] == "later"
    # A legacy stale ready object must also be hidden by every read path,
    # even before the next collection persists the normalized state.
    stale = {**changed, "translation": ready(second)["translation"]}
    current["feedback"] = [stale]
    with store.connection(write=True) as db:
        db.execute("UPDATE candidates SET payload=? WHERE id=?", (dump(current), "beta"))
    assert not translated_feedback_ready(store.get_candidate("beta")["feedback"][0])
    assert not translated_feedback_ready(next(item for item in store.list_candidates() if item["id"] == "beta")["feedback"][0])


def test_partial_translation_failure_is_retryable_and_keeps_successful_entries(store):
    first, second = comment(), comment("The second comment.", "two")
    store.patch_candidate("beta", {"feedback": [first, second]})
    job = store.create_job("translate_feedback", candidate_id="beta", regenerate=True)
    attempt = store.claim_job()
    failed = {**second, "translation": {"status": "failed", "source_hash": feedback_hash(second), "error": "翻译暂不可用，请重试。"}}
    partial = store.complete_feedback_translation(job["id"], {"feedback": [ready(first), failed]}, expected_attempt_id=attempt["attempt_id"])
    assert partial["status"] == "failed" and partial["result"]["translated_count"] == 1
    assert partial["result"]["remaining_count"] == 1
    assert partial["error"] == "部分评论翻译未完成，请重试。"
    store.retry_job(job["id"])
    next_attempt = store.claim_job()
    before = store.get_candidate("beta")
    store.complete_feedback_translation(job["id"], {"feedback": [ready(first), ready(second)]}, expected_attempt_id=attempt["attempt_id"])
    store.fail_job(job["id"], "Old failure", expected_attempt_id=attempt["attempt_id"])
    assert store.get_job(job["id"])["status"] == "running" and store.get_candidate("beta") == before
    complete = store.complete_feedback_translation(job["id"], {"feedback": [ready(second)]}, expected_attempt_id=next_attempt["attempt_id"])
    assert complete["status"] == "completed" and complete["result"]["translated_count"] == 2
    assert all(translated_feedback_ready(item) for item in store.get_candidate("beta")["feedback"])


def test_translation_with_no_feedback_completes_without_creating_content(store):
    job = store.create_job("translate_feedback", candidate_id="alpha", regenerate=True)
    attempt = store.claim_job()
    complete = store.complete_feedback_translation(job["id"], {"feedback": []}, expected_attempt_id=attempt["attempt_id"])
    assert complete["status"] == "completed" and complete["result"]["feedback_count"] == 0
    assert store.list_drafts() == [] and store.selected_candidate()["id"] == "alpha"
