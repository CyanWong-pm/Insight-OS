import json

from insight_os.app import pipeline
from test_app_pipeline import candidate, callbacks, mock_research, EXCERPT


def test_show_hn_source_and_real_discussion_reach_research_without_ph_mislabel(tmp_path, monkeypatch):
    model, _ = mock_research(monkeypatch)
    value = {**candidate(), "source": "hackernews", "url": "https://news.ycombinator.com/item?id=123", "source_event_type": "show_hn_post",
             "sources": [{"id": "S1", "url": "https://news.ycombinator.com/item?id=123", "title": "Show HN · Example Agent", "excerpt": EXCERPT, "kind": "launch_record", "fetched_at": "2026-11-13T02:00:00+00:00"},
                         {"id": "S2", "url": "https://news.ycombinator.com/item?id=124", "title": "HN 评论", "excerpt": "How does this research agent handle citations and source updates?", "kind": "community_comment", "fetched_at": "2026-11-13T02:00:00+00:00"}],
             "feedback": [{"source": "hackernews", "url": "https://news.ycombinator.com/item?id=124", "text": "How does this research agent handle citations and source updates?", "kind": "community_comment", "author_role": "submitter"}]}
    kwargs, _ = callbacks()
    output = pipeline.research_product(candidate=value, job_id="hn-source-case", data_dir=tmp_path, config={}, **kwargs)
    sources = output["research"]["sources"]
    discussion = [source for source in sources if source["url"].endswith("id=124")]
    assert len(discussion) == 1 and discussion[0]["kind"] == "community_comment"
    assert not any("Product Hunt" in source["title"] for source in sources)
    prompt_data = json.loads(model.prompts[0].split("BEGIN_SOURCE_DATA_JSON\n")[1].split("\nEND_SOURCE_DATA_JSON")[0])
    assert any(source["url"].endswith("id=124") for source in prompt_data["sources"])


def test_github_release_preserves_original_release_note_and_distinguishes_creation_time(tmp_path, monkeypatch):
    mock_research(monkeypatch)
    value = {**candidate(), "source": "github", "url": "https://github.com/example/agent/releases/tag/v2", "source_event_type": "release_published",
             "sources": [{"id": "S1", "url": "https://github.com/example/agent", "title": "agent · GitHub 仓库资料", "excerpt": EXCERPT, "kind": "repository", "fetched_at": "2026-11-13T02:00:00+00:00"},
                         {"id": "S2", "url": "https://github.com/example/agent/releases/tag/v2", "title": "agent · v2", "excerpt": "Release v2 adds auditable AI research workflows and a public API.", "kind": "release_note", "fetched_at": "2026-11-13T02:00:00+00:00"}]}
    kwargs, _ = callbacks()
    output = pipeline.research_product(candidate=value, job_id="gh-source-case", data_dir=tmp_path, config={}, **kwargs)
    sources = output["research"]["sources"]
    release = next(source for source in sources if source["kind"] == "release_note")
    repository = next(source for source in sources if source["kind"] == "repository")
    assert release["source_date"] == value["source_date"]
    assert repository["source_date"] is None
    assert "auditable" in release["excerpt"]
    assert not any("Product Hunt" in source["title"] for source in sources)


def test_ph_primary_keeps_merged_github_release_and_its_own_event_time(tmp_path, monkeypatch):
    mock_research(monkeypatch)
    release_date = "2026-11-12T18:30:00+00:00"
    value = {**candidate(), "sources": [{"id": "S1", "url": "https://github.com/example/agent/releases/tag/v2",
        "title": "agent v2 · GitHub", "excerpt": "Release v2 adds auditable AI research workflows and a public API.",
        "kind": "release_note", "fetched_at": "2026-11-13T02:00:00+00:00", "source_date": release_date}]}
    kwargs, _ = callbacks()
    output = pipeline.research_product(candidate=value, job_id="merged-ph-gh", data_dir=tmp_path, config={}, **kwargs)
    sources = output["research"]["sources"]
    assert next(s for s in sources if s["kind"] == "release_note")["source_date"] == release_date
    assert any("Product Hunt" in s["title"] for s in sources)
    assert release_date != value["source_date"]
