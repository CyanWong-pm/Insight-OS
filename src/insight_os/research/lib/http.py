from __future__ import annotations

import json
import re
import socket
import ssl
import time
from typing import Any
from urllib.parse import urlencode
import urllib.error
import urllib.request

import certifi


DEFAULT_TIMEOUT = 30
MAX_RETRIES = 3
MAX_429_RETRIES = 2
RETRY_DELAY = 2.0
USER_AGENT = "Insight-OS/0.1"
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


class HTTPError(Exception):
    """HTTP request error with status code and body."""

    def __init__(self, message: str, status_code: int | None = None, body: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _safe_url(url: str) -> str:
    return re.sub(r"([?&])(key|api_key|token|secret|access_token)=[^&]*", r"\1\2=***", url)


def _is_dns_failure(err: urllib.error.URLError) -> bool:
    return isinstance(getattr(err, "reason", None), socket.gaierror)


def request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    json_data: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = MAX_RETRIES,
    max_429_retries: int = MAX_429_RETRIES,
    raw: bool = False,
) -> dict[str, Any] | str:
    """Make an HTTP request with the stdlib and return JSON by default.

    This intentionally mirrors the last30days helper API so vendored source
    modules can be promoted into Insight OS without carrying a second HTTP
    client.
    """
    merged_headers = dict(headers or {})
    merged_headers.setdefault("User-Agent", USER_AGENT)

    if params:
        filtered = {key: str(value) for key, value in params.items() if value is not None}
        if filtered:
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}{urlencode(filtered)}"

    data = None
    if json_data is not None:
        data = json.dumps(json_data).encode("utf-8")
        merged_headers.setdefault("Content-Type", "application/json")

    last_error: Exception | None = None
    rate_limit_count = 0
    attempt = 0
    effective_retries = max(1, retries)

    while attempt < effective_retries:
        req = urllib.request.Request(url, data=data, headers=merged_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as response:
                body = response.read().decode("utf-8", errors="replace")
                if raw:
                    return body
                return json.loads(body) if body.strip() else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            last_error = HTTPError(f"HTTP {exc.code}: {exc.reason}", exc.code, body)
            if 400 <= exc.code < 500 and exc.code != 429:
                raise last_error
            if exc.code == 429:
                rate_limit_count += 1
                if rate_limit_count >= max_429_retries:
                    raise last_error
            if attempt >= effective_retries - 1:
                break
            retry_after = exc.headers.get("Retry-After") if hasattr(exc, "headers") else None
            try:
                delay = float(retry_after) if retry_after else RETRY_DELAY * (2 ** attempt)
            except ValueError:
                delay = RETRY_DELAY * (2 ** attempt)
            time.sleep(delay)
        except urllib.error.URLError as exc:
            last_error = HTTPError(f"URL Error: {exc.reason}")
            if _is_dns_failure(exc):
                effective_retries = max(effective_retries, 3)
            if attempt >= effective_retries - 1:
                break
            time.sleep(2 ** attempt)
        except json.JSONDecodeError as exc:
            raise HTTPError(f"Invalid JSON response from {_safe_url(url)}: {exc}") from exc
        except (OSError, TimeoutError, ConnectionResetError) as exc:
            last_error = HTTPError(f"Connection error: {type(exc).__name__}: {exc}")
            if attempt >= effective_retries - 1:
                break
            time.sleep(RETRY_DELAY * (attempt + 1))
        attempt += 1

    if last_error:
        raise last_error
    raise HTTPError(f"Request failed: {method} {_safe_url(url)}")


def get(url: str, headers: dict[str, str] | None = None, **kwargs: Any) -> dict[str, Any]:
    response = request("GET", url, headers=headers, **kwargs)
    return response if isinstance(response, dict) else {}


def post(
    url: str,
    json_data: dict[str, Any],
    headers: dict[str, str] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    response = request("POST", url, headers=headers, json_data=json_data, **kwargs)
    return response if isinstance(response, dict) else {}


def post_raw(
    url: str,
    json_data: dict[str, Any],
    headers: dict[str, str] | None = None,
    **kwargs: Any,
) -> str:
    response = request("POST", url, headers=headers, json_data=json_data, raw=True, **kwargs)
    return response if isinstance(response, str) else json.dumps(response)


def get_json(url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> dict:
    return get(url, headers=headers, timeout=timeout)


def get_text(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
    retries: int = 2,
    accept: str = "*/*",
) -> str:
    merged = {
        "User-Agent": BROWSER_USER_AGENT,
        "Accept": accept,
        "Accept-Language": "en-US,en;q=0.9",
    }
    if headers:
        merged.update(headers)
    response = request("GET", url, headers=merged, timeout=timeout, retries=retries, raw=True)
    return response if isinstance(response, str) else json.dumps(response)


def scrapecreators_headers(token: str) -> dict[str, str]:
    return {
        "x-api-key": token,
        "Content-Type": "application/json",
    }


def get_reddit_json(path: str, timeout: int = DEFAULT_TIMEOUT, retries: int = MAX_RETRIES) -> dict[str, Any]:
    if not path.startswith("/"):
        path = "/" + path
    path = path.rstrip("/")
    if not path.endswith(".json"):
        path = path + ".json"
    url = f"https://www.reddit.com{path}?raw_json=1"
    return get(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}, timeout=timeout, retries=retries)
