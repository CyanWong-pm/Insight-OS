"""Keyless web search used by the executor for comparison/contradiction tasks.

Uses the Bing HTML endpoint (public, no API key) and returns decoded result
summaries. It is intentionally small: enough to give the critic real
third-party URLs instead of "needs search" placeholders. When the environment
later configures Brave/Exa/Serper keys, ``research.lib`` adapters remain the
richer path; this module is the zero-config floor.
"""

from __future__ import annotations

import html
import re
import ssl
import urllib.parse
import urllib.request

import certifi

_SEARCH_URL = "https://www.bing.com/search?q={query}&setlang=en&count=10"
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def web_search(query: str, *, limit: int = 5) -> list[dict[str, str]]:
    """Return ``[{title, url, snippet}]`` for a plain-text query."""
    url = _SEARCH_URL.format(query=urllib.parse.quote_plus(query))
    request = urllib.request.Request(
        url,
        headers={"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20, context=_ssl_context()) as response:
            page = response.read().decode("utf-8", errors="replace")
    except Exception:
        return []
    return _parse_results(page)[:limit]


def _parse_results(page: str) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    for block in re.findall(r'<li class="b_algo".*?</li>', page, re.S):
        heading = re.search(r"<h2[^>]*>\s*<a[^>]+href=\"([^\"]+)\"[^>]*>(.*?)</a>", block, re.S)
        if not heading:
            continue
        url, title_html = heading.group(1), heading.group(2)
        title = html.unescape(re.sub(r"<[^>]+>", "", title_html)).strip()
        target = _absolute(url)
        if not target or not title or target.startswith("https://www.bing.com"):
            continue
        snippet_html = re.search(r'<p[^>]*>(.*?)</p>', block, re.S)
        snippet = html.unescape(re.sub(r"<[^>]+>", "", snippet_html.group(1))) if snippet_html else ""
        results.append({"title": title, "url": target, "snippet": " ".join(snippet.split())[:300]})
        if len(results) >= 10:
            break
    return results


def _absolute(href: str) -> str:
    if href.startswith("//"):
        return "https:" + href
    return href
