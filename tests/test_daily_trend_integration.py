from datetime import date, datetime, timedelta

import json
from types import SimpleNamespace

from insight_os.app import daily_trends, product_editorial, product_editorial_selection, wechat_delivery
from insight_os.app.daily_brief import BEIJING, DailyBrief, run_supplements
from insight_os.app.daily_trends import add_editorial_signals, read_digest, refresh_digest
from insight_os.app.store import AppStore, dump


def test_daily_view_compares_only_confirmed_github_editions(tmp_path):
    current = datetime(2026, 12, 1, 7, tzinfo=BEIJING)

    def collect(key, now, *_):
        result = {"status": "empty", "items": [], "sources": [], "method": "archive"}
        if key != "github":
            return result
        if now.date() == date(2026, 12, 2):
            return {**result, "status": "failed"}
        ids = ["alpha", "bravo", "charlie"] if now.day == 1 else ["bravo", "delta", "charlie"]
        return {**result, "status": "ok",
                "items": [{"id": "github:team/" + name, "rank": rank} for rank, name in enumerate(ids, 1)]}

    brief = DailyBrief(AppStore(tmp_path), dict, clock=lambda: current, collect=collect)
    for day in (1, 2, 3):
        current = current.replace(day=day)
        brief.prepare()

    first = brief.view(date(2026, 12, 1))["boards"]["github"]
    assert "compared_date" not in first
    assert all("change_label" not in item for item in first["items"])

    stale = brief.view(date(2026, 12, 2))["boards"]["github"]
    assert (stale["status"], stale["data_date"]) == ("stale", "2026-12-01")
    assert "compared_date" not in stale
    assert all("change_label" not in item for item in stale["items"])

    current_board = brief.view()["boards"]["github"]
    assert current_board["compared_date"] == "2026-12-01"
    assert [item["change_label"] for item in current_board["items"]] == [
        "第 2 → 1 名", "新进本次榜单", "名次持平"]


def test_archived_trends_keep_their_history_but_never_join_four_boards(tmp_path):
    current = datetime(2026, 12, 1, 7, 5, tzinfo=BEIJING)
    brief = DailyBrief(AppStore(tmp_path), dict, clock=lambda: current, collect=lambda *_: {
        "status": "empty", "items": [], "sources": [], "method": "archive"})
    brief.prepare()
    calls = []

    def collect(config):
        calls.append(config["trend_keywords"])
        return [{"source_id": "ranked", "kind": "ranked", "source_name": "产业观察",
                 "scope": "upstream-board", "status": "ok", "items": [{
                     "id": "17", "title": "AI Agent", "url": "https://example.org/articles/17",
                     "rank": 4 - len(calls)}]}]

    def refresh(words):
        refresh_digest(brief.store, current, {"trend_keywords": words}, collect=collect)
        assert brief.view()["trends"] is None
        with brief.store.connection() as db:
            return read_digest(db, current.date())

    saved = refresh(["AI", "MCP"])
    assert saved["items"][0]["change"] == "baseline"
    current += timedelta(minutes=10)
    assert refresh(["MCP", "ai"]) == saved
    assert len(calls) == 1

    # The same upstream item moves one place after the query changes. Since
    # the scope has changed, its new observation is a baseline, not a rise.
    changed = refresh(["Agent"])
    assert len(calls) == 2 and changed["items"][0]["change"] == "baseline"
    assert changed["sources"][0]["previous_observed_at"] is None
    current += timedelta(days=1)
    brief.prepare()
    assert brief.view()["trends"] is None
    next_day = refresh(["Agent"])
    assert len(calls) == 3
    assert (next_day["items"][0]["change"], next_day["items"][0]["previous_rank"]) == ("up", 2)
    assert brief.view(date(2026, 12, 1))["trends"] is None
    with brief.store.connection() as db:
        assert read_digest(db, date(2026, 12, 1)) == changed


def test_morning_delivery_does_not_sample_forum_posts(tmp_path, monkeypatch):
    current = datetime(2026, 12, 1, 7, 5, tzinfo=BEIJING)
    config = {"wechat_daily_enabled": False}
    brief = DailyBrief(AppStore(tmp_path), lambda: config, project_root=tmp_path, clock=lambda: current)
    calls = []
    monkeypatch.setattr(daily_trends, "refresh_digest", lambda *a: calls.append("trends"))
    monkeypatch.setattr(wechat_delivery, "send_configured", lambda *a, **kw: calls.append(kw["day"]))
    run_supplements(brief)
    config["wechat_daily_enabled"] = True
    run_supplements(brief)
    assert calls == [current.date()]


def test_matching_post_is_not_a_research_input_even_on_old_shortlist_retry(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    day = "2026-12-14"
    item = {"id": "item", "title": "ExampleTool", "url": "https://example.org/tool"}
    post = {"title": "ExampleTool 中文热帖", "source": "V2EX", "url": "https://v2ex.com/t/42",
            "change_label": "新见分享", "observed_at": day}
    with store.connection(write=True) as db:
        daily_trends.create_table(db)
        db.execute("INSERT INTO daily_trend_digest VALUES(?,?,?,?)", (day,day,"[]",dump({"items":[post]})))
    prompts = []
    def generate(model, prompt):
        prompts.append(prompt)
        return {"selected": [], "deferred": [{"item_id": "item", "reason": "暂无新材料"}]}
    monkeypatch.setattr(product_editorial_selection.providers, "resolve_runtime",
                        lambda cfg: (SimpleNamespace(model="offline"), SimpleNamespace(generate_json=generate)))
    product_editorial.prepare(store, day, [item], {})
    with store.connection() as db:
        assert json.loads(db.execute("SELECT shortlist FROM product_editorial_selection").fetchone()[0]) == [item]
    product_editorial_selection.select_products([{**item, "trend_mentions": [post]}], [], config={})
    assert len(prompts) == 2
    for prompt in prompts:
        assert item["url"] in prompt and post["title"] not in prompt and post["url"] not in prompt


def test_editorial_evidence_remains_separate_from_bounded_same_name_mentions():
    titles = ["MacroNote+ 发布新版", "Note+Beta announced", "体验 Note+ 编辑器",
              "note+ for teams", "Note+ changelog", "AI"]
    digest = {"items": [{"source": "技术分享", "title": title, "url": f"https://example.org/{i}",
                         "change_label": "新见分享", "observed_at": "2026-12-01T00:00:00+00:00"}
                        for i, title in enumerate(titles)]}
    products = [{"title": "Note+", "discovery_sources": [{"kind": "official"}], "signals": []},
                {"title": "AI", "signals": []}, {"title": "Unrelated", "signals": []}]
    result = add_editorial_signals(products, digest)
    assert [m["title"] for m in result[0]["trend_mentions"]] == titles[2:4]
    assert all("待核实" in m["metrics_scope"] for m in result[0]["trend_mentions"])
    assert result[0]["discovery_sources"] == products[0]["discovery_sources"]
    assert result[0]["signals"] == [] and "trend_mentions" not in products[0]
    assert result[1:] == products[1:]
