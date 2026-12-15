from datetime import datetime, timedelta, timezone
import json
from urllib.parse import parse_qs, urlsplit

from insight_os.app import community_sources as sources
from insight_os.app.daily_community import PublicDiscussion, get_community
from insight_os.app.daily_insight_clock import InsightClock
from insight_os.app.daily_brief import DailyBrief
from insight_os.app.store import AppStore

NOW = datetime(2026, 12, 14, 10, tzinfo=timezone.utc)
DAY = NOW.date().isoformat()
ITEM = {"title": "Motion Editing with Point Tracks", "url": "https://example.org/blog/point-tracks/",
        "id": "blog:track", "source": "Official", "source_url": "https://example.org/feed.xml"}
STAMP = int((NOW - timedelta(days=1)).timestamp())


def test_hn_requires_matching_link_thread_and_substantive_text():
    def get(url):
        params = parse_qs(urlsplit(url).query)
        assert params["numericFilters"] == [f"created_at_i>{int((NOW - timedelta(days=30)).timestamp())}"]
        if params["tags"] == ["story"]:
            return json.dumps({"hits": [
                {"objectID": 2, "title": ITEM["title"], "url": "https://other.org/blog/point-tracks", "num_comments": 3},
                {"objectID": 3, "title": ITEM["title"], "url": ITEM["url"] + "?utm_source=hn", "num_comments": 2}
            ]})
        assert params["tags"] == ["comment,story_3"]
        post = {"story_id": 3, "objectID": "9", "author": "anon", "created_at_i": STAMP,
                "comment_text": "<p>Maintaining background detail is challenging.</p>"}
        return json.dumps({"hits": [post, dict(post, story_id=4), dict(post, comment_text="[deleted]")]})
    row, = sources.hacker_news(ITEM, get, NOW)
    assert row["url"].endswith("item?id=9") and "<p>" not in row["excerpt"]
    assert sources._key("https://arxiv.org/pdf/2612.12345v3.pdf") == "arxiv.org/abs/2612.12345"
    assert not sources._same_title("Weaver", "Weaver for video editing")


def test_public_run_keeps_one_snapshot_per_feed_and_opens_no_unrelated_posts(tmp_path):
    store = AppStore(tmp_path)
    calls = []
    def get(url):
        calls.append(url)
        if url.startswith("https://www.reddit.com/"):
            raise OSError("403")
        if url == sources.TECHMEME:
            return b'<rss><channel><item><title>A related investigation</title><link>https://www.techmeme.com/1</link><pubDate>Sun, 13 Dec 2026 09:00:00 GMT</pubDate><description><![CDATA[<a href="https://example.org/blog/point-tracks/">Article</a>]]></description></item></channel></rss>'
        if url == sources.DEV:
            return json.dumps([{"title":ITEM["title"], "url":"https://dev.to/a/p", "published_at": NOW.isoformat()},
                               {"title":"A random AI article", "url":"https://dev.to/b/p", "published_at": NOW.isoformat()}])
        assert url.startswith(sources.HN)
        return b'{"hits":[]}'
    boards = {"blogs": {"items": [ITEM, dict(ITEM, title="Other", id="b", url="https://example.org/other")]},
              "github": {"status": "stale", "items": [dict(ITEM, id="stale")]}}
    batch = PublicDiscussion(store, get=get, now=NOW, media={})
    batch.run(DAY, boards)
    assert get_community(store, DAY, "github", "stale") is None
    assert calls.count(sources.DEV) == calls.count(sources.TECHMEME) == 1
    assert sum("reddit.com" in url for url in calls) == 1
    assert not get_community(store, DAY, "blogs", "b")["items"]
    packet = get_community(store, DAY, "blogs", ITEM["id"])
    assert {row["platform"] for row in packet["items"]} == {"Techmeme","DEV Community"}
    assert {row["name"]:row["status"] for row in packet["sources"]}["Reddit"] == "failed"
    count = len(calls)
    batch.run(DAY, boards)
    assert len(calls) == count
    fallback = PublicDiscussion(store, get=lambda url: (_ for _ in ()).throw(OSError()), now=NOW+timedelta(hours=7), media={})
    fallback.run(DAY, boards)
    after = get_community(store, DAY, "blogs", ITEM["id"])
    assert after["items"] == packet["items"]
    assert {row["name"]:row["status"] for row in after["sources"]}["Techmeme"] == "partial"


def test_discussion_survives_missing_editorial_report_and_is_not_in_primary_sources(tmp_path):
    store = AppStore(tmp_path)
    brief = DailyBrief(store, dict, clock=lambda: NOW)
    clock = InsightClock(brief)
    record = {"url": "https://www.producthunt.com/products/test?comment=4", "kind": "maker_statement",
              "excerpt": "We are still developing a desktop app.", "source_date": NOW.isoformat(), "author_role":"maker"}
    item = dict(ITEM, source="Product Hunt", discovery_sources=[
        record, record, dict(record, url="https://www.producthunt.com/products/test?comment=5",
                             author_role="unknown", author="[REDACTED]"),
        dict(record, url="https://unrelated.example/"), dict(record, url="https://www.producthunt.com/too-old",
        source_date=(NOW-timedelta(days=31)).isoformat())])
    boards = {"products": {"items": [item], "status": "ok", "sources": []}}
    with store.connection(write=True) as db:
        db.execute("INSERT INTO daily_editions VALUES(?,?)", (DAY,json.dumps({"boards":boards})))
    PublicDiscussion(store, get=lambda _:b'{}', now=NOW, media={}).run(DAY, boards)
    detail = clock.detail(NOW.date(), "products", ITEM["id"])
    assert detail["insight"] is None
    assert [r["kind"] for r in detail["community"]["items"]] == ["maker","comment"]
    assert "author" not in detail["community"]["items"][1]
    assert "community" not in brief.view()["boards"]["products"]["items"][0]


def test_source_failures_are_not_empty_and_video_metadata_is_not_a_quote(tmp_path):
    def media(item, data):
        assert "private" not in item
        return [{"url":"https://www.youtube.com/watch?v=1234567890A","title":"a comparison",
                 "excerpt":"Demo", "kind":"video", "published_at":NOW.isoformat(), "approximate":True}]
    batch = PublicDiscussion(AppStore(tmp_path), now=NOW, get=lambda url:b'{"hits":[]}', media={"YouTube":media})
    packet = batch.collect("blogs", dict(ITEM, private="private"), extra=True)
    row, = packet["items"]
    assert row["kind"] == "video" and "published_at" not in row
    assert {s["name"]:s["status"] for s in packet["sources"]}["Hacker News"] == "empty"
    skipped = batch.collect("products", dict(ITEM, title="Weaver"), extra=True)
    assert "YouTube" not in {s["name"] for s in skipped["sources"]}
