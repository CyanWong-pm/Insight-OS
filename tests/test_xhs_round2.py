import io
import json
import urllib.error

import pytest

from insight_os.research.lib.cn import xiaohongshu as xhs
from insight_os.research.lib.schema import ResearchQuery
from insight_os.research.lib.cn import xiaohongshu_guard as guard_lib


QUERY = ResearchQuery("产品 笔记", limit=3)
BASE = "http://127.0.0.1:18060"
FEED = {
    "id": "note123", "xsecToken": "ephemeral-search-token", "modelType": "note",
    "noteCard": {"displayTitle": "搜索标题", "user": {"nickname": "甲", "userId": "author"},
                 "interactInfo": {"likedCount": "1.7万", "commentCount": "0", "sharedCount": ""}},
}


@pytest.fixture(autouse=True)
def isolated_usage_file(monkeypatch, tmp_path):
    monkeypatch.setattr(guard_lib, "usage_path", lambda: tmp_path / "xhs-usage.sqlite3")


def install_http(monkeypatch, *responses, timeouts=None):
    calls = []
    queued = iter(responses)

    class Opener:
        def open(self, req, timeout):
            if timeouts is not None:
                timeouts.append(timeout)
            calls.append((req.get_method(), req.full_url, dict(req.header_items()),
                          json.loads(req.data) if req.data else None))
            response = next(queued)
            if isinstance(response, BaseException):
                raise response
            return io.BytesIO(json.dumps(response).encode())

    def build_opener(*handlers):
        assert any(isinstance(h, xhs._NoRedirect) for h in handlers)
        return Opener()

    monkeypatch.setattr(xhs.urllib.request, "build_opener", build_opener)
    monkeypatch.setattr(xhs, "get_config_value", lambda key: "")
    return calls


def envelope(**data):
    return {"success": True, "data": data}


def search():
    return xhs.XiaohongshuSource().search_configured(QUERY, api_base=BASE, mcp_token="service-secret")


@pytest.mark.parametrize(("reason", "status", "detail"), [
    ("READINESS_UNCONFIRMED", "failed", "未能识别笔记列表"),
    ("NAVIGATION_FAILED", "failed", "未能打开"),
    ("WRONG_PAGE", "failed", "未停留在本次关键词"),
    ("FILTER_UNCONFIRMED", "failed", "筛选条件"),
    ("LOGIN_REQUIRED", "login_required", "要求登录"),
    ("VERIFICATION_REQUIRED", "rate_limited", "暂停平台查询"),
])
def test_search_page_failure_reaches_workbench_without_detail_request(monkeypatch, reason, status, detail):
    from insight_os.app.social_search import run_search

    payload = {"code": "SEARCH_FEEDS_FAILED", "error": "搜索Feeds失败",
               "details": "waiting for search: XHS_SEARCH_" + reason}
    failure = urllib.error.HTTPError(BASE, 500, "", {}, io.BytesIO(json.dumps(payload).encode()))
    calls = install_http(monkeypatch, envelope(is_logged_in=True), failure)
    result = run_search("xiaohongshu", "离线样例", {"XIAOHONGSHU_API_BASE": BASE})
    assert result["status"] == status and detail in result["message"]
    assert not result["items"]
    assert len(calls) == 2
    if status == "rate_limited":
        assert search().status == "rate_limited" and len(calls) == 2


def test_mcp_reads_only_first_detail_and_preserves_search_fields(monkeypatch):
    second = {**FEED, "id": "note456"}
    timeouts = []
    calls = install_http(
        monkeypatch, envelope(is_logged_in=True),
        envelope(feeds=[{"modelType": "hot_query"}, FEED, FEED, second]),
        envelope(feed_id="note123", data={
            "note": {"noteId": "note123", "desc": "确实读取的正文", "title": "详情标题",
                     "time": 1702195200000, "xsecToken": "detail-secret",
                     "interactInfo": {"collectedCount": "5"}},
            "comments": {"list": [{"content": "评论非证据"}]},
        }), timeouts=timeouts,
    )
    result = search()
    assert result.status == "ok"
    assert [item.provenance.external_id for item in result.items] == ["note123", "note456"]
    first, second = result.items
    assert first.title == "详情标题" and first.summary == "确实读取的正文"
    assert first.provenance.author == "甲" and first.provenance.published_at.year == 2023
    assert first.engagement.likes == 17000 and first.engagement.num_comments == 0
    assert first.engagement.collects == 5 and first.engagement.shares is None
    assert second.title == "搜索标题" and second.summary == ""
    external = json.dumps(result.to_dict(), ensure_ascii=False)
    for private in ("ephemeral-search-token", "service-secret", "detail-secret", "评论非证据"):
        assert private not in external
    assert len(calls) == 3
    assert timeouts == [35, 90, 35]
    assert calls[0][0:2] == ("GET", BASE + "/api/v1/login/status")
    assert calls[1][0:2] == ("GET", BASE + "/api/v1/feeds/search?keyword=%E4%BA%A7%E5%93%81+%E7%AC%94%E8%AE%B0")
    assert calls[2][0:2] == ("POST", BASE + "/api/v1/feeds/detail")
    assert calls[2][3] == {"feed_id": "note123", "xsec_token": "ephemeral-search-token", "load_all_comments": False}
    assert all(call[2]["Authorization"] == "Bearer service-secret" for call in calls)


@pytest.mark.parametrize(("responses", "status", "message"), [
    ([TimeoutError()], "failed", "检查登录状态超时（等待 35 秒）"),
    ([envelope(is_logged_in=True), urllib.error.URLError(TimeoutError())],
     "failed", "等待笔记搜索结果超时（等待 90 秒）"),
    ([envelope(is_logged_in=True), envelope(feeds=[FEED]), TimeoutError()],
     "partial", "读取首条笔记正文超时（等待 35 秒）"),
    ([envelope(is_logged_in=True), ConnectionRefusedError()],
     "failed", "等待笔记搜索结果时连接失败"),
])
def test_reports_which_step_stopped_without_repeating_requests(monkeypatch, responses, status, message):
    calls = install_http(monkeypatch, *responses)
    result = search()
    assert result.status == status and message in result.error
    assert len(calls) == len(responses)
    assert len(result.items) == (1 if status == "partial" else 0)


@pytest.mark.parametrize(("responses", "status"), [
    ([envelope(is_logged_in=False)], "login_required"),
    ([envelope(is_logged_in="false")], "failed"),
    ([envelope(is_logged_in=True), envelope(feeds=[])], "empty"),
    ([envelope(is_logged_in=True), envelope(items=[])], "failed"),
    ([envelope(is_logged_in=True), envelope(feeds=[{}])], "failed"),
    ([envelope(is_logged_in=True), envelope(feeds=[{**FEED, "xsecToken": ""}])], "partial"),
    ([envelope(is_logged_in=True), envelope(feeds=[FEED]), envelope(data={"note":{"noteId": "other"}})], "partial"),
    ([urllib.error.HTTPError(BASE, 401, "secret-error", {}, io.BytesIO(b"private"))], "login_required"),
    ([urllib.error.HTTPError(BASE, 429, "secret-error", {}, io.BytesIO(b"private"))], "rate_limited"),
    ([ConnectionError("secret-error")], "failed"),
])
def test_mcp_classifies_errors_and_preserves_partial_results(monkeypatch, responses, status):
    calls = install_http(monkeypatch, *responses)
    result = search()
    assert result.status == status
    assert bool(result.items) == (status == "partial")
    assert bool(result.error) == (status != "empty")
    assert "secret-error" not in str(result.to_dict())
    assert len(calls) == len(responses)


def test_mcp_keeps_credentials_scoped_to_the_configured_service(monkeypatch):
    calls = install_http(monkeypatch, envelope(is_logged_in=False))
    settings = {"XIAOHONGSHU_API_BASE": "https://mcp.example", "XIAOHONGSHU_MCP_TOKEN": "original-server-secret"}
    monkeypatch.setattr(xhs, "get_config_value", lambda key: settings.get(key, ""))
    xhs.XiaohongshuSource().search_configured(QUERY, api_base=BASE)
    assert "Authorization" not in calls[0][2]
    for base in ("ftp://mcp.example", "https://secret@mcp.example", "http://mcp.example"):
        result = xhs.XiaohongshuSource().search_configured(QUERY, api_base=base, mcp_token="private")
        assert result.status == "not_configured"
    assert len(calls) == 1


def test_configured_search_stops_after_failed_login(monkeypatch):
    calls = install_http(monkeypatch, envelope(is_logged_in=False))
    monkeypatch.setattr(xhs, "get_config_value", lambda key: BASE if key == "XIAOHONGSHU_API_BASE" else "")
    result = xhs.XiaohongshuSource().search(QUERY)
    assert result.status == "login_required" and len(calls) == 1


def test_missing_service_returns_configuration_hint_without_network(monkeypatch):
    calls = install_http(monkeypatch)
    source = xhs.XiaohongshuSource()
    for result in (source.search(QUERY), source.search_configured(QUERY)):
        assert result.status == "not_configured" and not result.items
        assert "XIAOHONGSHU_API_BASE" in result.error
    assert not calls


def test_mcp_card_timestamps_and_hashtags():
    note = {"time": 1702195200, "displayTitle": "#产品", "desc": "#产品 #AI[话题]#"}
    item = xhs._map_card("note123", note)
    assert item["date"] == xhs._map_card("note123", {**note, "time": "1702195200000"})["date"]
    assert item["date"].endswith("+00:00")
    assert item["hashtags"] == ["产品", "AI"]
    assert xhs._map_card("note123", {"time": "unknown"})["date"] is None


def test_local_login_qr_validates_image_and_drops_upstream_extras(monkeypatch):
    from PIL import Image
    import base64

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(buf, format="JPEG")
    encoded = base64.b64encode(buf.getvalue() + b"trailing-private-data").decode("ascii")
    calls = install_http(monkeypatch, envelope(is_logged_in=False, img="data:image/jpeg;base64," + encoded,
                                               username="private-account"))
    result = xhs.get_login_qr(BASE)
    assert calls[0][:2] == ("GET", BASE + "/api/v1/login/qrcode")
    assert result.keys() == {"logged_in", "image"} and result["logged_in"] is False
    assert result["image"].startswith("data:image/png;base64,")
    pixels = base64.b64decode(result["image"].split(",")[1])
    assert b"trailing-private-data" not in pixels
    assert Image.open(io.BytesIO(pixels)).size == (32, 32)


@pytest.mark.parametrize("data", [
    {"img": "data:image/png;base64,QUJD"},
    {"is_logged_in": False, "img": "https://example.test/qr.png"},
    {"is_logged_in": False, "img": "data:image/svg+xml;base64,QUJD"},
    {"is_logged_in": False, "img": "data:image/png;base64,QUJD"},
    {"is_logged_in": False, "img": "data:image/png;base64,<>"},
])
def test_local_login_qr_fails_closed(monkeypatch, data):
    install_http(monkeypatch, envelope(**data))
    with pytest.raises(xhs._McpError, match="二维码"):
        xhs.get_login_qr(BASE)


def test_local_login_qr_already_logged_in(monkeypatch):
    install_http(monkeypatch, envelope(is_logged_in=True, username="private-user"))
    assert xhs.get_login_qr(BASE) == {"logged_in": True, "image": ""}


@pytest.mark.parametrize("desc", [None, "", "  \n", 123])
def test_detail_without_text_never_promotes_card_snippet_to_body(monkeypatch, desc):
    card = {**FEED, "noteCard": {**FEED["noteCard"], "desc": "搜索摘要"}}
    note = {"noteId": "note123", "imageList": [{"urlDefault": "https://example.test/image"}]}
    if desc is not None:
        note["desc"] = desc
    install_http(monkeypatch, envelope(is_logged_in=True), envelope(feeds=[card]),
                 envelope(feed_id="note123", data={"note": note}))
    result = search()
    item, = result.items
    assert result.status == "partial" and "没有返回文字正文" in result.error
    assert item.provenance.raw["payload"]["content_kind"] == "search_card"
    assert item.summary == "搜索摘要"


@pytest.mark.parametrize(("env_base", "expected"), [
    ("https://other.example", None),
    ("https://my-service.example/", "Bearer file-secret"),
])
def test_cli_file_token_only_sent_to_file_base(monkeypatch, env_base, expected):
    calls = install_http(monkeypatch, envelope(is_logged_in=False))
    saved = {"XIAOHONGSHU_API_BASE": "https://my-service.example", "XIAOHONGSHU_MCP_TOKEN": "file-secret"}
    monkeypatch.setattr(xhs, "load_env_file", lambda: saved)
    monkeypatch.setenv("XIAOHONGSHU_API_BASE", env_base)
    monkeypatch.delenv("XIAOHONGSHU_MCP_TOKEN", raising=False)
    monkeypatch.setattr(xhs, "get_config_value", lambda key: xhs.os.environ.get(key) or saved.get(key, ""))
    xhs.XiaohongshuSource().search(QUERY)
    assert calls[0][2].get("Authorization") == expected


def test_only_typed_auth_error_is_interpreted(monkeypatch):
    install_http(monkeypatch, {"code": "UNAUTHORIZED", "details": "private-user-info"})
    result = search()
    assert result.status == "login_required" and "private-user-info" not in result.error
    install_http(monkeypatch, {"code": "STATUS_CHECK_FAILED", "details": "login limit failed"})
    assert search().status == "failed"


def test_cache_reuses_original_evidence_without_login_or_another_search(monkeypatch):
    second = {**FEED, "id": "note456"}
    calls = install_http(monkeypatch, envelope(is_logged_in=True), envelope(feeds=[FEED, second]),
                         envelope(data={"note": {"noteId": FEED["id"], "desc": "已核实正文"}}))
    source = xhs.XiaohongshuSource()
    original = source.search_configured(ResearchQuery("  ＴＯＯＬ   测试", limit=1), api_base=BASE, mcp_token="")
    result = source.search_configured(ResearchQuery("tool 测试", limit=5), api_base=BASE, mcp_token="")
    assert original.status == result.status == "ok" and len(calls) == 3
    assert result.cache_hit and not original.cache_hit and result.fetched_at == original.fetched_at
    assert len(original.items) == 1 and len(result.items) == 2
    assert result.items[0].provenance.retrieved_at.isoformat() == result.fetched_at
    assert original.items[0].to_dict() == result.items[0].to_dict()


def test_budget_is_shared_by_cli_and_ui(monkeypatch):
    calls = install_http(monkeypatch, envelope(is_logged_in=True), envelope(feeds=[]))
    monkeypatch.setattr(xhs, "get_config_value", lambda key: BASE if key == "XIAOHONGSHU_API_BASE" else "")
    first = xhs.XiaohongshuSource().search(ResearchQuery("topic-one"))
    assert first.status == "empty" and not first.cache_hit
    repeated = xhs.XiaohongshuSource().search_configured(ResearchQuery("Topic-One"), api_base=BASE)
    assert repeated.status == "empty" and repeated.cache_hit and len(calls) == 2
    other = xhs.XiaohongshuSource().search_configured(ResearchQuery("topic-two"), api_base=BASE)
    assert other.status == "rate_limited" and "本地低频策略" in other.error
    assert not other.cache_hit and other.fetched_at is None and len(calls) == 2


def test_login_failure_uses_no_search_allowance(monkeypatch):
    calls = install_http(monkeypatch, envelope(is_logged_in=False), envelope(is_logged_in=True), envelope(feeds=[]))
    assert search().status == "login_required"
    assert search().status == "empty" and len(calls) == 3


def test_uncertain_platform_request_spends_attempt_but_caches_no_error(monkeypatch):
    calls = install_http(monkeypatch, envelope(is_logged_in=True), ConnectionError("unavailable"))
    assert search().status == "failed"
    again = search()
    assert again.status == "rate_limited" and not again.cache_hit and len(calls) == 2


def test_concurrent_clients_reserve_only_one_search_attempt(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import sqlite3
    from threading import Barrier

    path = tmp_path / "process-shared.sqlite3"
    barrier = Barrier(8)
    def claim(index):
        guard = guard_lib.SearchGuard(BASE, "", str(index), path=path, clock=lambda: 5000)
        barrier.wait(timeout=5)
        try:
            guard.claim()
        except guard_lib.SearchHold:
            return False
        guard.reserve()
        guard.finish(guard_lib.SearchOutcome(status="empty"))
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(claim, range(8))) == 1
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM searches").fetchone() == (1,)


def test_rolling_day_cap_expires_from_oldest_attempt_and_cache_expires(tmp_path):
    path = tmp_path / "rolling.sqlite3"
    initial = 100000
    def make(at, topic):
        return guard_lib.SearchGuard(BASE, "", topic, path=path, clock=lambda: at)

    for idx in range(guard_lib.MAX_SEARCHES):
        instance = make(initial + idx * guard_lib.MIN_INTERVAL_SECONDS, str(idx))
        assert instance.claim() is None
        instance.reserve()
        instance.finish(guard_lib.SearchOutcome(status="empty"))
    with pytest.raises(guard_lib.SearchHold, match="滚动 24 小时"):
        make(initial + guard_lib.WINDOW_SECONDS - 1, "new").claim()
    saved = make(initial + guard_lib.WINDOW_SECONDS - 1, "0").claim()
    assert saved.status == "empty" and saved.cache_hit
    next_day = make(initial + guard_lib.WINDOW_SECONDS, "0")
    assert next_day.claim() is None
    next_day.reserve()
    next_day.finish(guard_lib.SearchOutcome(status="empty"))


@pytest.mark.parametrize("challenge", [
    urllib.error.HTTPError(BASE, 429, "private-provider-text", {}, io.BytesIO(b"ignored")),
    {"success": False, "code": "CAPTCHA_REQUIRED"},
    {"code": "SEARCH_FEEDS_FAILED", "details": "等待搜索结果失败: 小红书要求安全验证：当前会话被判定可疑，已重定向到安全验证页。"},
    urllib.error.HTTPError(BASE, 500, "upstream", {}, io.BytesIO(
        json.dumps({"code": "SEARCH_FEEDS_FAILED", "details": "请完成安全验证"}).encode())),
])
def test_platform_challenge_on_search_blocks_other_terms_and_qr(monkeypatch, challenge):
    calls = install_http(monkeypatch, envelope(is_logged_in=True), challenge)
    result = search()
    assert result.status == "rate_limited" and "24 小时" in result.error
    other = xhs.XiaohongshuSource().search_configured(ResearchQuery("other"), api_base=BASE)
    assert other.status == "rate_limited" and "平台限流或验证" in other.error
    with pytest.raises(xhs._McpError, match="暂停"):
        xhs.get_login_qr(BASE)
    assert len(calls) == 2


def test_cache_excludes_secrets_and_upstream_comments(tmp_path, monkeypatch):
    import sqlite3
    calls = install_http(monkeypatch, envelope(is_logged_in=True), envelope(feeds=[FEED]),
                         envelope(data={"note": {"noteId": FEED["id"], "desc":"公开笔记",
                                                "user": {"nickname": {"private":"untrusted-object"}}},
                                        "comments":{"list":[{"content":"private-reply"}]}}))
    result = search()
    assert result.status == "ok"
    path = guard_lib.usage_path()
    assert not (path.stat().st_mode & 0o077)
    with sqlite3.connect(path) as db:
        saved = " ".join(db.iterdump())
    assert "公开笔记" in saved and len(calls) == 3
    for private in ("private-reply", "ephemeral-search-token", "service-secret", "untrusted-object", BASE):
        assert private not in saved


def test_upstream_cooldown_expires_after_full_day(tmp_path):
    path = tmp_path / "cooldown.sqlite3"
    first = guard_lib.SearchGuard(BASE, "", "first", path=path, clock=lambda: 2000)
    first.claim()
    first.finish(upstream_stop=True)
    blocked = guard_lib.SearchGuard("https://other.example", "other", "second", path=path,
                                    clock=lambda: 2000 + guard_lib.UPSTREAM_COOLDOWN_SECONDS - 1)
    with pytest.raises(guard_lib.SearchHold, match="暂停"):
        blocked.claim()
    done = guard_lib.SearchGuard(BASE, "", "first", path=path,
                                 clock=lambda: 2000 + guard_lib.UPSTREAM_COOLDOWN_SECONDS)
    assert done.claim() is None
    done.finish()


def test_partial_cache_preserves_status_and_never_retries_detail(monkeypatch):
    calls = install_http(monkeypatch, envelope(is_logged_in=True), envelope(feeds=[FEED]),
                         envelope(data={"note": {"noteId": FEED["id"], "desc": ""}}))
    first = search()
    replay = search()
    assert first.status == replay.status == "partial"
    assert first.error == replay.error and replay.cache_hit and not first.cache_hit
    assert len(calls) == 3 and replay.fetched_at == first.fetched_at
    assert replay.items[0].provenance.raw["payload"]["content_kind"] == "search_card"


def test_empty_title_preserves_body_and_displays_neutral_label_on_replay(monkeypatch):
    card = {**FEED, "noteCard": {**FEED["noteCard"], "displayTitle": ""}}
    calls = install_http(monkeypatch, envelope(is_logged_in=True), envelope(feeds=[card]),
                         envelope(data={"note": {"noteId": FEED["id"], "title": "", "desc": "确实读取到的原笔记正文"}}))
    for expected_cached in (False, True):
        result = search()
        item, = result.items
        assert result.cache_hit == expected_cached and result.status == "ok"
        assert item.title == "无标题笔记" and item.provenance.raw["payload"]["title"] == ""
        assert item.summary == "确实读取到的原笔记正文"
    assert len(calls) == 3


def test_upstream_login_redirect_marker_is_not_treated_as_a_platform_cooldown(monkeypatch):
    calls = install_http(monkeypatch, envelope(is_logged_in=True),
                         {"code": "SEARCH_FEEDS_FAILED", "details": "未登录或登录态已失效：请求被重定向到登录页，请重新扫码登录"},
                         envelope(is_logged_in=True))
    assert search().status == "login_required"
    assert xhs.get_login_qr(BASE)["logged_in"] and len(calls) == 3
