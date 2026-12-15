"""Offline regressions for the shared four-board reading set."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from insight_os.app import daily_calls, daily_insights, daily_reading, daily_sources, product_editorial_selection
from insight_os.app.daily_repositories import repository_key
from insight_os.app.daily_brief import BEIJING, DailyBrief
from insight_os.app.daily_insight_clock import InsightClock
from insight_os.app.store import AppStore


def repo(name, rank=1):
    return {"id": "github:" + name.lower(), "source": "GitHub Trending", "title": name,
            "rank": rank, "url": "https://github.com/" + name, "summary": "A repository."}


def save(brief, day, main, extras=(), *, fallback=None, products_stale=False):
    stamp = day.isoformat()
    data = {"github": {"status": "stale" if fallback else "ok", "items": main, "data_date": fallback or stamp},
            "products": {"status": "stale" if products_stale else "partial", "items": [],
                         "data_date": "2026-10-01" if products_stale else stamp,
                         "discovered_repositories": [{"id": key, "url": "https://github.com/" + key,
                                                      "source": "GitHub"} for key in extras]}}
    with brief.store.connection(write=True) as db:
        db.execute("INSERT INTO daily_editions VALUES(?,?)", (stamp, json.dumps({"boards": data})))


def test_discovery_uses_beijing_calendar_not_rank_case_or_latest_edition(tmp_path):
    day = date(2026, 12, 1)
    brief = DailyBrief(AppStore(tmp_path), dict, clock=lambda: datetime(2026, 12, 22, 9, tzinfo=BEIJING))
    save(brief, day, [repo("Team/Main")], ["ORG/Note/releases/tag/v1", "team/main"])
    save(brief, day + timedelta(days=1), [repo("Team/Main")], ["More/Fresh"], fallback=day.isoformat())
    save(brief, day + timedelta(days=7), [repo("Other/Main"), repo("Org/NOTE", 2)], ["Test/Retired"], products_stale=True)
    save(brief, day + timedelta(days=8), [repo("team/main")], ["More/Fresh", "Test/Retired"])
    save(brief, day + timedelta(days=9), [repo("other/main")])
    before = brief.view(day)["boards"]["github"]
    assert before["items"][0]["discovery_state"] == "baseline"
    assert before["discovery_count"] == 2
    stale = brief.view(day + timedelta(days=1))["boards"]["github"]
    assert stale["items"][0]["discovery_state"] == "stale"
    assert stale["related_repositories"][0]["discovery_state"] == "new"
    week = brief.view(day + timedelta(days=7))["boards"]["github"]
    assert week["related_repositories"] == []
    assert [i["discovery_state"] for i in week["items"]] == ["new", "repeat"]
    again = brief.view(day + timedelta(days=8))["boards"]["github"]
    assert again["items"][0]["discovery_state"] == "returning"
    assert again["items"][0]["last_seen_date"] == day.isoformat()
    assert [i["discovery_state"] for i in again["related_repositories"]] == ["repeat", "new"]
    assert brief.view()["boards"]["github"]["items"][0]["discovery_state"] == "repeat"


def test_trending_expands_without_replacing_original_top_ten(tmp_path):
    now = datetime(2026, 12, 2, 8, tzinfo=BEIJING)
    html = "".join(f'<article class="Box-row"><h2><a href="/team/r{n}">repo</a></h2></article>'
                   for n in range(1, 17)).encode()
    def collect(key, *_):
        if key == "github":
            return daily_sources.collect_board("github", now=now, fetch=lambda url: html)
        return {"status": "empty", "items": [], "sources": [], "method": ""}
    brief = DailyBrief(AppStore(tmp_path), dict, clock=lambda: now, collect=collect)
    save(brief, now.date() - timedelta(days=1), [repo("team/r" + str(i), i) for i in range(1, 11)], ["team/r11"])
    brief.prepare()
    board = brief.view()["boards"]["github"]
    assert [r["rank"] for r in board["items"]] == list(range(1, 11))
    assert [r["rank"] for r in board["related_repositories"]] == [12, 13, 14]
    assert board["discovery_count"] == 3 and "trending_pool" not in board
    assert brief.published_item(now.date(), "github", "github:team/r13")["rank"] == 13


def test_morning_reads_extra_repos_and_skips_stale_main(tmp_path, monkeypatch):
    now = datetime(2026, 12, 2, 8, tzinfo=BEIJING)
    brief = DailyBrief(AppStore(tmp_path), dict, project_root=tmp_path, clock=lambda: now)
    save(brief, now.date(), [repo("team/old")], ["team/fresh"], fallback="2026-12-01")
    visited = []
    def record(store, root, edition, key, item, *args, **kwargs):
        visited.append(item["id"])
        return "ready"
    monkeypatch.setattr(daily_insights, "get_runtime_config", lambda root: {})
    monkeypatch.setattr(daily_insights, "_entry", record)
    counts = InsightClock(brief).run_morning()
    assert visited == ["github:team/fresh"]
    assert counts["github"] == {"stale": 1, "ready": 1}


def test_unselected_product_reading_is_independent_of_approval_and_legacy(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    item = {"id": "one", "title": "Notes", "url": "https://notes.example/",
            "summary": "Save your meeting notes and export Markdown.", "editorial_version": 1}
    boards = {"products": {"items": [item]}}
    day = "2026-12-02"
    def choose(*args, **kwargs):
        return {"selected": [], "deferred": [{"item_id": "one", "reason": "skip"}]}
    monkeypatch.setattr(product_editorial_selection, "select_products", choose)
    daily_insights._schema(store)
    daily_insights._store_report(store, (day,"products","one"), "old", {"summary": "Earlier V3"}, 0)
    daily_insights.prepare_insights(store, tmp_path, day, boards, config={}, read=lambda *a, **k: None)
    report = daily_insights.get_insight(store, day, "products", "one")
    assert report["reading_only"] and "approved_revision_id" not in report
    assert report["summary"] == item["summary"]
    with store.connection() as db:
        assert db.execute("SELECT state,approved_revision_id FROM product_editorial_items").fetchone()[:] == ("candidate",None)
        assert db.execute("SELECT payload FROM daily_domain_insights WHERE board='products'").fetchone()[0] == json.dumps({"summary":"Earlier V3"})


def test_guide_failure_only_reserves_sent_rows(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    sent = []
    def generate(model, prompt):
        rows = json.loads(prompt.splitlines()[-1])
        sent.append(len(rows))
        if len(sent) == 1:
            raise TimeoutError
        return {"items": [{"id": row["id"], "summary_zh": "第二批已成功读取"} for row in rows]}
    monkeypatch.setattr(daily_reading, "get_runtime_config", lambda _: {})
    monkeypatch.setattr(daily_reading.providers, "resolve_runtime",
                        lambda cfg: (SimpleNamespace(model="offline"), SimpleNamespace(generate_json=generate)))
    data = {"blogs": {"items": [{"id": str(i), "title": str(i), "summary": "Text"} for i in range(25)]}}
    for _ in range(2):
        daily_reading.enrich_daily_reading(store, tmp_path, data)
    assert sent == [12, 12, 1]
    assert sum("summary_zh" in i for i in daily_reading.apply_cached_reading(store,data)["blogs"]["items"]) == 13


def test_paper_batch_dedupes_versions_and_honors_history():
    now = datetime(2026, 12, 5, 12, tzinfo=BEIJING)
    raw = [{"paper": {"id": "2612." + name, "title": "Paper " + name, "upvotes": votes,
                      "publishedAt":"2026-12-04T01:00:00Z", "summary": "Abstract."}}
           for name, votes in [("11111", 9), ("22222v1", 8), ("22222v2", 7), ("33333", 4), ("44444", 3), ("55555", 1)]]
    board = daily_sources.collect_board("paper", now=now, fetch=lambda _: json.dumps(raw).encode(),
                                        excluded_papers={"arxiv:2612.11111"}, paper_limit=3)
    assert [i["id"] for i in board["items"]] == ["arxiv:2612.22222","arxiv:2612.33333","arxiv:2612.44444"]


def test_repository_aliases_collapse_across_source_types_but_not_organizations():
    rows = [
        {"id": "github:example/notes.GIT"},
        {"url": "https://github.com/Example/Notes/releases/tag/v1?ref=feed"},
        {"url": "https://api.github.com/repos/EXAMPLE/notes"},
        {"source_url": "https://github.com/Example/Notes.git"},
    ]
    assert {repository_key(row) for row in rows} == {"github:example/notes"}
    html = "".join(f'<article class="Box-row"><h2><a href="/{repo}">name</a></h2></article>'
                   for repo in ["Example/Notes.git", "example/notes", "Other/Notes"]).encode()
    items, _ = daily_sources._github(lambda _: html)
    assert [i["id"] for i in items] == ["github:example/notes", "github:other/notes"]
    assert items[0]["url"] == "https://github.com/Example/Notes"


def test_repository_reuse_checks_original_commit_and_other_evidence(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    evidence = {"commit": "a" * 40, "license": "MIT", "issue": "Docs"}
    edited = []
    def research(out, fetch):
        out.extra["commit"] = evidence["commit"]
        for i, facts in enumerate(evidence.values()):
            ref = out.add(i, "README", out.item["url"], facts)
            out.section(i, "内容", facts, [ref])
    monkeypatch.setattr(daily_insights.analyzers, "_github", research)
    monkeypatch.setattr(daily_insights, "_edit", lambda *a, **k: edited.append(1) or "source")
    def day(n):
        item = repo("team/notes", rank=n)
        stamp = f"2026-12-{n:02}"
        counts = daily_insights.prepare_insights(store, tmp_path, stamp, {"github": {"items": [item]}}, config={})
        return counts["github"], daily_insights.get_insight(store, stamp, "github", item["id"])
    assert day(1)[0] == {"ready": 1}
    assert day(2)[0] == {"reused": 1}
    assert day(3)[1]["reused_from"] == "2026-12-01"
    assert len(edited) == 1
    for n, (key, value) in enumerate([("license", "Apache"), ("issue", "Tests"), ("commit", "b"*40)], 4):
        evidence[key] = value
        assert day(n)[0] == {"ready": 1}
    assert len(edited) == 4


def test_only_sent_daily_calls_consume_budget_and_unknown_calls_do_not_replay(tmp_path):
    store = AppStore(tmp_path)
    runtime = SimpleNamespace(provider="test", model="offline")
    entered, release = Event(), Event()
    def timeout():
        entered.set()
        assert release.wait(10)
        raise TimeoutError("do not log provider's body")
    def run(item, call):
        return daily_calls.request(store, {"daily_model_call_limit": 2}, runtime, "guide", "private text", call, item_id=item)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(run, "one", timeout)
        try:
            assert entered.wait(5)
            with pytest.raises(daily_calls.DailyCallPaused):
                run("one", lambda: pytest.fail("in flight"))
        finally:
            release.set()
        with pytest.raises(TimeoutError):
            first.result()
    with pytest.raises(daily_calls.DailyCallPaused):
        run("one", lambda: pytest.fail("outcome unknown"))
    assert run("two", lambda: "received") == "received"
    with pytest.raises(daily_calls.DailyCallPaused):
        run("three", lambda: pytest.fail("quota exceeded"))
    with store.connection() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM daily_model_calls ORDER BY id")]
        assert [r["status"] for r in rows] == ["unknown", "received"]
        assert "private text" not in str(rows) and "provider's body" not in str(rows)


def test_staged_reading_before_publication_cannot_expose_tomorrows_edition(tmp_path, monkeypatch):
    now = datetime(2026, 12, 2, 4, 51, tzinfo=BEIJING)
    def collect(key, *_):
        return {"status": "ok", "items": [{"id": key+"1", "title": key}], "method": "", "sources": []}
    brief = DailyBrief(AppStore(tmp_path), dict, clock=lambda: now, project_root=tmp_path, collect=collect)
    save(brief, now.date() - timedelta(days=1), [repo("team/yesterday")])
    clock = InsightClock(brief)
    monkeypatch.setattr(daily_insights, "get_runtime_config", lambda root: {})
    monkeypatch.setattr(daily_insights, "_entry", lambda *args, **kwargs: "ready")
    assert brief.prepare()["state"] == "prefetched"
    assert clock.run_morning()["state"] == "not_due"
    assert clock.run_morning(include_staged=True) == {"blogs": {"ready": 1}, "paper": {"ready": 1}}
    assert brief.view()["date"] == "2026-12-01"
    with pytest.raises(KeyError):
        brief.published_item(now.date(), "paper", "paper1")


def test_unexpected_editor_failure_does_not_block_other_items_or_loop_each_minute(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    stamp = "2026-12-02"
    boards = {"github": {"items": [repo("team/first"), repo("team/second")]}}
    monkeypatch.setattr(daily_insights.analyzers, "_github", lambda out, fetch: out.listing())
    def edit(store, report, *args, **kwargs):
        if report["item_id"] == "github:team/first":
            raise RuntimeError("private model error")
        return "source"
    monkeypatch.setattr(daily_insights, "_edit", edit)
    def run():
        return daily_insights.prepare_insights(store, tmp_path, stamp, boards, config={})["github"]
    assert run() == {"failed": 1, "partial": 1}
    report = daily_insights.get_insight(store, stamp, "github", "github:team/first")
    assert report["status"] == "failed" and "private model error" not in str(report)
    assert run() == {"deferred": 1, "cached": 1}
