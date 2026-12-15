"""Product Hunt featured launches form a separate, Pacific-calendar snapshot."""
from datetime import datetime
import json

import pytest

from insight_os.app import discovery
from insight_os.research.lib.http import HTTPError
from insight_os.research.lib.intl import producthunt


NOW = "2026-12-14T06:30:00+08:00"
START = "2026-12-13T08:00:00+00:00"


def launch(n, *, rank=None, votes=1, featured=START):
    return {"id": str(n), "name": f"Tool {n}", "url": f"https://www.producthunt.com/posts/tool-{n}",
            "website": f"https://tool{n}.example/", "tagline": "Research assistant",
            "description": "Takes a folder of documents and creates a sourced report.",
            "topics": {"nodes": [{"name": "Artificial Intelligence", "slug": "artificial-intelligence"}]},
            "dailyRank": rank, "votesCount": votes, "createdAt": "2026-10-18T08:00:00Z", "featuredAt": featured}


def page(rows, cursor=None):
    return {"data": {"posts": {"nodes": rows, "pageInfo": {"hasNextPage": bool(cursor), "endCursor": cursor}}}}


@pytest.fixture()
def run(tmp_path, monkeypatch):
    requests = []
    saved = []

    class Empty:
        def __init__(self, config):
            pass

        def search(self, **kwargs):
            return {"leads": [], "received_count": 0, "limitations": [], "transport": "test"}

    class Reddit:
        def __init__(self, config):
            self.config = config

        def search(self, **kwargs):
            assert "SCRAPECREATORS_API_KEY" not in self.config
            posts = [{"id": str(i), "title": "AI assistant", "selftext": "Notes about this product.",
                      "created_at": START, "url": f"https://tool{i}.example/?ref=post", "score": 1, "comments": 4,
                      "permalink": f"https://www.reddit.com/r/Test/comments/{i}/tool/"}
                     for i in (1, 999)]
            return {"posts": posts, "received_count": 2, "transport": "public_json", "limitations": []}

    monkeypatch.setattr(discovery, "HackerNewsDiscoverySource", Empty)
    monkeypatch.setattr(discovery, "GitHubDiscoverySource", Empty)
    monkeypatch.setattr(discovery, "RedditDiscoverySource", Reddit)

    def collect(*pages, now=NOW, resume=None):
        responses = iter(pages)

        def post(url, json_data, **kwargs):
            requests.append(json_data)
            assert kwargs["max_429_retries"] == 1
            response = next(responses)
            if isinstance(response, Exception):
                raise response
            return response

        monkeypatch.setattr(producthunt, "post", post)
        result = discovery.collect_products(
            data_dir=tmp_path,
            config={"daily_product_top": True, "daily_product_now": datetime.fromisoformat(now),
                    "PRODUCTHUNT_ACCESS_TOKEN": "test-token", "SCRAPECREATORS_API_KEY": "paid-key", "codex_web_search": True},
            progress=lambda *_: None, checkpoint=saved.append, saved_checkpoint=resume or {}, cancelled=lambda: False)
        assert "codex_live" not in result["source_status"]
        assert result["source_status"]["reddit"]["status"] == "ok"
        assert "test-token" not in json.dumps(saved)
        return result

    collect.requests = requests
    collect.saved = saved
    return collect


def test_ph_rank_before_votes_correct_window_no_unrelated_leads_or_six_product_cap(run):
    items = [launch(2, rank=2, votes=8), launch(5, votes=700), launch(6, votes=720),
             launch(1, rank=1), launch(4, rank=8), launch(3, rank=3), launch(7, rank=4),
             launch(9, featured="2026-12-13T07:59:59Z"), launch(10, featured="2026-12-13T22:30:01Z"),
             {**launch(11), "topics": {"nodes": []}}]
    result = run(page(items))
    assert result["product_day"] == "2026-12-13"
    assert result["product_limit"] == 50
    assert result["source_status"]["producthunt"]["window_start"] == START
    assert "featured: true" in run.requests[0]["query"]
    assert "order: RANKING" in run.requests[0]["query"]
    assert run.requests[0]["variables"]["postedAfter"] == START
    assert run.requests[0]["variables"]["postedBefore"] == "2026-12-13T22:30:00+00:00"
    rows = result["candidates"]
    assert [i["source_external_id"] for i in rows] == ["1", "2", "3", "7", "4", "6", "5"]
    assert [i["signals"][0].get("rank") for i in rows] == [1, 2, 3, 4, 8, None, None]
    assert [s["source"] for s in rows[0]["signals"]] == ["producthunt", "reddit"]
    assert not any(i["recommended"] for i in rows)
    assert all(i["source"] == "producthunt" for i in rows)


@pytest.mark.parametrize("now,start", [
    ("2026-06-01T19:00:00+08:00", "2026-06-01T07:00:00+00:00"),
    ("2026-03-08T20:00:00+08:00", "2026-03-08T08:00:00+00:00"),
    ("2026-11-01T20:00:00+08:00", "2026-11-01T07:00:00+00:00"),
])
def test_pacific_midnight_uses_its_own_dst_offset(run, now, start):
    result = run(page([]), now=now)
    assert result["candidates"] == []
    assert result["source_status"]["producthunt"]["status"] == "empty"
    assert run.requests[0]["variables"]["postedAfter"] == start


def test_later_page_throttling_keeps_exact_matches_without_duplicate_rank_or_secrets(run):
    result = run(page([launch(1, rank=4)], "p2"), page([launch(1, rank=3), launch(2)], "p3"),
                 HTTPError("private-response", 429))
    assert [r["variables"]["after"] for r in run.requests] == [None, "p2", "p3"]
    assert [i["name"] for i in result["candidates"]] == ["Tool 1", "Tool 2"]
    assert result["candidates"][0]["signals"][0]["rank"] == 3
    assert result["source_status"]["producthunt"]["partial"]
    assert "private-response" not in json.dumps(run.saved)


def test_first_page_failure_does_not_promote_other_sources_or_report_empty(run):
    result = run(HTTPError("private-response", 429))
    assert result["candidates"] == []
    ph = result["source_status"]["producthunt"]
    assert ph["status"] == "failed" and "429" in ph["message"]
    assert "private-response" not in json.dumps(run.saved)


def test_limit_and_day_boundary_never_reuse_wrong_checkpoint(run):
    result = run(*(page([launch(i) for i in range(start, start + 20)], str(start)) for start in (1, 21, 41)))
    assert [r["variables"]["first"] for r in run.requests] == [20, 20, 10]
    assert len(result["candidates"]) == 50
    assert result["source_status"]["producthunt"]["partial"]
    saved = run.saved[-1]
    assert run(resume=saved) == result
    assert len(run.requests) == 3
    assert run(page([]), resume=saved, now="2026-12-14T16:01:00+08:00")["candidates"] == []
    assert run.requests[-1]["variables"]["postedAfter"] == "2026-12-14T08:00:00+00:00"


def test_comment_metadata_distinguishes_makers_and_unverified_replies(run):
    item = launch(1)
    item["makers"] = [{"username": "creator"}]
    item["comments"] = {"nodes": [
        {"body": "I made it.", "createdAt": START, "url": item["url"] + "#comment-1",
         "user": {"username": "Creator"}, "replies": {"nodes": [
             {"body": "Does it export PDF?", "url": item["url"] + "#reply-1", "user": {"username": "reader"}}]}}]}
    sources = run(page([item]))["candidates"][0]["sources"]
    maker, reader = sources[1:3]
    assert maker["kind"] == "maker_statement" and maker["author_role"] == "maker"
    assert maker["author"] == "Creator" and maker["url"].endswith("#comment-1") and maker["source_date"] == START
    assert reader["kind"] == "community_comment" and reader["author_role"] == "unknown"
    assert reader["author"] == "reader" and "source_date" not in reader


def test_hidden_accounts_and_misleading_comment_links_never_replace_the_ph_redirect(run):
    entry = "https://www.producthunt.com/r/redirect1"
    redacted = {"username": "[REDACTED]", "name": "[REDACTED]"}
    record = {**launch(1), "name": "Example AI", "website": entry + "?utm_source=app",
              "makers": [redacted], "comments": {"nodes": [
                  {"body": "Refer to “https://example.ai/SKILL.md”", "user": redacted},
                  {"body": "Another tool https://github.com/owner/example", "user": redacted},
              ]}}
    item = run(page([record]))["candidates"][0]
    assert item["website"] == entry and not item.get("source_urls")
    assert all(s["author_role"] == "unknown" and not s["author"] for s in item["feedback"])
    assert all(s["kind"] == "community_comment" for s in item["sources"][1:])
    assert "[REDACTED]" not in json.dumps(item)
    assert discovery.product_url("https://example.ai/SKILL.md”") == "https://example.ai/SKILL.md"


def test_explicit_launch_url_may_link_support_without_overriding_ph_redirect(run):
    redirect = "https://www.producthunt.com/r/redirect1"
    record = {**launch(1), "name": "Tool1", "website": redirect, "description": "Visit https://tool1.example/."}
    item = run(page([record]))["candidates"][0]
    assert item["website"] == redirect and item["source_urls"] == ["https://tool1.example/"]
    assert [s["source"] for s in item["signals"]] == ["producthunt", "reddit"]
