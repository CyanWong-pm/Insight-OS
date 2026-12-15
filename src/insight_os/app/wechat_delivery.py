"""Deliver a single short daily editorial selection to a WeCom text webhook."""
from __future__ import annotations

from datetime import date
from http.client import HTTPException, HTTPSConnection
import json
import re
from time import time
from urllib.parse import parse_qsl, urlsplit

from .discovery import product_url


_WEBHOOK = re.compile(r"https://qyapi\.weixin\.qq\.com(?::443)?/cgi-bin/webhook/send\?key=[A-Za-z0-9_-]{1,256}")
_TEXT_LIMIT = 2048  # WeCom text.content limit, in UTF-8 bytes
_UNKNOWN = "无法确认企业微信是否已接收。请检查手机消息，本期暂停重发。"
_TABLE = """CREATE TABLE IF NOT EXISTS daily_wechat_delivery (
    edition_date TEXT PRIMARY KEY, content TEXT NOT NULL, status TEXT NOT NULL,
    message TEXT NOT NULL, attempts INTEGER NOT NULL, updated_at REAL NOT NULL)"""


def validate_webhook(url: str) -> str:
    if not isinstance(url, str) or not _WEBHOOK.fullmatch(url.strip()):
        raise ValueError("请输入企业微信机器人的完整 HTTPS Webhook 地址。")
    return url.strip()


def _post(webhook: str, content: str) -> tuple[str, str]:
    """Use a fixed TLS origin. http.client neither follows redirects nor logs the key."""
    data = json.dumps({"msgtype": "text", "text": {"content": content}}, ensure_ascii=False).encode()
    connection = HTTPSConnection("qyapi.weixin.qq.com", timeout=8)
    target = urlsplit(webhook)
    try:
        connection.connect()
    except (OSError, HTTPException):
        connection.close()
        return "failed", "未建立企业微信连接。请检查网络后重试。"
    try:
        connection.request("POST", target.path + "?" + target.query, data, {"Content-Type": "application/json"})
        response = connection.getresponse()
        if 300 <= response.status < 400:
            return "failed", "企业微信端点返回跳转，请核对 Webhook。"
        if 400 <= response.status < 500 and response.status != 408:
            return "failed", f"企业微信拒绝请求（HTTP {response.status}）。请检查配置后重试。"
        if response.status != 200:
            return "unknown", _UNKNOWN
        result = json.loads(response.read(16_385))
        code = result.get("errcode") if isinstance(result, dict) else None
        if type(code) is not int:
            return "unknown", _UNKNOWN
        if code != 0:
            return "failed", f"企业微信拒绝消息（错误码 {code}）。请检查配置后重试。"
        return "sent", "企业微信已接收消息，请在微信端查看。"
    except (OSError, HTTPException, ValueError):
        return "unknown", _UNKNOWN
    finally:
        connection.close()


def send_test(webhook_url: str) -> dict:
    if not webhook_url:
        return {"status": "unconfigured", "message": "请先保存企业微信 Webhook。"}
    status, message = _post(validate_webhook(webhook_url), "Insight-OS 微信推送测试\n看到这条消息即表示当前微信接收端已连通。")
    return {"status": status, "message": message}


def _line(value: str, limit: int) -> str:
    # Only the separately checked source link should be clickable in the message.
    text = re.sub(r"(?:https?://|www\.)\S+", "", str(value or ""), flags=re.I)
    return " ".join(text.split())[:limit]


def _source_url(value: str) -> str:
    url = product_url(value, allow_platforms=True)
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (not url or "." not in host or host == "qyapi.weixin.qq.com"
            or any(key.lower() in {"key", "signature", "sig"} for key, _ in parse_qsl(parts.query))
            or len(url.encode()) > 600 or re.search(r"[\s\\]", url)):
        return ""
    return url


def _digest(db, day: str) -> tuple[str, str]:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_editions'").fetchone():
        return "", "等待本期日报。"
    edition = db.execute("SELECT payload FROM daily_editions WHERE edition_date=?", (day,)).fetchone()
    if not edition:
        return "", "等待本期日报。"
    board = json.loads(edition[0]).get("boards", {}).get("products", {})
    if board.get("data_date") != day or board.get("status") not in {"ok", "partial", "empty"}:
        return "", "等待本期产品来源更新。"
    header = f"Insight-OS 产品深读安排 · {day}"
    if not board.get("items"):
        if board.get("status") == "partial":
            return "", "本期来源尚不完整，等待产品深读安排。"
        return header + "\n本期产品榜暂无候选。", ""
    row = db.execute("SELECT shortlist,result FROM product_editorial_selection WHERE edition_date=?", (day,)).fetchone()
    if not row or not row["result"]:
        return "", "等待本期产品深读安排。"
    choices = json.loads(row["result"])["selected"]
    if not choices:
        return header + "\n主编已完成筛选，本期产品候选全部暂缓深读。", ""
    shortlist = {item["id"]: item for item in json.loads(row["shortlist"])}
    blocks = [header]
    for choice in choices:
        item = shortlist.get(choice["item_id"], {})
        title = _line(item.get("title", ""), 65)
        url = _source_url(item.get("source_url", "")) or _source_url(item.get("url", ""))
        if not title or not url:
            continue
        reason = _line(choice.get("reason", ""), 110)
        block = "\n".join(part for part in (title, reason, url) if part)
        if len("\n\n".join([*blocks, block]).encode()) <= _TEXT_LIMIT:
            blocks.append(block)
        if len(blocks) == 3:
            break
    if len(blocks) == 1:
        return "", "本期深读产品暂无可推送的公开原文链接。"
    return "\n\n".join(blocks), ""


def _status(day: str, row) -> dict:
    if row is None:
        return {"date": day, "status": "ready", "message": "本期尚未发送。", "attempts": 0}
    state, message = row["status"], row["message"]
    # A crashed process can disappear after POST and before recording the result.
    if state == "sending" and time() - row["updated_at"] > 90:
        state, message = "unknown", _UNKNOWN
    return {"date": day, "status": state, "message": message, "attempts": row["attempts"]}


def delivery_status(store, day: date | str) -> dict:
    day = date.fromisoformat(str(day)).isoformat()
    with store.connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_wechat_delivery'").fetchone():
            return _status(day, None)
        return _status(day, db.execute("SELECT * FROM daily_wechat_delivery WHERE edition_date=?", (day,)).fetchone())


def deliver_daily(store, day: date | str, webhook_url: str, *, retry: bool = False, send_text=None) -> dict:
    """Freeze content and reserve in SQLite before doing network I/O outside the transaction."""
    day = date.fromisoformat(str(day)).isoformat()
    if not webhook_url and send_text is None:
        return {"date": day, "status": "unconfigured", "message": "请先保存企业微信 Webhook。", "attempts": 0}
    if send_text is None:
        webhook = validate_webhook(webhook_url)
        send_text = lambda content: _post(webhook, content)
    with store.connection(write=True) as db:
        db.execute(_TABLE)
        row = db.execute("SELECT * FROM daily_wechat_delivery WHERE edition_date=?", (day,)).fetchone()
        if row and not (retry and row["status"] in {"failed", "activating"}):
            return _status(day, row)
        if row:
            content, attempts = row["content"], row["attempts"] + 1
        else:
            content, waiting = _digest(db, day)
            if not content:
                return {"date": day, "status": "waiting", "message": waiting, "attempts": 0}
            attempts = 1
        db.execute("""INSERT INTO daily_wechat_delivery VALUES(?,?,'sending',?,?,?)
                      ON CONFLICT(edition_date) DO UPDATE SET status=excluded.status,message=excluded.message,
                      attempts=excluded.attempts,updated_at=excluded.updated_at""",
                   (day, content, "正在发送本期日报。", attempts, time()))
    status, message = send_text(content)
    with store.connection(write=True) as db:
        db.execute("UPDATE daily_wechat_delivery SET status=?,message=?,updated_at=? WHERE edition_date=?",
                   (status, message, time(), day))
    return {"date": day, "status": status, "message": message, "attempts": attempts}


def send_configured(store, project_root, *, day=None, retry=False):
    from . import personal_weixin
    from .runtime import get_wechat_webhook
    account = personal_weixin.status(store)
    if account.get("bound"):
        if account["status"] == "activating":
            account = personal_weixin.poll(store)
        if account["status"] != "connected":
            return {"status": account["status"], "message": account["message"]}
        if day is None:
            state, message = personal_weixin.send(store, "Insight-OS 微信推送测试。看到这条消息表示个人微信连接成功。")
            return {"status": state, "message": message}
        def send_personal(text):
            status, message = personal_weixin.send(store, text)
            if status == "failed" and personal_weixin.status(store)["status"] == "activating":
                return "activating", message
            return status, message
        reactivated = delivery_status(store, day)["status"] == "activating"
        return deliver_daily(store, day, "", retry=retry or reactivated, send_text=send_personal)
    if account["status"] != "unconfigured":
        return {"status": account["status"], "message": account["message"]}
    webhook = get_wechat_webhook(project_root)
    if not webhook:
        return {"status": "unconfigured", "message": "请先在设置页用个人微信扫码连接。"}
    return send_test(webhook) if day is None else deliver_daily(store, day, webhook, retry=retry)
