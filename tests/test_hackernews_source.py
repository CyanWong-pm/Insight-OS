from insight_os.research.lib.native import hackernews
from insight_os.research.lib.native.hackernews import HackerNewsSource
from insight_os.research.lib.schema import ResearchQuery


def test_hackernews_filters_low_point_items_client_side(monkeypatch):
    requested_urls: list[str] = []

    def fake_get_json(url, headers=None):
        requested_urls.append(url)
        return {
            "hits": [
                {
                    "objectID": "1",
                    "title": "Too small",
                    "url": "https://example.com/small",
                    "author": "a",
                    "created_at_i": 1782864000,
                    "points": 1,
                    "num_comments": 10,
                },
                {
                    "objectID": "2",
                    "title": "Agent story",
                    "url": "https://example.com/agent",
                    "author": "b",
                    "created_at_i": 1782864000,
                    "points": 12,
                    "num_comments": 3,
                },
            ]
        }

    monkeypatch.setattr(hackernews, "get_json", fake_get_json)

    result = HackerNewsSource().search(ResearchQuery(topic="AI agent", limit=1))

    assert "points" not in requested_urls[0].split("numericFilters=", 1)[1]
    assert [item.title for item in result.items] == ["Agent story"]
