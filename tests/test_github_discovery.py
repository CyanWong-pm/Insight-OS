from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from insight_os.app import github_discovery as github

NOW = datetime(2026, 11, 16, 3, tzinfo=timezone.utc)
START = NOW - timedelta(hours=48)


def repo(name="team/research-agent", *, created=None, pushed=None, **extra):
    return {"id": 101, "full_name": name, "name": name.split("/")[1], "description": "AI research assistant app that organizes source documents into research briefs.",
        "created_at": (created or NOW - timedelta(hours=3)).isoformat(), "pushed_at": (pushed or NOW).isoformat(),
        "html_url": "https://github.com/" + name, "homepage": "https://research.example/", "topics": ["ai-agent", "research"],
        "private": False, "fork": False, "archived": False, "is_template": False,
        "stargazers_count": 42, "forks_count": 3, "open_issues_count": 2, "license": {"spdx_id": "MIT"}, **extra}


def release(*, hours=2, draft=False, prerelease=False, published_at=None, **extra):
    return {"id": 202, "name": "Research Agent 1.0", "tag_name": "v1.0", "draft": draft, "prerelease": prerelease,
        "created_at": (NOW-timedelta(days=10)).isoformat(), "published_at": published_at or (NOW-timedelta(hours=hours)).isoformat(),
        "html_url": "https://github.com/team/research-agent/releases/tag/v1.0", "body": "Adds a document upload workflow and sourced brief output.", **extra}


def run(config=None, cancelled=lambda: False):
    return github.GitHubDiscoverySource({"GITHUB_DISCOVERY_WATCHLIST": []} if config is None else config).search(window_start=START, window_end=NOW, cancelled=cancelled)


def fake_api(monkeypatch, repos=None, releases=None, watchlist=None, search_error=None):
    calls = []
    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        parts = urlsplit(url)
        if parts.path == "/search/repositories":
            if search_error:
                raise search_error
            return {"items": repos if repos is not None else [repo()], "incomplete_results": False}
        if parts.path.endswith("/releases"):
            return releases if releases is not None else [release()]
        name = parts.path.removeprefix("/repos/")
        return (watchlist or {}).get(name, {})
    monkeypatch.setattr(github.http, "request", request)
    return calls


def test_exact_created_and_published_events_use_existing_http_and_raw_counters(monkeypatch):
    calls = fake_api(monkeypatch)
    result = run()
    assert [lead["event_type"] for lead in result["leads"]] == ["release_published", "repository_created"]
    assert result["leads"][1]["published_at"] == (NOW-timedelta(hours=3)).isoformat()
    assert result["leads"][0]["published_at"] == (NOW-timedelta(hours=2)).isoformat()
    assert result["leads"][0]["published_at"] != release()["created_at"]
    assert all(lead["signals"][0]["stars"] == 42 for lead in result["leads"])
    assert all("不是最近 48 小时增长" in lead["signals"][0]["metrics_scope"] for lead in result["leads"])
    assert all(lead["feedback"] == [] for lead in result["leads"])
    assert result["request_count"] == 2
    assert result["received_count"] == 2
    assert not result["partial"]
    query = parse_qs(urlsplit(calls[0][1]).query)["q"][0]
    assert "topic:ai-agent" in query and START.isoformat().replace("+00:00", "Z") in query
    assert "pushed:" not in query
    assert all(call[0] == "GET" for call in calls)
    assert all("Authorization" not in call[2]["headers"] for call in calls)
    assert all(call[2]["retries"] == 1 and call[2]["timeout"] == 12 for call in calls)


def test_old_repository_recent_push_is_not_a_new_product(monkeypatch):
    fake_api(monkeypatch, repos=[repo(created=NOW-timedelta(days=100), pushed=NOW)], releases=[release(hours=49)])
    assert run()["leads"] == []


@pytest.mark.parametrize("created", [NOW-timedelta(hours=49), NOW+timedelta(minutes=1)])
def test_repository_events_outside_supplied_window_are_excluded(monkeypatch, created):
    fake_api(monkeypatch, repos=[repo(created=created)], releases=[])
    assert run()["leads"] == []


def test_query_uses_documented_second_precision_but_local_filter_keeps_exact_boundary(monkeypatch):
    exact_start = START.replace(microsecond=500000)
    calls = fake_api(monkeypatch, repos=[repo(created=START.replace(microsecond=200000))], releases=[])
    result = github.GitHubDiscoverySource().search(window_start=exact_start, window_end=exact_start+timedelta(hours=48), cancelled=lambda:False)
    assert result["leads"] == []
    assert ".500000" not in parse_qs(urlsplit(calls[0][1]).query)["q"][0]


def test_unknown_or_day_only_dates_are_not_assumed_recent(monkeypatch):
    source = repo(created_at="2026-11-16")
    fake_api(monkeypatch, repos=[source], releases=[release(published_at="2026-11-16")])
    assert run()["leads"] == []


def test_release_can_be_recent_while_repository_is_old(monkeypatch):
    fake_api(monkeypatch, repos=[], watchlist={"team/research-agent": repo(created=NOW-timedelta(days=100))})
    result = run({"GITHUB_DISCOVERY_WATCHLIST": ["team/research-agent"]})
    assert len(result["leads"]) == 1
    assert result["leads"][0]["event_type"] == "release_published"
    assert {source["kind"] for source in result["leads"][0]["sources"]} == {"repository_metadata", "release_notes"}


def test_draft_prerelease_and_outside_window_releases_are_excluded(monkeypatch):
    fake_api(monkeypatch, repos=[], watchlist={"team/research-agent": repo()}, releases=[release(draft=True), release(prerelease=True), release(hours=49), release(hours=-1)])
    assert run({"GITHUB_DISCOVERY_WATCHLIST": ["team/research-agent"]})["leads"] == []


@pytest.mark.parametrize("change", [
    {"fork": True}, {"archived": True}, {"private": True}, {"is_template": True},
    {"description": "An awesome curated list of AI research tools."},
    {"description": "Gemini AI API key checker app for checking credentials."},
    {"description": "A small helper."},
    {"description": "A calendar application for teams.", "topics": ["calendar"]},
])
def test_product_gate_excludes_non_products_and_obvious_noisy_repository_classes(monkeypatch, change):
    calls = fake_api(monkeypatch, repos=[repo(**change)])
    assert run()["leads"] == []
    assert len(calls) == 1


def test_watchlist_targets_are_explicit_validated_and_request_budget_is_five(monkeypatch):
    watch = {f"owner{i}/product": repo(f"owner{i}/product") for i in range(5)}
    calls = fake_api(monkeypatch, repos=[repo()], watchlist=watch)
    result = run({"GITHUB_DISCOVERY_WATCHLIST": ["../bad", "owner0/product", "owner1/product", "owner2/product", "https://evil.example/secret"]})
    assert result["request_count"] == 5
    assert len(calls) == 5
    assert all(url.startswith("https://api.github.com/") for _, url, _ in calls)
    assert not any("owner2" in url or "evil.example" in url for _, url, _ in calls)


def test_config_token_is_memory_only_and_never_in_leads(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "global-token-not-for-this-call")
    calls = fake_api(monkeypatch)
    anonymous = run()
    assert all("Authorization" not in kwargs["headers"] for _, _, kwargs in calls)
    calls.clear()
    authenticated = run({"GITHUB_TOKEN": "configured-private-token"})
    assert all(kwargs["headers"]["Authorization"] == "Bearer configured-private-token" for _, _, kwargs in calls)
    assert "configured-private-token" not in str(authenticated)
    assert "global-token-not-for-this-call" not in str(anonymous)


def test_failed_search_can_preserve_successful_watchlist_release(monkeypatch):
    fake_api(monkeypatch, repos=[], search_error=github.http.HTTPError("HTTP 403 sensitive-response", 403), watchlist={"team/research-agent": repo()})
    result = run({"GITHUB_DISCOVERY_WATCHLIST": ["team/research-agent"]})
    assert result["partial"] and result["leads"]
    assert result["errors"][0]["http_status"] == 403
    assert "sensitive-response" not in str(result)


def test_all_source_errors_are_actionable_and_not_empty_success(monkeypatch):
    fake_api(monkeypatch, search_error=github.http.HTTPError("HTTP 429 private-provider-body", 429))
    with pytest.raises(github.GitHubDiscoveryError, match="429") as error:
        run()
    assert "private-provider-body" not in str(error.value)


def test_invalid_response_shape_is_not_reported_as_empty_success(monkeypatch):
    monkeypatch.setattr(github.http, "request", lambda *args, **kwargs: {"message": "not a search listing"})
    with pytest.raises(github.GitHubDiscoveryError, match="格式无效"):
        run()


def test_incomplete_search_marks_partial_even_without_request_failures(monkeypatch):
    monkeypatch.setattr(github.http, "request", lambda *args, **kwargs: {"items": [], "incomplete_results": True})
    result = run()
    assert result["partial"] is True
    assert result["errors"] == []
    assert any("incomplete_results" in message for message in result["limitations"])


def test_cancel_stops_before_any_request_and_between_steps(monkeypatch):
    calls = fake_api(monkeypatch)
    with pytest.raises(github.GitHubDiscoveryError, match="取消"):
        run(cancelled=lambda: True)
    assert not calls
    with pytest.raises(github.GitHubDiscoveryError, match="取消"):
        run(cancelled=lambda: bool(calls))
    assert len(calls) == 1


def test_source_urls_are_real_github_and_homepage_is_never_guessed(monkeypatch):
    source = repo(homepage="https://user:password@127.0.0.1/private", html_url="https://evil.example/repo")
    public_release = release(html_url="http://evil.example/release")
    fake_api(monkeypatch, repos=[source], releases=[public_release])
    for lead in run()["leads"]:
        assert lead["website"] == "https://github.com/team/research-agent"
        assert all(item["url"].startswith("https://github.com/team/research-agent") for item in lead["sources"])
        assert "password" not in str(lead)


def test_maximum_six_leads_and_explicit_empty_overrides_default_watchlist(monkeypatch):
    sources = [repo(f"owner{i}/product", id=i) for i in range(20)]
    calls = fake_api(monkeypatch, repos=sources, releases=[])
    result = run()
    assert len(result["leads"]) == 6
    assert len(calls) == 3
    assert not any("langgenius/dify" in url or "OpenHands/OpenHands" in url for _, url, _ in calls)
    assert any("配置的发布关注名单：空" in message for message in result["limitations"])


def test_fresh_watched_release_is_not_crowded_out_by_many_new_repositories(monkeypatch):
    sources = [repo(f"owner{i}/product", id=i) for i in range(20)]
    fake_api(monkeypatch, repos=sources, releases=[release()], watchlist={"team/research-agent": repo(created=NOW-timedelta(days=200))})
    result = run({"GITHUB_DISCOVERY_WATCHLIST": ["team/research-agent"]})
    assert len(result["leads"]) == 6
    assert result["leads"][0]["event_type"] == "release_published"
    assert result["leads"][0]["published_at"] == (NOW-timedelta(hours=2)).isoformat()


def test_topic_only_ai_product_preserves_exact_fetched_topics_in_source_excerpt(monkeypatch):
    source = repo("team/briefing", description="A research assistant app for organizing documents into briefs.", topics=["ai-agent", "research", "developer-tools"])
    fake_api(monkeypatch, repos=[source], releases=[])
    result = run()
    assert len(result["leads"]) == 1
    excerpt = result["leads"][0]["sources"][0]["excerpt"]
    assert "Repository-supplied topics: ai-agent, research, developer-tools" in excerpt
    assert github.AI.search(excerpt)
    assert "certified" not in excerpt and "官方认证" not in excerpt
    assert source["topics"] == ["ai-agent", "research", "developer-tools"]


def test_absent_topics_are_not_fabricated_in_source_excerpt():
    source = repo(topics=None)
    assert "topics:" not in github._repo_source(source, NOW.isoformat())["excerpt"].lower()


def test_default_watchlist_is_two_verified_public_product_repos_with_five_request_limit(monkeypatch):
    metadata = {name: repo(name, created=NOW-timedelta(days=300)) for name in github.DEFAULT_WATCHLIST}
    calls = fake_api(monkeypatch, repos=[], releases=[release()], watchlist=metadata)
    result = github.GitHubDiscoverySource().search(window_start=START, window_end=NOW, cancelled=lambda:False)
    assert result["request_count"] == 5
    assert len(calls) == 5
    assert {urlsplit(url).path for _, url, _ in calls} == {
        "/search/repositories", "/repos/langgenius/dify", "/repos/langgenius/dify/releases",
        "/repos/OpenHands/OpenHands", "/repos/OpenHands/OpenHands/releases"}
    assert {lead["event_type"] for lead in result["leads"]} == {"release_published"}
    assert all(lead["published_at"] == (NOW-timedelta(hours=2)).isoformat() for lead in result["leads"])
    assert any("默认发布关注名单仅为 langgenius/dify、OpenHands/OpenHands" in message for message in result["limitations"])


def test_explicit_watchlist_replaces_both_defaults_and_search_still_runs(monkeypatch):
    calls = fake_api(monkeypatch, repos=[], releases=[], watchlist={"team/research-agent": repo()})
    result = github.GitHubDiscoverySource({"GITHUB_DISCOVERY_WATCHLIST": ["team/research-agent"]}).search(window_start=START, window_end=NOW, cancelled=lambda:False)
    assert result["request_count"] == 3
    assert urlsplit(calls[0][1]).path == "/search/repositories"
    assert not any("langgenius/dify" in url or "OpenHands/OpenHands" in url for _, url, _ in calls)
    assert any("配置的发布关注名单：team/research-agent" in message for message in result["limitations"])


def test_explicit_empty_with_empty_search_does_not_query_defaults(monkeypatch):
    calls = fake_api(monkeypatch, repos=[], releases=[])
    result = github.GitHubDiscoverySource({"GITHUB_DISCOVERY_WATCHLIST": []}).search(window_start=START, window_end=NOW, cancelled=lambda:False)
    assert result["request_count"] == 1
    assert len(calls) == 1
    assert result["leads"] == []


def test_default_release_watch_runs_independently_when_new_repo_search_fails(monkeypatch):
    metadata = {name: repo(name, created=NOW-timedelta(days=300)) for name in github.DEFAULT_WATCHLIST}
    calls = fake_api(monkeypatch, search_error=github.http.HTTPError("HTTP 403 search quota", 403), watchlist=metadata)
    result = github.GitHubDiscoverySource().search(window_start=START, window_end=NOW, cancelled=lambda:False)
    assert len(calls) == 5
    assert result["partial"]
    assert len(result["leads"]) == 2
    assert all(lead["event_type"] == "release_published" for lead in result["leads"])


def test_default_known_products_do_not_turn_recent_push_or_old_releases_into_new_events(monkeypatch):
    metadata = {name: repo(name, created=NOW-timedelta(days=300), pushed=NOW) for name in github.DEFAULT_WATCHLIST}
    fake_api(monkeypatch, repos=[], releases=[release(hours=49)], watchlist=metadata)
    result = github.GitHubDiscoverySource().search(window_start=START, window_end=NOW, cancelled=lambda:False)
    assert result["leads"] == []
    assert result["request_count"] == 5
