"""Public, read-only sources for the daily dashboard. All times are source timestamps."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Collection
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import proxy_bypass_environment
from xml.etree import ElementTree

import httpx
import markdown
from bs4 import BeautifulSoup

from .github_discovery import REPO_NAME
from .source_extraction import extract_page


@dataclass(frozen=True)
class Blog:
    name: str
    feed: str
    host: str
    path: str
    ai_only: bool = False


BLOGS = (
    Blog("OpenAI News", "https://openai.com/news/rss.xml", "openai.com", "/index/"),
    Blog("Anthropic Engineering", "https://www.anthropic.com/engineering", "www.anthropic.com", "/"),
    Blog("Google DeepMind", "https://deepmind.google/blog/rss.xml", "deepmind.google", "/blog/"),
    Blog("Microsoft Research", "https://www.microsoft.com/en-us/research/feed/", "www.microsoft.com", "/en-us/research/blog/"),
    Blog("NVIDIA 技术博客", "https://developer.nvidia.com/blog/feed/", "developer.nvidia.com", "/blog/"),
    Blog("AWS Machine Learning", "https://aws.amazon.com/blogs/machine-learning/feed/", "aws.amazon.com",
         "/blogs/machine-learning/", ai_only=True),
    Blog("Cloudflare AI", "https://blog.cloudflare.com/tag/ai/rss/", "blog.cloudflare.com", "/", ai_only=True),
    Blog("Google Research", "https://research.google/blog/rss/", "research.google", "/blog/", ai_only=True),
    Blog("Hugging Face Blog", "https://huggingface.co/blog/feed.xml", "huggingface.co", "/blog/"),
)
AI_TOPIC = re.compile(
    r"\b(?:AI|GenAI|ML|LLMs?|VLMs?|RAG|MCP|agentic|agents?|artificial intelligence|"
    r"machine (?:learning|intelligence)|deep learning|neural networks?|reinforcement learning|"
    r"natural language processing|computer vision|multimodal|transformers?|inference|"
    r"(?:language|foundation|reasoning|diffusion|generative|vision) models?|"
    r"Gemini|Claude|Bedrock|SageMaker|GPT|ChatGPT|Copilot)\b", re.I,
)
HF_BLOG_REPO = "https://raw.githubusercontent.com/huggingface/blog/main/"
GITHUB = "https://github.com/trending?since=daily"
PAPERS = "https://huggingface.co/api/daily_papers"
ARXIV_CATEGORIES = ("cs.AI", "cs.LG", "cs.CL", "cs.CV", "cs.RO", "cs.SE")
ARXIV_NAME = "arXiv · " + " / ".join(ARXIV_CATEGORIES)


def _arxiv_query(categories: tuple[str, ...], size: int) -> str:
    return "https://export.arxiv.org/api/query?" + urlencode({
        "search_query": " OR ".join("cat:" + name for name in categories),
        "sortBy": "submittedDate", "sortOrder": "descending", "max_results": size,
    })


ARXIV = _arxiv_query(ARXIV_CATEGORIES, 60)
ARXIV_AI = _arxiv_query(("cs.AI",), 20)
MAX_BYTES = 3_000_000
MAX_TEXT = 12_000
Fetch = Callable[[str], bytes]

METHOD = {
    "blogs": "按原始发布日期排列最近 7 天的官方博客，每次每个来源最多取 3 篇。AWS、Cloudflare 和 Google Research 只收录 AI 相关内容。正文、节选和摘要按实际取得的内容标注。",
    "github": "保留 GitHub Trending 日榜前十原序，新增不足时从同页后续名次补充，标注原排名。同期发现另列。新发现按近 7 天已采集的项目去重。",
    "paper": "只选近 14 天发表且此前未推荐的论文。优先按 Hugging Face Daily Papers 最近可用榜期的赞数推荐。缺少候选时按 arXiv 首次提交时间选取，优先覆盖人工智能、机器学习、语言、视觉、机器人和软件工程中的不同 AI 方向。多分类查询超时后尝试 cs.AI。",
}


class SourceError(Exception):
    pass


def _url(value: object, base: str, host: str) -> str:
    """Only accept URLs on the selected source; even redirects are checked."""
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        parsed = urlsplit(urljoin(base, value.strip()))
        if (parsed.scheme != "https" or parsed.hostname != host or parsed.username is not None
                or parsed.password is not None or parsed.port not in (None, 443)
                or "\\" in parsed.path or any(ord(c) < 32 for c in value)):
            return ""
    except ValueError:
        return ""
    query = urlencode([(k, v) for k, v in parse_qsl(parsed.query) if not k.lower().startswith("utm_")])
    return urlunsplit(("https", host, parsed.path, query, ""))


def _fetch(url: str, *, host_proxies: dict[str, str] | None = None) -> bytes:
    try:
        data, _ = _fetch_with_url(url, host_proxies=host_proxies)
    except (httpx.ConnectError, httpx.TimeoutException):
        from .runtime import host_proxy_environment
        proxy = host_proxy_environment()
        if host_proxies is not None or not proxy:
            raise
        data, _ = _fetch_with_url(url, host_proxies=proxy)
    return data


def _fetch_with_url(url: str, *, host_proxies: dict[str, str] | None = None) -> tuple[bytes, str]:
    host = urlsplit(url).hostname
    allowed = {blog.host for blog in BLOGS} | {"blog.google", "github.com", "huggingface.co", "export.arxiv.org", "raw.githubusercontent.com"}
    if host not in allowed:
        raise SourceError("来源地址无效")
    deadline = monotonic() + 18
    proxies = {k.lower().removesuffix("_proxy"): v for k, v in (host_proxies or {}).items()}
    with ExitStack() as stack:
        clients = {}
        for _ in range(4):
            proxy = None
            if proxies and not proxy_bypass_environment(host, proxies):
                proxy = proxies.get("https") or proxies.get("all")
            if proxy not in clients:
                options = {"proxy": proxy, "trust_env": False} if host_proxies is not None else {}
                clients[proxy] = stack.enter_context(httpx.Client(
                    headers={"User-Agent": "Insight-OS/0.1", "Accept-Encoding": "identity"}, **options))
            client = clients[proxy]
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise SourceError("来源读取超时")
            with client.stream("GET", url, timeout=min(remaining, 10)) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    # DeepMind also publishes on Google's official corporate blog.
                    # Other feeds and redirect chains remain scoped to their own host.
                    next_url = _url(location, url, host)
                    if not next_url and host == "deepmind.google":
                        next_url = _url(location, url, "blog.google")
                    url = next_url
                    if not url:
                        raise SourceError("来源跳转地址无效")
                    host = urlsplit(url).hostname
                    continue
                if response.status_code != 200:
                    raise SourceError(f"来源返回 HTTP {response.status_code}")
                data = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    if len(data) + len(chunk) > MAX_BYTES:
                        raise SourceError("来源响应超过读取上限")
                    if monotonic() >= deadline:
                        raise SourceError("来源读取超时")
                    data.extend(chunk)
                return bytes(data), url
    raise SourceError("来源跳转次数过多")


def _date(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
        except (ValueError, TypeError, OverflowError):
            return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _plain(value: str) -> str:
    if not value:
        return ""
    if re.search(r"<[a-zA-Z][^>]*>", value):
        soup = BeautifulSoup(value, "html.parser")
        for tag in soup(["style", "script", "iframe", "template", "noscript", "svg"]):
            tag.decompose()
        for tag in soup.find_all(["p", "li", "h2", "h3", "br", "div"]):
            tag.append("\n")
        value = soup.get_text()
    return "\n".join(text for line in value.splitlines() if (text := " ".join(line.split())))


def _blog_item(blog: Blog, href: str, title: str, published: datetime, body: str, label: str) -> dict | None:
    url = _url(href, blog.feed, blog.host)
    if not url or not urlsplit(url).path.startswith(blog.path) or not title.strip():
        return None
    identity = hashlib.sha256(url.rstrip("/").encode()).hexdigest()[:24]
    content = body[:MAX_TEXT].strip()
    return {"id": "blog:" + identity, "title": title.strip()[:400], "url": url,
            "source": blog.name, "source_url": blog.feed, "language": "en",
            "published_at": published.isoformat(), "summary": " ".join(content.split())[:360],
            "content": content, "content_label": label if len(body) <= MAX_TEXT else "正文节选"}


def _rss(blog: Blog, data: bytes, now: datetime) -> list[dict]:
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", data.replace(b"\x00", b""), re.I):
        raise SourceError("订阅文件含未支持的 XML 声明")
    root = ElementTree.fromstring(data)
    local = lambda tag: tag.rsplit("}", 1)[-1]
    if local(root.tag) not in ("rss", "RDF", "feed"):
        raise SourceError("来源未返回 RSS 或 Atom")
    rows = []
    for entry in root.iter():
        if local(entry.tag) not in ("item", "entry"):
            continue
        fields = {}
        for child in entry:
            key = local(child.tag)
            if key == "link":
                if child.get("rel", "alternate") != "alternate":
                    continue
                fields[key] = child.get("href") or (child.text or "").strip()
            elif key in ("title", "pubDate", "date", "published", "updated", "description", "summary", "encoded", "content"):
                fields[key] = "".join(child.itertext()).strip()
        stamp = _date(fields.get("pubDate") or fields.get("published") or fields.get("date") or fields.get("updated"))
        if stamp is None or stamp > now:
            continue
        title = _plain(fields.get("title", ""))
        description = fields.get("description") or fields.get("summary") or ""
        if blog.ai_only:
            # Google Research uses a category as its RSS description. Treat it
            # only as a topic tag and fetch the official article for its text.
            topics = ""
            if blog.host == "research.google":
                tags = [(node.text or "").strip() for node in entry if local(node.tag) == "category"]
                topics = " ".join(tags)
                if description.strip() in tags:
                    description = ""
            if not AI_TOPIC.search(f"{title} {topics} {_plain(description)}"):
                continue
        # Only extract large RSS content bodies from entries in the visible time window.
        body = ""
        primary = fields.get("encoded") or fields.get("content")
        if stamp >= now - timedelta(days=7):
            body = _plain(primary or description)
        label = "订阅源正文" if primary else "来源摘要"
        if blog.host == "developer.nvidia.com" and primary:
            label = "订阅源节选"
            body = re.sub(r"\n(?:Source|Read (?:the )?full article)\s*$", "", body, flags=re.I)
        row = _blog_item(blog, fields.get("link", ""), title, stamp, body, label)
        if row:
            rows.append(row)
    return rows


def _anthropic(blog: Blog, data: bytes, now: datetime) -> list[dict]:
    soup = BeautifulSoup(data, "html.parser")
    rows = []
    cards = soup.select("main article")
    if not cards:
        raise SourceError("官方索引缺少文章列表")
    for card in cards:
        link = card.select_one("h3 a[href], h2 a[href]")
        if not link:
            continue
        timer = card.find("time")
        if timer and timer.get("datetime"):
            stamp = _date(timer["datetime"])
        else:
            match = re.search(r"\b[A-Z][a-z]{2} \d{1,2}, 20\d{2}\b", card.get_text(" ", strip=True))
            stamp = datetime.strptime(match[0], "%b %d, %Y").replace(tzinfo=timezone.utc) if match else None
        if stamp is not None and stamp <= now:
            desc = card.find("p")
            row = _blog_item(blog, link["href"], link.get_text(" ", strip=True), stamp,
                             desc.get_text(" ", strip=True) if desc else "", "来源摘要")
            if row:
                rows.append(row)
    if not rows:
        raise SourceError("官方索引中的文章日期或链接无法解析")
    return rows


def _coverage(name: str, url: str, status: str, count: int, **details) -> dict:
    return dict(name=name, url=url, status=status, count=count, **details)


def _error(exc: Exception) -> str:
    if isinstance(exc, SourceError):
        return str(exc)
    if isinstance(exc, httpx.TimeoutException):
        return "来源读取超时"
    if isinstance(exc, httpx.RequestError):
        return "来源连接失败"
    return "来源数据无法解析"


def _hf_repo_blog(blog: Blog, now: datetime, fetch: Fetch, failure: str) -> tuple[list, dict]:
    """The publisher's _blog.yml gives release dates; commit dates include edits."""
    index = fetch(HF_BLOG_REPO + "_blog.yml").decode("utf-8")
    entries = {}
    for record in re.split(r"(?m)^- ", index)[1:]:
        # Read only the catalog's simple local slug/date fields. External links,
        # approximate dates from older catalogs and unpublished entries are ineligible.
        slug = re.match(r"local: ([a-zA-Z0-9_][-a-zA-Z0-9_/]*)[ \t]*$", record, re.M)
        date = re.search(r"(?m)^  date: ([A-Za-z]+ \d{1,2}, \d{4})[ \t]*$", record)
        if not slug or not date or re.search(r"(?m)^  (?:(?:draft|hidden): true|published: false)", record):
            continue
        for fmt in ("%B %d, %Y", "%b %d, %Y"):
            try:
                published = datetime.strptime(date[1], fmt).replace(tzinfo=timezone.utc)
                break
            except ValueError:
                continue
        else:
            continue
        if published <= now:
            entries[slug[1]] = published
    if not entries:
        raise SourceError("官方博客仓库索引缺少有效发布日期")
    selected = sorted(((date, slug) for slug, date in entries.items() if date >= now - timedelta(days=7)), reverse=True)[:3]
    items = []
    for published, slug in selected:
        try:
            document = fetch(HF_BLOG_REPO + slug + ".md").decode("utf-8")
            parts = re.split(r"(?m)^---[ \t]*\r?$", document, maxsplit=2)
            if len(parts) != 3:
                continue
            title = re.search(r"(?m)^title:[ \t]*(.+)$", parts[1])
            heading = re.search(r"(?m)^# (.+)$", parts[2])
            if not (title or heading):
                continue
            name = (heading or title)[1].strip().strip('"').strip("'")
            text = _plain(markdown.markdown(parts[2][:32000], extensions=["fenced_code"]))
            if not text:
                continue
            row = _blog_item(blog, "/blog/" + slug, name, published, text, "官方仓库正文节选")
            if row:
                row["source_url"] = "https://github.com/huggingface/blog/blob/main/" + slug + ".md"
                row["date_precision"] = "day"
                items.append(row)
        except (SourceError, httpx.RequestError, ValueError):
            continue
    status = "partial" if len(items) != len(selected) else "ok" if items else "empty"
    return items, _coverage(blog.name, HF_BLOG_REPO + "_blog.yml", status, len(items),
                            latest_published_at=max(entries.values()).isoformat(),
                            message=f"主订阅读取未完成（{failure}），已读取 Hugging Face 官方博客仓库。")


def _collect_blog(blog: Blog, now: datetime, fetch: Fetch) -> tuple[list, dict]:
    try:
        data = fetch(blog.feed)
        rows = _anthropic(blog, data, now) if blog.name == "Anthropic Engineering" else _rss(blog, data, now)
        latest = max((row["published_at"] for row in rows), default=None)
        cutoff = (now - timedelta(days=7)).isoformat()
        unique = {}
        for row in sorted(rows, key=lambda item: item["published_at"], reverse=True):
            if row["published_at"] >= cutoff:
                unique.setdefault(row["id"], row)
        selected = list(unique.values())[:3]
        missing = 0
        article_deadline = monotonic() + 18
        for row in selected:
            if row["content"]:
                continue
            try:
                if monotonic() >= article_deadline:
                    raise SourceError("本次补读时间已用完")
                page = fetch(row["url"]).decode("utf-8", errors="replace")
                soup = BeautifulSoup(page, "html.parser")
                description = soup.select_one('meta[property="og:description"], meta[name=description]')
                summary = _plain(str(description.get("content") or "")) if description else ""
                article = extract_page(page, row["url"], kind="article", content_type="text/html", soup=soup)
                # Use the publisher's summary when a visible article body couldn't be identified.
                text = article.excerpt.strip() if len(article.excerpt.strip()) >= 150 and soup.find(["article", "main"]) else ""
                if text or summary:
                    row.update(content=(text or summary)[:MAX_TEXT], summary=(summary or " ".join(text.split()))[:360],
                               content_label="官网正文节选" if text else "来源摘要")
            except (SourceError, httpx.RequestError, ValueError) as exc:
                row["content_note"] = _error(exc)
            if not row["content"]:
                row["content_label"] = "仅取得标题"
                row.setdefault("content_note", "来源未提供可读取的正文或摘要")
                missing += 1
        status = "partial" if missing else "ok" if selected else "empty"
        return selected, _coverage(blog.name, blog.feed, status, len(selected), latest_published_at=latest,
                                   message=f"{missing} 篇只取得标题" if missing else "")
    except (SourceError, httpx.RequestError, ValueError, ElementTree.ParseError) as exc:
        message = _error(exc)
        if blog.host == "huggingface.co":
            try:
                return _hf_repo_blog(blog, now, fetch, message)
            except (SourceError, httpx.RequestError, ValueError) as fallback_error:
                message += "；官方博客仓库" + _error(fallback_error)
        return [], _coverage(blog.name, blog.feed, "failed", 0, message=message)


def _blogs(now: datetime, fetch: Fetch) -> tuple[list, list]:
    with ThreadPoolExecutor(max_workers=5) as pool:
        result = list(pool.map(lambda blog: _collect_blog(blog, now, fetch), BLOGS))
    unique = {row["id"]: row for rows, _ in result for row in rows}
    return sorted(unique.values(), key=lambda row: row["published_at"], reverse=True), [s for _, s in result]


def _github(fetch: Fetch) -> tuple[list, list]:
    soup = BeautifulSoup(fetch(GITHUB), "html.parser")
    items = []
    seen = set()
    for card in soup.select("article.Box-row"):
        heading = card.select_one("h2 a[href]")
        if not heading:
            continue
        href = _url(heading["href"], GITHUB, "github.com")
        name = urlsplit(href).path.strip("/")
        if name.casefold().endswith(".git"):
            name = name[:-4]
        if not REPO_NAME.fullmatch(name) or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        description = card.find("p")
        summary = description.get_text(" ", strip=True) if description else ""
        stars = re.search(r"([\d,]+)\s+stars?\s+today\b", card.get_text(" ", strip=True), re.I)
        language = card.select_one('[itemprop="programmingLanguage"]')
        item = {"id": "github:" + name.lower(), "title": name, "source": "GitHub Trending", "url": "https://github.com/" + name,
                "source_url": GITHUB, "published_at": None, "summary": summary, "content": summary,
                "content_label": "仓库介绍", "rank": len(items) + 1}
        if stars:
            item.update(stars_today=int(stars[1].replace(",", "")), metric="今日新增 " + stars[1] + " Star")
        if language:
            item["programming_language"] = language.get_text(" ", strip=True)
        items.append(item)
        if len(items) == 25:
            break
    if not items:
        raise SourceError("GitHub 日榜未返回可识别的仓库列表")
    return items, [_coverage("GitHub Trending", GITHUB, "ok", len(items))]


def _hf_paper(now: datetime, excluded: Collection[str], fetch: Fetch, limit: int) -> tuple[list, list]:
    coverage = []
    for offset in range(7):
        edition = (now - timedelta(days=offset)).date().isoformat()
        source = "https://huggingface.co/papers/date/" + edition
        payload = json.loads(fetch(PAPERS + "?" + urlencode({"date": edition, "limit": 100})))
        if not isinstance(payload, list):
            raise SourceError("论文源未返回日榜列表")
        candidates = []
        for entry in payload:
            paper = entry.get("paper") if isinstance(entry, dict) else None
            if not isinstance(paper, dict):
                continue
            arxiv_id = str(paper.get("id") or "")
            if not re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?", arxiv_id):
                continue
            identifier = "arxiv:" + arxiv_id.split("v")[0]
            published = _date(paper.get("publishedAt"))
            submitted = _date(paper.get("submittedOnDailyAt"))
            if (identifier in excluded or published is None or not now - timedelta(days=14) <= published <= now
                    or (submitted is not None and (submitted > now or submitted.date().isoformat() != edition))):
                continue
            title = str(paper.get("title") or "").strip()
            abstract = str(paper.get("summary") or "").strip()
            if not title or not abstract:
                continue
            votes = paper.get("upvotes")
            votes = votes if type(votes) is int and votes >= 0 else None
            item = {"id": identifier, "title": title, "source": "Hugging Face Daily Papers", "url": "https://arxiv.org/abs/" + arxiv_id,
                    "source_url": "https://huggingface.co/papers/" + arxiv_id, "published_at": published.isoformat(),
                    "summary": " ".join(abstract.split())[:480], "content": abstract[:MAX_TEXT],
                    "content_label": "论文原文摘要", "language": "en", "edition_date": edition,
                    "metric": f"{edition} 日榜" + (f" · {votes} 票" if votes is not None else "")}
            candidates.append((votes if votes is not None else -1, published, identifier, item))
        coverage.append(_coverage("Daily Papers · " + edition, source, "ok" if candidates else "empty", len(candidates)))
        if candidates:
            ordered = sorted(candidates, key=lambda entry: entry[:3], reverse=True)
            unique = {}
            for _, _, identifier, item in ordered:
                unique.setdefault(identifier, item)
            return list(unique.values())[:limit], coverage
    return [], coverage


def _arxiv_paper(now: datetime, excluded: Collection[str], fetch: Fetch, limit: int,
                 *, query: str = ARXIV, source_name: str = ARXIV_NAME) -> tuple[list, dict]:
    raw = fetch(query)
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", raw.replace(b"\x00", b""), re.I):
        raise SourceError("arXiv 来源返回未支持的 XML 声明")
    root = ElementTree.fromstring(raw)
    if root.tag != "{http://www.w3.org/2005/Atom}feed":
        raise SourceError("arXiv 未返回论文 Atom 列表")
    candidates = []
    for entry in root.findall("{*}entry"):
        original = entry.findtext("{*}id") or ""
        match = re.fullmatch(r"https?://arxiv\.org/abs/(\d{4}\.\d{4,5})(?:v\d+)?", original.strip())
        if not match:
            if "error" in original.lower():
                raise SourceError("arXiv 来源暂时无法提供论文")
            continue
        ident = "arxiv:" + match[1]
        published = _date(entry.findtext("{*}published"))
        title = " ".join((entry.findtext("{*}title") or "").split())
        abstract = " ".join((entry.findtext("{*}summary") or "").split())
        if (ident in excluded or not title or not abstract or published is None
                or not now - timedelta(days=14) <= published <= now):
            continue
        categories = [tag.get("term") for tag in entry.findall("{*}category")]
        primary = entry.find("{*}primary_category")
        if primary is not None:
            categories.insert(0, primary.get("term"))
        category = next((name for name in categories if name in ARXIV_CATEGORIES), None)
        if categories and not category:
            continue
        # These two archives also include non-AI engineering and mechanical
        # design. Require an AI cross-listing or topical evidence in the paper.
        if (category in {"cs.SE", "cs.RO"} and not set(categories).intersection({"cs.AI", "cs.LG", "cs.CL", "cs.CV"})
                and not AI_TOPIC.search(f"{title} {abstract}")):
            continue
        candidates.append({
            "id": ident, "title": title, "url": "https://arxiv.org/abs/" + match[1],
            "source": f"arXiv · {category}" if category else "arXiv",
            "source_url": f"https://arxiv.org/list/{category}/recent" if category else query,
            "language": "en", "published_at": published.isoformat(), "summary": abstract[:480],
            "content": abstract[:MAX_TEXT], "content_label": "论文原文摘要",
            "metric": "按 arXiv 首次提交时间推荐",
        })
    candidates.sort(key=lambda row: (row["published_at"], row["id"]), reverse=True)
    unique = {}
    for item in candidates:
        unique.setdefault(item["id"], item)
    source = _coverage(source_name, query, "ok" if unique else "empty", len(unique))
    # Preserve recency within each pass. Cross-listed or revised papers have
    # only one slot, and repeated categories fill any remaining places.
    first, rest = {}, []
    for item in unique.values():
        if item["source"] in first:
            rest.append(item)
        else:
            first[item["source"]] = item
    return [*first.values(), *rest][:limit], source


def _paper(now: datetime, excluded: Collection[str], fetch: Fetch, limit: int) -> tuple[list, list]:
    try:
        items, coverage = _hf_paper(now, excluded, fetch, limit)
        if items:
            return items, coverage
    except (SourceError, httpx.RequestError, ValueError) as exc:
        coverage = [_coverage("Hugging Face Daily Papers", PAPERS, "failed", 0, message=_error(exc))]
    # One combined query instead of six requests. Only a slow timeout permits
    # the smaller fallback. Never retry a rate limit or an invalid response.
    started = monotonic()
    for query, name in ((ARXIV, ARXIV_NAME), (ARXIV_AI, "arXiv · cs.AI")):
        try:
            items, source = _arxiv_paper(now, excluded, fetch, limit, query=query, source_name=name)
            return items, [*coverage, source]
        except (SourceError, httpx.RequestError, ValueError, ElementTree.ParseError) as exc:
            coverage.append(_coverage(name, query, "failed", 0, message=_error(exc)))
            if not isinstance(exc, httpx.TimeoutException) or monotonic() - started < 3:
                break
    return [], coverage


def collect_board(key: str, *, now: datetime, excluded_papers: Collection[str] = (),
                  fetch: Fetch | None = None, paper_limit: int = 1) -> dict:
    if now.tzinfo is None:
        raise ValueError("采集时间必须包含时区")
    now = now.astimezone(timezone.utc)
    fetch = fetch or _fetch
    if key not in METHOD:
        raise ValueError("未知的每日榜单")
    try:
        if key == "blogs":
            items, sources = _blogs(now, fetch)
        elif key == "github":
            items, sources = _github(fetch)
        else:
            items, sources = _paper(now, excluded_papers, fetch, max(1, min(5, paper_limit)))
    except (SourceError, httpx.RequestError, ValueError) as exc:
        name, url = ("GitHub Trending", GITHUB) if key == "github" else ("Hugging Face Daily Papers", PAPERS)
        items, sources = [], [_coverage(name, url, "failed", 0, message=_error(exc))]
    states = {s["status"] for s in sources}
    if states == {"failed"}:
        status = "failed"
    elif states & {"failed", "partial"}:
        status = "partial"
    else:
        status = "ok" if items else "empty"
    result = {"status": status, "items": items, "sources": sources, "method": METHOD[key], "checked_at": now.isoformat()}
    if key == "github" and len(items) > 10:
        result.update(items=items[:10], trending_pool=items[10:])
    return result
