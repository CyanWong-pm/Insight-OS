import copy
from io import BytesIO
import json
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from insight_os.app import x_search as xs
from insight_os.app.feedback_translation import feedback_hash
from insight_os.app.pipeline import PipelineCancelled


OPTIONS = {"query": '"Claude" -is:retweet', "start_time": "2026-11-14T02:00:00+00:00",
           "end_time": "2026-11-16T02:00:00Z", "limit": 10, "translate": False}


def post(id="100", created_at="2026-11-15T12:30:00Z", text="A useful product", **extra):
    return {"id": id, "created_at": created_at, "text": text, "author_id": "7",
            "public_metrics": {"like_count": 12, "reply_count": 3}, **extra}


def payload(*posts, **extra):
    return {"data": list(posts), "includes": {"users": [{"id": "7", "username": "creator", "name": "Creator"}]}, **extra}


def run(tmp_path, *, options=None, saved=None, config=None, checkpoint=lambda _: None, cancelled=lambda: False):
    return xs.run_x_search(options=options or OPTIONS, data_dir=tmp_path,
        config=config if config is not None else {"X_BEARER_TOKEN": "fixture-secret"},
        progress=lambda *_: None, checkpoint=checkpoint, saved_checkpoint=saved or {}, cancelled=cancelled)


def transport(monkeypatch, response):
    calls = []
    def request(params, token):
        calls.append(copy.deepcopy(params))
        return copy.deepcopy(response)
    monkeypatch.setattr(xs, "_request_recent", request)
    return calls


def test_exact_aware_window_full_post_and_real_metrics_without_quality_score(tmp_path, monkeypatch):
    start = post("100", "2026-11-14T10:00:00+08:00")
    last = post("101", "2026-11-16T01:59:59.999999Z")
    end = post("102", "2026-11-16T02:00:00Z")
    old = post("103", "2026-11-14T01:59:59.999999Z")
    calls = transport(monkeypatch, payload(start, last, end, old))
    monkeypatch.setattr(xs, "translate_feedback", lambda **_: pytest.fail("translation disabled"))
    result = run(tmp_path)
    assert [item["id"] for item in result["posts"]] == ["101", "100"]
    assert result["status"] == "ok" and result["translation_status"] == "skipped"
    assert result["posts"][0]["public_metrics"] == {"like_count": 12, "reply_count": 3}
    assert "score" not in result["posts"][0] and result["posts"][0]["url"] == "https://x.com/creator/status/101"
    assert result["window_end"] == "2026-11-16T02:00:00+00:00"
    assert len(calls) == result["request_count"] == 1
    assert calls[0] == {"query": OPTIONS["query"], "start_time": OPTIONS["start_time"],
        "end_time": result["window_end"], "max_results": 10, "sort_order": "recency",
        "post.fields": "id,text,created_at,public_metrics,lang,entities,note_post",
        "expansions": "author_id", "user.fields": "username,name"}


@pytest.mark.parametrize("changes", [
    {"start_time": "2026-11-14T02:00:00"}, {"start_time": "2026-11-15T02:00:00Z"},
    {"end_time": "garbage"}, {"limit": 100}, {"limit": True}, {"limit": 10.0}, {"query": ""},
    {"query": "a" * 513}, {"translate": "yes"}, {"query": "one\ntwo"},
])
def test_invalid_options_make_no_paid_request(tmp_path, monkeypatch, changes):
    monkeypatch.setattr(xs, "_request_recent", lambda *_: pytest.fail("invalid input made a request"))
    with pytest.raises(xs.XSearchError):
        run(tmp_path, options={**OPTIONS, **changes})


def test_missing_official_token_no_requests_and_no_xai_or_cookie_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(xs, "_request_recent", lambda *_: pytest.fail("missing token made a request"))
    with pytest.raises(xs.XSearchError, match="X_BEARER_TOKEN"):
        run(tmp_path, config={"XAI_API_KEY": "not-x-token", "AUTH_TOKEN": "session", "CT0": "csrf"})


def test_unknown_dates_partial_errors_and_pagination_never_claim_empty_coverage(tmp_path, monkeypatch):
    calls = transport(monkeypatch, payload(post(), post("101", None), post("102", "2026-11-15T12:00:00"),
        errors=[{"detail": "provider-secret-must-not-be-saved"}], meta={"next_token": "unused"}))
    result = run(tmp_path)
    assert result["status"] == "partial" and result["has_more"] and len(result["posts"]) == 1
    assert len(calls) == 1 and all("next_token" not in call for call in calls)
    assert "provider-secret" not in json.dumps(result)
    assert any("带时区" in note for note in result["limitations"])


@pytest.mark.parametrize("response,status", [({"meta": {"result_count": 0}}, "empty"),
    ({"errors": [{"title": "Unavailable"}]}, "partial"),
    ({"data": [post(created_at="unknown")]}, "partial"), ({"data": {}}, "partial"), ({}, "partial")])
def test_real_empty_distinguished_from_missing_or_failed_resources(tmp_path, monkeypatch, response, status):
    transport(monkeypatch, response)
    result = run(tmp_path)
    assert result["status"] == status and result["posts"] == []


def test_long_note_post_preserved_and_legacy_note_only_parsed_no_extra_request(tmp_path, monkeypatch):
    full = "Long original. " * 500
    calls = transport(monkeypatch, payload(
        post("100", text="truncated", note_post={"text": full, "entities": {"urls": [
            {"expanded_url": "https://product.example/docs"}, {"expanded_url": "http://127.0.0.1/private"}]}}),
        post("101", text="also truncated", note_tweet={"text": "Legacy original"})))
    result = run(tmp_path)
    by_id = {item["id"]: item for item in result["posts"]}
    assert by_id["100"]["text"] == full and len(full) > 500
    assert by_id["101"]["text"] == "Legacy original" and len(calls) == 1
    assert by_id["100"]["links"] == ["https://product.example/docs"]


def test_unknown_author_no_lookup_and_no_invented_metrics(tmp_path, monkeypatch):
    transport(monkeypatch, {"data": [post(author_id="42", public_metrics={"like_count": -1, "reply_count": True})]})
    item = run(tmp_path)["posts"][0]
    assert item["author"] == {"id": "42"} and item["url"] == "https://x.com/i/web/status/100"
    assert item["public_metrics"] == {}


def test_cancel_after_response_saves_raw_before_check_then_disk_resume_is_free(tmp_path, monkeypatch):
    flag = [False]
    saved = []
    def request(*_):
        flag[0] = True
        return payload(post(text="Already paid-for original"))
    monkeypatch.setattr(xs, "_request_recent", request)
    with pytest.raises(PipelineCancelled):
        run(tmp_path, checkpoint=saved.append, cancelled=lambda: flag[0])
    assert saved[-1]["raw_result"]["posts"][0]["text"] == "Already paid-for original"
    monkeypatch.setattr(xs, "_request_recent", lambda *_: pytest.fail("resume fetched X again"))
    restored = run(tmp_path, config={})
    assert restored["posts"][0]["text"] == "Already paid-for original"
    assert restored["fetched_at"] == saved[-1]["raw_result"]["fetched_at"]
    assert "fixture-secret" not in "".join(path.read_text() for path in tmp_path.rglob("*.json"))


def test_cancel_before_request_and_query_change_does_not_reuse_wrong_raw(tmp_path, monkeypatch):
    calls = transport(monkeypatch, payload(post()))
    with pytest.raises(PipelineCancelled):
        run(tmp_path, cancelled=lambda: True)
    assert calls == []
    saved = []
    run(tmp_path, checkpoint=saved.append)
    run(tmp_path, options={**OPTIONS, "query": "another product"}, saved=saved[-1])
    assert len(calls) == 2


def test_translate_original_source_binding_and_retry_child_checkpoint(tmp_path, monkeypatch):
    calls = transport(monkeypatch, payload(post(text="Original statement")))
    saved, translation_inputs = [], []
    def translate(**kwargs):
        translation_inputs.append(copy.deepcopy(kwargs))
        assert kwargs["candidate"]["feedback"][0]["source"] == "x"
        assert kwargs["candidate"]["feedback"][0]["kind"] == "community_post"
        entry = kwargs["candidate"]["feedback"][0]
        entry["translation"] = {"status": "ready", "text_zh": "原始陈述", "source_hash": feedback_hash(entry), "provider": "test"}
        kwargs["checkpoint"]({"feedback": [entry]})
        return {"feedback": [entry]}
    monkeypatch.setattr(xs, "translate_feedback", translate)
    result = run(tmp_path, options={**OPTIONS, "translate": True}, checkpoint=saved.append)
    assert result["translation_status"] == "ready" and result["posts"][0]["text"] == "Original statement"
    assert result["posts"][0]["translation"]["text_zh"] == "原始陈述"
    assert "translation" not in saved[-1]["raw_result"]["posts"][0]
    run(tmp_path, options={**OPTIONS, "translate": True}, saved=saved[0], config={})
    assert len(calls) == 1 and translation_inputs[-1]["saved_checkpoint"]["feedback"][0]["translation"]["status"] == "ready"


def test_model_cannot_replace_original_or_attach_translation_to_changed_source(tmp_path, monkeypatch):
    transport(monkeypatch, payload(post(text="Original statement")))
    def translate(**kwargs):
        altered = {**kwargs["candidate"]["feedback"][0], "text": "Model invented a different statement"}
        altered["translation"] = {"status": "ready", "text_zh": "其他陈述", "source_hash": feedback_hash(altered)}
        return {"feedback": [altered]}
    monkeypatch.setattr(xs, "translate_feedback", translate)
    result = run(tmp_path, options={**OPTIONS, "translate": True})
    assert result["translation_status"] == "failed" and result["posts"][0]["text"] == "Original statement"
    assert result["posts"][0]["translation"]["status"] == "failed"
    assert "text_zh" not in result["posts"][0]["translation"]


def test_translation_failure_safe_and_retry_has_no_new_x_request(tmp_path, monkeypatch):
    calls = transport(monkeypatch, payload(post()))
    def fail(**_):
        raise RuntimeError("secret provider key and raw response")
    monkeypatch.setattr(xs, "translate_feedback", fail)
    result = run(tmp_path, options={**OPTIONS, "translate": True})
    assert result["translation_status"] == "failed" and result["posts"][0]["text"] == "A useful product"
    assert "secret provider" not in json.dumps(result)
    run(tmp_path, options={**OPTIONS, "translate": True})
    assert len(calls) == 1


def test_successful_translation_preserves_source_partial_and_original(tmp_path, monkeypatch):
    calls = transport(monkeypatch, payload(post(text="原文帖子"), errors=[{"title": "Some resource missing"}]))
    result = run(tmp_path, options={**OPTIONS, "translate": True}, config={"X_BEARER_TOKEN": "fixture-secret"})
    assert result["status"] == "partial" and result["translation_status"] == "ready"
    assert result["posts"][0]["translation"]["text_zh"] == result["posts"][0]["text"] == "原文帖子"
    monkeypatch.setattr(xs, "_request_recent", lambda *_: pytest.fail("translation retry queried X"))
    retried = run(tmp_path, options={**OPTIONS, "translate": True}, config={})
    assert retried["status"] == "partial" and retried["translation_status"] == "ready" and len(calls) == 1


def test_cancel_after_translation_return_persists_it_before_cancelling(tmp_path, monkeypatch):
    transport(monkeypatch, payload(post()))
    flag, saved = [False], []
    def translate(**kwargs):
        entry = kwargs["candidate"]["feedback"][0]
        entry["translation"] = {"status": "ready", "text_zh": "有用的产品", "source_hash": feedback_hash(entry)}
        flag[0] = True
        return {"feedback": [entry]}
    monkeypatch.setattr(xs, "translate_feedback", translate)
    with pytest.raises(PipelineCancelled):
        run(tmp_path, options={**OPTIONS, "translate": True}, checkpoint=saved.append, cancelled=lambda: flag[0])
    assert saved[-1]["translation"]["feedback"][0]["translation"]["status"] == "ready"


def test_cancel_after_translation_keeps_raw_and_completed_child_state(tmp_path, monkeypatch):
    calls = transport(monkeypatch, payload(post()))
    saved = []
    def translate(**kwargs):
        entry = kwargs["candidate"]["feedback"][0]
        entry["translation"] = {"status": "ready", "text_zh": "有用的产品", "source_hash": feedback_hash(entry)}
        kwargs["checkpoint"]({"feedback": [entry]})
        raise PipelineCancelled("cancelled")
    monkeypatch.setattr(xs, "translate_feedback", translate)
    with pytest.raises(PipelineCancelled):
        run(tmp_path, options={**OPTIONS, "translate": True}, checkpoint=saved.append)
    assert saved[-1]["raw_result"]["posts"] and saved[-1]["translation"]["feedback"][0]["translation"]["status"] == "ready"
    assert len(calls) == 1


@pytest.mark.parametrize("code,expected", [(400, "未自动重发"), (401, "X_BEARER_TOKEN"),
    (402, "余额"), (403, "权限"), (429, "限制"), (503, "服务状态"), (302, "HTTP 302")])
def test_http_failures_are_actionable_redacted_and_exactly_one_attempt(monkeypatch, code, expected):
    calls = []
    def open_request(request, timeout):
        calls.append(request)
        assert request.get_header("Authorization") == "Bearer do-not-expose"
        raise HTTPError(request.full_url, code, "do-not-expose", {}, BytesIO(b"secret-body"))
    monkeypatch.setattr(xs, "build_opener", lambda *_: SimpleNamespace(open=open_request))
    with pytest.raises(xs.XSearchError, match=expected) as error:
        xs._request_recent({"query": "test"}, "do-not-expose")
    assert len(calls) == 1 and "do-not-expose" not in str(error.value) and "secret-body" not in str(error.value)


def test_fixed_https_transport_no_redirects_and_bounded_response(monkeypatch):
    captured = []
    class Response:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def getcode(self): return 200
        def read(self, count):
            assert count == xs.MAX_RESPONSE_BYTES + 1
            return b'{"meta":{"result_count":0}}'
    def build(*handlers):
        assert any(isinstance(handler, xs._NoRedirect) for handler in handlers)
        def open_request(request, timeout):
            captured.append(request)
            assert timeout == xs.REQUEST_TIMEOUT
            return Response()
        return SimpleNamespace(open=open_request)
    monkeypatch.setattr(xs, "build_opener", build)
    assert xs._request_recent({"query": "AI tools"}, "token")["meta"]["result_count"] == 0
    parts = urlsplit(captured[0].full_url)
    assert parts.scheme == "https" and parts.netloc == "api.x.com" and parts.path == "/2/tweets/search/recent"
    assert parse_qs(parts.query) == {"query": ["AI tools"]}
    assert xs._NoRedirect().redirect_request(None, None, 302, None, None, "https://other.example") is None


@pytest.mark.parametrize("failure", [TimeoutError("secret"), URLError("secret"), ValueError("secret")])
def test_network_and_json_errors_never_echo_credentials(monkeypatch, failure):
    def open_request(*_, **__): raise failure
    monkeypatch.setattr(xs, "build_opener", lambda *_: SimpleNamespace(open=open_request))
    with pytest.raises(xs.XSearchError) as error:
        xs._request_recent({}, "secret")
    assert "secret" not in str(error.value)
