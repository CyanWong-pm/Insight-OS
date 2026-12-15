import json

from insight_os import cli
from insight_os.product import analyze as analyze_module
from insight_os.research.lib.intl import producthunt


def _post_node(post_id, name, *, votes=100, comments=10):
    return {
        "id": post_id,
        "name": name,
        "tagline": f"Tagline for {name}",
        "description": "A useful product description.",
        "url": f"https://www.producthunt.com/posts/{name}",
        "website": "https://example.com",
        "votesCount": votes,
        "commentsCount": comments,
        "reviewsCount": 5,
        "reviewsRating": 4.5,
        "createdAt": "2026-08-13T08:00:00Z",
        "featuredAt": "2026-08-13T08:00:00Z",
        "dailyRank": 1,
        "thumbnail": {"url": "https://example.com/t.png"},
        "user": {"username": "hunter", "name": "Hunter"},
        "topics": {"nodes": [{"name": "AI", "slug": "ai"}]},
        "makers": [{"username": "maker", "name": "Maker"}],
        "comments": {"nodes": []},
    }


def _mock_producthunt(monkeypatch):
    def fake_config(key, default=""):
        return "ph-token" if key == "PRODUCTHUNT_ACCESS_TOKEN" else default

    def fake_post(url, json_data, headers=None, timeout=30):
        return {"data": {"posts": {"nodes": [_post_node("1", "Alpha")]}}}

    monkeypatch.setattr(producthunt, "get_config_value", fake_config)
    monkeypatch.setattr(producthunt, "post", fake_post)
    # Force facts-only (no LLM) regardless of the machine's env/.env.
    monkeypatch.setattr(analyze_module, "get_research_config", lambda: {})


def test_report_cli_emits_facts_only_json(monkeypatch, capsys):
    _mock_producthunt(monkeypatch)

    code = cli.main(["report", "--emit", "json", "--no-store"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, list) and len(payload) == 1
    report = payload[0]
    assert report["meta"]["name"] == "Alpha"
    assert report["traction"]["votes"] == 100
    assert report["thesis"] == ""  # facts-only fallback


def test_report_cli_emits_markdown(monkeypatch, capsys):
    _mock_producthunt(monkeypatch)

    code = cli.main(["report", "--emit", "md", "--no-store"])

    assert code == 0
    out = capsys.readouterr().out
    assert "产品洞察：Alpha" in out
    assert "增长信号" in out
