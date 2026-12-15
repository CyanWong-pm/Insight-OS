from insight_os.app.daily_repositories import attach_discovered_repositories


def test_supplemental_repositories_keep_provenance_and_official_ranks():
    listed = {"id": "github:org/listed", "title": "Org/Listed", "rank": 1,
              "url": "https://github.com/Org/Listed", "stars_today": 85}
    launch = {"id": "product", "source": "Product Hunt", "title": "Service", "url": "https://service.test",
              "discovery_sources": [{"kind": "repository", "url": "https://github.com/org/evidence"}]}
    hn = {"id": "hn", "source": "Hacker News", "title": "Show HN: Note",
          "url": "https://github.com/org/Note", "source_url": "https://news.ycombinator.com/item?id=11",
          "published_at": "2026-11-26", "summary": "A public note-taking tool."}
    duplicate = {"id": "github2", "source": "GitHub", "url": "https://github.com/ORG/NOTE/releases/tag/v2"}
    release = {"id": "github3", "source": "GitHub", "url": "https://project.test",
               "source_url": "https://github.com/org/other/releases/tag/v1"}
    boards = {"products": {"items": [launch, hn], "discovered_repositories": [
        duplicate, release, {"id": "old", "source": "GitHub", "url": "https://github.com/org/LISTED"}]},
        "github": {"items": [listed]}}
    attach_discovered_repositories(boards)
    assert boards["github"]["items"] == [listed]
    extra = boards["github"]["related_repositories"]
    assert [item["id"] for item in extra] == ["github:org/note", "github:org/other"]
    assert extra[0]["source_url"] == hn["source_url"] and extra[0]["source"] == "Hacker News"
    assert extra[1]["url"] == "https://github.com/org/other"
    assert all("rank" not in item and "stars_today" not in item for item in extra)
