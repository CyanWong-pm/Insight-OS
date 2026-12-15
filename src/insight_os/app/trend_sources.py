"""Public Chinese radar inputs. Preserve provider rank and keep share feeds unranked."""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from http.client import HTTPException
from time import monotonic
from urllib.parse import urlencode, urlsplit
from urllib.request import proxy_bypass_environment

import httpx

from .daily_sources import _url
from .runtime import host_proxy_environment
from .source_reader import SourceReadError, _request, validate_public_url

DEFAULT_TREND_KEYWORDS = (
    "AI", "人工智能", "大模型", "智能体", "Agent", "Claude", "GPT", "ChatGPT", "OpenAI",
    "DeepSeek", "Gemini", "Codex", "MCP", "通义", "千问", "智谱", "开源", "开发工具", "API",
)
DEFAULT_NEWSNOW = "https://newsnow.busiyi.world/api/s"
V2EX_FEEDS = tuple(f"https://www.v2ex.com/feed/{node}.json" for node in ("create", "ideas", "programmer", "share"))
WALLSTREET = "https://api-one-wscn.awtmt.com/apiv1/content/articles/hot?period=all"
SOURCES = (
    ("v2ex-share", "V2EX 最新分享", "feed"),
    ("wallstreetcn-hot", "华尔街见闻热门", "ranked"),
)
MAX_BYTES = 2_500_000
READ_ERRORS = (ValueError, OSError, HTTPException, httpx.HTTPError, SourceReadError)


def _fetch(url: str) -> bytes:
    # Custom aggregator endpoints come from user settings. Pin public addresses
    # and keep TLS hostname validation, following the existing public reader.
    if urlsplit(url).hostname not in {"api-one-wscn.awtmt.com", "www.v2ex.com", "newsnow.busiyi.world"}:
        target, host, port, addresses = validate_public_url(url)
        status, _, body = _request(target, host, port, addresses[0], 8, MAX_BYTES)
        if status != 200 or len(body) > MAX_BYTES:
            raise ValueError(f"聚合服务 HTTP {status} 或响应超过限制")
        return body

    try:
        return _read_origin(url)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        # Workbench direct mode clears process proxy variables. As for official
        # source pages, retry a connection failure using the host's saved route.
        proxies = {k.lower().removesuffix("_proxy"): v for k, v in host_proxy_environment().items()}
        proxy = proxies.get("https") or proxies.get("all", "")
        if not proxy.startswith(("http://", "https://")) or proxy_bypass_environment(urlsplit(url).hostname, proxies):
            raise
        return _read_origin(url, proxy=proxy)


def _read_origin(url, *, proxy=None):
    deadline = monotonic() + 10
    with httpx.stream("GET", url, headers={"Accept": "application/json", "User-Agent": "Insight-OS/0.1"},
                      timeout=6, proxy=proxy, trust_env=proxy is None, follow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}")
        body = bytearray()
        for chunk in response.iter_bytes(65536):
            if len(body) + len(chunk) > MAX_BYTES or monotonic() > deadline:
                raise ValueError("来源超过读取上限")
            body.extend(chunk)
        return bytes(body)


def _response(fetch, url):
    data = json.loads(fetch(url))
    if not isinstance(data, dict):
        raise ValueError("来源返回了无法识别的数据")
    return data


def _stamp(value):
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000 if value > 10**11 else value, timezone.utc).isoformat()
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc).isoformat() if stamp.tzinfo else None
    except (ValueError, OverflowError, OSError):
        return None


def _node(fetch, url):
    try:
        data = _response(fetch, url)
        if not str(data.get("version", "")).startswith("https://jsonfeed.org/version/") or not isinstance(data.get("items"), list):
            raise ValueError("分享节点未返回有效 JSON Feed")
        return data["items"], None
    except READ_ERRORS as exc:
        return [], _reason(exc)


def _official(fetch, source_id):
    if source_id == "wallstreetcn-hot":
        data = _response(fetch, WALLSTREET)
        rows = data.get("data")
        if not isinstance(rows, dict) or not isinstance(rows.get("day_items"), list):
            raise ValueError("原站未返回日榜")
        return rows["day_items"], {"provider": "华尔街见闻原站", "status": "ok",
                                   "scope": "wallstreetcn:official:day_items", "source_url": WALLSTREET}

    with ThreadPoolExecutor(max_workers=4) as pool:
        nodes = list(pool.map(partial(_node, fetch), V2EX_FEEDS))
    errors = [url.rsplit("/", 1)[1] + " " + err for url, (_, err) in zip(V2EX_FEEDS, nodes) if err]
    if len(errors) == len(nodes):
        raise ValueError("；".join(errors))
    rows = [row for entries, _ in nodes for row in entries]
    included = [url.rsplit("/", 1)[1].removesuffix(".json") for url, (_, err) in zip(V2EX_FEEDS, nodes) if not err]
    details = {"provider": "V2EX 节点订阅", "status": "partial" if errors else "ok",
               "scope": "v2ex:official:" + ",".join(included), "nodes": included}
    if errors:
        details["message"] = "部分节点读取失败：" + "；".join(errors)
    return rows, details


def _aggregator(fetch, endpoint, source_id):
    parts = urlsplit(endpoint)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment):
        raise ValueError("聚合接口需要不含凭据、查询参数或片段的 HTTPS 地址")
    data = _response(fetch, endpoint + "?" + urlencode({"id": source_id, "latest": "true"}))
    rows, status = data.get("items"), data.get("status")
    if data.get("id") != source_id or not isinstance(rows, list) or status not in ("success", "cache"):
        raise ValueError("聚合服务未返回所请求来源的有效列表")
    return rows, {"provider": "NewsNow", "scope": f"newsnow:{endpoint}:{source_id}",
                  "status": "cache" if status == "cache" else "ok",
                  "upstream_updated_at": _stamp(data.get("updatedTime"))}


def _rules(config):
    words = config.get("trend_keywords", DEFAULT_TREND_KEYWORDS)
    if not isinstance(words, (list, tuple)):
        words = DEFAULT_TREND_KEYWORDS
    rules = {}
    for word in words[:64]:
        if not isinstance(word, str) or not (word := word.strip()[:80]) or word.casefold() in rules:
            continue
        pattern = re.escape(word)
        if word.isascii():
            pattern = rf"(?<![a-z0-9]){pattern}(?![a-z])"
        rules[word.casefold()] = (word, re.compile(pattern, re.I))
    return list(rules.values())


def _item(source_id, row, rank):
    if not isinstance(row, dict) or not isinstance(row.get("title"), str):
        return None
    title = " ".join(row["title"].split())[:600]
    if not title:
        return None
    is_feed = source_id == "v2ex-share"
    raw_url = row.get("url") or row.get("uri")
    hosts = ("www.v2ex.com", "v2ex.com") if is_feed else ("wallstreetcn.com", "www.wallstreetcn.com")
    url = next((clean for host in hosts if (clean := _url(raw_url, "https://" + host, host))), "")
    path = urlsplit(url).path
    article = re.fullmatch(r"/t/(\d+)/?" if is_feed else r"/articles/(\d+)/?", path)
    if not article:
        return None
    out = {"id": article[1], "title": title, "url": url}
    if is_feed:
        extra = row.get("extra")
        updated = row.get("date_modified") or (extra.get("date") if isinstance(extra, dict) else None)
        for field, stamp in (("published_at", row.get("date_published")), ("updated_at", updated)):
            if parsed := _stamp(stamp):
                out[field] = parsed
    else:
        out["rank"] = rank
    return out


def _prepare(rows, details, source, rules):
    source_id, name, kind = source
    unique, invalid = {}, 0
    for rank, raw in enumerate(rows, 1):
        item = _item(source_id, raw, rank)
        if not item:
            invalid += 1
            continue
        matched = [word for word, regex in rules if regex.search(item["title"])]
        if (matched or not rules) and item["id"] not in unique:
            item["matched_keywords"] = matched
            unique[item["id"]] = item
    items = list(unique.values())
    if kind == "feed":
        items.sort(key=lambda i: i.get("updated_at") or i.get("published_at") or "", reverse=True)
    if rows and invalid == len(rows):
        raise ValueError("来源条目均缺少可核验的原文链接或标题")
    result = {**details, "source_id": source_id, "source_name": name, "kind": kind, "items": items,
              "received_count": len(rows), "matched_count": len(items)}
    if invalid:
        result["message"] = (result.get("message", "") + f" 忽略 {invalid} 条无有效原文的记录。").strip()
        if result["status"] == "ok":
            result["status"] = "partial"
    if result["status"] == "ok" and not items:
        result["status"] = "empty"
    return result


def _reason(exc):
    if type(exc) is ValueError or isinstance(exc, SourceReadError):
        return str(exc)[:150]
    return type(exc).__name__


def _collect(source, *, endpoint, fetch, rules):
    official = partial(_official, fetch, source[0])
    aggregated = partial(_aggregator, fetch, endpoint or DEFAULT_NEWSNOW, source[0])
    routes = (aggregated, official) if endpoint else (official, aggregated)
    errors = []
    for route in routes:
        try:
            rows, details = route()
            result = _prepare(rows, details, source, rules)
            if errors:
                result["message"] = "首选接口未完成（" + errors[0] + "），已取替代接口。" + result.get("message", "")
            return result
        except READ_ERRORS as exc:
            errors.append(_reason(exc))
    return {"source_id": source[0], "source_name": source[1], "kind": source[2], "status": "failed", "scope": "",
            "message": "；".join(errors), "items": []}


def collect_trend_sources(config, *, fetch=None) -> list[dict]:
    """Collect two independent batches. An explicit empty keyword list selects all titles."""
    collect = partial(_collect, endpoint=config.get("trend_newsnow_url") or "",
                      fetch=fetch or _fetch, rules=_rules(config))
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        return list(pool.map(collect, SOURCES))
