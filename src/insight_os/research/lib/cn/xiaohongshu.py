"""Insight OS client for a user-configured Xiaohongshu MCP HTTP service."""

from datetime import datetime, timezone
import base64
import binascii
import http.client
import io
import ipaddress
import json
import os
import re
import sqlite3
import ssl
import urllib.error
import urllib.parse
import urllib.request

import certifi

from insight_os.research.lib.config import get_config_value, load_env_file
from insight_os.research.lib.schema import CollectionStatus, ResearchQuery, SourceResult
from insight_os.research.lib.source_adapter import raw_items_to_result

from .xiaohongshu_guard import SearchGuard, SearchHold, SearchOutcome


class _McpError(Exception):
    def __init__(self, message: str, status: CollectionStatus = "failed"):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _matching_service_token(base: str) -> str:
    file_config = load_env_file()
    file_base = file_config.get("XIAOHONGSHU_API_BASE", "").rstrip("/")
    effective_base = os.environ.get("XIAOHONGSHU_API_BASE") or file_base
    if base.rstrip("/") != effective_base.rstrip("/"):
        return ""
    if token := os.environ.get("XIAOHONGSHU_MCP_TOKEN"):
        return token
    # A file token is paired with the address from that same file.
    if base.rstrip("/") == file_base:
        return file_config.get("XIAOHONGSHU_MCP_TOKEN", "")
    return ""


def _validate_base(base: str, token: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(base)
        hostname = parsed.hostname
        parsed.port  # validate any explicit port
        if (parsed.scheme not in {"http", "https"} or not hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment):
            raise ValueError
    except ValueError:
        raise _McpError("请配置有效的小红书 MCP 服务地址，不要在地址中填写凭证。", "not_configured") from None
    if token and parsed.scheme != "https" and hostname != "localhost":
        try:
            loopback = ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise _McpError("带服务令牌的远程 MCP 连接需要 HTTPS。", "not_configured")
    return base.rstrip("/")


def _platform_error(payload: object) -> _McpError | None:
    if not isinstance(payload, dict) or payload.get("success") is True:
        return None
    code = payload.get("code")
    if code == "UNAUTHORIZED":
        return _McpError("MCP 服务拒绝访问，请检查服务令牌和授权。", "login_required")
    if code in ("RATE_LIMITED", "TOO_MANY_REQUESTS", "CAPTCHA_REQUIRED", "VERIFICATION_REQUIRED", 429):
        return _platform_stop_error()
    # MCP wraps its distinct login / verification sentinel errors inside endpoint error details.
    error_text = " ".join(v[:512] for k in ("error", "details") if isinstance(v := payload.get(k), str))
    if code == "SEARCH_FEEDS_FAILED":
        if "XHS_SEARCH_VERIFICATION_REQUIRED" in error_text:
            return _platform_stop_error()
        if "XHS_SEARCH_LOGIN_REQUIRED" in error_text:
            return _McpError("打开搜索页后小红书要求登录，请扫码确认。", "login_required")
        stages = {
            "XHS_SEARCH_READINESS_UNCONFIRMED": "搜索页已打开，但未能识别笔记列表或明确的空结果提示。",
            "XHS_SEARCH_NAVIGATION_FAILED": "浏览器未能打开小红书搜索页。",
            "XHS_SEARCH_FILTER_UNCONFIRMED": "无法确认搜索页是否已应用所选筛选条件。",
            "XHS_SEARCH_WRONG_PAGE": "浏览器未停留在本次关键词的搜索结果页。",
        }
        for marker, message in stages.items():
            if marker in error_text:
                return _McpError(message)
    if "未登录或登录态已失效" in error_text:
        return _McpError("小红书登录已过期，请手动扫码登录。", "login_required")
    if any(marker in error_text for marker in ("小红书要求安全验证", "请完成安全验证", "访问频次过高", "访问过于频繁",
                                               "需要安全验证", "触发风控", "遇到验证码")):
        return _platform_stop_error()
    return None


def _platform_stop_error() -> _McpError:
    return _McpError("小红书返回限流或安全验证，已暂停平台查询 24 小时，请稍后手动再试。", "rate_limited")


def _mcp_request(base: str, path: str, token: str, *, query=None, body=None) -> dict:
    stage, timeout = {
        "login/status": ("检查登录状态", 35),
        "login/qrcode": ("获取登录二维码", 35),
        "feeds/search": ("等待笔记搜索结果", 90),
        "feeds/detail": ("读取首条笔记正文", 35),
    }[path]
    url = base + "/api/v1/" + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    headers = {"Accept": "application/json", "User-Agent": "Insight-OS"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    limit = 4 * 1024 * 1024
    try:
        req = urllib.request.Request(url, headers=headers, data=data)
        tls = urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=certifi.where()))
        with urllib.request.build_opener(_NoRedirect(), tls).open(req, timeout=timeout) as response:
            raw = response.read(limit + 1)
        if len(raw) > limit:
            raise _McpError("小红书 MCP 响应过大。")
        payload = json.loads(raw)
    except urllib.error.HTTPError as exc:
        with exc:
            if exc.code == 429:
                raise _platform_stop_error() from None
            try:
                bounded_body = exc.read(8193)
            except (OSError, http.client.HTTPException):
                bounded_body = b""
        try:
            info = json.loads(bounded_body) if len(bounded_body) <= 8192 else None
        except (ValueError, UnicodeError):
            info = None
        if platform_error := _platform_error(info):
            raise platform_error from None
        if exc.code in {401, 403}:
            raise _McpError("MCP 服务拒绝访问，请检查服务令牌和授权。", "login_required") from None
        raise _McpError(f"小红书采集服务在{stage}时返回 HTTP {exc.code}。") from None
    except (ValueError, UnicodeError):
        raise _McpError("小红书 MCP 返回的内容无法解析，请检查服务地址和版本。") from None
    except (OSError, http.client.HTTPException) as exc:
        cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(cause, TimeoutError):
            raise _McpError(f"小红书{stage}超时（等待 {timeout} 秒）。") from None
        raise _McpError(f"小红书{stage}时连接失败，请检查采集服务和网络。") from None
    if platform_error := _platform_error(payload):
        raise platform_error
    if not isinstance(payload, dict) or payload.get("success") is not True or not isinstance(payload.get("data"), dict):
        raise _McpError("小红书 MCP 未返回有效结果，请检查服务状态和版本。")
    return payload["data"]


def get_login_qr(api_base: str, mcp_token: str = "") -> dict:
    """Request one fresh QR from the configured service for the local workbench."""
    base = _validate_base(api_base, mcp_token)
    guard = SearchGuard(base, mcp_token, "")
    try:
        guard.claim(login_only=True)
        stopped = False
        try:
            data = _mcp_request(base, "login/qrcode", mcp_token)
        except _McpError as exc:
            stopped = exc.status == "rate_limited"
            raise
        finally:
            guard.finish(upstream_stop=stopped)
    except SearchHold as exc:
        raise _McpError(str(exc), "rate_limited") from None
    except (sqlite3.Error, OSError):
        raise _McpError("无法读写小红书低频查询记录。") from None
    from PIL import Image  # Workbench dependency; CLI searches do not need Pillow.

    if data.get("is_logged_in") is True:
        return {"logged_in": True, "image": ""}
    src = data.get("img")
    if data.get("is_logged_in") is not False or not isinstance(src, str) or len(src) > 700_000:
        raise _McpError("小红书 MCP 未返回有效的登录二维码，请重新获取。")
    prefix, _, encoded = src.partition(",")
    formats = {"data:image/png;base64": "PNG", "data:image/jpeg;base64": "JPEG", "data:image/jpg;base64": "JPEG"}
    if prefix not in formats:
        raise _McpError("小红书 MCP 返回的二维码格式不受支持。")
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > 512 * 1024:
            raise ValueError
        with Image.open(io.BytesIO(raw), formats=[formats[prefix]]) as img:
            if max(img.size) > 1024 or getattr(img, "n_frames", 1) != 1:
                raise ValueError
            # Re-encode pixels to strip metadata and any trailing untrusted payload.
            output = io.BytesIO()
            img.convert("RGB").save(output, format="PNG")
        clean = base64.b64encode(output.getvalue()).decode("ascii")
    except (binascii.Error, OSError, ValueError, Image.DecompressionBombError):
        raise _McpError("小红书 MCP 登录二维码图像无效，请重新获取。") from None
    return {"logged_in": False, "image": "data:image/png;base64," + clean}


def _mcp_count(value: object) -> int | None:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    match = re.fullmatch(r"(\d{1,15}(?:\.\d{1,6})?)\s*([万亿]?)\+?", str(value).strip().replace(",", ""))
    if not match:
        return None
    return int(float(match[1]) * {"": 1, "万": 10000, "亿": 100000000}[match[2]])


def _map_card(note_id: str, card: dict) -> dict:
    user = card.get("user") if isinstance(card.get("user"), dict) else {}
    stats = card.get("interactInfo") if isinstance(card.get("interactInfo"), dict) else {}
    fields = {"likes": "likedCount", "collects": "collectedCount", "comments": "commentCount", "shares": "sharedCount"}

    def text_field(value, max_chars: int) -> str:
        return value[:max_chars] if isinstance(value, str) else ""

    # MCP cards supply Unix seconds or milliseconds. Keep the timestamp in UTC
    # so the same cached card renders consistently on different machines.
    published = card.get("time")
    when = None
    if type(published) in (str, int) and re.fullmatch(r"[0-9]{10}(?:[0-9]{3})?", str(published)):
        value = int(published)
        seconds = value / 1000 if len(str(published)) == 13 else value
        when = datetime.fromtimestamp(seconds, timezone.utc).isoformat()

    title = text_field(card.get("title") or card.get("displayTitle"), 300)
    body = text_field(card.get("desc"), 16000)
    tags = re.findall(r"#([\w-]+)", title + " " + body)
    return {
        "source": "xiaohongshu-mcp",
        "content_kind": "search_card",
        "id": note_id,
        "url": "https://www.xiaohongshu.com/explore/" + note_id,
        "title": title,
        "desc": body,
        "date": when,
        "hashtags": list(dict.fromkeys(tags)),
        "author_id": text_field(user.get("userId"), 128),
        "author_name": text_field(user.get("nickname") or user.get("nickName"), 128),
        "engagement": {k: count for k, field in fields.items() if (count := _mcp_count(stats.get(field))) is not None},
    }


def _guarded_search(topic: str, base: str, token: str) -> SearchOutcome:
    try:
        base = _validate_base(base, token)
        guard = SearchGuard(base, token, topic)
        cached = guard.claim()
        if cached is not None:
            return cached
        outcome = SearchOutcome(status="failed", error="小红书查询未完成。")
        stopped = False
        try:
            outcome, stopped = _read_mcp(topic, base, token, guard)
        finally:
            guard.finish(outcome, upstream_stop=stopped)
        return outcome
    except _McpError as exc:
        return SearchOutcome(status=exc.status, error=str(exc))
    except SearchHold as exc:
        return SearchOutcome(status="rate_limited", error=str(exc))
    except (sqlite3.Error, OSError, ValueError):
        return SearchOutcome(status="failed", error="无法读写小红书低频查询记录，请检查本地数据目录权限。")


def _read_mcp(topic: str, base: str, token: str, guard: SearchGuard) -> tuple[SearchOutcome, bool]:
    items = []
    try:
        login = _mcp_request(base, "login/status", token).get("is_logged_in")
        if login is False:
            raise _McpError("小红书账号未登录或登录已过期，请在 MCP 服务中扫码登录。", "login_required")
        if login is not True:
            raise _McpError("小红书 MCP 未返回有效的登录状态。")
        guard.reserve()
        result = _mcp_request(base, "feeds/search", token, query={"keyword": topic})
        feeds = result.get("feeds")
        if not isinstance(feeds, list):
            raise _McpError("小红书搜索响应缺少 feeds 列表，请检查 MCP 版本。")
        seen = set()
        first_detail_token = None
        invalid = False
        for feed in feeds:
            if isinstance(feed, dict) and feed.get("modelType") not in (None, "", "note"):
                continue  # Search also returns suggestion cards, which are not notes.
            note_id = feed.get("id") if isinstance(feed, dict) else None
            card = feed.get("noteCard") if isinstance(feed, dict) else None
            if not isinstance(note_id, str) or not re.fullmatch(r"[\w-]{1,128}", note_id) or not isinstance(card, dict):
                invalid = True
                continue
            if note_id in seen:
                continue
            seen.add(note_id)
            if not items:
                first_detail_token = feed.get("xsecToken")
            items.append(_map_card(note_id, card))
            if len(items) >= 40:
                break
        if not items:
            if invalid:
                raise _McpError("小红书搜索返回的笔记卡片无法解析，请检查 MCP 版本。")
            return SearchOutcome(status="empty"), False
        # Fetch only the first note body. Keep its short-lived read token out of results and logs.
        first = items[0]
        if not isinstance(first_detail_token, str) or not first_detail_token:
            raise _McpError("首条笔记缺少详情读取凭据。")
        detail = _mcp_request(base, "feeds/detail", token, body={
            "feed_id": first["id"], "xsec_token": first_detail_token, "load_all_comments": False,
        })
        envelope = detail.get("data")
        note = envelope.get("note") if isinstance(envelope, dict) else None
        if not isinstance(note, dict) or note.get("noteId") != first["id"] or detail.get("feed_id", first["id"]) != first["id"]:
            raise _McpError("详情响应未返回对应的笔记。")
        updated = _map_card(first["id"], note)
        for key in ("title", "author_name", "author_id", "date", "hashtags"):
            if updated[key]:
                first[key] = updated[key]
        first["engagement"].update(updated["engagement"])
        if not updated["desc"].strip():
            raise _McpError("首条笔记的详情没有返回文字正文，已保留搜索卡片。")
        first["desc"] = updated["desc"]
        first["content_kind"] = "detail"
        if invalid:
            raise _McpError("部分笔记卡片无法解析。")
    except _McpError as exc:
        return SearchOutcome(items, "partial" if items else exc.status, str(exc)), exc.status == "rate_limited"
    return SearchOutcome(items), False


class XiaohongshuSource:
    name = "xiaohongshu"

    def search_configured(self, query: ResearchQuery, *, api_base: str | None = None,
                          mcp_token: str | None = None) -> SourceResult:
        base = get_config_value("XIAOHONGSHU_API_BASE") if api_base is None else api_base
        if not base:
            return SourceResult(source=self.name, status="not_configured", error="请配置小红书 MCP 服务地址（XIAOHONGSHU_API_BASE）并扫码登录。")
        token = _matching_service_token(base) if mcp_token is None else mcp_token
        outcome = _guarded_search(query.topic, base, token)
        result = raw_items_to_result(source=self.name, raw_items=outcome.items, module_path=__file__,
                                     limit=query.limit, status=outcome.status, error=outcome.error,
                                     cache_hit=outcome.cache_hit, fetched_at=outcome.fetched_at)
        for item in result.items:
            if not item.provenance.raw["payload"]["title"].strip():
                item.title = "无标题笔记"  # Display label only; retain the empty original title in provenance.
        return result

    def search(self, query: ResearchQuery) -> SourceResult:
        return self.search_configured(query)
