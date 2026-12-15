"""Cross-route protections using only an isolated store and local test client."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from insight_os.app import api, product_editorial
from insight_os.app.daily_brief import BEIJING


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "prepare_runtime", lambda _: tmp_path / "app")
    monkeypatch.setattr(api, "get_runtime_config", lambda _: {})
    monkeypatch.setattr("insight_os.app.exports.render_wewrite_variant", lambda *_: False)
    value = api.create_app(tmp_path, start_worker=False)
    value.state.daily_brief.clock = lambda: datetime(2026, 12, 12, 8, tzinfo=BEIJING)
    value.state.store.upsert_candidates([{"id": "a", "name": "A", "website": "https://a.example"}])
    return value


def article(number):
    return {"title": f"Article {number}", "body_html": f"<p>Version {number}</p>", "body_md": f"Version {number}",
            "research": {"sources": [{"id": "S1", "url": f"https://a.example/{number}", "title": f"Source {number}"}],
                         "summary": "Test", "limitations": []}}


def two_editions(store):
    job = store.create_job("research", candidate_id="a")
    store.claim_job()
    draft_id = store.complete_research(job["id"], article(1))["result"]["draft_id"]
    second = article(2)
    store.save_draft(draft_id, base_revision=1, title=second["title"], body_html=second["body_html"],
                     body_md=second["body_md"], restored_metadata={"research": second["research"]})
    return draft_id


def test_quality_restore_export_and_review_are_bound_to_same_revision(app, monkeypatch):
    store = app.state.store
    draft_id = two_editions(store)
    path = f"/api/drafts/{draft_id}"
    monkeypatch.setattr("insight_os.app.content_quality.evaluate_draft_quality",
                        lambda draft, version: {"source": draft["research"]["sources"][0]["url"]})
    with TestClient(app, base_url="http://127.0.0.1") as client:
        v2 = client.get(path).json()
        review = {"base_revision": 2, "title": v2["title"], "body_html": v2["body_html"],
                  "review_hash": v2["review_hash"], "review_status": "reviewed"}
        for changes in ({"base_revision": 1}, {"review_hash": None}, {"review_hash": "0"*64},
                        {"title": "wrong"}, {"body_html": "<p>Wrong</p>"}):
            assert client.put(path, json={**review, **changes}).status_code == 409
        assert client.get(path).json()["current_revision"] == 2
        restored = client.post(path + "/restore", json={"base_revision": 2, "revision": 1}).json()
        assert restored["current_revision"] == 3
        assert restored["revisions"][0]["reason"] == "restored:1"
        for version, origin in [(1, 1), (2, 2), (3, 1)]:
            url = f"https://a.example/{origin}"
            assert client.get(path + f"/quality?revision={version}").json()["source"] == url
            exported = client.post(path + "/export", json={"revision": version}).json()
            assert json.loads((Path(exported["path"]) / "sources.json").read_text())[0]["url"] == url
        update = {**review, "title": restored["title"], "body_html": restored["body_html"], "base_revision": 3}
        assert client.put(path, json=update).status_code == 409
        reviewed = client.put(path, json={**update, "review_hash": restored["review_hash"]}).json()
        assert reviewed["review_status"] == "reviewed"
        assert reviewed["body_md"] == restored["body_md"]
        assert reviewed["revisions"][0]["reviewed_revision"] == 3
        assert reviewed["revisions"][0]["reviewed_hash"] == restored["review_hash"]


def test_damaged_mixed_history_never_borrows_current_sources(app):
    store = app.state.store
    draft_id = two_editions(store)
    with store.connection(write=True) as db:
        db.execute("UPDATE revisions SET payload=json_remove(payload,'$.research') WHERE draft_id=? AND revision=1",
                   (draft_id,))
    path = f"/api/drafts/{draft_id}"
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get(path).json()["revisions"][-1]["research_unavailable"]
        assert "Version 1" in client.get(path + "/preview?revision=1").text
        assert client.get(path + "/quality?revision=1").status_code == 409
        assert client.post(path + "/export", json={"revision": 1}).status_code == 409
        assert client.post(path + "/restore", json={"base_revision": 2, "revision": 1}).status_code == 409
        assert store.get_draft(draft_id)["current_revision"] == 2


def test_conflicting_v3_never_swaps_in_daily_and_regeneration_keeps_request_key(app):
    store = app.state.store
    day = "2026-12-12"
    entry = {"id": "a", "title": "A", "url": "https://a.example", "source": "Product Hunt"}
    with store.connection(write=True) as db:
        db.execute("INSERT INTO daily_editions VALUES (?,?)",
                   (day, json.dumps({"boards": {"products": {"status": "ok", "items": [entry]}}})))
        product_editorial.register_items(db, day, [entry])
    endpoint = "/api/candidates/a/research"
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post(endpoint, json={"insight_revision_id": "v3"}).status_code == 409

        def approve(reading_only):
            report = {"approved_revision_id": "r1", "reading_only": reading_only}
            with store.connection(write=True) as db:
                db.execute("INSERT OR REPLACE INTO product_editorial_reports VALUES(?,?,?,?,?,?)",
                           ("r1", day, "a", json.dumps(report), '{"decision":"approved"}', day))
                db.execute("UPDATE product_editorial_items SET state='approved', approved_revision_id='r1'")

        approve(True)
        assert client.post(endpoint, json={}).status_code == 409
        approve(False)
        assert client.post(endpoint, json={"insight_revision_id": "v3", "regenerate": True}).status_code == 409
        assert store.list_jobs() == []
        first = client.post(endpoint, json={}).json()
        assert first["options"]["daily_origin"]["approved_revision_id"] == "r1"
        store.claim_job()
        store.complete_research(first["id"], article(1))
        regenerate = {"regenerate": True, "request_key": "new-request"}
        other = client.post(endpoint, json=regenerate).json()
        assert other["id"] != first["id"]
        store.claim_job()
        store.complete_research(other["id"], article(2))
        assert client.post(endpoint, json=regenerate).json()["id"] == other["id"]
