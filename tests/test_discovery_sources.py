from __future__ import annotations

import copy
from datetime import timedelta

import pytest

from insight_os.app import discovery
from test_app_discovery import NOW, EXCERPT, setup, run, ph_item


def lead(source="hackernews", name="Gamma", hours=2, website="https://gamma.example/"):
    url = "https://news.ycombinator.com/item?id=123" if source == "hackernews" else "https://github.com/example/" + name
    return {"id": name, "name": name, "tagline": "AI research product", "description": EXCERPT,
            "website": website, "url": url, "published_at": (NOW-timedelta(hours=hours)).isoformat(),
            "event_type": "show_hn_post" if source == "hackernews" else "repository_created",
            "sources": [{"title": name, "url": url, "kind": "launch_record" if source == "hackernews" else "repository", "excerpt": EXCERPT}],
            "signals": [{"score": 20, "comments": 3} if source == "hackernews" else {"stars": 42, "forks": 2, "metrics_scope": "累计快照，不是48小时增速"}],
            "feedback": [{"url": "https://news.ycombinator.com/item?id=124", "text": "Does this AI research tool support private documents?", "kind": "community_comment", "author_role": "unknown"}] if source == "hackernews" else []}


def stub(monkeypatch, name, leads):
    calls = []
    class Adapter:
        def __init__(self, config):
            pass
        def search(self, **kwargs):
            calls.append(kwargs)
            return {"leads": copy.deepcopy(leads), "received_count": len(leads), "transport": "test_public", "limitations": ["合成样本"]}
    monkeypatch.setattr(discovery, name, Adapter)
    return calls


def test_new_sources_work_when_original_sources_fail_and_ground_chinese_briefs(tmp_path, monkeypatch):
    setup(monkeypatch, ph_error="API unavailable", reddit_error=RuntimeError("HTTP 403"))
    hn = stub(monkeypatch, "HackerNewsDiscoverySource", [lead()])
    gh = stub(monkeypatch, "GitHubDiscoverySource", [lead("github", "Delta", website="https://delta.example/")])
    result, saved = run(tmp_path)
    assert [c["source"] for c in result["candidates"]] == ["hackernews", "github"]
    assert result["source_status"]["hackernews"]["status"] == result["source_status"]["github"]["status"] == "ok"
    assert result["source_status"]["reddit"]["status"] == "failed"
    assert result["source_status"]["producthunt"]["status"] == "failed"
    assert hn[0]["window_start"] == gh[0]["window_start"] == NOW-timedelta(hours=48)
    assert hn[0]["window_end"] == gh[0]["window_end"] == NOW
    assert saved[-1]["discovery_sources"] == list(discovery.DISCOVERY_SOURCES)
    for candidate in result["candidates"]:
        assert candidate["breakdown"]["status"] == "ready"
        assert candidate["source_coverage"][candidate["source"]]
        assert candidate["breakdown"]["source_fingerprint"] == discovery.compute_brief_source_hash(candidate["sources"])
        assert "质量排名" in candidate["recommendation_basis"]
        assert candidate["source_event_type"] in {"show_hn_post", "repository_created"}
    assert result["candidates"][0]["feedback"][0]["translation"]["status"] == "ready"
    assert any(s["kind"] == "community_comment" for s in result["candidates"][0]["sources"])
    assert result["candidates"][1]["signals"][0]["stars"] == 42


@pytest.mark.parametrize("change", [
    {"published_at": (NOW-timedelta(hours=49)).isoformat()},
    {"published_at": (NOW+timedelta(seconds=1)).isoformat()},
    {"published_at": "2026-11-14"},
    {"event_type": "repository_pushed"},
    {"website": "http://127.0.0.1/private"},
    {"url": "https://unrelated.example/launch"},
    {"name": "Ordinary", "tagline": "A clock", "description": "A regular wall clock", "sources": [{"url": "https://news.ycombinator.com/item?id=123", "excerpt": "A wall clock"}]},
    {"sources": []},
])
def test_extra_source_boundary_rejects_non_events_stale_unsafe_and_unrelated_records(change):
    value = {**lead(), **change}
    assert discovery._external_candidates([value], "hackernews", NOW-timedelta(hours=48), NOW, NOW.isoformat()) == []


def test_cross_source_round_robin_merges_same_product_and_caps_six_without_comparing_stars():
    ph = discovery._ph_candidates([ph_item("Alpha").to_dict()], NOW-timedelta(hours=48), NOW, NOW.isoformat())
    hn = discovery._external_candidates([lead(name=str(i), website=f"https://tool{i}.example/") for i in range(8)], "hackernews", NOW-timedelta(hours=48), NOW, NOW.isoformat())
    gh = discovery._external_candidates([lead("github", "AlphaGH", website="https://alpha.example/")], "github", NOW-timedelta(hours=48), NOW, NOW.isoformat())
    chosen = discovery._select(ph, [], hn, gh)
    assert len(chosen) == 6
    assert chosen[0]["source_coverage"]["producthunt"] and chosen[0]["source_coverage"]["github"]
    assert chosen[1]["source"] == "hackernews"
    assert {s["source"] for s in chosen[0]["signals"]} == {"producthunt", "github"}
    assert len({s["id"] for s in chosen[0]["sources"]}) == len(chosen[0]["sources"])


def test_legacy_checkpoint_keeps_original_two_source_contract_without_new_paid_inputs(tmp_path, monkeypatch):
    setup(monkeypatch)
    hn = stub(monkeypatch, "HackerNewsDiscoverySource", [lead()])
    gh = stub(monkeypatch, "GitHubDiscoverySource", [lead("github")])
    state = {"discovery_schema_version": discovery.LEGACY_SCHEMA_VERSION, "window_start": (NOW-timedelta(hours=48)).isoformat(),
             "window_end": NOW.isoformat(), "discovery_run_id": "discovery-" + "b"*16,
             "source_items": {"producthunt": [], "reddit": []}, "source_status": {"producthunt": {"status": "empty"}, "reddit": {"status": "empty"}}}
    result, saved = run(tmp_path, state=state)
    assert result["candidates"] == [] and not hn and not gh
    assert saved[-1]["discovery_sources"] == ["producthunt", "reddit"]


def test_repository_is_not_promoted_to_commercial_homepage_or_github_platform_pricing(tmp_path, monkeypatch):
    from insight_os.app.source_reader import ReadPage, relevant_links
    value = discovery._external_candidates([lead("github", website="https://github.com/example/Gamma")], "github", NOW-timedelta(hours=48), NOW, NOW.isoformat())[0]
    monkeypatch.setattr(discovery, "fetch_page", lambda *args, **kwargs: pytest.fail("Discovery should use original repository metadata"))
    discovery._enrich(value, data_dir=tmp_path, cancelled=lambda: False)
    assert not value["source_coverage"]["official"] and not value["source_coverage"]["pricing"]
    page = ReadPage("https://github.com/example/Gamma", "Gamma", EXCERPT, NOW.isoformat(), "repository", links=[
        "https://github.com/pricing", "https://docs.github.com/guide", "https://github.com/example/Other/blob/main/pricing.md",
        "https://github.com/example/Gamma/blob/main/docs/guide.md"])
    assert relevant_links(page) == [("https://github.com/example/Gamma/blob/main/docs/guide.md", "docs")]


def test_redirected_repository_is_not_mislabelled_as_commercial_homepage(tmp_path, monkeypatch):
    from insight_os.app.source_reader import ReadPage
    item = discovery._ph_candidates([ph_item().to_dict()], NOW-timedelta(hours=48), NOW, NOW.isoformat())[0]
    calls = []
    def fetch(url, **kwargs):
        calls.append(url)
        return ReadPage("https://github.com/example/Gamma", "Gamma", EXCERPT, NOW.isoformat(), "homepage", links=["https://github.com/pricing"])
    monkeypatch.setattr(discovery, "fetch_page", fetch)
    discovery._enrich(item, data_dir=tmp_path, cancelled=lambda: False)
    assert len(calls) == 1
    assert item["sources"][-1]["kind"] == "repository"
    assert not item["source_coverage"]["official"] and not item["source_coverage"]["pricing"]
