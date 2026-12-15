from insight_os.research.lib.intl import producthunt
from insight_os.research.lib.intl.producthunt import ProductHuntSource
from insight_os.research.lib.schema import ResearchQuery


def test_producthunt_requires_access_token(monkeypatch):
    monkeypatch.setattr(producthunt, "get_config_value", lambda key, default="": "")

    result = ProductHuntSource().search(ResearchQuery(topic="AI agent", limit=3))

    assert result.source == "producthunt"
    assert result.items == []
    assert "PRODUCTHUNT_ACCESS_TOKEN" in (result.error or "")


def test_producthunt_accepts_runtime_token_without_environment_mutation(monkeypatch):
    import os

    monkeypatch.delenv("PRODUCTHUNT_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(producthunt, "get_config_value", lambda key, default="": "")
    captured = {}

    def fake_post(url, json_data, headers, timeout):
        captured.update(headers)
        return {"data": {"posts": {"nodes": []}}}

    monkeypatch.setattr(producthunt, "post", fake_post)
    result = ProductHuntSource(config={"PRODUCTHUNT_ACCESS_TOKEN": "runtime-token"}).search(ResearchQuery(topic="AI", limit=3))
    assert result.error is None
    assert captured["Authorization"] == "Bearer runtime-token"
    assert "PRODUCTHUNT_ACCESS_TOKEN" not in os.environ


def test_producthunt_parses_posts_graphql_response(monkeypatch):
    captured_payload = {}

    def fake_config(key, default=""):
        return "ph-token" if key == "PRODUCTHUNT_ACCESS_TOKEN" else default

    def fake_post(url, json_data, headers=None, timeout=30):
        captured_payload["url"] = url
        captured_payload["json_data"] = json_data
        captured_payload["headers"] = headers
        return {
            "data": {
                "posts": {
                    "nodes": [
                        {
                            "id": "123",
                            "name": "Agent Harness",
                            "tagline": "A harness loop for AI agents",
                            "description": "Evaluate autonomous AI agent workflows.",
                            "url": "https://www.producthunt.com/posts/agent-harness",
                            "website": "https://example.com",
                            "votesCount": 42,
                            "commentsCount": 7,
                            "reviewsCount": 2,
                            "reviewsRating": 4.8,
                            "createdAt": "2026-07-01T10:00:00Z",
                            "featuredAt": "2026-07-02T10:00:00Z",
                            "dailyRank": 1,
                            "weeklyRank": 3,
                            "monthlyRank": 9,
                            "thumbnail": {"url": "https://example.com/thumb.png"},
                            "media": [{"type":"video","url":"https://example.com/poster.jpg",
                                       "videoUrl":"https://example.com/launch.mp4"}],
                            "user": {"username": "hunter", "name": "Hunter"},
                            "topics": {
                                "nodes": [
                                    {"name": "Artificial Intelligence", "slug": "artificial-intelligence"},
                                    {"name": "Developer Tools", "slug": "developer-tools"},
                                ]
                            },
                            "makers": [{"username": "maker", "name": "Maker"}],
                            "comments": {
                                "nodes": [
                                    {
                                        "id": "c1",
                                        "body": "This makes it much easier to observe what coding agents are doing.",
                                        "url": "https://www.producthunt.com/posts/agent-harness#comment-c1",
                                        "votesCount": 9,
                                        "createdAt": "2026-07-02T11:00:00Z",
                                        "user": {"username": "commenter", "name": "Commenter"},
                                        "replies": {
                                            "nodes": [
                                                {
                                                    "id": "r1",
                                                    "body": "The live evidence trail is the useful bit.",
                                                    "url": "https://www.producthunt.com/posts/agent-harness#comment-r1",
                                                    "votesCount": 3,
                                                    "createdAt": "2026-07-02T11:30:00Z",
                                                    "user": {"username": "reply_user", "name": "Reply User"},
                                                }
                                            ]
                                        },
                                    }
                                ]
                            },
                        }
                    ]
                }
            }
        }

    monkeypatch.setattr(producthunt, "get_config_value", fake_config)
    monkeypatch.setattr(producthunt, "post", fake_post)

    result = ProductHuntSource().search(ResearchQuery(topic="AI agent harness loop", limit=5))

    assert captured_payload["url"] == producthunt.PRODUCTHUNT_GRAPHQL_URL
    assert captured_payload["headers"]["Authorization"] == "Bearer ph-token"
    assert captured_payload["json_data"]["variables"]["first"] == 25
    assert "comments(first: 5, order: VOTES_COUNT)" in captured_payload["json_data"]["query"]
    assert result.error is None
    assert len(result.items) == 1
    item = result.items[0]
    assert item.title == "Agent Harness"
    assert "What it does: A harness loop for AI agents" in item.summary
    assert "Details: Evaluate autonomous AI agent workflows." in item.summary
    assert "Top comments: @commenter, 9 votes" in item.summary
    assert item.engagement.score == 42
    assert item.engagement.num_comments == 7
    assert item.provenance.url == "https://www.producthunt.com/posts/agent-harness"
    assert item.provenance.external_id == "123"
    assert item.provenance.author == "hunter"
    assert item.provenance.date_confidence == "high"
    assert "artificial-intelligence" in item.tags
    assert item.provenance.raw["website"] == "https://example.com"
    assert "videoUrl" in captured_payload["json_data"]["query"]
    assert item.provenance.raw["media"][0]["videoUrl"] == "https://example.com/launch.mp4"
    assert item.provenance.raw["makers"] == [{"username": "maker", "name": "Maker"}]
    assert item.provenance.raw["comments"][0]["body"].startswith("This makes it much easier")
    assert item.provenance.raw["comments"][0]["replies"][0]["body"] == "The live evidence trail is the useful bit."
    assert item.provenance.raw["comment_summary"].startswith("@commenter, 9 votes")
