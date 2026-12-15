import json

from insight_os import cli
from insight_os.research.lib.intl import producthunt
from insight_os.research.lib.intl.producthunt import ProductHuntSource
from insight_os.research.lib.pipeline import ResearchPipeline
from insight_os.research.lib.schema import ResearchQuery


def _post_node(post_id, name, *, votes, comments, reviews, rating, daily_rank, rich=False):
    node = {
        "id": post_id,
        "name": name,
        "tagline": f"Tagline for {name}",
        "description": "",
        "url": f"https://www.producthunt.com/posts/{name}",
        "website": "https://example.com",
        "votesCount": votes,
        "commentsCount": comments,
        "reviewsCount": reviews,
        "reviewsRating": rating,
        "createdAt": "2026-08-13T08:00:00Z",
        "featuredAt": "2026-08-13T08:00:00Z",
        "dailyRank": daily_rank,
        "thumbnail": {"url": "https://example.com/t.png"},
        "user": {"username": "hunter", "name": "Hunter"},
        "topics": {"nodes": []},
        "makers": [],
        "comments": {"nodes": []},
    }
    if rich:
        node["description"] = "A detailed product that solves real problems for teams and is worth deep-diving into. " * 4
        node["topics"] = {
            "nodes": [
                {"name": "Artificial Intelligence", "slug": "artificial-intelligence"},
                {"name": "Developer Tools", "slug": "developer-tools"},
            ]
        }
        node["makers"] = [{"username": "maker", "name": "Maker"}]
        node["comments"] = {
            "nodes": [
                {
                    "id": "c1",
                    "body": "This is a genuinely useful product.",
                    "url": "https://www.producthunt.com/posts/x#c1",
                    "votesCount": 5,
                    "createdAt": "2026-08-13T09:00:00Z",
                    "user": {"username": "u", "name": "U"},
                    "replies": {"nodes": []},
                }
            ]
        }
    return node


def _two_nodes():
    # "Thin" has more raw votes but almost no material to deep-dive; "Rich"
    # has lower votes but strong reviews, ranking, and information richness —
    # so insight scoring should rank "Rich" first despite fewer votes.
    return [
        _post_node("1", "Thin", votes=1000, comments=0, reviews=0, rating=None, daily_rank=50),
        _post_node(
            "2",
            "Rich",
            votes=200,
            comments=100,
            reviews=30,
            rating=4.9,
            daily_rank=2,
            rich=True,
        ),
    ]


def test_daily_pipeline_ranks_by_insight_not_votes(monkeypatch):
    def fake_config(key, default=""):
        return "ph-token" if key == "PRODUCTHUNT_ACCESS_TOKEN" else default

    def fake_post(url, json_data, headers=None, timeout=30):
        return {"data": {"posts": {"nodes": _two_nodes()}}}

    monkeypatch.setattr(producthunt, "get_config_value", fake_config)
    monkeypatch.setattr(producthunt, "post", fake_post)

    pipeline = ResearchPipeline(sources={"producthunt": ProductHuntSource()}, daily=True)
    run = pipeline.run(
        ResearchQuery(
            topic="daily products",
            days=1,
            limit=5,
            sources=["producthunt"],
            query_type="product",
        )
    )

    result = next(r for r in run.results if r.source == "producthunt")
    assert [item.title for item in result.items] == ["Rich", "Thin"]
    assert result.items[0].score > result.items[1].score
    assert "insight" in result.items[0].signals


def test_cli_daily_emits_json(monkeypatch, capsys):
    def fake_config(key, default=""):
        return "ph-token" if key == "PRODUCTHUNT_ACCESS_TOKEN" else default

    def fake_post(url, json_data, headers=None, timeout=30):
        return {"data": {"posts": {"nodes": _two_nodes()}}}

    monkeypatch.setattr(producthunt, "get_config_value", fake_config)
    monkeypatch.setattr(producthunt, "post", fake_post)

    code = cli.main(["research", "--daily", "--emit", "json", "--no-store"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["query"]["query_type"] == "product"
    assert payload["results"][0]["source"] == "producthunt"
    assert payload["items"][0]["title"] == "Rich"


def test_cli_requires_topic_without_daily(capsys):
    code = cli.main(["research", "--emit", "json"])
    assert code == 2
