import io
import json
import time
import urllib.error
from types import SimpleNamespace

import pytest

from insight_os.app import douyin_login
from insight_os.research.lib.cn import douyin, douyin_browser
from insight_os.research.lib.schema import ResearchQuery, SourceResult


Q = ResearchQuery("人工智能", limit=3)
VIDEO = {"aweme_info": {"aweme_id": "731111", "desc": "人工智能产品介绍", "author": {"nickname": "开发者"},
                        "statistics": {"digg_count": 14}, "create_time": 1770000000}}


def stub_transport(monkeypatch, payload):
    requests = []

    def open_request(req, timeout):
        requests.append(req)
        if isinstance(payload, BaseException):
            raise payload
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(douyin.urllib.request, "build_opener", lambda *handlers: SimpleNamespace(open=open_request))
    return requests


def test_supplier_search_uses_documented_post_one_page_and_stable_video_links(monkeypatch):
    """TikHub OpenAPI VideoSearchV1Request and ResponseModel with a synthetic video."""
    requests = stub_transport(monkeypatch, {"code": 200, "data": {"status_code": 0, "data": [VIDEO, VIDEO], "has_more": 1}})
    result = douyin.DouyinSource().search_configured(Q, api_key="test-token")
    assert result.status == "ok" and len(result.items) == 1
    assert len(requests) == 1
    request = requests[0]
    assert request.full_url == "https://api.tikhub.io/api/v1/douyin/search/fetch_video_search_v1"
    assert request.method == "POST" and request.get_header("Authorization") == "Bearer test-token"
    assert json.loads(request.data) == {"keyword": Q.topic, "cursor": 0, "sort_type": "0",
                                        "content_type": "1", "search_id": "", "backtrace": ""}
    assert douyin._NoRedirect().redirect_request(request, None, 302, "", {}, "https://example.org") is None
    first = result.items[0]
    assert first.provenance.external_id == "731111"
    assert first.provenance.url == "https://www.douyin.com/video/731111"
    assert first.provenance.raw["engine"] == "tikhub" and first.provenance.author == "开发者"
    assert first.summary == "人工智能产品介绍" and first.engagement.likes == 14
    assert first.engagement.views is None
    assert "test-token" not in str(result.to_dict())


@pytest.mark.parametrize(("response", "status"), [
    ({"code": 200, "data": {"status_code": 0, "data": [], "has_more": 0}}, "empty"),
    ({"code": 200, "data": {"status_code": 0, "data": [], "has_more": 1}}, "failed"),
    ({"code": 200, "data": {"status_code": 0, "data": [None, VIDEO]}}, "partial"),
    ({"code": 200, "data": {"status_code": 0, "data": [None]}}, "failed"),
    ({"code": 200, "data": {"status_code": 0}}, "failed"),
    ({"code": 200, "data": {"status_code": 900, "status_msg": "请登录"}}, "login_required"),
    ({"code": 200, "data": {"status_code": 800, "status_msg": "频率过高"}}, "rate_limited"),
    ({"code": 429}, "rate_limited"), ({"code": 403}, "login_required"),
    ({"code": 402}, "failed"), ({}, "failed"),
    (urllib.error.HTTPError("https://private?secret", 401, "secret", {}, None), "login_required"),
    (OSError("secret"), "failed"),
])
def test_tikhub_statuses_are_explicit_and_safe(monkeypatch, response, status):
    requests = stub_transport(monkeypatch, response)
    result = douyin.DouyinSource().search_configured(Q, api_key="test-token")
    assert result.status == status and len(requests) == 1
    assert "secret" not in str(result.to_dict()) and "test-token" not in str(result.to_dict())


def test_douyin_credentials_never_sent_to_third_party(monkeypatch):
    keys = []

    def config(name):
        keys.append(name)
        return "wrong-provider-secret" if name == "DOUYIN_API_KEY" else ""

    monkeypatch.setattr(douyin, "get_config_value", config)
    requests = stub_transport(monkeypatch, {"code": 429})
    src = douyin.DouyinSource()
    assert src.search_configured(Q).status == "not_configured"
    monkeypatch.setattr(src, "search_browser", lambda q: SourceResult("douyin", status="login_required"))
    assert src.search(Q).status == "login_required"
    assert set(keys) == {"TIKHUB_API_KEY"} and not requests


def test_browser_requires_results_for_current_query_only():
    assert douyin_browser._matches_query("https://www.douyin.com/aweme/v1/web/search/item/?keyword=%E7%8C%AB", "猫")
    assert not douyin_browser._matches_query("https://outside.org/aweme/v1/web/search/item/?keyword=猫", "猫")
    assert not douyin_browser._matches_query("https://www.douyin.com/aweme/v1/web/search/item/?keyword=狗", "猫")


def test_browser_search_preserves_existing_jar_and_stops_at_gate(monkeypatch, tmp_path):
    sync_api = pytest.importorskip("playwright.sync_api")
    jar = tmp_path / "cookies.json"
    stored = [{"name": "sid", "value": "fixture", "domain": ".douyin.com"},
              {"name": "other", "value": "fixture", "domain": "sibling.example"}]
    jar.write_text(json.dumps(stored))
    before = jar.read_bytes()
    used = []
    page = SimpleNamespace(on=lambda *a: None, goto=lambda *a, **kw: None,
                           url="https://www.douyin.com/search/topic", evaluate=lambda *a: {"state": "gate"})
    context = SimpleNamespace(new_page=lambda: page, add_cookies=used.extend)
    browser = SimpleNamespace(new_context=lambda **kw: context, close=lambda: None)
    from contextlib import nullcontext
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: nullcontext(SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kw: browser))))
    monkeypatch.setattr(douyin_browser, "_COOKIE_PATH", jar)
    result = douyin.DouyinSource().search_browser(Q)
    assert result.status == "login_required" and not result.items
    assert jar.read_bytes() == before and used == [stored[0]]
    assert "fixture" not in str(result.to_dict())


def test_unknown_browser_page_is_not_empty(monkeypatch):
    page = SimpleNamespace(on=lambda *args: None, goto=lambda *args, **kw: None,
                           url="https://www.douyin.com/search/topic", evaluate=lambda *a: {"state": "pending"})
    clock = iter([0, 11])
    monkeypatch.setattr(douyin_browser.time, "monotonic", lambda: next(clock))
    with pytest.raises(douyin._SearchFailure) as caught:
        douyin_browser._read_page(page, "topic", 1)
    assert caught.value.status == "failed"


def test_login_only_persists_a_confirmed_douyin_session(tmp_path):
    def session(value):
        return {"name": "sessionid", "value": value, "domain": ".douyin.com", "expires": time.time()+3600}
    old, new = [session("old")], [session("new")]
    assert not douyin_login._completed(old, old, "items", False)
    assert not douyin_login._completed(old, new, "gate", True)
    assert not douyin_login._completed([], [{**new[0], "expires": 1}], "items", True)
    assert douyin_login._completed(old, new, "items", False)
    assert douyin_login._completed(old, old, "items", True)
    jar = tmp_path / "local" / "jar.json"
    douyin_login._save(jar, [*new, {**new[0], "domain": "other.org"}])
    assert json.loads(jar.read_text()) == new and jar.stat().st_mode & 0o777 == 0o600


def test_login_window_single_session_and_no_write_on_failure(monkeypatch, tmp_path):
    starts = []
    class Thread:
        def __init__(self, **kwargs):
            starts.append(kwargs)
        def start(self):
            pass

    monkeypatch.setattr(douyin_login.threading, "Thread", Thread)
    monkeypatch.setattr(douyin_login, "_STATUS", {"status":"idle","message":""})
    jar = tmp_path / "preserved.json"
    jar.write_text("preserve")
    monkeypatch.setattr(douyin_login, "_COOKIE_PATH", jar)
    assert douyin_login.start_login()["status"] == "waiting"
    assert douyin_login.start_login()["status"] == "waiting" and len(starts) == 1
    def network_failure():
        raise RuntimeError("credential")
    monkeypatch.setattr(douyin_login, "_run", network_failure)
    starts[0]["target"]()
    assert douyin_login.login_status()["status"] == "failed"
    assert "credential" not in str(douyin_login.login_status())
    assert jar.read_text() == "preserve"


@pytest.mark.parametrize("browser_status", ["failed", "empty", "login_required", "rate_limited", "not_configured"])
def test_legacy_keyless_fallback_only_for_missing_browser(monkeypatch, browser_status):
    src = douyin.DouyinSource()
    monkeypatch.setattr(douyin, "get_config_value", lambda name: "")
    monkeypatch.setattr(src, "search_browser", lambda q: SourceResult("douyin", status=browser_status))
    requests = stub_transport(monkeypatch, {"status_code": 0, "data": [VIDEO]})
    result = src.search(Q)
    if browser_status == "not_configured":
        assert result.status == "partial" and result.error and len(result.items) == 1
        assert result.items[0].provenance.raw["engine"] == "douyin-public"
        assert len(requests) == 1 and requests[0].startswith("https://www.douyin.com/")
    else:
        assert result.status == browser_status and not requests


@pytest.mark.parametrize("terminal", ["closed", "expired"])
def test_interrupted_login_does_not_replace_previous_jar(monkeypatch, tmp_path, terminal):
    pytest.importorskip("playwright.sync_api")
    jar = tmp_path / "cookies.json"
    jar.write_text("existing")
    monkeypatch.setattr(douyin_login, "_COOKIE_PATH", jar)
    clock = iter([0, 181])
    monkeypatch.setattr(douyin_login.time, "monotonic", lambda: next(clock))
    page = SimpleNamespace(is_closed=lambda: terminal == "closed")
    assert douyin_login._wait_for_login(page, None, [])[0] == terminal
    assert jar.read_text() == "existing"


@pytest.mark.parametrize("error_text", ["Navigation interrupted", "net::ERR_PROXY_CONNECTION_FAILED token=private"])
def test_slow_or_interrupted_initial_navigation_keeps_login_window_open(monkeypatch, error_text):
    sync_api = pytest.importorskip("playwright.sync_api")
    def navigate(url, *, wait_until, timeout):
        assert wait_until == "commit"
        raise sync_api.Error(error_text)
    monkeypatch.setattr(douyin_login, "_STATUS", {"status": "idle", "message": ""})
    page = SimpleNamespace(goto=navigate, is_closed=lambda: False)
    douyin_login._open_login_page(page)
    state = douyin_login.login_status()
    assert state["status"] == "waiting" and "private" not in state["message"]
    if "ERR_PROXY" in error_text:
        assert "ERR_PROXY_CONNECTION_FAILED" in state["message"]


def test_document_replacement_waits_for_new_page_before_saving(monkeypatch, tmp_path):
    sync_api = pytest.importorskip("playwright.sync_api")
    states = iter([sync_api.Error("Execution context was destroyed, most likely because of a navigation."),
                   {"state": "pending"}, {"state": "items"}])
    def evaluate(*args):
        state = next(states)
        if isinstance(state, BaseException):
            raise state
        return state
    path = tmp_path / "login.json"
    monkeypatch.setattr(douyin_login, "_COOKIE_PATH", path)
    monkeypatch.setattr(douyin_login.time, "sleep", lambda _: None)
    avatar = SimpleNamespace(first=SimpleNamespace(is_visible=lambda: True))
    page = SimpleNamespace(url="https://www.douyin.com/search/test", is_closed=lambda: False,
                           evaluate=evaluate, locator=lambda _: avatar, wait_for_timeout=lambda _: None)
    cookies = [{"name": "sessionid", "domain": ".douyin.com", "value": "fixture", "expires": -1}]
    status, _ = douyin_login._wait_for_login(page, SimpleNamespace(cookies=lambda: cookies), [])
    assert status == "saved" and json.loads(path.read_text()) == cookies


def test_unexpected_error_identifies_login_stage_without_private_error_text():
    sync_api = pytest.importorskip("playwright.sync_api")
    def evaluate(*args):
        raise sync_api.Error("unknown login failure, private trace")
    page = SimpleNamespace(url="https://www.douyin.com/search/test", is_closed=lambda: False, evaluate=evaluate)
    status, message = douyin_login._wait_for_login(page, None, [])
    assert status == "failed" and "读取抖音登录页面" in message and "private" not in message
