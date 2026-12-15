from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from insight_os.app.store import AppStore
from insight_os.app.trend_observations import update_observations


START = datetime(2026, 12, 3, 5, 30, tzinfo=timezone(timedelta(hours=8)))


def item(key, rank=None, **extra):
    return {"id": key, "title": f"产品 {key}", "url": f"https://example.org/item?id={key}",
            "rank": rank, **extra}


def batch(items, source="industry", kind="ranked", status="ok", **extra):
    return {"source_id": source, "source_name": source, "kind": kind, "status": status, "items": items, **extra}


def poll(store, hour, *batches):
    return update_observations(store, list(batches), observed_at=START + timedelta(hours=hour))


def test_tracks_real_movements_and_retains_source_query_ids_across_restarts(tmp_path):
    store = AppStore(tmp_path)
    original = poll(store, 0, batch([item("a", 9), item("b", 6), item("c", 2)]))
    assert [row["rank"] for row in original["items"]] == [2, 6, 9]
    assert all(row["change"] == "baseline" for row in original["items"])

    # Neither a cached replay nor an incomplete response can establish a new rank.
    assert poll(store, 1, batch([item("a", 1)], status="cache"))["items"][0]["change"] == "cache"
    assert poll(store, 2, batch([item("a", 5)], status="partial"))["items"][0]["change"] == "partial"
    failed = poll(store, 3, batch([], status="failed", message="超时"))
    assert failed["sources"][0]["message"] == "超时" and not failed["items"]
    current = poll(AppStore(tmp_path), 4, batch([item("a", 5), item("d", 3), item("c", 2)]))
    assert [(row["item_id"], row["change"]) for row in current["items"]] == [
        ("d", "new"), ("a", "up"), ("c", "steady")]
    source = current["sources"][0]
    assert source["previous_observed_at"] == original["sources"][0]["observed_at"]
    assert [row["item_id"] for row in source["absent_from_sample"]] == ["b"]
    assert current["items"][1]["previous_rank"] == 9
    assert current["items"][1]["first_seen_at"] == original["observed_at"]
    identical = poll(store, 5, batch([item("a", 5), item("d", 3), item("c", 2)]))
    assert identical["sources"][0]["unchanged"] is True
    assert {row["change"] for row in identical["items"]} == {"steady"}

    empty = poll(store, 6, batch([], status="empty"))
    assert not empty["items"] and len(empty["sources"][0]["absent_from_sample"]) == 3
    assert poll(store, 7, batch([item("b", 6)]))["items"][0]["change"] == "returning"
    baseline = poll(store, 8, batch([item("b", 9)], scope="新的关键词"))
    assert baseline["items"][0]["change"] == "baseline"


def test_merges_exact_articles_but_keeps_distinct_threads_and_feed_order(tmp_path):
    store = AppStore(tmp_path)
    raw = item("a", 4, url="https://example.org/item?id=1&utm_source=test")
    same = item("alternate", 2, url="https://example.org/item?id=1")
    other = item("b", 1, url="https://example.org/item?id=2")
    first = poll(store, 0, batch([raw, item("a", 6)]), batch([other, same], "community", "feed"))
    assert len(first["items"]) == 2
    article, thread = first["items"]
    assert article["url"].endswith("id=1") and thread["url"].endswith("id=2")
    assert [match["source_id"] for match in article["sources"]] == ["industry", "community"]
    assert article["sources"][1]["rank"] is None
    assert article["id"] == poll(store, 1, batch([same], "community", "feed"))["items"][0]["id"]
    replay = poll(store, 2, batch([same, other], "community", "feed"))
    assert [(row["item_id"], row["change"]) for row in replay["items"]] == [
        ("alternate", "seen"), ("b", "returning")]
    rename = poll(store, 3, batch([{**same, "title": "产品改名"}], "community", "feed"))
    assert rename["items"][0]["change"] == "retitled"


def test_matching_slot_retries_are_atomic_and_freeze_the_first_good_result(tmp_path):
    store = AppStore(tmp_path)
    poll(store, 0, batch([], status="failed", batch_id="morning"))
    complete = batch([item("c", 2)], batch_id="morning")
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: poll(store, 1, complete), range(6)))
    assert results == [results[0]] * 6
    late_retry = poll(store, 2, batch([item("e", 1)], batch_id="morning"))
    assert late_retry["items"] == results[0]["items"]
    with pytest.raises(ValueError):
        poll(store, 3, batch([item("x", 1)]), batch([], status="unknown", source="other"))
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM trend_samples").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM trend_first_seen").fetchone()[0] == 1


def test_within_tier_rank_score_uses_only_recent_distinct_complete_platform_snapshots(tmp_path):
    store = AppStore(tmp_path)
    # Old history and degraded probes do not count as observations in the current window.
    poll(store, -200, batch([item("b", 1)]))
    poll(store, 0, batch([item("a", 3), item("c", 2)]))
    poll(store, 1, batch([item("a", 3), item("c", 2)]))
    poll(store, 2, batch([item("a", 3, title="新标题"), item("c", 2)]))
    poll(store, 3, batch([item("a", 9)], status="cache"))
    poll(store, 4, batch([item("a", 9)], status="partial"))
    poll(store, 5, batch([item("a", 2), item("b", 1)]))
    current = poll(store, 6, batch([item("a", 2), item("b", 1), item("d", 9)]))
    # 'd' is new, and priority precedes score. For the steady tier the weighted
    # score is allowed to sort differently from the raw platform ordering.
    assert current["items"][0]["item_id"] == "d"
    rows = {row["item_id"]: row for row in current["items"]}
    assert rows["a"]["sample_count"] == 3
    assert rows["a"]["appearance_count"] == 3 and rows["a"]["high_rank_count"] == 3
    assert rows["b"]["appearance_count"] == 2
    assert round(rows["b"]["trend_score"]) == 90
    assert all(row["rank"] > 0 for row in current["items"])

    for hour in range(7, 25):
        poll(store, hour, batch([item("a", 3), item("context", hour)]))
    last = poll(store, 25, batch([item("a", 2), item("d", 4), item("b", 1)]))
    assert all(row["sample_count"] == 12 for row in last["items"])
    assert last["items"][0]["item_id"] == "a"  # broader recent coverage outweighs b's raw rank
    feed = poll(store, 26, batch([item("a", 5), item("b", 1)], "sharing", "feed"))
    assert [row["item_id"] for row in feed["items"]] == ["a", "b"]
    assert all(row["trend_score"] is None and row["sample_count"] == 0 for row in feed["items"])
