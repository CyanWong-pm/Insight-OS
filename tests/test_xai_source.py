"""Offline tests for the CLI X source."""

import json

import pytest

from insight_os.research.lib.http import HTTPError
from insight_os.research.lib.intl import x, xai_x
from insight_os.research.lib.schema import ResearchQuery


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(x, "get_research_config", lambda: {"XAI_API_KEY": "dummy-key"})
    monkeypatch.setattr(xai_x.http, "post", lambda *a, **kw: pytest.fail("Unexpected xAI request"))


@pytest.mark.parametrize("key", ["", "  "])
def test_no_request_without_xai_key(monkeypatch, key):
    monkeypatch.setattr(x, "get_research_config", lambda: {"XAI_API_KEY": key, "X_BEARER_TOKEN": "unrelated"})
    result = x.XSource().search(ResearchQuery(topic="data tools"))
    assert result.status == "not_configured"
    assert result.source == "x" and result.items == []


def test_cli_source_calls_xai_and_normalizes_posts(monkeypatch):
    config = {"XAI_API_KEY": "dummy-key", "LAST30DAYS_X_MODEL": "test-model"}
    monkeypatch.setattr(x, "get_research_config", lambda: config)
    monkeypatch.setattr(x, "query_date_range", lambda query: ("2026-05-01", "2026-05-08"))
    posts = [
        {"text": "Launch", "url": "https://x.com/team/status/23", "author_handle": "@team",
         "date": "2026-05-04", "engagement": {"likes": 12}, "relevance": 0.8},
        {"text": "News", "url": "https://x.com/team/status/24"},
    ]

    def fake_post(url, payload, *, headers, timeout):
        assert url == "https://api.x.ai/v1/responses"
        assert headers["Authorization"] == "Bearer dummy-key"
        assert payload["model"] == "test-model"
        assert payload["tools"] == [{"type": "x_search", "from_date": "2026-05-01", "to_date": "2026-05-08"}]
        assert "data tools" in payload["input"][0]["content"]
        assert timeout == 90
        return {"output": json.dumps({"items": posts})}

    monkeypatch.setattr(xai_x.http, "post", fake_post)
    result = x.XSource().search(ResearchQuery(topic="data tools", depth="quick", days=7, limit=1))
    assert result.status == "ok" and result.source == "x"
    item, = result.items
    assert item.identity() == "x:https://x.com/team/status/23"
    assert item.provenance.author == "team"
    assert item.engagement.likes == 12 and item.relevance == 0.8
    assert "dummy-key" not in json.dumps(result.to_dict())


@pytest.mark.parametrize(("response", "status"), [
    ({"output": '{"items":[]}'}, "empty"),
    ({"error": {"message": "dummy-key"}}, "failed"),
    ({"output": "bad format dummy-key"}, "failed"),
    (HTTPError("dummy-key", status_code=429), "rate_limited"),
])
def test_api_results_and_errors(monkeypatch, response, status):
    def fake_post(*args, **kwargs):
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(xai_x.http, "post", fake_post)
    result = x.XSource().search(ResearchQuery(topic="data tools"))
    assert result.status == status
    assert result.items == []
    assert "dummy-key" not in json.dumps(result.to_dict())
