from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest

from insight_os.app import hackernews_discovery as hn

END = datetime(2026, 11, 16, 3, tzinfo=timezone.utc)
START = END - timedelta(hours=48)


def hit(id="100", *, title="Show HN: Alpha – AI research briefs", hours=1, points=1, url="https://alpha.example/"):
    return {"objectID": id, "title": title, "created_at_i": int((END-timedelta(hours=hours)).timestamp()),
        "url": url, "points": points, "num_comments": 4, "author": "op", "_tags": ["story", "show_hn"]}


def search():
    return hn.HackerNewsDiscoverySource({}).search(window_start=START, window_end=END, cancelled=lambda: False)


def test_show_hn_uses_exact_window_keeps_low_point_ai_products_and_raw_signals(monkeypatch):
    calls = []
    def get(url, **kwargs):
        calls.append((url, kwargs))
        if url == hn.SEARCH_URL:
            return {"hits": [hit(), hit("101", hours=49), hit("102", hours=-1),
                hit("103", title="AI company raises funding"), hit("104", title="Show HN: A kitchen timer"), hit("105", url="http://127.0.0.1/admin")], "nbPages": 1}
        return {"id": 100, "type": "story", "by": "op", "kids": []}
    monkeypatch.setattr(hn.http, "get", get)
    result = search()
    assert [lead["id"] for lead in result["leads"]] == ["100"]
    lead = result["leads"][0]
    assert lead["event_type"] == "show_hn_post"
    assert lead["published_at"] == (END-timedelta(hours=1)).isoformat()
    assert lead["signals"][0]["points"] == 1
    assert lead["signals"][0]["created_at"] != lead["signals"][0]["collected_at"]
    assert calls[0][1]["params"]["tags"] == "show_hn"
    assert calls[0][1]["params"]["numericFilters"] == f"created_at_i>={int(START.timestamp())},created_at_i<={int(END.timestamp())}"
    assert "Authorization" not in calls[0][1]["headers"]


def test_native_comments_are_cited_and_submitter_is_not_verified_customer(monkeypatch):
    def get(url, **kwargs):
        if url == hn.SEARCH_URL:
            return {"hits": [hit()], "nbPages": 1}
        id = url.rsplit("/", 1)[-1].split(".")[0]
        if id == "100":
            return {"type": "story", "by": "op", "title": "Show HN: Alpha AI", "text": "I built an AI research tool.", "kids": [201, 202, 203]}
        return {"type": "comment", "by": "op" if id == "201" else "someone", "text": "<p>A public comment about workflow.</p>"}
    monkeypatch.setattr(hn.http, "get", get)
    result = search()
    lead = result["leads"][0]
    assert [entry["author_role"] for entry in lead["feedback"]] == ["submitter", "unknown"]
    assert len(lead["feedback"]) == 2
    assert all(entry["kind"] == "community_comment" for entry in lead["feedback"])
    assert all(urlsplit(entry["url"]).scheme == "https" and urlsplit(entry["url"]).hostname == "news.ycombinator.com" for entry in lead["sources"] + lead["feedback"])
    assert "<p>" not in lead["feedback"][0]["text"]


def test_ai_assisted_development_alone_is_not_product_function():
    assert not hn._ai_product("Show HN: A tiny factory game built with Claude", "I used Claude to write a game. Heavy AI assistance.")
    assert not hn._ai_product("Show HN: An AI-coded factory game", "A native terminal game about factories.")
    assert hn._ai_product("Show HN: A terminal factory game", "Adding Claude Code hooks sends the agent's responses into the game so users can review progress.")
    assert hn._ai_product("Show HN: Research briefs", "An AI-powered research tool that generates sourced summaries.")


def test_discovery_budget_covers_only_two_pages_two_details_four_comments(monkeypatch):
    calls = []
    def get(url, **kwargs):
        calls.append(url)
        if url == hn.SEARCH_URL:
            return {"hits": [hit(str(kwargs["params"]["page"]*100+i+1), points=i) for i in range(100)], "nbPages": 5}
        if int(url.rsplit("/", 1)[-1].split(".")[0]) < 1000:
            return {"type": "story", "kids": [1001, 1002, 1003]}
        return {"type": "comment", "text": "Public workflow question."}
    monkeypatch.setattr(hn.http, "get", get)
    result = search()
    assert result["received_count"] == 200
    assert len(result["leads"]) == 8
    assert len(calls) == 8
    assert result["partial"] is True
    assert any("后续页" in text for text in result["limitations"])


def test_index_failure_is_not_empty_success_and_does_not_leak_response(monkeypatch):
    def get(*args, **kwargs):
        raise hn.http.HTTPError("HTTP 403 secret-token", 403, "sensitive-body")
    monkeypatch.setattr(hn.http, "get", get)
    with pytest.raises(hn.HackerNewsDiscoveryError, match="HTTP 403") as error:
        search()
    assert "secret-token" not in str(error.value) and "sensitive-body" not in str(error.value)


def test_optional_details_failure_keeps_real_index_lead_with_limitation(monkeypatch):
    def get(url, **kwargs):
        if url == hn.SEARCH_URL:
            return {"hits": [hit()], "nbPages": 1}
        raise hn.http.HTTPError("HTTP 503", 503)
    monkeypatch.setattr(hn.http, "get", get)
    result = search()
    assert len(result["leads"]) == 1
    assert result["leads"][0]["feedback"] == []
    assert result["partial"] is True
    assert any("HTTP 503" in text for text in result["limitations"])


def test_optional_comment_failure_is_partial_without_dropping_real_story(monkeypatch):
    def get(url, **kwargs):
        if url == hn.SEARCH_URL:
            return {"hits": [hit()], "nbPages": 1}
        if url.endswith("100.json"):
            return {"type": "story", "kids": [201]}
        raise hn.http.HTTPError("HTTP 503", 503)
    monkeypatch.setattr(hn.http, "get", get)
    result = search()
    assert len(result["leads"]) == 1
    assert result["partial"] is True
    assert result["leads"][0]["feedback"] == []
    assert any("评论读取失败" in text for text in result["limitations"])


def test_deleted_story_and_dead_comments_are_not_evidence(monkeypatch):
    def get(url, **kwargs):
        if url == hn.SEARCH_URL:
            return {"hits": [hit("100", points=3), hit("101")], "nbPages": 1}
        if url.endswith("100.json"):
            return {"type": "story", "dead": True}
        if url.endswith("101.json"):
            return {"type": "story", "kids": [201]}
        return {"type": "comment", "dead": True, "text": "Should not be cited."}
    monkeypatch.setattr(hn.http, "get", get)
    result = search()
    assert [lead["id"] for lead in result["leads"]] == ["101"]
    assert result["leads"][0]["feedback"] == []


def test_cancelled_and_invalid_windows_do_not_call_network(monkeypatch):
    monkeypatch.setattr(hn.http, "get", lambda *args, **kwargs: pytest.fail("network should not run"))
    source = hn.HackerNewsDiscoverySource()
    with pytest.raises(hn.HackerNewsDiscoveryError, match="取消"):
        source.search(window_start=START, window_end=END, cancelled=lambda: True)
    with pytest.raises(hn.HackerNewsDiscoveryError, match="时间窗"):
        source.search(window_start=END, window_end=START, cancelled=lambda: False)
