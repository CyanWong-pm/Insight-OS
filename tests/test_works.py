"""Offline end-to-end writing projects with an isolated scheduler and fake writer."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from insight_os.app import daily_insights, daily_publication, product_editorial
from insight_os.app.api import create_app
from insight_os.app.daily_brief import BEIJING


DAY = "2026-12-12"


def report(board, version="1"):
    text = f"The {board} version {version} reads documents and exports graphs."
    return {"title": board, "summary": "文档图谱", "board": board, "status": "ready",
            "sources": [{"id": "S1", "kind": "homepage" if board == "products" else "article", "title": board,
                         "url": f"https://example.org/{board}/{version}", "excerpt": text}],
            "sections": [{"heading": "图谱", "body": f"{board} 版本 {version} 生成图谱。", "source_ids": ["S1"]}]}


@pytest.fixture()
def api(tmp_path, monkeypatch):
    app = create_app(tmp_path, start_worker=False)
    store = app.state.store
    app.state.daily_brief.clock = lambda: datetime(2026, 12, 12, 9, tzinfo=BEIJING)
    boards = {k: {"items": [{"id": k, "title": k, "url": f"https://example.org/{k}"}],
                  "status": "ok"} for k in ("github", "blogs", "paper", "products")}
    with store.connection(write=True) as db:
        db.execute("INSERT INTO daily_editions VALUES(?,?)", (DAY, json.dumps({"boards": boards})))
        product_editorial.register_items(db, DAY, boards["products"]["items"])
    daily_insights._schema(store)
    for board in ("github", "blogs"):
        daily_insights._store_report(store, (DAY, board, board), "hash", report(board), 0)
    monkeypatch.setattr(daily_publication, "_research", lambda *_: pytest.fail("unexpected research"))
    monkeypatch.setattr(daily_publication.providers, "resolve_runtime",
                        lambda *_: pytest.fail("unexpected model resolution"))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def source(api, board):
    reply = api.get(f"/api/daily/{DAY}/insight/{board}", params={"item_id": board})
    assert reply.status_code == 200, reply.text
    return {"edition_date": DAY, "board": board, "item_id": board, "insight_ref": reply.json()["insight_ref"]}


def create(api, key, request="create"):
    result = api.post("/api/works", json={**key, "request_key": request})
    assert result.status_code == 200, result.text
    return result.json()


def approve(api, revision):
    with api.app.state.store.connection(write=True) as db:
        approved = {**report("products", revision), "approved_revision_id": revision}
        db.execute("INSERT INTO product_editorial_reports VALUES(?,?,?,?,?,?)",
                   (revision, DAY, "products", json.dumps(approved), '{"decision":"approved"}', "now"))
        db.execute("UPDATE product_editorial_items SET state='approved', approved_revision_id=?", (revision,))


def test_start_work_no_generation_duplicate_click_conflict_and_explicit_version_change(api):
    old = source(api, "github")
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda key: create(api, old, key), ["create", "retry"])
    assert first == second
    assert api.get("/api/works").json()["works"] == [first]
    assert api.post("/api/works", json={**source(api, "paper"), "request_key": "create"}).status_code == 409
    assert api.post("/api/works", json={**old, "insight_ref": "bogus", "request_key": "bogus"}).status_code == 409
    path = "/api/works/" + first["id"]
    daily_insights._store_report(api.app.state.store, (DAY, "github", "github"), "v2", report("github", "2"), 0)
    new = source(api, "github")
    assert new != old
    assert create(api, new, "reopen") == first
    edit = {"base_revision": 1, "title": "测试", "note": "笔记", "sources": [new]}
    updated = api.patch(path, json=edit).json()
    assert updated["revision"] == 2 and updated["sources"][0]["insight_ref"] == new["insight_ref"]
    assert api.patch(path, json=edit).status_code == 409
    assert api.patch(path, json={"base_revision": 2, "sources": [new, new]}).status_code == 409
    assert api.patch(path, json={"base_revision": 2, "sources": [source(api, "blogs")]}).status_code == 409
    assert api.get(path).json() == updated
    assert api.app.state.store.list_jobs() == []


def test_stale_edition_can_be_organized_but_cannot_supply_evidence(api):
    with api.app.state.store.connection(write=True) as db:
        edition = json.loads(db.execute("SELECT payload FROM daily_editions").fetchone()[0])
        edition["boards"]["blogs"].update(status="stale", data_date="2026-12-11")
        db.execute("UPDATE daily_editions SET payload=?", (json.dumps(edition),))
    work = create(api, source(api, "blogs"))
    assert not work["sources"][0]["can_write"]
    path = f"/api/works/{work['id']}/drafts"
    assert api.post(path, json={"base_revision": 1, "request_key": "stale"}).status_code == 409
    assert api.app.state.store.list_jobs() == []


def test_large_cross_board_packet_prioritizes_original_body_and_keeps_every_item():
    materials = []
    keys = []
    for n, board in enumerate(["blogs", "products", "github", "paper"] * 2):
        key = {"insight_ref": f"r{n}", "board": board}
        document = report(board)
        original = document["sources"][0]
        document["sources"] = [
            *[{**original, "id": f"caption-{i}", "kind": "caption", "excerpt": "图片说明"} for i in range(32)],
            *[{**original, "id": f"body-{i}", "excerpt": f"other {i}"} for i in range(4)],
            original,
        ]
        materials.append({"entry": {"title": board}, "report": document})
        keys.append(key)
    sources, ids, notes, _ = daily_publication._work_evidence({"sources": keys}, materials)
    assert len(sources) == daily_publication.WORK_SOURCE_LIMIT == 24
    assert ids["S1"] == "S1"
    assert [s["work_source_ref"] for s in sources] == [key["insight_ref"] for key in keys for _ in range(3)]
    assert [n["source_ids"] for n in notes] == [[f"S{i}"] for i in range(1, 25, 3)]
    assert all(s["kind"] != "caption" for s in sources)
    assert all(len(m["report"]["sources"]) == 37 for m in materials)


def test_empty_material_and_unreviewed_secondary_product_block_writing(api):
    paper = create(api, source(api, "paper"), "paper")
    assert not paper["sources"][0]["can_write"]
    assert api.post(f"/api/works/{paper['id']}/drafts", json={"base_revision": 1, "request_key": "draft"}).status_code == 409
    main = source(api, "github")
    created = create(api, main)
    path = "/api/works/" + created["id"]
    before = source(api, "products")
    w = api.patch(path, json={"base_revision": 1, "sources": [main, before]}).json()
    assert not w["sources"][1]["can_write"]
    assert api.post(path + "/drafts", json={"base_revision": 2, "request_key": "draft"}).status_code == 409
    assert api.app.state.store.list_jobs() == []
    approve(api, "approved-1")
    after = source(api, "products")
    assert before != after
    assert api.post(path + "/drafts", json={"base_revision": 2, "request_key": "draft"}).status_code == 409
    assert api.patch(path, json={"base_revision": 2, "sources": [main, after]}).json()["sources"][1]["can_write"]
    job = api.post(path + "/drafts", json={"base_revision": 3, "request_key": "draft"}).json()
    with api.app.state.store.connection(write=True) as db:
        db.execute("UPDATE product_editorial_reports SET report='{}' WHERE id='approved-1'")
    assert api.app.state.worker.run_once()
    assert api.app.state.store.get_job(job["id"])["status"] == "failed"
    assert api.app.state.store.list_drafts() == []


@pytest.mark.parametrize("board", ["github", "products"])
def test_frozen_multisource_generation_note_opt_in_and_manual_publication(api, monkeypatch, board):
    if board == "products":
        approve(api, "approved-1")
    main = source(api, board)
    extra = source(api, "blogs")
    work = create(api, main)
    path = "/api/works/" + work["id"]
    store = api.app.state.store
    private = "Do not send my private notes"
    response = api.patch(path, json={"base_revision": 1, "question": "适合哪些团队？", "note": private,
                                    "sources": [main, extra]})
    assert response.status_code == 200, response.text
    daily_insights._store_report(store, (DAY, "blogs", "blogs"), "v2", report("blogs", "2"), 0)
    request = {"base_revision": 2, "request_key": "draft"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = list(pool.map(lambda _: api.post(path + "/drafts", json=request).json(), range(2)))
    assert jobs[0]["id"] == jobs[1]["id"] and len(store.list_jobs()) == 1
    assert private not in json.dumps(store.list_jobs())
    assert api.post(path + "/drafts", json={**request, "include_note": True}).status_code == 409
    if board == "products":
        approve(api, "approved-2")
        assert main != source(api, board)
    prompts = []

    class FakeWriter:
        def generate_json(self, model, prompt):
            packet = json.loads(prompt.splitlines()[-1])
            prompts.append(packet)
            if "passages" in packet:
                return {"angle": "项目文档图谱", "sections": [
                    {"title": "图谱", "question": "如何创建？", "claim": "可以生成图谱。", "passage_id": "S1-Q1"},
                    {"title": "导出", "question": "输出什么？", "claim": "可导出图谱。", "passage_id": "S2-Q1"}]}
            return {"title": "图谱的生成与导出", "sections": [
                {"id": "sec1", "title": "图谱", "body_md": "项目文档解释了图谱的形成过程。它将输入文档转换成图谱。[S1]"},
                {"id": "sec2", "title": "导出", "body_md": "博客说明了图谱的导出方式。它可以将生成的图谱交给读者。[S2]"}],
                "diagrams": [{"visual_id": "explainer", "title": "步骤", "nodes": [
                    {"title": "文档", "detail": "读取文档内容"}, {"title": "图谱", "detail": "导出图谱"}],
                    "source_ids": ["S1", "S2"], "claim_ids": ["C1", "C2"]}]}

    monkeypatch.setattr(daily_publication.providers, "resolve_runtime", lambda *_: (SimpleNamespace(model="test"), FakeWriter()))
    assert api.app.state.worker.run_once()
    complete = store.get_job(jobs[0]["id"])
    assert complete["status"] == "completed", complete["error"]
    assert len(prompts) == 2 and all(private not in json.dumps(p) for p in prompts)
    assert all(p["reader_question"] == "适合哪些团队？" for p in prompts)
    assert "blogs version 1" in prompts[0]["passages"]["S2-Q1"]
    draft_id = complete["result"]["draft_id"]
    draft = store.get_draft(draft_id)
    if board == "products":
        assert draft["research"]["approved_product"]["revision_id"] == "approved-1"
        assert "approved-1" in prompts[0]["passages"]["S1-Q1"]
    assert draft["research"]["work_sources"] == [main, extra]
    assert [s["id"] for s in draft["research"]["sources"]] == ["S1", "S2"]
    assert "published_revision" not in api.get(path).json()["drafts"][0]
    record = {"draft_id": draft_id, "revision": 1}
    assert api.post(path + "/publications", json={**record, "revision": 99}).status_code == 409
    assert api.post("/api/works", json={**extra, "request_key": "stale"}).status_code == 409
    other = create(api, source(api, "blogs"), "other")
    assert api.post(f"/api/works/{other['id']}/publications", json=record).status_code == 409
    for _ in range(2):
        assert api.post(path + "/publications", json=record).json()["drafts"][0]["published_revision"] == 1
    with store.connection() as db:
        assert db.execute("SELECT count(*) FROM work_publications").fetchone()[0] == 1
    assert api.patch(path, json={"base_revision": 2, "note": private + " rev2"}).status_code == 200
    assert api.post(path + "/drafts", json=request).json()["id"] == complete["id"]
    assert api.post(path + "/drafts", json={**request, "request_key": "another"}).status_code == 409
    allowed = {"base_revision": 3, "request_key": "allowed", "include_note": True}
    assert api.post(path + "/drafts", json=allowed).status_code == 200
    assert api.app.state.worker.run_once()
    assert len(prompts) == 4 and prompts[-1]["author_note"] == private + " rev2"
