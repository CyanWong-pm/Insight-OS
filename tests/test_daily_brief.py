from datetime import date, datetime, timedelta
from threading import Event, Thread

import pytest

from insight_os.app.daily_brief import BEIJING, BOARDS, DailyBrief
from insight_os.app.store import AppStore


def moment(day, hour, minute):
    return datetime(2026, 11, day, hour, minute, tzinfo=BEIJING)


def board(key, now, status="ok", suffix=""):
    item = {"id": key + str(now.day) + suffix, "title": key, "source": key,
            "summary": key, "published_at": now.isoformat(), "url": "https://example.org/" + key}
    return {"status": status, "method": "test", "sources": [],
            "items": [] if status in {"failed", "empty"} else [item]}


def test_edition_release_daily_rollover_and_paper_history(tmp_path):
    now = [moment(21, 23, 0)]
    seen = []
    def collect(key, current, papers, config, initial):
        if key == "paper":
            seen.append(set(papers))
        return board(key, current)
    brief = DailyBrief(AppStore(tmp_path), dict, clock=lambda: now[0], collect=collect)
    assert brief.view()["date"] is None
    assert brief.prepare()["updated"] == list(BOARDS)
    assert brief.view()["status"] == "ready"
    now[0] = moment(22, 4, 0)
    assert brief.prepare()["state"] == "not_due"
    now[0] = moment(22, 5, 30)
    assert brief.prepare()["state"] == "prepared"
    assert seen == [set(), {"paper21"}]
    now[0] = moment(22, 6, 29)
    assert brief.view()["date"] == "2026-11-21"
    assert brief.view()["available_dates"] == ["2026-11-21"]
    with pytest.raises(KeyError):
        brief.view(date(2026, 11, 22))
    now[0] = moment(22, 6, 30)
    assert brief.view()["date"] == "2026-11-22"
    assert brief.view()["release_at"] == now[0].isoformat()
    now[0] = moment(23, 10, 0)
    assert brief.view()["status"] == "stale"
    assert brief.view(date(2026, 11, 21))["status"] == "ready"


def test_retries_failed_once_per_slot_and_refreshes_only_blog(tmp_path):
    now = [moment(22, 5, 30)]
    unavailable = set()
    seen = []
    def collect(key, current, papers, config, initial):
        seen.append(key)
        return board(key, current, "failed" if key in unavailable else "ok", str(current.minute))
    brief = DailyBrief(AppStore(tmp_path), dict, clock=lambda: now[0], collect=collect)
    brief.prepare()
    now[0] = moment(23, 5, 30)
    unavailable.update(["github", "paper"])
    brief.prepare()
    assert brief.prepare()["state"] == "current"
    now[0] = moment(23, 6, 10)
    assert brief.prepare()["updated"] == ["github", "paper"]
    assert brief.prepare()["state"] == "current"
    now[0] = moment(23, 6, 30)
    github = brief.view()["boards"]["github"]
    assert (github["status"], github["data_date"]) == ("stale", "2026-11-22")
    assert github["collected_at"].startswith("2026-11-22")
    assert github["checked_at"].startswith("2026-11-23")
    assert brief.view()["status"] == "partial"
    unavailable.clear()
    now[0] = moment(23, 7, 15)
    assert brief.prepare()["updated"] == ["blogs", "github", "paper"]
    fresh = brief.view()
    assert fresh["status"] == "ready"
    assert fresh["boards"]["github"]["data_date"] == "2026-11-23"
    assert len(fresh["boards"]["blogs"]["items"]) == 2
    now[0] += timedelta(minutes=61)
    assert brief.prepare()["updated"] == ["blogs"]


def test_targeted_repair_preserves_other_boards(tmp_path):
    calls = []
    def collect(key, current, *_):
        calls.append(key)
        return board(key, current, "partial")
    brief = DailyBrief(AppStore(tmp_path), dict, clock=lambda: moment(23, 9, 0), collect=collect)
    brief.prepare()
    calls.clear()
    assert brief.prepare(retry_board="blogs")["updated"] == ["blogs"]
    assert calls == ["blogs"]
    assert set(brief.view()["boards"]) == set(BOARDS)


def test_legacy_repo_moves_to_github_and_old_product_links_remain_read_only(tmp_path):
    import json
    from fastapi.testclient import TestClient
    from insight_os.app.api import create_app
    from insight_os.app.product_editorial import register_items

    day = "2026-11-25"
    app = create_app(tmp_path, start_worker=False)
    brief = app.state.daily_brief
    brief.clock = lambda: moment(25, 9, 0)
    entry = {"id": "old-repo", "title": "Example", "source": "Hacker News",
             "url": "https://github.com/acme/example", "source_url": "https://news.ycombinator.com/item?id=42",
             "summary": "A source-only repository", "published_at": day}
    product = {**entry, "id": "product", "url": "https://example.org/app",
               "discovery_sources": [{"url": entry["url"], "title": "Source code"}]}
    trending = {**entry, "id": "github:acme/trending", "title": "acme/trending", "url": "https://github.com/acme/trending"}
    product_board = {**board("products", brief.clock()), "data_date": day, "items": [entry, product]}
    boards = {"products": product_board, "github": {**board("github", brief.clock()), "items": [trending]}}
    with brief.store.connection(write=True) as db:
        db.execute("INSERT INTO daily_editions VALUES (?,?)", (day, json.dumps({"boards": boards})))
        register_items(db, day, [entry, product])
    with TestClient(app, base_url="http://127.0.0.1") as client:
        edition = client.get("/api/daily/latest").json()
        assert [item["id"] for item in edition["boards"]["products"]["items"]] == ["product"]
        assert edition["boards"]["products"]["items"][0]["discovery_sources"][0]["url"] == entry["url"]
        assert [item["id"] for item in edition["boards"]["github"]["items"]] == [trending["id"]]
        related, = edition["boards"]["github"]["related_repositories"]
        assert related["url"].lower().rstrip("/") == entry["url"]
        assert "archived_product" not in edition
        old = client.get(f"/api/daily/{day}?product_item=old-repo").json()
        assert old["archived_product"]["archived_product"] is True
        assert old["archived_product"]["id"] == entry["id"]
        old_route = f"/api/daily/{day}/insight/products?item_id=old-repo"
        assert client.get(old_route).json()["archived_product"] is True
        assert client.post(old_route).status_code == 404
        assert client.post("/api/daily/wechat", json={"board": "products", "edition_date": day, "item_id": entry["id"]}).status_code == 404
        github_route = f"/api/daily/{day}/insight/github"
        assert client.get(github_route, params={"item_id": related["id"]}).status_code == 200
        assert client.post(github_route, params={"item_id": related["id"]}).status_code == 202
        assert client.post("/api/daily/wechat", json={"board": "github", "edition_date": day, "item_id": related["id"]}).status_code in {200, 202}

        fresh = {**board("products", brief.clock()), "items": [{**product, "id": "other"}]}
        merged = DailyBrief._merge_board("products", fresh, product_board, day, brief.clock().isoformat())
        assert [i["id"] for i in merged["items"]] == ["product", "other"]
        assert [i["id"] for i in merged["discovered_repositories"]] == [entry["id"]]
        boards["products"] = merged
        with brief.store.connection(write=True) as db:
            db.execute("UPDATE daily_editions SET payload=? WHERE edition_date=?", (json.dumps({"boards": boards}), day))
        assert client.get(f"/api/daily/{day}?product_item=old-repo").json()["archived_product"]["id"] == entry["id"]

        # A product listed in a prior day's fallback doesn't enter today's GitHub section.
        product_board.update(status="stale", data_date="2026-11-24")
        boards["products"] = product_board
        with brief.store.connection(write=True) as db:
            db.execute("UPDATE daily_editions SET payload=? WHERE edition_date=?", (json.dumps({"boards": boards}), day))
        assert client.get(f"/api/daily/{day}").json()["boards"]["github"]["related_repositories"] == []


def test_article_remains_readable_when_followup_only_finds_headline():
    day = "2026-11-23"
    old = {"data_date": day, "collected_at": "2026-11-23T08:00:00+08:00",
           "items": [{"id": "a", "summary": "Excerpt", "content": "Saved article", "content_label": "官网正文节选"}]}
    fresh = {"status": "partial", "items": [{"id": "a", "title": "Headline", "content": ""}]}
    article, = DailyBrief._merge_board("blogs", fresh, old, day, "2026-11-23T09:00:00+08:00")["items"]
    assert article["content"] == "Saved article" and article["content_as_of"] == old["collected_at"]


def test_overlapping_jobs_are_single_flight_and_readers_never_see_incomplete_boards(tmp_path):
    current = moment(23, 7, 0)
    started = Event()
    finish = Event()
    def collect(key, *args):
        started.set()
        assert finish.wait(5)
        return board(key, current)
    brief = DailyBrief(AppStore(tmp_path), dict, clock=lambda: current, collect=collect)
    task = Thread(target=brief.prepare)
    task.start()
    try:
        assert started.wait(2)
        assert brief.prepare()["state"] == "running"
        assert brief.view()["boards"] == {}
    finally:
        finish.set()
        task.join(5)
    assert set(brief.view()["boards"]) == set(BOARDS)
    assert brief.prepare()["state"] == "current"


def test_manual_collect_results_are_reused_without_schedule_or_paid_insight_jobs(tmp_path, monkeypatch):
    current = moment(23, 8, 0)
    store = AppStore(tmp_path)
    brief = DailyBrief(store, dict, clock=lambda: current)
    raw = {"id": "candidate-1", "name": "Tool", "website": "https://example.org/",
           "url": "https://example.org/news", "description": "a real tool", "source": "hackernews"}
    store.upsert_candidates([raw])
    result = {"window_end": (current - timedelta(minutes=20)).isoformat(), "candidates": [raw], "source_status": {}}
    scheduled = store.create_job("collect")
    store.claim_job()
    store.update_job(scheduled["id"], checkpoint={"collection_result": result})
    with store.connection(write=True) as db:
        db.execute("UPDATE jobs SET status='completed' WHERE id=?", (scheduled["id"],))
    import insight_os.app.pipeline as pipeline
    monkeypatch.setattr(pipeline, "collect_products", lambda **kw: pytest.fail("unnecessary second collection"))
    item = brief._products(current, {}, initial=True)["items"][0]
    assert item["candidate_id"] == raw["id"]
    assert item["summary"] == "a real tool"
    assert [job["kind"] for job in store.list_jobs()] == ["collect"]


def test_all_product_sources_fail_with_each_reason_and_new_products_link_to_their_website(tmp_path, monkeypatch):
    from insight_os.app import pipeline
    from insight_os.app.daily_brief import PRODUCT_SOURCES
    current = moment(23, 6, 10)
    store = AppStore(tmp_path)
    brief = DailyBrief(store, dict, clock=lambda: current)
    errors = {source: {"status": "failed", "message": f"{name} 暂不可用"} for source, name in PRODUCT_SOURCES.items()}
    def offline(**kwargs):
        kwargs["checkpoint"]({"source_status": errors})
        raise pipeline.PipelineError("没有可用来源")
    monkeypatch.setattr(pipeline, "collect_products", offline)
    unavailable = brief._products(current, {}, initial=False)
    assert unavailable["status"] == "failed"
    assert len(unavailable["sources"]) == 4
    assert all(source["message"] for source in unavailable["sources"])

    def found(**kwargs):
        return {"window_end": current.isoformat(), "source_status": {k: {"status": "ok"} for k in errors},
                "candidates": [{"id": "new", "name": "New", "url": "https://example.org/launch",
                                "website": "https://example.org/product", "source": "producthunt"}]}
    monkeypatch.setattr(pipeline, "collect_products", found)
    item = brief._products(current, {}, initial=False)["items"][0]
    assert item["candidate_id"] is None
    assert item["url"] == "https://example.org/product"
    assert store.list_candidates() == []
    assert store.list_jobs() == []


def test_api_hides_prepared_editions_until_beijing_release(tmp_path):
    from fastapi.testclient import TestClient
    from insight_os.app.api import create_app
    app = create_app(tmp_path, start_worker=False)
    current = [moment(25, 6, 28)]
    brief = app.state.daily_brief
    brief.clock = lambda: current[0]
    brief.collect = lambda key, now, *_: board(key, now)
    # The API only reads cached translations. An offline fixture has none.
    brief._prepare(False)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/daily/latest").json()["boards"] == {}
        assert client.get("/api/daily/2026-11-25").status_code == 404
        current[0] = moment(25, 6, 30)
        public = client.get("/api/daily/latest").json()
        assert list(public["boards"]) == list(BOARDS)
        assert public == client.get("/api/daily/2026-11-25").json()
