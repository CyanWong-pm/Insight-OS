from __future__ import annotations

from collections import deque
import json
from types import SimpleNamespace

import pytest

from insight_os.app import personal_weixin as channel


@pytest.fixture
def app(tmp_path):
    return SimpleNamespace(data_dir=tmp_path / "state")


def fake_protocol(monkeypatch, replies):
    calls = []
    queue = deque(replies)
    def request(host, endpoint, **kwargs):
        calls.append((host, endpoint, kwargs))
        reply = queue.popleft()
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(channel, "_request", request)
    return calls


QR = {"qrcode": "poll-secret", "qrcode_img_content": "https://ilinkai.weixin.qq.com/q/test-qrcode"}
ACCOUNT = {"status": "confirmed", "ilink_user_id": "owner", "ilink_bot_id": "bot", "bot_token": "private-auth"}
OWNER = {"message_type": 1, "from_user_id": "owner", "to_user_id": "bot", "context_token": "private-context",
         "item_list": [{"text_item": {"text": "sensitive-owner-text"}}]}


def test_no_network_or_creation_reading_empty_status(app, monkeypatch):
    fake_protocol(monkeypatch, [])
    assert channel.status(app.data_dir)["status"] == "unconfigured"
    assert not app.data_dir.exists()


def test_self_bind_pin_refresh_owner_only_and_private_storage(app, monkeypatch):
    calls = fake_protocol(monkeypatch, [QR, {"status": "need_verifycode"}, {"status": "scaned"}, ACCOUNT,
        {"ret": 0, "get_updates_buf": "cursor", "msgs": [{**OWNER, "group_id": "g"}, {**OWNER, "from_user_id": "other"}]},
        {"ret": 0, "get_updates_buf": "cursor2", "msgs": [OWNER]}, {"ret": 0}, {"ret": 0}])
    opened = channel.start(app)
    assert opened["status"] == "scan" and opened["qr_image"].startswith("data:image/png;base64,")
    assert "poll-secret" not in str(opened)
    assert channel.start(app) == opened
    assert calls[0][2]["body"] == {"local_token_list": []}
    assert channel.poll(app)["status"] == "need_pin"
    assert channel.poll(app)["status"] == "need_pin" and len(calls) == 2
    assert channel.poll(app, "0102")["status"] == "scanned"
    assert calls[-1][2]["query"]["verify_code"] == "0102"
    assert channel.poll(app)["status"] == "activating"
    assert channel.poll(app)["status"] == "activating"
    assert channel.poll(app)["status"] == "connected"
    assert calls[-1][2]["body"] == {"get_updates_buf":"cursor"}
    public = channel.status(app)
    assert "private-" not in str(public) and "owner" not in str(public) and "qr_image" not in public
    assert channel.send(app, "日报")[0] == "sent"
    host, endpoint, sent = calls[-1]
    assert endpoint == "sendmessage" and sent["body"]["msg"]["to_user_id"] == "owner"
    assert sent["body"]["msg"]["context_token"] == "private-context"
    assert sent["body"]["msg"]["item_list"] == [{"type": 1, "text_item":{"text":"日报"}}]
    path = app.data_dir / "config/personal-weixin.json"
    assert path.stat().st_mode & 0o777 == 0o600
    assert all(value not in path.read_text() for value in ("0102", "sensitive-owner-text", "poll-secret"))


def test_context_rejection_recovers_with_new_private_message(app, monkeypatch):
    fake_protocol(monkeypatch, [QR, ACCOUNT, {"msgs":[OWNER]}, {}, channel.ILinkError("微信拒绝请求。", code=1001),
                                {"msgs":[{**OWNER, "context_token":"new-context"}]}, {"ret":0}])
    channel.start(app)
    channel.poll(app)
    channel.poll(app)
    assert channel.send(app,"test")[0] == "failed"
    assert channel.status(app)["status"] == "activating" and channel.status(app)["bound"]
    assert channel.send(app,"test")[0] == "sent"


@pytest.mark.parametrize("reply", [
    {"status": "scaned_but_redirect", "redirect_host": "evil.tld"},
    {**ACCOUNT, "baseurl": "https://ilinkai.weixin.qq.com@evil.tld"},
    {"status": "verify_code_blocked"}, {"status":"denied"},
    {"status":"confirmed", "bot_token":"private-auth"},
])
def test_invalid_or_refused_binding_fails_closed(app, monkeypatch, reply):
    calls = fake_protocol(monkeypatch, [QR, reply])
    channel.start(app)
    assert channel.poll(app)["status"] == "failed"
    assert channel.poll(app)["status"] == "failed" and len(calls) == 2
    assert "private-auth" not in channel._statefile(app).read_text()


def test_expired_login_does_not_fall_back_while_rebinding(app, monkeypatch):
    fake_protocol(monkeypatch, [QR, ACCOUNT, {"msgs":[OWNER]}, channel.ILinkError("expired", code=-14),
                                 QR, {"status":"expired"}])
    channel.start(app)
    channel.poll(app)
    channel.poll(app)
    assert channel.send(app,"test")[0] == "failed"
    assert channel.status(app)["status"] == "expired" and channel.status(app)["bound"]
    assert channel.start(app)["bound"]
    assert channel.poll(app)["bound"]


@pytest.mark.parametrize(("reply", "status"), [(channel.ILinkError("timeout",uncertain=True),"unknown"), ({}, "unknown"),
                                                ({"ret":0},"sent"), ({"message_id": "10000000000000000001"}, "sent")])
def test_outbound_delivery_receipt(app, monkeypatch, reply, status):
    fake_protocol(monkeypatch, [QR, ACCOUNT, {"msgs":[OWNER]}, {"msgs":[]}, reply])
    channel.start(app)
    channel.poll(app)
    channel.poll(app)
    assert channel.send(app,"日报")[0] == status


def test_https_wire_identifies_our_client_and_never_follows_redirect(app, monkeypatch):
    calls = []
    class Connection:
        def __init__(self, host, timeout):
            assert host == "ilinkai.weixin.qq.com"
        def connect(self):
            pass
        def request(self, method, path, payload, headers):
            calls.append((method, path, json.loads(payload), headers))
        def getresponse(self):
            return SimpleNamespace(status=302)
        def close(self):
            pass
    monkeypatch.setattr(channel, "HTTPSConnection", Connection)
    with pytest.raises(channel.ILinkError):
        channel._request(channel._HOST, "sendmessage", body={}, token="private")
    assert calls[0][2]["base_info"]["bot_agent"] == "Insight-OS/0.1.0"
    assert calls[0][3]["Authorization"] == "Bearer private" and len(calls) == 1
