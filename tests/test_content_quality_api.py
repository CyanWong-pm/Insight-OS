from copy import deepcopy

from fastapi.testclient import TestClient

from insight_os.app.api import create_app
from insight_os.app.exports import canonical_content


def make_draft(store, platform="wechat"):
    candidate = store.upsert_candidates([{"id": "quality-product", "name": "核查示例", "website": "https://example.com/"}])[0]
    job = store.create_job("research", candidate_id=candidate["id"], options={"platform": platform})
    running = store.claim_job()
    html, md = canonical_content('<p>官网说明每月价格为 15 美元。[S1]</p><p>仅依据公开资料，未亲测。</p>')
    result = store.complete_research(job["id"], {
        "title": "公开价格与使用边界", "body_html": html, "body_md": md, "platform": platform,
        "research": {"sources": [{"id": "S1", "title": "定价页", "url": "https://example.com/pricing", "excerpt": "Hosted plans start at $15 per month.", "kind": "pricing"}], "limitations": ["未亲测"]},
    }, expected_attempt_id=running["attempt_id"])
    return store.get_draft(result["result"]["draft_id"])


def test_quality_api_reads_requested_revision_without_mutating_or_queueing(tmp_path):
    app = create_app(tmp_path, start_worker=False)
    store = app.state.store
    draft = make_draft(store)
    store.save_draft(draft["id"], base_revision=1, title="需要核查的新稿", body_html="<p>我实测后认为完全免费。[S404]</p>", body_md="我实测后认为完全免费。[S404]")
    before = deepcopy(store.get_draft(draft["id"]))
    jobs = deepcopy(store.list_jobs())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        old = client.get(f'/api/drafts/{draft["id"]}/quality?revision=1')
        current = client.get(f'/api/drafts/{draft["id"]}/quality')
        assert old.status_code == current.status_code == 200
        assert old.json()["revision"] == 1
        assert current.json()["revision"] == 2
        assert old.json()["judge"]["status"] == current.json()["judge"]["status"] == "not_run"
        assert current.json()["issues"]
        assert old.headers["cache-control"] == "no-store"
        assert client.get(f'/api/drafts/{draft["id"]}/quality?revision=999').status_code == 404
        assert client.get(f'/api/drafts/{draft["id"]}/quality?revision=0').status_code == 422
        assert client.get('/api/drafts/missing/quality').status_code == 404
    assert store.get_draft(draft["id"]) == before
    assert store.list_jobs() == jobs


def test_quality_api_keeps_localhost_boundary_and_rejects_mutation(tmp_path):
    app = create_app(tmp_path, start_worker=False)
    draft = make_draft(app.state.store)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        path = f'/api/drafts/{draft["id"]}/quality'
        assert client.get(path, headers={"host": "outside.example"}).status_code == 403
        assert client.post(path, json={"judge": True}).status_code in {404, 405}


def test_xhs_preview_binds_revision_and_only_resolves_registered_assets(tmp_path, monkeypatch):
    from insight_os.app import publication_media
    app = create_app(tmp_path, start_worker=False)
    store = app.state.store
    draft = make_draft(store, "xiaohongshu")
    store.save_draft(draft["id"], base_revision=1, title="新版标题", body_html="<p>新版正文</p>", body_md="新版正文")
    asset = publication_media.render_diagram({"title": "公开流程", "nodes": [{"title": "输入", "detail": "资料进入"}, {"title": "核对", "detail": "人工确认"}], "source_ids": ["S1"], "claim_ids": []}, store.data_dir)
    seen = []
    def document(title, body, *, asset_resolver):
        seen.append((title, body))
        assert asset_resolver(asset["url"]).startswith(b"\x89PNG")
        for forbidden in ("https://example.com/remote.png", "file:///etc/passwd", "/api/assets/../app.sqlite3"):
            import pytest
            with pytest.raises((KeyError, ValueError)):
                asset_resolver(forbidden)
        return '<!doctype html><section class="card">指定版本</section>'
    monkeypatch.setattr(publication_media, "xiaohongshu_document", document)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get(f'/api/drafts/{draft["id"]}/preview?revision=1')
        assert response.status_code == 200
        assert seen == [(draft["title"], draft["body_html"])]
        policy = response.headers["content-security-policy"]
        assert "img-src data:" in policy and "font-src data:" in policy
        assert "allow-scripts" not in policy
        assert client.get(f'/api/drafts/{draft["id"]}/preview?revision=0').status_code == 422
