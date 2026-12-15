from threading import Event, Thread

from insight_os.app import product_editorial as editorial
from insight_os.app.daily_insights import get_insight
from insight_os.app.store import AppStore

DAY = "2026-11-25"
ITEMS = [{"id": "one", "title": "One"}, {"id": "two", "title": "Two"}]


def choose(items, history, *, config, limit):
    assert [i["id"] for i in items] == ["one", "two"]
    return {"selected": [{"item_id": "two", "reason": "有具体问题", "question": "谁会使用？", "unknowns": ["成本"]}],
            "deferred": [{"item_id": "one", "reason": "只保留简介"}]}


def approved(*args, **kw):
    from insight_os.app.product_editorial_research import report_fingerprint
    report = {"summary": "正式稿", "sections": []}
    return {"state": "approved", "review": {"decision": "approved", "report_fingerprint": report_fingerprint(report)}, "report": report}


def impossible(*args, **kwargs):
    raise AssertionError("重复执行了已完成的工作")


def test_leader_selects_real_id_and_reuses_completed_report(tmp_path):
    store = AppStore(tmp_path)
    result = editorial.prepare(store, DAY, ITEMS, {}, select=choose, run=approved)
    assert result == {"candidate": 1, "approved": 1}
    assert get_insight(store, DAY, "products", "one") is None
    published = get_insight(store, DAY, "products", "two")
    assert published["summary"] == "正式稿"
    assert editorial.prepare(store, DAY, ITEMS[::-1], {}, select=impossible, run=impossible) == result
    assert editorial.current_for_candidate(store, "two")["approved_revision_id"] == published["approved_revision_id"]
    board = {"items": [dict(i) for i in ITEMS]}
    editorial.attach_states(store, DAY, board)
    assert board["items"][1]["editorial"]["state"] == "approved"


def test_reviewed_revision_stays_visible_during_retry_and_rework(tmp_path):
    store = AppStore(tmp_path)
    editorial.prepare(store, DAY, ITEMS, {}, select=choose, run=approved)
    old = editorial.detail(store, DAY, "two")["approved_revision_id"]
    def reject(item, commission, *, save, **kw):
        save({"phase": "revising", "revisions": [{"report": {"body": "错误价格"}, "review": {
            "revision": 1, "decision": "revise", "reason": "请核对币种。", "issues": []}}]})
        public = editorial.detail(store, DAY, "two")
        assert public["report"]["summary"] == "正式稿" and public["state"] == "revising"
        assert public["review_history"][0]["reason"] == "请核对币种。"
        assert "错误价格" not in str(public)
        return {"state": "needs_materials", "report": None, "review": {"decision": "revise", "reason": "价格需核对"}}
    assert editorial.prepare(store, DAY, ITEMS, {}, item_id="two", run=reject, refresh=True) == {"needs_materials": 1}
    assert editorial.detail(store, DAY, "two")["approved_revision_id"] == old
    assert editorial.prepare(store, DAY, ITEMS, {}, run=impossible, select=impossible)["needs_materials"] == 1
    editorial.prepare(store, DAY, ITEMS, {}, item_id="two", run=approved)
    assert editorial.detail(store, DAY, "two")["approved_revision_id"] != old


def test_manual_request_merges_with_morning_lock_and_nonapproved_is_private(tmp_path):
    store = AppStore(tmp_path)
    started, resume = Event(), Event()
    def wait_for_review(item, commission, *, save, **options):
        save({"phase": "reviewing", "revisions": [{"body": "private draft"}]})
        started.set()
        assert resume.wait(3)
        return {"state": "approved", "review": {"decision":"revise"}, "report": {"summary": "invalid"}}
    t = Thread(target=editorial.prepare, args=(store, DAY, ITEMS, {}), kwargs={"run":wait_for_review,"select":choose})
    t.start()
    try:
        assert started.wait(3)
        assert editorial.prepare(store, DAY, ITEMS, {}, item_id="two", run=impossible) == {"running": 1}
        assert get_insight(store, DAY, "products", "two") is None
    finally:
        resume.set()
        t.join(4)
    assert editorial.detail(store, DAY, "two")["state"] == "retry"
    assert editorial.detail(store, DAY, "two")["approved_revision_id"] is None


def test_model_outage_does_not_select_first_or_repeat_every_minute(tmp_path):
    store = AppStore(tmp_path)
    def unavailable(*args, **kw):
        raise RuntimeError("模型服务临时不可用")
    assert editorial.prepare(store, DAY, ITEMS, {}, select=unavailable, run=impossible) == {"candidate": 2}
    assert "待重试" in editorial.detail(store, DAY, "one")["progress"][0]
    assert editorial.prepare(store, DAY, ITEMS, {}, select=impossible, run=impossible) == {"candidate": 2}
    assert editorial.prepare(store, DAY, ITEMS, {}, item_id="one", run=approved) == {"approved": 1}
    assert editorial.detail(store, DAY, "one")["commission"]["origin"] == "user"


def test_morning_retry_excludes_repo_from_frozen_shortlist_and_saved_research(tmp_path):
    import json

    store = AppStore(tmp_path)
    repo = {"id": "old-repo", "title": "Code only", "url": "https://github.com/acme/code",
            "source": "Hacker News"}
    old = [repo, *ITEMS]
    with store.connection(write=True) as db:
        editorial.register_items(db, DAY, old)
        db.execute("UPDATE product_editorial_items SET state='selected' WHERE item_id=?", (repo["id"],))
        db.execute("INSERT INTO product_editorial_selection(edition_date,shortlist,updated_at) VALUES(?,?,?)",
                   (DAY, json.dumps(old), DAY))

    # The older persisted selection and the per-item work queue both contain the repository.
    assert editorial.prepare(store, DAY, old, {}, select=choose, run=approved) == {"candidate": 1, "approved": 1}
    assert editorial.detail(store, DAY, repo["id"])["state"] == "selected"
    assert editorial.prepare(store, DAY, [repo], {}, item_id=repo["id"], run=impossible) == {}


def test_changed_report_cannot_reuse_approval(tmp_path):
    store = AppStore(tmp_path)
    def changed(*args, **kwargs):
        result = approved()
        result["report"]["summary"] = "审核后被修改"
        return result
    assert editorial.prepare(store, DAY, ITEMS, {}, select=choose, run=changed)["retry"] == 1
    assert editorial.detail(store, DAY, "two")["report"] is None


def test_stale_board_is_displayable_without_commissioning_old_news(tmp_path):
    from insight_os.app.daily_insights import prepare_insights
    store = AppStore(tmp_path)
    boards = {"products": {"status": "stale", "data_date": "2026-11-24", "editorial_version": 1, "items": ITEMS}}
    assert prepare_insights(store, tmp_path, DAY, boards, config={}) == {"products": {"stale": 2}}
    assert editorial.detail(store, DAY, "two") is None


def test_candidate_lookup_respects_visible_edition(tmp_path):
    store = AppStore(tmp_path)
    for day in ("2026-11-24", DAY):
        editorial.prepare(store, day, ITEMS, {}, select=choose, run=approved)
    assert editorial.current_for_candidate(store, "two", latest_day="2026-11-24")["edition_date"] == "2026-11-24"
