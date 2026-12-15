"""Personal WeChat self-binding and owner-only text delivery using Tencent iLink.

Protocol: Tencent/openclaw-weixin, docs/protocol.md, commit ffc7ae1686e8.
Only opaque binding credentials and the latest owner context/cursor are persisted.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import fcntl
from http.client import HTTPException, HTTPSConnection
import io
import json
from pathlib import Path
import re
import secrets
from time import time
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from .runtime import _atomic_private

_HOST = "ilinkai.weixin.qq.com"
_VERSION = "3.0.0/insight-os-0.1.0"
_MESSAGES = {
    "unconfigured": "尚未绑定个人微信。",
    "scan": "请用自己的微信扫描二维码，并在手机上确认。",
    "scanned": "已扫码，请在微信中完成确认。",
    "need_pin": "请输入微信手机端显示的数字配对码。",
    "activating": "请在刚绑定的微信 ClawBot 私聊中发送一条消息，以激活或更新收件会话。",
    "connected": "已关联个人微信，可发送测试消息。",
    "expired": "微信绑定已过期，请重新扫码。",
    "failed": "微信绑定未完成，请检查手机上的提示后重新开始。",
}
_PENDING = {"scan", "scanned", "need_pin"}


class ILinkError(Exception):
    """Only a local diagnostic or numeric protocol error is exposed."""
    def __init__(self, message, *, code=None, uncertain=False):
        super().__init__(message)
        self.code = code
        self.uncertain = uncertain


def _official_host(value: str) -> str:
    try:
        parts = urlsplit(value if "://" in value else "https://" + value)
        host = parts.hostname or ""
        if (parts.scheme == "https" and parts.netloc == host and parts.path in {"", "/"}
                and not parts.query and not parts.fragment and re.fullmatch(r"[a-z0-9.-]+", host)
                and host.endswith(".weixin.qq.com")):
            return host
    except (TypeError, ValueError):
        pass
    raise ILinkError("微信返回的服务地址无法验证，已停止连接。")


def _request(host, endpoint, *, body=None, token="", query=None, timeout=10):
    host = _official_host(host)
    path = "/ilink/bot/" + endpoint + ("?" + urlencode(query) if query else "")
    headers = {"iLink-App-Id": "bot", "iLink-App-ClientVersion": str(3 << 16)}
    payload = None
    if body is not None:
        headers.update({"Content-Type": "application/json", "AuthorizationType": "ilink_bot_token",
                        "X-WECHAT-UIN": base64.b64encode(str(secrets.randbits(32)).encode()).decode()})
        if token:
            headers["Authorization"] = "Bearer " + token
            body = {**body, "base_info": {"channel_version": _VERSION, "bot_agent": "Insight-OS/0.1.0"}}
        payload = json.dumps(body, ensure_ascii=False).encode()
    connection = HTTPSConnection(host, timeout=timeout)
    try:
        connection.connect()
    except (OSError, HTTPException):
        connection.close()
        raise ILinkError("无法连接微信服务，请检查网络。") from None
    try:
        connection.request("POST" if body is not None else "GET", path, payload, headers)
        response = connection.getresponse()
        if response.status != 200:
            raise ILinkError(f"微信服务返回 HTTP {response.status}。", code=response.status,
                             uncertain=response.status == 408 or response.status >= 500)
        data = response.read(2_000_001)
        if len(data) > 2_000_000:
            raise ValueError
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError
        for key in ("ret", "errcode"):
            if key in result:
                code = result[key]
                if type(code) is not int:
                    raise ValueError
                if code:
                    raise ILinkError(f"微信拒绝请求（错误码 {code}）。", code=code)
        return result
    except (OSError, HTTPException, ValueError):
        raise ILinkError("微信响应未确认。", uncertain=True) from None
    finally:
        connection.close()


def _statefile(store):
    directory = store if isinstance(store, Path) else store.data_dir
    return directory / "config" / "personal-weixin.json"


@contextmanager
def _lock(store):
    path = _statefile(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _read(store):
    path = _statefile(store)
    if not path.exists():
        return {}
    if path.is_symlink():
        raise ValueError("个人微信配置无法读取。")
    state = json.loads(path.read_text(encoding="utf-8"))
    if state.get("status") in _PENDING and time() >= state["expires_at"]:
        return {"status": "expired", "previously_bound": state.get("previously_bound", False)}
    return state


def _save(store, state):
    _atomic_private(_statefile(store), json.dumps(state, ensure_ascii=False))


def _public(state):
    stage = state.get("status", "unconfigured")
    result = {"status": stage, "message": state.get("message") or _MESSAGES[stage],
              "bound": bool(state.get("bot_token") or state.get("previously_bound"))}
    if stage in _PENDING and state.get("qr_image"):
        result["qr_image"] = state["qr_image"]
    return result


def status(store):
    return _public(_read(store))


def start(store):
    import qrcode

    with _lock(store):
        state = _read(store)
        if state.get("status") in _PENDING | {"connected", "activating"}:
            return _public(state)
        bound = _public(state)["bound"]
        try:
            reply = _request(_HOST, "get_bot_qrcode", query={"bot_type": "3"}, body={"local_token_list": []})
            code, content = reply.get("qrcode"), reply.get("qrcode_img_content")
            if not all(isinstance(x, str) and 0 < len(x.encode()) <= 1800 for x in (code, content)):
                raise ILinkError("微信未返回有效绑定码。")
            png = io.BytesIO()
            qrcode.make(content).save(png, format="PNG")
            state = {"status": "scan", "host": _HOST, "qrcode": code, "expires_at": time() + 480,
                     "qr_image": "data:image/png;base64," + base64.b64encode(png.getvalue()).decode()}
        except ILinkError as exc:
            state = {"status": "failed", "message": str(exc)}
        state["previously_bound"] = bound
        _save(store, state)
        return _public(state)


def _expire_session(state):
    # Keep the owner binding marker so the scheduler cannot switch recipients.
    state.update(status="expired", message="个人微信登录已失效，请重新扫码。")
    state.pop("context", None)


def _updates(store, state, timeout):
    try:
        result = _request(state["host"], "getupdates", body={"get_updates_buf": state.get("cursor", "")},
                          token=state["bot_token"], timeout=timeout)
    except ILinkError as exc:
        if exc.code in {-14, 401, 403}:
            _expire_session(state)
            _save(store, state)
        return
    if isinstance(result.get("get_updates_buf"), str) and result["get_updates_buf"]:
        state["cursor"] = result["get_updates_buf"]
    for msg in result.get("msgs") or []:
        if (isinstance(msg, dict) and msg.get("from_user_id") == state["owner"] and msg.get("message_type") == 1
                and not msg.get("group_id") and msg.get("to_user_id") in (None, "", state["bot"])
                and isinstance(msg.get("context_token"), str) and msg["context_token"]):
            state.update(status="connected", context=msg["context_token"])
            state.pop("message", None)
    _save(store, state)


def poll(store, verify_code: str = ""):
    if verify_code and not re.fullmatch(r"[0-9]{1,16}", verify_code):
        raise ValueError("请填写微信显示的数字配对码。")
    with _lock(store):
        state = _read(store)
        stage = state.get("status")
        if stage in {"activating", "connected"}:
            _updates(store, state, timeout=5)
        elif stage in _PENDING:
            if stage == "need_pin" and not verify_code:
                return _public(state)
            bound = _public(state)["bound"]
            query = {"qrcode": state["qrcode"]}
            if verify_code and stage == "need_pin":
                query["verify_code"] = verify_code
            try:
                reply = _request(state["host"], "get_qrcode_status", query=query, timeout=8)
                outcome = str(reply.get("status") or "")
                if outcome == "confirmed":
                    fields = [reply.get(k) for k in ("bot_token", "ilink_user_id", "ilink_bot_id")]
                    if not all(isinstance(x, str) and x and not any(ord(c) < 32 for c in x) for x in fields):
                        raise ILinkError("微信没有返回完整的本人绑定信息。")
                    state = {"status": "activating", "host": _official_host(reply.get("baseurl") or state["host"]),
                             "bot_token": fields[0], "owner": fields[1], "bot": fields[2]}
                elif "need_verifycode" in outcome:
                    state.update(status="need_pin")
                elif outcome == "scaned_but_redirect":
                    state.update(host=_official_host(reply.get("redirect_host") or ""), status="scanned")
                elif outcome == "scaned":
                    state.update(status="scanned")
                elif outcome == "expired":
                    state = {"status": "expired"}
                elif outcome != "wait":
                    state = {"status": "failed", "message": "微信已终止本次绑定，请检查手机提示后重新开始。"}
                state["previously_bound"] = bound
                _save(store, state)
            except ILinkError as exc:
                if exc.code is None and (exc.uncertain or "无法连接" in str(exc)):
                    return {**_public(state), "message": "等候微信确认，正在重新查询。"}
                state = {"status": "failed", "message": str(exc), "previously_bound": bound}
                _save(store, state)
        return _public(state)


def send(store, content):
    with _lock(store):
        state = _read(store)
        if state.get("status") not in {"activating", "connected"}:
            return "failed", _public(state)["message"]
        _updates(store, state, timeout=3)
        if state["status"] != "connected" or not state.get("context"):
            return "failed", _public(state)["message"]
        body = {"msg": {"from_user_id": "", "to_user_id": state["owner"], "client_id": uuid4().hex,
                        "message_type": 2, "message_state": 2, "context_token": state["context"],
                        "item_list": [{"type": 1, "text_item": {"text": content}}]}}
        try:
            result = _request(state["host"], "sendmessage", body=body, token=state["bot_token"])
        except ILinkError as exc:
            if exc.uncertain:
                return "unknown", "微信响应未确认，请核对手机消息。"
            if exc.code in {-14, 401, 403}:
                _expire_session(state)
            elif exc.code is not None:
                state.update(status="activating", message="微信暂未接受本次发送。请先在 ClawBot 私聊发一条消息，然后重试。")
                state.pop("context", None)
            _save(store, state)
            return "failed", str(exc) + " " + _public(state)["message"]
        message_id = result.get("message_id")
        if result.get("ret") != 0 and not (str(message_id).isdigit() and int(message_id) > 0):
            return "unknown", "微信响应未确认，请核对手机消息。"
        return "sent", "个人微信服务已接收消息，请打开 ClawBot 对话查看。"
