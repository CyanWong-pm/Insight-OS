"""Keyless lookups tied to an edition entry. These links never create board candidates."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup
import httpx

from .daily_sources import _date, _plain
from .runtime import host_proxy_environment

WINDOW = 30
HN = "https://hn.algolia.com/api/v1/search?"
DEV = "https://dev.to/api/articles?tag=ai&per_page=100"
TECHMEME = "https://www.techmeme.com/feed.xml"
HOSTS = {"hn.algolia.com", "www.reddit.com", "dev.to", "www.techmeme.com",
         "api.github.com", "huggingface.co"}


def get_bytes(url):
    """Read only known public indexes. URLs mentioned in comments are never fetched."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc not in HOSTS:
        raise ValueError("无效的讨论来源")
    env = {k.lower(): v for k, v in host_proxy_environment().items()}
    proxy = env.get("https_proxy") or env.get("all_proxy")
    with httpx.stream("GET", url, headers={"User-Agent": "InsightOS/1.0 (read-only research)",
                                          "Accept-Encoding": "identity"},
                      timeout=6, trust_env=False, proxy=proxy) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_bytes():
            if len(data) + len(chunk) > 3_000_000:
                raise ValueError("讨论页超出读取上限")
            data.extend(chunk)
        return bytes(data)


def _key(value):
    try:
        parsed = urlsplit(value or "")
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
            return ""
        host = parsed.hostname.removeprefix("www.")
        path = parsed.path.rstrip("/")
        if host == "github.com":
            path = path.casefold()
        if host in {"arxiv.org", "huggingface.co"}:
            paper = re.fullmatch(r"/(?:abs|pdf|html|papers)/(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?", path)
            if paper:
                return "arxiv.org/abs/" + paper[1]
        return host + path
    except (ValueError, AttributeError):
        return ""


def targets(item):
    keys = [_key(item.get("url"))]
    linked = _key(item.get("source_url"))
    if linked.startswith(("producthunt.com/products/", "producthunt.com/posts/", "github.com/", "arxiv.org/abs/")):
        keys.append(linked)
    return list(dict.fromkeys(k for k in keys if k and not k.startswith((
        "news.ycombinator.com/", "github.com/trending", "producthunt.com/r/", "arxiv.org/list/",
        "huggingface.co/api/", "reddit.com/")) and k not in {"github.com", "producthunt.com"}))


def _same_title(title, other):
    # A product called "Weaver" or an acronym is not enough evidence of identity.
    words = re.findall(r"[\w]+", title.casefold())
    haystack = " " + " ".join(re.findall(r"[\w]+", other.casefold())) + " "
    return len(words) >= 4 and len("".join(words)) >= 22 and (" " + " ".join(words) + " ") in haystack


def _stamp(ts):
    if type(ts) in (float, int) and 0 < ts < 4102444800:
        return datetime.fromtimestamp(ts, timezone.utc).isoformat()
    return ""


def hacker_news(item, get, now):
    """Resolve the story by its outbound link before sampling actual comments."""
    keys = targets(item)
    if not keys:
        return []
    since = int((now - timedelta(days=WINDOW)).timestamp())
    def hits(**params):
        payload = json.loads(get(HN + urlencode({**params, "numericFilters": f"created_at_i>{since}",
                                                "hitsPerPage": 12})))
        if not isinstance(payload.get("hits"), list):
            raise ValueError("HN 索引未返回结果列表")
        return payload["hits"]
    query = keys[0].split("/")[-1] if keys[0].startswith("arxiv.org/abs/") else keys[0]
    rows = hits(query=query, tags="story", restrictSearchableAttributes="url")
    result = []
    for row in rows:
        ident = str(row.get("objectID") or "")
        if not ident.isdigit() or _key(row.get("url")) not in keys or not row.get("num_comments"):
            continue
        for post in hits(tags=f"comment,story_{ident}"):
            comment = str(post.get("objectID") or "")
            if not comment.isdigit() or str(post.get("story_id")) != ident:
                continue
            excerpt = _plain(post.get("comment_text") or "")
            if len(excerpt) < 24 or excerpt.startswith(("[deleted]", "[dead]")):
                continue
            result.append({"url": "https://news.ycombinator.com/item?id=" + comment, "kind": "comment",
                           "title": row.get("title") or "查看原讨论", "excerpt": excerpt,
                           "author": post.get("author"), "published_at": _stamp(post.get("created_at_i"))})
        break
    return result


def reddit(item, get):
    keys = targets(item)
    if not keys:
        return []
    params = {"q": 'url:"' + keys[0] + '"', "sort": "new", "t": "month", "limit": 10, "raw_json": 1}
    rows = json.loads(get("https://www.reddit.com/search.json?" + urlencode(params)))["data"]["children"]
    result = []
    for entry in rows:
        post = entry["data"]
        if _key(post.get("url_overridden_by_dest") or post.get("url")) not in keys:
            continue
        path = post.get("permalink") or ""
        if not re.fullmatch(r"/r/[\w]+/comments/[a-z0-9]+/[\w-]*/?", path) or post.get("over_18"):
            continue
        result.append({"url": "https://www.reddit.com" + path, "kind": "discussion",
                       "title": post["title"], "excerpt": post.get("selftext") or "",
                       "author": post.get("author"), "published_at": _stamp(post.get("created_utc"))})
    return result


def current_launch_source(item, row):
    """Earlier or undated PH replies are context, never evidence about this release."""
    if item.get("source") != "Product Hunt" or row.get("kind") not in {"community_comment", "maker_statement"}:
        return True
    launch = _date(item.get("published_at"))
    posted = _date(row.get("source_date"))
    return not launch or bool(posted and posted >= launch)


def launch_feedback(item, *, current_only=False):
    launch = _date(item.get("published_at"))
    for src in item.get("discovery_sources", []):
        if src.get("kind") not in {"maker_statement", "community_comment"}:
            continue
        if current_only and not current_launch_source(item, src):
            continue
        if not _key(src.get("url")).startswith("producthunt.com/"):
            continue
        maker = src.get("kind") == "maker_statement" and src.get("author_role") == "maker"
        posted = _date(src.get("source_date"))
        title = "查看发布者原话" if maker else "查看发布页评论（身份未核实）"
        if launch and posted and posted < launch:
            title = "本次发布前的讨论，可能涉及旧版"
        yield {"kind": "maker" if maker else "comment", "author": src.get("author"),
               "title": title,
               "excerpt": src.get("excerpt"), "url": src.get("url"),
               "published_at": src.get("source_date")}


def articles(url, get):
    """Read each index once per batch. Only article metadata is used for matching."""
    body = get(url)
    if url == DEV:
        rows = json.loads(body)
        if not isinstance(rows, list):
            raise ValueError("DEV 未返回文章列表")
        for row in rows:
            yield {"title": row["title"], "url": row["url"], "excerpt": row.get("description", ""),
                   "author": (row.get("user") or {}).get("username"), "published_at": row.get("published_at"),
                   "kind": "article", "links": [row.get("canonical_url")]}
    elif url == TECHMEME:
        if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", body.replace(b"\x00", b""), re.I):
            raise ValueError("不支持的 RSS 声明")
        root = ElementTree.fromstring(body)
        if root.tag != "rss":
            raise ValueError("Techmeme 没有返回 RSS")
        for element in root.findall("./channel/item"):
            desc = BeautifulSoup(element.findtext("description") or "", "html.parser")
            yield {"title": element.findtext("title") or "", "url": element.findtext("link"),
                   "excerpt": desc.get_text(" ", strip=True), "published_at": element.findtext("pubDate"),
                   "kind": "article", "links": [a["href"] for a in desc.select("a[href]")]}


def related_articles(item, rows):
    keys = set(targets(item))
    for row in rows:
        links = [*row["links"], *re.findall(r'https?://[^\s<>()"]+', row["excerpt"] or "")]
        if any(_key(link) in keys for link in links) or _same_title(item["title"], row["title"]):
            yield row


def sample(row, platform, now):
    """A dated, attributable excerpt or external title. Never use retrieval time as publication time."""
    stamp = _date(row.get("published_at"))
    if not stamp or not now - timedelta(days=WINDOW) <= stamp <= now:
        return None
    link = row.get("url", "")
    if not _key(link) or len(link) > 1600:
        return None
    def clip(value, size):
        text = " ".join(str(value or "").split())
        return text if len(text) <= size else text[:size].rstrip() + "…"
    excerpt, title = clip(row.get("excerpt"), 480), clip(row.get("title"), 200)
    if not (title or excerpt) or (not excerpt and row["kind"] in {"maker", "comment"}):
        return None
    author = clip(row.get("author"), 64)
    return {"platform": platform, "url": link, "kind": row["kind"], "title": title, "excerpt": excerpt,
            **({"author": author} if author and author.casefold() not in {"[redacted]", "[deleted]"} else {}),
            **({} if row.get("approximate") else {"published_at": stamp.isoformat()})}
