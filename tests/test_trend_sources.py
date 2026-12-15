import json
from urllib.parse import parse_qs, urlsplit

from insight_os.app import trend_sources as sources


def feed(rows):
    return json.dumps({"version": "https://jsonfeed.org/version/1", "items": rows}).encode()


def test_official_sources_keep_board_rank_and_feed_dates_and_keyword_identity():
    def fetch(url):
        if url == sources.WALLSTREET:
            return json.dumps({"data": {"day_items": [
                {"title": "Retail", "uri": "https://wallstreetcn.com/articles/22"},
                {"title": "AI chip", "uri": "https://wallstreetcn.com/articles/23?utm_source=test"},
                {"title": "AI duplicate", "uri": "https://wallstreetcn.com/articles/23"},
                {"title": "failures", "uri": "https://wallstreetcn.com/articles/24"},
            ]}})
        if url.endswith("create.json"):
            return feed([{"title": "AI助手", "url": "https://www.v2ex.com/t/230#reply4",
                          "date_published": "2026-11-05T00:00:00Z"}])
        if url.endswith("share.json"):
            return feed([{"title": "复盘 AI", "url": "https://www.v2ex.com/t/240",
                          "date_modified": "2026-11-08T08:00:00+08:00"},
                         {"title": "AI助手", "url": "https://www.v2ex.com/t/230"}])
        return feed([])
    v2ex, wall = sources.collect_trend_sources({"trend_keywords": ["AI", "ai"]}, fetch=fetch)
    assert v2ex["status"] == wall["status"] == "ok"
    assert v2ex["scope"] == "v2ex:official:create,ideas,programmer,share"
    assert [r["id"] for r in v2ex["items"]] == ["240", "230"]
    assert all("rank" not in r for r in v2ex["items"])
    assert "published_at" not in v2ex["items"][0]
    assert v2ex["items"][1]["published_at"] == "2026-11-05T00:00:00+00:00"
    assert wall["items"] == [{"id": "23", "rank": 2, "title": "AI chip",
                              "url": "https://wallstreetcn.com/articles/23", "matched_keywords": ["AI"]}]


def test_configured_newsnow_cache_and_validated_source_identity():
    instance = "https://example.org/api/s"
    def fetch(url):
        if url.startswith(instance):
            source_id = parse_qs(urlsplit(url).query)["id"][0]
            if source_id == "v2ex-share":
                return json.dumps({"id": source_id, "status": "cache", "updatedTime": 1796266990000,
                                   "items": [{"title": "AI", "url": "https://v2ex.com/t/12"}]})
            return json.dumps({"id": "unrelated", "status": "success", "items": []})
        assert url == sources.WALLSTREET
        return json.dumps({"data": {"day_items": []}})
    v2ex, wall = sources.collect_trend_sources({"trend_newsnow_url": instance}, fetch=fetch)
    assert v2ex["status"] == "cache" and v2ex["items"][0]["id"] == "12"
    assert v2ex["upstream_updated_at"].startswith("2026-12-")
    assert wall["status"] == "empty" and wall["scope"] == "wallstreetcn:official:day_items"
    assert "替代" in wall["message"]


def test_incomplete_node_coverage_and_untrusted_links():
    def fetch(url):
        if url.endswith("ideas.json"):
            raise TimeoutError()
        if url == sources.WALLSTREET:
            return json.dumps({"data": {"day_items": [
                {"title": "articles", "uri": "https://wallstreetcn.com.evil.test/articles/1"},
                {"title": "market", "uri": "https://wallstreetcn.com/articles/2"},
            ]}})
        return feed([{"title": "工具", "url": "https://www.v2ex.com/t/2"}])
    v2ex, wall = sources.collect_trend_sources({"trend_keywords": []}, fetch=fetch)
    assert v2ex["status"] == "partial" and "ideas.json" in v2ex["message"]
    assert "ideas" not in v2ex["scope"] and len(v2ex["items"]) == 1
    assert wall["status"] == "partial" and wall["items"][0]["rank"] == 2


def test_empty_filtered_results_and_failed_fetch_are_distinguishable():
    def fetch(url):
        if url in sources.V2EX_FEEDS:
            return feed([{"title": "婚礼", "url": "https://www.v2ex.com/t/9"}])
        return b"<html>unavailable</html>"
    v2ex, wall = sources.collect_trend_sources({}, fetch=fetch)
    assert v2ex["status"] == "empty" and v2ex["received_count"] > 0
    assert wall["status"] == "failed" and not wall["items"]


def test_official_connection_timeout_uses_host_route_only_for_transport(monkeypatch):
    import httpx
    calls = []
    def read(url, *, proxy=None):
        calls.append(proxy)
        if proxy is None:
            raise httpx.ConnectTimeout("timeout")
        return b"ok"
    monkeypatch.setattr(sources, "_read_origin", read)
    monkeypatch.setattr(sources, "host_proxy_environment", lambda: {"HTTPS_PROXY": "http://127.0.0.1:7890"})
    assert sources._fetch(sources.V2EX_FEEDS[0]) == b"ok"
    assert calls == [None, "http://127.0.0.1:7890"]
