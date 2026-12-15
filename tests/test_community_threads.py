"""Pinned public discussion APIs. Never make a live request during tests."""
import html
import json

import pytest

from insight_os.app.community_threads import paper_comments, repository_issues

PAPER = {"url": "https://arxiv.org/abs/2612.12345v2", "id": "arxiv:2612.12345"}
REPO = {"url": "https://github.com/Example/Viewer", "id": "github:example/viewer"}


def comment(cid="abc", author="reader", text="Do the authors report the failure rate on longer videos?", day=11):
    return {"id": cid, "type": "comment", "author": {"name": author, "_id": author, "type": "user"},
            "createdAt": f"2026-12-{day:02d}T09:00:00.000Z",
            "data": {"hidden": False, "latest": {"raw": text, "html": "not the raw sample"}}}


def page(comments, pid="2612.12345"):
    paper = {"id": pid, "summary": "Never surface this abstract as feedback.",
             "authors": [{"name": "reader"}, {"user": {"_id": "researcher"}, "status": "claimed_verified"}]}
    props = html.escape(json.dumps({"paper": paper, "comments": comments}))
    return f'<div data-target="PaperContent" data-props="{props}"></div>'.encode()


def test_hf_exact_paper_and_author_account_not_author_display_name():
    calls = []
    def get(url):
        calls.append(url)
        return page([comment(), comment("def", "researcher", day=12)])

    author, reader = paper_comments(PAPER, get)
    assert calls == ["https://huggingface.co/papers/2612.12345"]
    assert author["kind"] == "maker" and author["author"] == "researcher"
    assert reader["kind"] == "comment" and reader["published_at"] == "2026-12-11T09:00:00+00:00"
    assert reader["excerpt"] == comment()["data"]["latest"]["raw"]
    assert reader["url"] == calls[0] + "#abc" and author["url"] == calls[0] + "#def"


def test_hf_ignores_abstract_automation_reports_hidden_and_link_only_replies():
    hidden = comment()
    hidden["data"]["hidden"] = True
    report = comment()
    report["data"]["isReport"] = True
    rows = [hidden, report, None, {}, comment(author="librarian-bot"), comment(text="https://example.test/"),
            comment(text="This is an automated message from the indexer."),
            dict(comment(), createdAt=None), dict(comment(), deleted=True), dict(comment(), type="status"),
            dict(comment(), id="../../private"), dict(comment(), data={"latest": {"html": "only a rendered quote"}})]
    assert paper_comments(PAPER, lambda _: page(rows)) == []
    assert paper_comments(PAPER, lambda _: page([])) == []


def test_paper_excludes_pasted_abstract_even_when_clipped_but_keeps_a_distinct_question():
    abstract = "We introduce a new learning method for long videos. " * 12
    rows = [comment("copied", text=abstract), comment("native", text="Never surface this abstract as feedback."),
            comment("question")]
    answer, = paper_comments(dict(PAPER, summary=abstract), lambda _: page(rows))
    assert answer["url"].endswith("#question")


def test_hf_distinguishes_wrong_page_and_invalid_response_from_no_discussion():
    for data in (b"login required", page([], pid="2612.99999"), page("invalid")):
        with pytest.raises(ValueError):
            paper_comments(PAPER, lambda _: data)


def test_hf_caps_distinct_comments_and_prioritizes_recent_creation_dates():
    rows = [comment(str(i), day=i) for i in range(1, 7)]
    results = paper_comments(PAPER, lambda _: page(rows + rows))
    assert [r["url"].split("#")[1] for r in results] == ["6", "5", "4"]


def issue(number=1, **overrides):
    return {"number": number, "html_url": f"https://github.com/example/viewer/issues/{number}",
            "repository_url": "https://api.github.com/repos/example/viewer", "user": {"login": "reader", "type": "User"},
            "created_at": "2026-12-09T11:00:00Z", "updated_at": "2026-12-14T10:00:00Z",
            "title": "Export crashes on long videos", "state": "open",
            "body": "### Description\n<!-- private template -->\nExport fails for **longer clips**.\n```\nError log\n```",
            **overrides}


def test_repository_issues_uses_fixed_endpoint_and_opening_date_removing_template_and_logs():
    calls = []
    def get(url):
        calls.append(url)
        return json.dumps([issue(), issue(1), issue(2, author_association="OWNER"), issue(3), issue(4)]).encode()

    samples = repository_issues(REPO, get)
    assert calls == ["https://api.github.com/repos/Example/Viewer/issues?state=open&per_page=3"]
    assert len(samples) == 3
    assert samples[0] == dict(author="reader", kind="discussion", excerpt="Export fails for longer clips.",
                              title="Issue #1 · Export crashes on long videos", published_at="2026-12-09T11:00:00+00:00",
                              url="https://github.com/Example/Viewer/issues/1")
    assert samples[1]["kind"] == "maker"


def test_repository_issues_scopes_permalink_owner_repo_and_only_uses_public_open_human_reports():
    invalid = [
        None, issue(pull_request={}), issue(state="closed"), issue(user={"type": "Bot", "login": "random"}),
        issue(user={"type": "User", "login": "renovate[bot]"}), issue(private=True),
        issue(repository={"visibility": "private"}), issue(number=4, html_url=issue()["html_url"]),
        issue(repository_url="https://api.github.com/repos/other/viewer"),
        issue(html_url="https://github.com/other/viewer/issues/1"), issue(html_url="https://github.com.evil/a/b/issues/1"),
        issue(html_url="https://github.com/example/viewer/issues/1?secret=value"), issue(body=None),
        issue(body="### Description\n- [x] I tried this first"), issue(body=issue()["title"]), issue(created_at="bad"),
    ]
    assert repository_issues(REPO, lambda _: json.dumps(invalid).encode()) == []
    with pytest.raises(ValueError):
        repository_issues(REPO, lambda _: b'{"message":"rate limit"}')


@pytest.mark.parametrize("private", [
    "Contact me at support@example.test", "token=sample_value", "Authorization: Bearer sample",
    "file /Users/sample/dev/cache.json", "security advisory", "private password: sample",
    "Phone: +1 (555) 123-4567", "BEGIN RSA PRIVATE KEY", "CVE-2026-0000",
])
def test_sensitive_text_in_issue_body_title_or_comment_does_not_reach_reader(private):
    body = "The upload failed after several minutes. " + private
    assert repository_issues(REPO, lambda _: json.dumps([issue(body=body), issue(title=private)]).encode()) == []
    assert paper_comments(PAPER, lambda _: page([comment(text=body)])) == []


def test_bad_or_conflicting_item_identity_prevents_any_request():
    def get(url):
        pytest.fail(f"unexpected public lookup {url}")

    for item in (dict(REPO, id="github:other/name"), dict(REPO, overview_only=True),
                 {"url": "https://github.com/example/.."}, {"url": "https://github.com/example/name/issues/1"}):
        assert repository_issues(item, get) == []
    for item in (dict(PAPER, id="arxiv:2612.12346"), {"url": "https://arxiv.org.bad/abs/2612.12345"}):
        assert paper_comments(item, get) == []
