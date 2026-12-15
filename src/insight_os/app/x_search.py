"""One-page official X search, durably saved before optional translation.

This is an independent search result, never a product candidate collector.
There are no endpoint fallbacks, automatic retries, or cookie/model transports.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import socket
import ssl
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

import certifi

from .feedback_translation import feedback_hash, translate_feedback, translated_feedback_ready
from .pipeline import PipelineCancelled, PipelineError


ENDPOINT = "https://api.x.com/2/tweets/search/recent"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
REQUEST_TIMEOUT = 20
_VERSION = 1


class XSearchError(PipelineError):
    """Safe, actionable error without request headers or provider bodies."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _date(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(timezone.utc) if result.tzinfo is not None and result.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _options(options: dict) -> dict:
    query = options.get("query")
    if not isinstance(query, str) or not query.strip() or len(query.strip()) > 512 or any(ord(c) < 32 for c in query):
        raise XSearchError("X 搜索词必须为 1–512 个字符，且不能包含控制字符。")
    if type(options.get("limit", 10)) is not int or options.get("limit", 10) != 10:
        raise XSearchError("X 搜索每次仅允许 10 条、1 页；请将 limit 设为 10。")
    if not isinstance(options.get("translate", False), bool):
        raise XSearchError("translate 必须为布尔值。")
    start, end = _date(options.get("start_time")), _date(options.get("end_time"))
    if not start or not end or end - start != timedelta(hours=48):
        raise XSearchError("X 搜索需要带时区的 start_time/end_time，且窗口必须恰好为 48 小时。")
    return {"query": query.strip(), "start_time": start.isoformat(), "end_time": end.isoformat(),
            "limit": 10, "translate": options.get("translate", False)}


def _http_error(status: int) -> XSearchError:
    advice = {
        400: "请核对搜索语法和最近 7 天内的时间窗口；当前接口参数未被接受，未自动重发兼容请求。",
        401: "请在设置中配置有效的 X Developer App Bearer Token（X_BEARER_TOKEN），不是 xAI 模型密钥。",
        402: "请在 X Developer Console 检查 API 余额与消费上限后手动重试。",
        403: "请在 X Developer Console 检查 App 的搜索访问权限、账户状态和消费限制。",
        429: "已达到 X 接口速率或使用限制；请稍后手动重试，并检查控制台。",
    }.get(status, "请检查 X 服务状态与网络后手动重试。")
    return XSearchError(f"X 搜索失败（HTTP {status}）。{advice}")


def _request_recent(params: dict, token: str) -> dict:
    """Exactly one GET, with TLS verification and redirects/retries disabled."""
    request = Request(ENDPOINT + "?" + urlencode(params), headers={
        "Authorization": "Bearer " + token, "Accept": "application/json",
        "User-Agent": "Insight-OS/0.1 (official X recent search)",
    })
    opener = build_opener(_NoRedirect(), HTTPSHandler(context=ssl.create_default_context(cafile=certifi.where())))
    try:
        with opener.open(request, timeout=REQUEST_TIMEOUT) as response:
            status = response.getcode()
            if status != 200:
                raise _http_error(status)
            body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise XSearchError("X 响应超过 2 MiB 上限；未自动重发请求。")
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("not an object")
        return payload
    except HTTPError as exc:
        # Never expose/read provider error bodies, which can echo headers/query.
        raise _http_error(exc.code) from None
    except (TimeoutError, socket.timeout):
        raise XSearchError("X 搜索连接或读取超时；未自动重试，请检查网络后手动重试。") from None
    except URLError as exc:
        reason = "TLS 证书验证失败" if isinstance(exc.reason, ssl.SSLError) else "网络连接失败"
        raise XSearchError(f"X 搜索{reason}；未自动重试，请检查网络后手动重试。") from None
    except (ValueError, UnicodeError):
        raise XSearchError("X 返回的响应不是有效 JSON 对象；未自动重发请求。") from None
    except OSError:
        raise XSearchError("X 搜索网络连接失败；未自动重试，请检查网络后手动重试。") from None


def _public_link(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower().rstrip(".")
        if (parts.scheme not in {"https", "http"} or not host or parts.username or parts.password
                or host == "localhost" or "." not in host or host.endswith((".local", ".localhost", ".internal"))):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            pass
        return value
    except ValueError:
        return None


def _normalize(payload: dict, options: dict) -> dict:
    fetched = _now()
    users = {}
    includes = payload.get("includes")
    if isinstance(includes, dict) and isinstance(includes.get("users"), list):
        users = {str(user["id"]): user for user in includes["users"] if isinstance(user, dict) and user.get("id")}
    rows = payload.get("data", [])
    malformed_data = (not isinstance(rows, list) or not any(key in payload for key in ("data", "meta", "errors")))
    rows = rows if isinstance(rows, list) else []
    invalid = outside = duplicates = 0
    posts, seen = [], set()
    start, end = _date(options["start_time"]), _date(options["end_time"])
    for row in rows[:10]:
        if not isinstance(row, dict):
            invalid += 1
            continue
        post_id, created = str(row.get("id") or ""), _date(row.get("created_at"))
        note = row.get("note_post") or row.get("note_tweet")
        note = note if isinstance(note, dict) else {}
        text = note.get("text") if isinstance(note.get("text"), str) and note["text"] else row.get("text")
        if not re.fullmatch(r"[0-9]{1,25}", post_id) or not created or not isinstance(text, str) or not text.strip():
            invalid += 1
            continue
        if not start <= created < end:
            outside += 1
            continue
        if post_id in seen:
            duplicates += 1
            continue
        seen.add(post_id)
        author_id = str(row.get("author_id") or "")
        user = users.get(author_id, {})
        author = {"id": author_id}
        username = user.get("username")
        if isinstance(username, str) and re.fullmatch(r"[A-Za-z0-9_]{1,15}", username):
            author["username"] = username
        if isinstance(user.get("name"), str):
            author["name"] = user["name"]
        metrics = row.get("public_metrics")
        metrics = {key: value for key, value in metrics.items()
                   if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool) and value >= 0} if isinstance(metrics, dict) else {}
        post = {"id": post_id, "text": text, "created_at": created.isoformat(), "author": author,
                "url": f"https://x.com/{author['username']}/status/{post_id}" if author.get("username") else f"https://x.com/i/web/status/{post_id}",
                "public_metrics": metrics}
        if isinstance(row.get("lang"), str):
            post["lang"] = row["lang"]
        links = []
        for entities in (row.get("entities"), note.get("entities")):
            if not isinstance(entities, dict) or not isinstance(entities.get("urls"), list):
                continue
            for link in entities["urls"]:
                if isinstance(link, dict):
                    url = _public_link(link.get("unwound_url") or link.get("expanded_url") or link.get("url"))
                    if url and url not in links:
                        links.append(url)
        if links:
            post["links"] = links
        posts.append(post)
    posts.sort(key=lambda post: (post["created_at"], int(post["id"])), reverse=True)
    meta = payload.get("meta")
    has_more = bool(isinstance(meta, dict) and (meta.get("next_token") or meta.get("pagination_token")))
    errors = payload.get("errors")
    partial = bool(errors or malformed_data or invalid or len(rows) > 10 or has_more)
    limitations = ["仅查询最近 48 小时、按时间排序的首屏最多 10 条，未读取后续页；样本不代表完整讨论或用户共识。",
                   "帖子是作者公开陈述，身份与产品效果未经独立核验；点赞、回复等为采样时累计计数，不是 48 小时增量。"]
    if errors:
        limitations.append("X 同时返回部分资源错误；已保留可验证时间的成功帖子，未把缺失资源视为无讨论。")
    if malformed_data or invalid:
        limitations.append(f"{invalid + int(malformed_data)} 条数据格式、正文或带时区发布时间不完整，已排除。")
    if outside:
        limitations.append(f"{outside} 条帖子位于请求的精确 48 小时窗口之外，已排除。")
    if duplicates:
        limitations.append(f"已按帖子 ID 去除 {duplicates} 条重复记录。")
    if has_more or len(rows) > 10:
        limitations.append("接口提示还有结果或返回超出首屏上限；本次未继续付费翻页，覆盖不完整。")
    return {"status": "partial" if partial else "ok" if posts else "empty", "query": options["query"],
            "window_start": options["start_time"], "window_end": options["end_time"], "fetched_at": fetched,
            "posts": posts, "limitations": limitations, "has_more": has_more, "request_count": 1,
            "translation_status": "skipped"}


def _feedback(post: dict) -> dict:
    return {"source": "x", "kind": "community_post", "author_role": "unknown", "url": post["url"], "text": post["text"]}


def _save(path: Path, state: dict, checkpoint) -> None:
    state["_checkpoint_seq"] = int(state.get("_checkpoint_seq", 0)) + 1
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        json.dump(state, handle, ensure_ascii=False, indent=2)
    temporary.replace(path)
    checkpoint(copy.deepcopy(state))


def run_x_search(*, options: dict, data_dir: Path, config: dict, progress, checkpoint,
                 saved_checkpoint: dict, cancelled) -> dict:
    """Fetch once; retry translation/cancellation from an immutable raw checkpoint."""
    options = _options(options)
    identity = {key: options[key] for key in ("query", "start_time", "end_time", "limit")}
    signature = hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    base = Path(data_dir).resolve()
    root = base / "runs" / ("x-search-" + signature[:24])
    if not root.resolve().is_relative_to(base):
        raise XSearchError("X 搜索缓存必须位于应用数据目录内。")
    root.mkdir(parents=True, exist_ok=True)
    path = root / "checkpoint.json"
    if path.is_symlink():
        raise XSearchError("X 搜索缓存不能是符号链接。")
    states = [saved_checkpoint or {}]
    if path.is_file():
        try:
            states.append(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, OSError):
            pass
    states = [state for state in states if isinstance(state, dict) and state.get("input_hash") == signature
              and state.get("version") == _VERSION]
    state = copy.deepcopy(max(states, key=lambda item: int(item.get("_checkpoint_seq", 0)))) if states else {
        "version": _VERSION, "input_hash": signature, "input": identity}
    if cancelled():
        raise PipelineCancelled("X 搜索已取消；已保存的原文和翻译会保留。")
    if not isinstance(state.get("raw_result"), dict):
        token = config.get("X_BEARER_TOKEN")
        if not isinstance(token, str) or not token.strip():
            raise XSearchError("尚未配置 X 搜索。请在设置中填写 X Developer App 的 Bearer Token（X_BEARER_TOKEN）；xAI 模型密钥不能用于此接口。")
        progress("x_search", "正在读取 X 官方最近搜索的首屏最多 10 条；不会自动翻页。")
        params = {"query": options["query"], "start_time": options["start_time"], "end_time": options["end_time"],
                  "max_results": 10, "sort_order": "recency", "post.fields": "id,text,created_at,public_metrics,lang,entities,note_post",
                  "expansions": "author_id", "user.fields": "username,name"}
        state["raw_result"] = _normalize(_request_recent(params, token.strip()), options)
        # This durable write must precede cancellation and any model operation.
        _save(path, state, checkpoint)
    result = copy.deepcopy(state["raw_result"])
    if cancelled():
        raise PipelineCancelled("X 搜索已取消；已保存的原文和翻译会保留。")
    if not options["translate"]:
        return result
    progress("x_translation", "原文已保存，正在逐条翻译；失败时仍可查看完整原文。")
    def translation_checkpoint(value):
        state["translation"] = copy.deepcopy(value)
        _save(path, state, checkpoint)
    entries = [_feedback(post) for post in result["posts"]]
    try:
        translated = translate_feedback(candidate={"feedback": entries}, data_dir=base, config=config,
            progress=progress, checkpoint=translation_checkpoint, saved_checkpoint=state.get("translation", {}), cancelled=cancelled)
        translation_checkpoint(translated)
        if cancelled():
            raise PipelineCancelled("X 搜索翻译已取消；已保存的原文和翻译会保留。")
    except PipelineCancelled:
        raise
    except Exception:
        # No provider exception bodies or configuration values in persisted state.
        result["limitations"].append("中文翻译失败；完整原文已保存，可在检查模型配置后重试翻译。")
        state["translation_error"] = "中文翻译失败，原文已保留。"
        _save(path, state, checkpoint)
        translated = state.get("translation", {})
    by_hash = {feedback_hash(item): item for item in translated.get("feedback", []) if isinstance(item, dict)}
    ready = 0
    for post in result["posts"]:
        entry = _feedback(post)
        translated_entry = by_hash.get(feedback_hash(entry), {})
        # Validate against the original, never accept model-modified source text.
        candidate = {**entry, "translation": translated_entry.get("translation")}
        if translated_feedback_ready(candidate):
            post["translation"] = copy.deepcopy(candidate["translation"])
            ready += 1
        else:
            post["translation"] = {"status": "failed", "source_hash": feedback_hash(entry), "error": "翻译未完成或未通过原文绑定校验。"}
    result["translation_status"] = "ready" if ready == len(entries) else "partial" if ready else "failed"
    if ready != len(entries):
        result["limitations"].append("部分中文翻译未完成或未通过校验；请以保留的原文为准，可重试翻译。")
    return result
