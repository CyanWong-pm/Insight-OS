from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit
import json

import httpx
import pytest

from insight_os.app import daily_sources as daily


NOW = datetime(2026, 11, 23, 15, tzinfo=timezone.utc)


def test_feeds_keep_original_date_distinguish_body_and_summary_and_skip_untrusted_links(monkeypatch):
    blog = daily.BLOGS[0]
    monkeypatch.setattr(daily, "BLOGS", (blog,))
    rss = b"""<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
    <item><title>New research</title><link>https://openai.com/index/a?utm_source=blog</link><pubDate>Mon, 23 Nov 2026 06:00:00 GMT</pubDate>
    <content:encoded><![CDATA[<p>First paragraph.</p><script>unwanted()</script><p>Second paragraph.</p>]]></content:encoded></item>
    <item><title>Copy</title><link>https://openai.com/index/a</link><pubDate>Mon, 23 Nov 2026 06:00:00 GMT</pubDate></item>
    <item><title>Update</title><link>https://openai.com/index/b</link><pubDate>Sat, 21 Nov 2026 09:00:00 GMT</pubDate><description>Publisher abstract.</description></item>
    <item><title>Third party</title><link>https://evil.example/path</link><pubDate>Mon, 23 Nov 2026 06:00:00 GMT</pubDate></item>
    <item><title>Future</title><link>https://openai.com/index/next</link><pubDate>Mon, 23 Nov 2026 20:00:00 GMT</pubDate></item>
    </channel></rss>"""
    result = daily.collect_board("blogs", now=NOW, fetch=lambda _: rss)
    first, second = result["items"]
    assert result["status"] == "ok"
    assert (first["title"], first["content"], first["content_label"], first["language"]) == (
        "New research", "First paragraph.\nSecond paragraph.", "订阅源正文", "en")
    assert first["url"] == "https://openai.com/index/a"
    assert second["content_label"] == "来源摘要"
    assert result["sources"][0]["latest_published_at"] == "2026-11-23T06:00:00+00:00"


def test_healthy_source_with_no_weekly_news_preserves_timestamp_and_another_failure(monkeypatch):
    old, broken = daily.BLOGS[:2]
    monkeypatch.setattr(daily, "BLOGS", (old, broken))

    def fetch(url):
        if url == broken.feed:
            raise httpx.ReadTimeout("timeout")
        return b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>x</id><title>Old</title>
        <published>2026-10-10T00:00:00Z</published><link rel="alternate" href="https://openai.com/index/old" /></entry></feed>"""

    result = daily.collect_board("blogs", now=NOW, fetch=fetch)
    assert result["items"] == []
    assert result["status"] == "partial"
    assert result["sources"][0]["latest_published_at"].startswith("2026-10-10")
    assert [s["status"] for s in result["sources"]] == ["empty", "failed"]


def test_blog_with_no_feed_abstract_reads_article_or_reports_title_only(monkeypatch):
    blog = daily.BLOGS[1]
    monkeypatch.setattr(daily, "BLOGS", (blog,))
    article_path = "/research/example"

    def fetch(url):
        if url == blog.feed:
            return f"""<main><article><time>Nov 22, 2026</time><h3><a href="{article_path}">Memory paper</a></h3></article></main>""".encode()
        assert url == "https://www.anthropic.com" + article_path
        return b'<html><head><meta property="og:description" content="The official short preview."></head><body><h1>Memory</h1></body></html>'

    result = daily.collect_board("blogs", now=NOW, fetch=fetch)
    assert result["items"][0]["content"] == "The official short preview."
    assert result["items"][0]["content_label"] == "来源摘要"

    def blocked(url):
        if url == blog.feed:
            return fetch(url)
        raise daily.SourceError("HTTP 403")
    result = daily.collect_board("blogs", now=NOW, fetch=blocked)
    assert result["status"] == "partial" and result["items"][0]["content_label"] == "仅取得标题"


def test_unreadable_rss_is_failed_not_no_updates(monkeypatch):
    monkeypatch.setattr(daily, "BLOGS", daily.BLOGS[:1])
    for payload in (b"<html><p>access denied</p></html>", b"<!DOCTYPE rss [<!ENTITY e 'test'>]><rss/>"):
        assert daily.collect_board("blogs", now=NOW, fetch=lambda _: payload)["status"] == "failed"


@pytest.mark.parametrize(("host", "prefix"), [
    ("aws.amazon.com", "/blogs/machine-learning/"),
    ("blog.cloudflare.com", "/"),
])
def test_engineering_feeds_check_topic_host_and_retain_text(host, prefix):
    blog = next(b for b in daily.BLOGS if b.host == host)
    def item(title, url):
        return (f"<item><title>{title}</title><link>{url}</link><category>AI</category>"
                "<pubDate>Mon, 23 Nov 2026 06:00:00 GMT</pubDate>"
                "<content:encoded>First technical paragraph.</content:encoded></item>")
    xml = ('<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>'
           + item("Faster inference in Rust", f"https://{host}{prefix}engine")
           + item("Improving website discovery", f"https://{host}{prefix}discovery")
           + item("Faster inference in Rust", f"https://{host}.example{prefix}fake")
           + '</channel></rss>').encode()
    rows, source = daily._collect_blog(blog, NOW, lambda url: xml)
    assert source["status"] == "ok"
    row, = rows
    assert row["title"] == "Faster inference in Rust"
    assert row["content"] == "First technical paragraph."
    assert row["source_url"] == blog.feed


def test_google_research_reads_real_page_instead_of_tag_as_summary():
    blog = next(b for b in daily.BLOGS if b.host == "research.google")
    xml = b"""<rss><channel>
    <item><title>Commitment tuning</title><link>/blog/reasoning/</link>
        <description>General Science</description>
        <category>General Science</category><category>Machine Intelligence</category>
        <pubDate>Mon, 23 Nov 2026 06:00:00 GMT</pubDate></item>
    <item><title>Annual meeting</title><link>/blog/event/</link>
        <description>Events</description><category>Events</category>
        <pubDate>Mon, 23 Nov 2026 07:00:00 GMT</pubDate></item>
    </channel></rss>"""
    def fetch(url):
        if url == blog.feed:
            return xml
        assert url == "https://research.google/blog/reasoning/"
        return b'<html><head><meta name="description" content="Training reasoning models."></head></html>'

    rows, source = daily._collect_blog(blog, NOW, fetch)
    assert source["status"] == "ok"
    row, = rows
    assert row["summary"] == "Training reasoning models."
    assert row["url"] == "https://research.google/blog/reasoning/"


def test_github_retains_official_order_and_daily_star_metric():
    result = daily.collect_board("github", now=NOW, fetch=lambda _: b"""
    <article class="Box-row"><h2><a href="/sample/project"> sample / project </a></h2><p>One.</p>
    <a href="/sample/project/stargazers">99,900</a><span>42 stars today</span></article>
    <article class="Box-row"><h2><a href="https://other.test/org/repo">bad</a></h2></article>
    <article class="Box-row"><h2><a href="/sample/second">Second</a></h2><p>Two.</p><span>1,234 stars today</span></article>""")
    first, second = result["items"]
    assert [first["stars_today"], second["stars_today"]] == [42, 1234]
    assert [first["rank"], second["rank"]] == [1, 2]
    assert first["published_at"] is None
    assert daily.collect_board("github", now=NOW, fetch=lambda _: b"<html>error</html>")["status"] == "failed"


def test_daily_paper_rolls_back_for_weekends_and_excludes_prior_winners():
    def paper(ident, votes, day="2026-11-20"):
        return {"paper": {"id": ident, "title": ident, "publishedAt": day + "T01:00:00Z",
                          "upvotes": votes, "summary": "Abstract.", "submittedOnDailyAt": "2026-11-20T00:00:00Z"}}

    def fetch(url):
        date = parse_qs(urlsplit(url).query)["date"][0]
        records = [] if date > "2026-11-20" else [
            paper("2611.12345v2", 800), paper("2611.23567", 99), paper("2611.34567", 3),
            paper("2610.12345", 5000, "2026-10-06"), paper("2611.33333", 1000, "2026-11-24")]
        return json.dumps(records).encode()

    result = daily.collect_board("paper", now=NOW, excluded_papers=["arxiv:2611.12345"], fetch=fetch)
    winner, = result["items"]
    assert winner["id"] == "arxiv:2611.23567"
    assert winner["edition_date"] == "2026-11-20"
    assert winner["published_at"] == "2026-11-20T01:00:00+00:00"
    assert winner["url"] == "https://arxiv.org/abs/2611.23567"
    assert "99 票" in winner["metric"]


def test_now_requires_aware_timestamp():
    with pytest.raises(ValueError):
        daily.collect_board("paper", now=datetime(2026, 1, 1))


def test_arxiv_official_fallback_after_hugging_face_timeout_keeps_real_dates():
    def fetch(url):
        if url.startswith(daily.PAPERS):
            raise httpx.ConnectTimeout("timeout")
        assert url == daily.ARXIV
        articles = [("2611.11111v2", "2026-11-22"), ("2611.22222v1", "2026-11-21"),
                    ("2611.33333v1", "2026-11-24"), ("2610.44444v1", "2026-10-05")]
        return ('<feed xmlns="http://www.w3.org/2005/Atom">' + "".join(
            f'<entry><id>http://arxiv.org/abs/{id_}</id><title>Foundation models</title><published>{day}T02:00:00Z</published>'
            '<category term="cs.AI"/><summary>We investigated three model families.</summary></entry>' for id_, day in articles
        ) + '</feed>').encode()
    result = daily.collect_board("paper", now=NOW, excluded_papers=["arxiv:2611.11111"], fetch=fetch)
    assert result["status"] == "partial"
    assert [s["status"] for s in result["sources"]] == ["failed", "ok"]
    winner, = result["items"]
    assert winner["id"] == "arxiv:2611.22222"
    assert winner["published_at"].startswith("2026-11-21")
    assert winner["source"] == "arXiv · cs.AI"
    assert "票" not in winner["metric"]


def _arxiv_results(*records):
    return ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">' + "".join(
        f'<entry><id>https://arxiv.org/abs/{ident}</id><title>{title}</title>'
        f'<published>2026-11-22T{hour:02}:00:00Z</published><summary>Experiments and results.</summary>'
        f'<arxiv:primary_category term="{category}"/><category term="{category}"/></entry>'
        for ident, category, title, hour in records
    ) + '</feed>').encode()


def test_arxiv_one_query_six_categories_diverse_fresh_papers_with_real_categories():
    calls = []
    def fetch(url):
        if url.startswith(daily.PAPERS):
            raise httpx.ReadTimeout("timed out")
        calls.append(url)
        return _arxiv_results(
            ("2611.10501", "cs.SE", "Software processes", 20),
            ("2611.10502", "cs.CV", "Already seen", 19),
            ("2611.10503v2", "cs.LG", "Predictors", 18),
            ("2611.10503v1", "cs.CV", "Earlier version", 17),
            ("2611.10504", "cs.LG", "Other predictors", 16),
            ("2611.10505", "cs.RO", "Robot agents", 15),
            ("2611.10506", "cs.SE", "LLMs for testing", 14),
            ("2611.10507", "cs.CL", "Translation", 13),
            ("2611.10508", "cs.DS", "Unrelated", 12),
        )
    board = daily.collect_board("paper", now=NOW, excluded_papers=["arxiv:2611.10502"], fetch=fetch, paper_limit=5)
    assert calls == [daily.ARXIV]
    assert parse_qs(urlsplit(calls[0]).query)["search_query"] == [
        "cat:cs.AI OR cat:cs.LG OR cat:cs.CL OR cat:cs.CV OR cat:cs.RO OR cat:cs.SE"
    ]
    assert [item["id"] for item in board["items"]] == [
        "arxiv:2611.10503", "arxiv:2611.10505", "arxiv:2611.10506", "arxiv:2611.10507", "arxiv:2611.10504"
    ]
    assert board["sources"][-1]["count"] == 5
    assert board["items"][1]["source_url"] == "https://arxiv.org/list/cs.RO/recent"
    assert board["items"][1]["source"] == "arXiv · cs.RO"


def test_arxiv_slow_timeout_only_falls_back_once_and_keeps_coverage(monkeypatch):
    calls = []
    clock = iter([100, 110])
    monkeypatch.setattr(daily, "monotonic", lambda: next(clock))
    def fetch(url):
        if url.startswith(daily.PAPERS):
            raise httpx.ReadTimeout("timed out")
        calls.append(url)
        if url == daily.ARXIV:
            raise httpx.ReadTimeout("timed out")
        return _arxiv_results(("2611.10503", "cs.AI", "Planning", 16))
    board = daily.collect_board("paper", now=NOW, fetch=fetch)
    assert calls == [daily.ARXIV, daily.ARXIV_AI]
    assert [s["status"] for s in board["sources"]] == ["failed", "failed", "ok"]
    assert board["items"][0]["source"] == "arXiv · cs.AI"


def test_arxiv_no_automatic_retry_on_rate_limit():
    calls = []
    def fetch(url):
        calls.append(url)
        raise daily.SourceError("来源返回 HTTP 429")
    board = daily.collect_board("paper", now=NOW, fetch=fetch)
    assert len(calls) == 2 and calls[-1] == daily.ARXIV
    assert board["status"] == "failed"


def test_deepmind_article_can_redirect_only_to_explicit_google_publisher(monkeypatch):
    origin = "https://deepmind.google/blog/example/"
    def run(host):
        def handler(req):
            if req.url.host == "deepmind.google":
                return httpx.Response(302, headers={"location": "https://" + host + "/article/"})
            return httpx.Response(200, content=b"article text")
        original = httpx.Client
        with monkeypatch.context() as scoped:
            scoped.setattr(httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
            return daily._fetch(origin)
    assert run("blog.google") == b"article text"
    with pytest.raises(daily.SourceError):
        run("blog.google.example.com")


def test_hf_official_blog_repo_fallback_dates_previews_and_canonical_ids(monkeypatch):
    blog = daily.BLOGS[-1]
    monkeypatch.setattr(daily, "BLOGS", (blog,))
    catalog = b"""- local: new-post
  date: November 22, 2026
  tags:
    - research
- local: future
  date: November 27, 2026
- local: unpublished
  draft: true
  date: November 22, 2026
- local: old
  date: May 11, 2026
"""
    def fetch(url):
        if url == blog.feed:
            raise httpx.ConnectTimeout("timeout")
        if url.endswith("_blog.yml"):
            return catalog
        assert url == daily.HF_BLOG_REPO + "new-post.md"
        return b'---\ntitle: "New methods"\n---\n# New methods\n\nWe studied [neural networks](https://example.org).'

    result = daily.collect_board("blogs", now=NOW, fetch=fetch)
    assert result["status"] == "ok"
    post, = result["items"]
    assert (post["url"], post["title"], post["date_precision"]) == ("https://huggingface.co/blog/new-post", "New methods", "day")
    assert post["source_url"].startswith("https://github.com/huggingface/blog/")
    assert "We studied neural networks." in post["content"]


def test_nvidia_atom_labels_and_cleans_teasers():
    blog = next(b for b in daily.BLOGS if b.host == "developer.nvidia.com")
    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Research</title>
    <published>2026-11-22T01:00:00Z</published><link href="https://developer.nvidia.com/blog/example/"/>
    <content type="html">&lt;p&gt;A short excerpt...&lt;/p&gt;&lt;p&gt;Source&lt;/p&gt;</content></entry></feed>"""
    post, = daily._rss(blog, atom, NOW)
    assert post["content_label"] == "订阅源节选"
    assert post["content"] == "A short excerpt..."
