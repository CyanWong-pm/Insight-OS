from datetime import datetime
import json

from insight_os.app import daily_insights, pipeline, product_editorial
from insight_os.app.daily_brief import BEIJING, DailyBrief, PH_METHOD
from insight_os.app.daily_insight_clock import InsightClock
from insight_os.app.source_reader import ReadPage
from insight_os.app.store import AppStore

DAY = "2026-12-14"
NOW = datetime(2026, 12, 14, 6, 40, tzinfo=BEIJING)


def product(i):
    return {"id": f"example-{i}", "name": f"Example{i}", "website":f"https://example{i}.org/",
            "url":f"https://www.producthunt.com/products/example{i}", "description":"Video editing for product demonstrations.",
            "source":"producthunt", "source_date":"2026-12-13T08:01:00+00:00", "signals":[{"source":"producthunt", "rank":i}],
            "sources":[{"title":"Discussion","kind":"community_comment","excerpt":"Can my existing clips be imported?",
                        "url":f"https://www.producthunt.com/products/example{i}?comment=3", "author":"Account", "author_role":"unknown",
                        "source_date":"2026-12-13T09:07:00Z"}]}


def test_daily_product_board_ignores_cross_source_cache_and_keeps_full_ranked_set(tmp_path, monkeypatch):
    brief = DailyBrief(AppStore(tmp_path), dict, clock=lambda: NOW)
    job = brief.store.create_job("collect")
    brief.store.claim_job()
    brief.store.update_job(job["id"], checkpoint={"collection_result":{"window_end":NOW.isoformat(),
                           "candidates":[product(101)],"source_status":{}}})
    with brief.store.connection(write=True) as db:
        db.execute("UPDATE jobs SET status='completed' WHERE id=?", (job["id"],))

    def collect(**kw):
        assert kw["config"]["daily_product_top"] and not kw["config"]["codex_web_search"]
        assert kw["config"]["daily_product_now"] == NOW
        ph = {"status":"ok","candidate_count":9,"received_count":14}
        return {"window_end":NOW.isoformat(), "candidates":[product(i) for i in range(2,11)],
                "product_day":"2026-12-13","product_limit":50, "source_status":{"producthunt":ph, "reddit":{"status":"failed"}}}
    monkeypatch.setattr(pipeline, "collect_products", collect)
    data = brief._collect("products", NOW, set(), {"codex_web_search":True}, True)
    assert data["method"] == PH_METHOD and data["product_day"] == "2026-12-13"
    assert data["status"] == "ok" and data["sources"][0]["received_count"] == 14
    assert [item["product_rank"] for item in data["items"]] == list(range(2,11))
    assert data["items"][0]["discovery_sources"][0]["author_role"] == "unknown"
    merged = brief._merge_board("products", data, {"items":[brief._product_entry(product(101))],"data_date":DAY},DAY,NOW.isoformat())
    assert merged["items"] == data["items"]
    new = dict(data, product_day="2026-12-14", items=[], status="failed")
    stale = brief._merge_board("products", new, merged, DAY, NOW.isoformat())
    assert stale["status"] == "stale" and stale["product_day"] == "2026-12-13"
    assert stale["items"] == data["items"]


def test_prelaunch_replies_stay_in_discussion_only(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from insight_os.app import community_sources, product_editorial_research, product_editorial_selection
    store = AppStore(tmp_path)
    item = DailyBrief(store, dict, clock=lambda: NOW)._product_entry(product(1))
    current, = item["discovery_sources"]
    old = dict(current, excerpt="Old build feedback", source_date="2026-12-10T08:00:00Z")
    item["discovery_sources"] = [old, dict(old, source_date=None), current]
    assert "发布前" in next(community_sources.launch_feedback(item))["title"]
    assert len(list(community_sources.launch_feedback(item, current_only=True))) == 1
    seed = product_editorial_research._seed(item, store)
    assert old["excerpt"] not in json.dumps(seed) and current["excerpt"] in json.dumps(seed)

    def select(model, prompt):
        assert old["excerpt"] not in prompt and current["excerpt"] in prompt
        return {"selected": [], "deferred": [{"item_id": item["id"], "reason": "缺少原文"}]}

    monkeypatch.setattr(product_editorial_selection.providers, "resolve_runtime",
                        lambda cfg: (SimpleNamespace(model="test"), SimpleNamespace(generate_json=select)))
    product_editorial_selection.select_products([item], [], config={})


def test_all_products_are_read_before_extra_research_including_website_and_limitations(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    brief = DailyBrief(store, dict, clock=lambda: NOW)
    items = [brief._product_entry(product(i)) for i in range(1,9)]
    entries = {"products":{"items":items,"editorial_version":1,"status":"ok"}}
    sequence = []
    def read(url, kind, **kw):
        if "example8.org" in url:
            raise ValueError("unavailable")
        name = url.split("/")[2].split(".")[0]
        excerpt = {"homepage":"Import your product clip.","docs":"Open Clips and select a file.", "pricing":"Costs $10 per month."}[kind]
        return ReadPage(url,name,excerpt,NOW.isoformat(),kind,links=[url+"pricing",url+"docs"])
    def scout(store, day, batch, config, select):
        for item in batch:
            reading = daily_insights.get_insight(store, day, "products", item["id"])
            assert reading["reading_only"] and reading["sections"]
            kinds = {s["kind"] for s in reading["sources"]}
            if item["id"] != "example-8":
                assert {"homepage","docs","pricing","community_comment"} <= kinds
            else:
                assert "homepage" not in kinds and reading["status"] == "partial"
            sequence.append(item["id"])
    monkeypatch.setattr(product_editorial, "_choose", scout)
    daily_insights.prepare_insights(store,tmp_path,DAY,entries,config={},read=read)
    assert sequence == [i["id"] for i in items]
    assert len(sequence) == 8


def test_community_reads_are_cached_even_if_the_primary_reader_does_not_yet_have_a_report(tmp_path,monkeypatch):
    from insight_os.app import daily_community, community_sources
    store=AppStore(tmp_path)
    item={"id":"b","title":"A specific long blog post","url":"https://example.org/post"}
    boards={"blogs":{"items":[item], "status":"ok"}}
    brief=DailyBrief(store,lambda:{"daily_community":True},clock=lambda:NOW)
    clock=InsightClock(brief)
    with store.connection(write=True) as db:
        db.execute("INSERT INTO daily_editions VALUES(?,?)",(DAY,json.dumps({"boards":boards})))
    count=[]
    def fake(url):
        count.append(url)
        return b'{"hits":[]}'
    monkeypatch.setattr(daily_insights,"prepare_insights",lambda *args,**kwargs:{"blogs":{"cached":1}})
    monkeypatch.setattr("insight_os.app.daily_insight_clock.PublicDiscussion",
                        lambda store: daily_community.PublicDiscussion(store,now=NOW,get=fake,media={}))
    assert clock.run_morning() == {"blogs":{"cached":1}}
    assert clock.detail(NOW.date(),"blogs","b")["community"]["items"] == []
    clock.run_morning()
    assert count.count(community_sources.DEV)==1
