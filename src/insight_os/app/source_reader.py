"""Bounded public-web reading; redirects and DNS addresses are checked per hop.

Connections are pinned to the validated address, retaining the original TLS
server name and Host header. This prevents a second DNS lookup from turning a
validated public hostname into an internal request.
"""

from __future__ import annotations

import http.client
import ipaddress
import queue
import re
import socket
import ssl
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit
from urllib.request import proxy_bypass_environment

import certifi
from bs4 import BeautifulSoup

from .runtime import host_proxy_environment
from .source_extraction import extract_page


class SourceReadError(RuntimeError):
    pass


def _resolve(host: str, port: int, timeout: float = 4) -> list[str]:
    # getaddrinfo has no Python timeout; a daemon resolver bounds the caller
    # without allowing a stuck system DNS call to stall the single worker.
    results: queue.Queue = queue.Queue(maxsize=1)

    def run() -> None:
        try:
            results.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError as exc:
            results.put(exc)

    threading.Thread(target=run, daemon=True, name="insight-public-dns").start()
    try:
        value = results.get(timeout=timeout)
    except queue.Empty:
        raise SourceReadError("官网域名解析超时，请检查网址或稍后重试。") from None
    if isinstance(value, OSError):
        raise SourceReadError("官网域名解析失败，请检查网址或稍后重试。") from None
    return list(dict.fromkeys(entry[4][0] for entry in value))


@dataclass
class ReadPage:
    url: str
    title: str
    excerpt: str
    fetched_at: str
    kind: str = "primary"
    links: list[str] = field(default_factory=list)
    redirects: list[str] = field(default_factory=list)
    truncated: bool = False
    images: list[dict] = field(default_factory=list)

    metadata: dict = field(default_factory=dict)
    extraction: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def validate_public_url(url: str, *, dns_timeout: float = 4) -> tuple[str, str, int, list[str]]:
    """Reject credentials, non-web ports, and any non-public DNS answer."""
    try:
        parsed = urlsplit(url.strip())
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except (ValueError, UnicodeError) as exc:
        raise SourceReadError("网页地址格式无效，请提供公开的 HTTP/HTTPS 官网链接。") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not host or parsed.username or parsed.password:
        raise SourceReadError("只允许不含登录凭据的公开 HTTP/HTTPS 网页。")
    if port not in {80, 443} or host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        raise SourceReadError("已阻止本机、内网或非标准端口地址；请使用公开官网。")
    if any(re.search(r"(?:token|secret|password|api.?key|authorization)", key, re.I) for key, _ in parse_qsl(parsed.query)):
        raise SourceReadError("网页地址包含敏感参数，请提供无需凭据的公开地址。")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    try:
        addresses = [str(literal)] if literal else _resolve(host, port, timeout=dns_timeout)
    except OSError as exc:
        raise SourceReadError("官网域名解析失败，请检查网址或稍后重试。") from exc
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise SourceReadError("已阻止指向本机、保留地址或内网的网页及跳转。")
    display_host = f"[{host}]" if ":" in host else host
    netloc = display_host if port == (443 if parsed.scheme.lower() == "https" else 80) else f"{display_host}:{port}"
    normalized = urlunsplit((parsed.scheme.lower(), netloc, parsed.path or "/", parsed.query, ""))
    return normalized, host, port, addresses


def _request(url: str, host: str, port: int, address: str, timeout: float, max_bytes: int,
             *, byte_range: str | None = None, http_tunnel: str | None = None) -> tuple[int, dict, bytes]:
    deadline = time.monotonic() + timeout
    parsed = urlsplit(url)
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    if http_tunnel:
        proxy = urlsplit(http_tunnel)
        if proxy.scheme != "http" or not proxy.hostname:
            raise SourceReadError("系统代理不支持本次公开页面读取。")
        # CONNECT to the already validated IP. TLS below still verifies the
        # product's real hostname; redirects undergo the full public-IP check.
        proxy_conn = http.client.HTTPConnection(proxy.hostname, proxy.port or 80, timeout=timeout)
        try:
            proxy_conn.set_tunnel(f"[{address}]" if ":" in address else address, port)
            proxy_conn.connect()
            raw_socket = proxy_conn.sock
            proxy_conn.sock = None
        finally:
            proxy_conn.close()
    else:
        raw_socket = socket.create_connection((address, port), timeout=timeout)
    timer = None
    aborted = threading.Event()
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("public page connection deadline exceeded")
        raw_socket.settimeout(remaining)
        if parsed.scheme == "https":
            context = ssl.create_default_context(cafile=certifi.where())
            raw_socket = context.wrap_socket(raw_socket, server_hostname=host)
        # A wall-clock shutdown also bounds peers that continually drip bytes
        # quickly enough to avoid a socket's per-read inactivity timeout.
        def abort() -> None:
            aborted.set()
            try:
                raw_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("public page TLS deadline exceeded")
        raw_socket.settimeout(remaining)
        timer = threading.Timer(remaining, abort)
        timer.daemon = True
        timer.start()
        connection.sock = raw_socket
        target = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
        request_headers = {
            "User-Agent": "Mozilla/5.0 (compatible; InsightOS/1.0; public product research)",
            "Accept": "text/html,text/plain;q=0.8", "Accept-Encoding": "identity",
        }
        if byte_range:
            request_headers.update({"Range":byte_range, "Accept":"video/*,application/octet-stream;q=0.8"})
        connection.request("GET", target, headers=request_headers)
        response = connection.getresponse()
        headers = {key.lower(): value for key, value in response.getheaders()}
        body = response.read(max_bytes + 1)
        if aborted.is_set():
            raise TimeoutError("public page deadline exceeded")
        return response.status, headers, body
    finally:
        if timer:
            timer.cancel()
        connection.close()
        raw_socket.close()


def fetch_page(url: str, *, kind: str = "primary", timeout: float = 15, max_bytes: int = 1_500_000,
               cancelled: Callable[[], bool] = lambda: False,
               before_request: Callable[[str], None] | None = None,
               after_response: Callable[[str, int, dict, bytes], None] | None = None,
               cached_response: Callable[[str], tuple | None] | None = None,
               proxy_for: Callable[[str], str | None] | None = None) -> ReadPage:
    deadline = time.monotonic() + min(max(timeout, 1), 25)
    redirects: list[str] = []
    current = url
    for hop in range(6):
        if cancelled():
            raise SourceReadError("研究已取消。")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SourceReadError("官网读取超时，请重试或补充可读取的公开链接。")
        current, host, port, addresses = validate_public_url(current, dns_timeout=min(4, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SourceReadError("官网读取超时，请重试或补充可读取的公开链接。")
        response = cached_response(current) if cached_response else None
        # IPv4 first avoids a common local IPv6 connectivity failure; every
        # attempted address has already passed the same public-address gate.
        targets = sorted(addresses, key=lambda address: ipaddress.ip_address(address).version)[:4]
        for index, address in enumerate(targets):
            if response is not None:
                break
            if cancelled():
                raise SourceReadError("研究已取消。")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            attempt_timeout = max(0.2, remaining / (len(targets) - index))
            try:
                if before_request:
                    before_request(current)
                tunnel = proxy_for(current) if proxy_for else None
                response = _request(current, host, port, address, attempt_timeout, max_bytes,
                                    **({"http_tunnel": tunnel} if tunnel else {}))
                if after_response:
                    after_response(current, *response)
                break
            except (OSError, http.client.HTTPException):
                continue
        if response is None:
            raise SourceReadError("官网连接失败或超时，请重试或补充公开资料链接。")
        status, headers, body = response
        if status in {301, 302, 303, 307, 308}:
            location = headers.get("location")
            if not location or hop == 5:
                raise SourceReadError("官网跳转过多或没有目标地址，请提供直接官网链接。")
            redirects.append(current)
            current = urljoin(current, location)
            continue
        if status >= 400:
            raise SourceReadError(f"官网返回 HTTP {status}；请稍后重试或补充公开资料，系统不会绕过访问限制。")
        if status != 200:
            raise SourceReadError(f"官网未返回可读取正文（HTTP {status}）。")
        content_type = headers.get("content-type", "text/html").lower()
        if not any(value in content_type for value in ("text/html", "text/plain", "application/xhtml+xml")):
            raise SourceReadError("官网返回的不是 HTML 或文本，请提供公开文档页面。")
        if headers.get("content-encoding", "identity").lower() not in {"", "identity"}:
            raise SourceReadError("官网忽略文本传输要求，暂时无法安全读取该页面。")
        if len(body) > max_bytes:
            raise SourceReadError("网页超过读取大小限制，请补充较小的公开文档页面。")
        charset = re.search(r"charset=([\w-]+)", content_type)
        try:
            text = body.decode(charset.group(1) if charset else "utf-8", errors="replace")
        except LookupError:
            text = body.decode("utf-8", errors="replace")
        if content_type.startswith("text/plain"):
            extracted = extract_page(text, current, kind=kind, content_type=content_type)
            if len(extracted.excerpt) < extracted.minimum_length:
                raise SourceReadError("官网可读取正文不足，可能依赖登录或 JavaScript；请补充公开文档后重试。")
            return ReadPage(current, host, extracted.excerpt[:14000], datetime.now(timezone.utc).isoformat(),
                            kind=kind, redirects=redirects, truncated=len(extracted.excerpt) > 14000,
                            extraction=extracted.extraction)
        soup = BeautifulSoup(text, "html.parser")
        page_title = soup.title.get_text(" ", strip=True) if soup.title else ""
        if re.search(r"(?:just a moment|access denied|attention required|security check|verify.*human)", page_title, re.I) or re.search(r"(?:enable javascript and cookies to continue|verify you are human)", soup.get_text(" ", strip=True)[:1500], re.I):
            raise SourceReadError("官网要求访问验证，系统不会绕过。请补充无需验证的公开文档页面。")
        # Some launch directories use an HTML refresh rather than an HTTP redirect.
        refresh = soup.find("meta", attrs={"http-equiv": re.compile("^refresh$", re.I)})
        if refresh:
            match = re.search(r"url\s*=\s*['\"]?([^'\"]+)", str(refresh.get("content", "")), re.I)
            if match:
                if hop == 5:
                    raise SourceReadError("官网跳转过多，请提供直接官网链接。")
                redirects.append(current)
                current = urljoin(current, match.group(1).strip())
                continue
        title = page_title or host
        extracted = extract_page(text, current, kind=kind, content_type=content_type, soup=soup)
        excerpt = extracted.excerpt
        if len(excerpt) < extracted.minimum_length:
            raise SourceReadError("官网可读取正文不足，可能依赖登录或 JavaScript；请补充公开文档后重试。")
        return ReadPage(current, title[:300], excerpt[:14000], datetime.now(timezone.utc).isoformat(),
                        kind=kind, links=extracted.links, redirects=redirects, truncated=len(excerpt) > 14000,
                        images=extracted.images, metadata=extracted.metadata, extraction=extracted.extraction)
    raise SourceReadError("官网跳转过多。")


def fetch_original(url: str, **kwargs) -> ReadPage:
    """Read directly first; on connection failure retry via the user's configured proxy."""
    try:
        return fetch_page(url, **kwargs)
    except SourceReadError as exc:
        if "连接失败或超时" not in str(exc):
            raise
        proxies = {key.lower().removesuffix("_proxy"): value for key, value in host_proxy_environment().items()}

        def tunnel(target):
            parsed = urlsplit(target)
            if proxy_bypass_environment(parsed.hostname, proxies):
                return None
            proxy = proxies.get(parsed.scheme) or proxies.get("all", "")
            return proxy if proxy.startswith("http://") else None

        if not tunnel(url):
            raise
        return fetch_page(url, proxy_for=tunnel, **kwargs)


def relevant_links(page: ReadPage, *, limit: int = 3) -> list[tuple[str, str]]:
    host = (urlsplit(page.url).hostname or "").removeprefix("www.")
    ranked: list[tuple[int, str, str]] = []
    for url in page.links:
        parts = urlsplit(url)
        target_host = (parts.hostname or "").removeprefix("www.")
        if target_host != host and not target_host.endswith("." + host):
            continue
        if host == "github.com":
            # Platform pricing/privacy/docs do not describe this repository's
            # product. Only repository-owned documents are eligible here.
            segments = [part for part in urlsplit(page.url).path.split("/") if part]
            prefix = "/" + "/".join(segments[:2]) + "/"
            if len(segments) < 2 or target_host != host or not parts.path.startswith(prefix):
                continue
        path = (parts.path + " " + target_host).lower()
        if re.search(r"(?:login|signin|sign-up|signup|checkout|logout|delete|invite|auth|cart|subscribe)", path):
            continue
        kind = next((label for label, pattern in (
            ("pricing", r"(?:pricing|plans)"), ("docs", r"(?:docs|documentation|features|product|guide)"),
            ("about", r"(?:about|faq|security|privacy)")
        ) if re.search(pattern, path)), "")
        if kind and url.rstrip("/") != page.url.rstrip("/"):
            ranked.append(({"pricing": 0, "docs": 1, "about": 2}[kind], url, kind))
    out: list[tuple[str, str]] = []
    kinds: set[str] = set()
    for _, url, kind in sorted(ranked):
        if kind not in kinds:
            out.append((url, kind))
            kinds.add(kind)
        if len(out) == limit:
            break
    return out
