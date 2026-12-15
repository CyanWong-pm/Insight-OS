from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event

import pytest

from insight_os.app import wechat_delivery as wechat
from insight_os.app.store import AppStore, dump

DAY = "2026-12-03"
HOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=fixture-token"


def test_personal_reactivation_retries_only_a_confirmed_rejection(tmp_path, monkeypatch):
    from insight_os.app import personal_weixin
    store = AppStore(tmp_path)
    edition(store)
    channel = {"status": "connected", "bound": True, "message": ""}
    monkeypatch.setattr(personal_weixin, "status", lambda _: channel.copy())
    monkeypatch.setattr(personal_weixin, "poll", lambda _: channel.copy())
    sends = []
    def receive(_, message):
        sends.append(message)
        if len(sends) == 1:
            channel["status"] = "activating"
            return "failed", "请给 ClawBot 发一条消息。"
        return "sent", "微信已接收。"
    monkeypatch.setattr(personal_weixin, "send", receive)
    assert wechat.send_configured(store, tmp_path, day=DAY)["status"] == "activating"
    assert wechat.send_configured(store, tmp_path, day=DAY)["status"] == "activating"
    channel["status"] = "connected"
    assert wechat.send_configured(store, tmp_path, day=DAY)["status"] == "sent"
    assert wechat.send_configured(store, tmp_path, day=DAY, retry=True)["status"] == "sent"
    assert len(sends) == 2 and sends[0] == sends[1]


def test_pending_personal_binding_cannot_redirect_to_enterprise_group(tmp_path, monkeypatch):
    from insight_os.app import personal_weixin
    monkeypatch.setenv("WEWORK_WEBHOOK_URL", HOOK)
    store = AppStore(tmp_path)
    monkeypatch.setattr(personal_weixin, "status", lambda _: {"status": "scan", "bound": False, "message": "待扫码"})
    monkeypatch.setattr(wechat, "_post", lambda *_: pytest.fail("sent to another channel"))
    assert wechat.send_configured(store, tmp_path)["status"] == "scan"


def edition(store, *, selected=True, date=DAY):
    items = [{"id": "tool", "title": "工具📱" * 60, "source_url": "https://news.ycombinator.com/item?id=99",
              "summary": "PRIVATE NOTES", "report": "PRIVATE BODY"}]
    choices = {"selected": [{"item_id": "tool", "reason": "已发布的工具，核查使用场景。" * 40}] if selected else []}
    with store.connection(write=True) as db:
        db.execute("CREATE TABLE daily_editions (edition_date TEXT PRIMARY KEY,payload TEXT)")
        db.execute("INSERT INTO daily_editions VALUES(?,?)", (DAY, dump({"boards": {"products": {
            "data_date": date, "status": "ok", "items": items}}})))
        db.execute("INSERT INTO product_editorial_selection(edition_date,shortlist,result,updated_at) VALUES(?,?,?,?)",
                   (DAY, dump(items), dump(choices), DAY))


@pytest.mark.parametrize("url", [
    HOOK.replace("https:", "http:"), HOOK.replace(".com/", ".com.evil.example/"), HOOK + "&next=hello",
    HOOK.replace("qyapi", "user:pass@qyapi"), HOOK + "#fragment", HOOK.replace("send", "other"),
    "https://127.0.0.1/cgi-bin/webhook/send?key=fixture-token",
])
def test_validates_official_endpoint_without_disclosing_key(url):
    with pytest.raises(ValueError) as error:
        wechat.validate_webhook(url)
    assert "fixture-token" not in str(error.value)
    assert wechat.validate_webhook(HOOK) == HOOK


def test_blocks_concurrent_or_repeated_delivery_and_keeps_identity_url(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    edition(store)
    started, resume = Event(), Event()
    messages = []
    def fake_post(url, content):
        messages.append(content)
        started.set()
        assert resume.wait(3)
        return "sent", "accepted"
    monkeypatch.setattr(wechat, "_post", fake_post)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(wechat.deliver_daily, store, DAY, HOOK)
        assert started.wait(3)
        try:
            assert wechat.deliver_daily(store, DAY, HOOK, retry=True)["status"] == "sending"
        finally:
            resume.set()
        assert attempt.result()["status"] == "sent"
    assert wechat.deliver_daily(store, DAY, HOOK, retry=True)["attempts"] == 1
    assert wechat.delivery_status(store, DAY)["status"] == "sent"
    assert len(messages) == 1 and len(messages[0].encode()) <= 2048
    assert "?id=99" in messages[0] and "PRIVATE" not in messages[0]


def test_failed_requires_explicit_retry_and_uncertain_is_not_resent(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    edition(store, selected=False)
    results = iter([("failed", "拒绝"), ("unknown", "响应丢失")])
    messages = []
    def fake_post(url, content):
        messages.append(content)
        return next(results)
    monkeypatch.setattr(wechat, "_post", fake_post)
    assert wechat.deliver_daily(store, DAY, HOOK)["status"] == "failed"
    assert wechat.deliver_daily(store, DAY, HOOK)["attempts"] == 1
    assert wechat.deliver_daily(store, DAY, HOOK, retry=True)["status"] == "unknown"
    assert wechat.deliver_daily(store, DAY, HOOK, retry=True)["attempts"] == 2
    assert len(set(messages)) == 1 and "暂缓" in messages[0]


def test_no_edition_or_stale_does_not_reserve(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    monkeypatch.setattr(wechat, "_post", lambda *args: pytest.fail("unexpected request"))
    assert wechat.deliver_daily(store, DAY, "")["status"] == "unconfigured"
    assert wechat.deliver_daily(store, DAY, HOOK)["status"] == "waiting"
    edition(store, date="2026-12-02")
    assert wechat.deliver_daily(store, DAY, HOOK)["status"] == "waiting"
    assert wechat.delivery_status(store, DAY)["attempts"] == 0


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, b'{"errcode":0}', "sent"), (200, b'{"errcode":40058,"errmsg":"fixture-token"}', "failed"),
    (302, b"", "failed"), (503, b"", "unknown"), (200, b"broken", "unknown"),
    (200, b'{"errcode":false}', "unknown"), (200, None, "unknown"),
])
def test_provider_acceptance_and_safe_uncertainty(monkeypatch, status, body, expected):
    requests = []
    class Connection:
        def __init__(self, host, timeout):
            assert host == "qyapi.weixin.qq.com" and timeout > 0
        def connect(self):
            pass
        def request(self, method, target, payload, headers):
            requests.append(json.loads(payload))
        def getresponse(self):
            self.status = status
            return self
        def read(self, limit):
            if body is None:
                raise TimeoutError
            return body
        def close(self):
            pass
    monkeypatch.setattr(wechat, "HTTPSConnection", Connection)
    result = wechat.send_test(HOOK)
    assert result["status"] == expected
    assert "fixture-token" not in result["message"]
    assert len(requests) == 1 and requests[0]["msgtype"] == "text"


def test_recover_interrupted_reservation_without_resending(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    edition(store)
    def crash(*args):
        raise SystemExit
    monkeypatch.setattr(wechat, "_post", crash)
    with pytest.raises(SystemExit):
        wechat.deliver_daily(store, DAY, HOOK)
    with store.connection(write=True) as db:
        db.execute("UPDATE daily_wechat_delivery SET updated_at=0 WHERE edition_date=?", (DAY,))
    assert wechat.delivery_status(store, DAY)["status"] == "unknown"
    assert wechat.deliver_daily(store, DAY, HOOK, retry=True)["status"] == "unknown"


def test_digest_excludes_archived_trend_posts_and_respects_budget(tmp_path, monkeypatch):
    from insight_os.app.daily_trends import create_table
    store = AppStore(tmp_path)
    edition(store)
    def lead(source, url):
        return {"source_id": source, "source": source, "title": f"来自 {source} 的分享", "url": url, "change_label": "新见分享"}
    radar = {"sources": [{"id": name, "status": state} for name, state in
                         [("知乎", "partial"), ("V2EX", "cache"), ("技术社区", "ok")]],
             "items": [lead("知乎", "http://127.0.0.1/private"), lead("知乎", "https://example.com/api?key=fixture-token"),
                       lead("知乎", "https://news.ycombinator.com/item?id=99"), lead("知乎", "https://zhihu.com/question/1"),
                       lead("V2EX", "https://v2ex.com/t/22"), lead("技术社区", "https://example.org/3")]}
    with store.connection(write=True) as db:
        create_table(db)
        db.execute("INSERT INTO daily_trend_digest VALUES(?,?,?,?)", (DAY, DAY, "[]", dump(radar)))
    messages = []
    def post(url, content):
        messages.append(content)
        return "sent", "accepted"
    monkeypatch.setattr(wechat, "_post", post)
    assert wechat.deliver_daily(store, DAY, HOOK)["status"] == "sent"
    text, = messages
    assert text.count("?id=99") == 1 and "产品深读安排" in text
    assert "中文线索" not in text and "来自" not in text
    assert "zhihu.com" not in text and "v2ex.com" not in text and "example.org" not in text
    assert "fixture-token" not in text and "127.0.0.1" not in text and "技术社区" not in text
    assert len(text.encode()) <= 2048


def test_pending_selection_waits_even_when_radar_already_sampled(tmp_path, monkeypatch):
    from insight_os.app.daily_trends import create_table
    store = AppStore(tmp_path)
    edition(store)
    with store.connection(write=True) as db:
        create_table(db)
        db.execute("INSERT INTO daily_trend_digest VALUES(?,?,?,?)", (DAY, DAY, "[]", dump({"items": []})))
        db.execute("UPDATE product_editorial_selection SET result=NULL WHERE edition_date=?", (DAY,))
    monkeypatch.setattr(wechat, "_post", lambda *args: pytest.fail("unexpected request"))
    assert wechat.deliver_daily(store, DAY, HOOK)["status"] == "waiting"
