"""Bounded public GitHub product events, never treating a push as a launch.

Reuse the research HTTP helper, but preserve repository-created and release-
published timestamps independently. The general GitHub research source uses
push recency; that is useful research context, not a new-product event.
"""
from __future__ import annotations

import re
import ipaddress
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from insight_os.research.lib import http


API_ROOT = "https://api.github.com"
MAX_SEARCH_REPOS = 20
MAX_RELEASE_REPOS = 2
MAX_RELEASES_PER_REPO = 5
MAX_LEADS = 6
DEFAULT_WATCHLIST = ("langgenius/dify", "OpenHands/OpenHands")
AI = re.compile(r"\b(?:AI|LLMs?|GPT|artificial intelligence|machine learning|generative|copilot|chatbot)\b|人工智能|大模型|智能体", re.I)
TASK = re.compile(r"\b(?:apps?|applications?|assistants?|chatbots?|agents?|workflows?|editors?|copilots?|search|knowledge|browsers?|videos?|voice|meeting|research|coding|documents?|automation|cli)\b|应用|助手|工作流|编辑器|搜索|视频|语音|文档|自动化", re.I)
NON_PRODUCT = re.compile(r"\b(?:awesome|curated list|resource list|tutorial|course|dataset|benchmark|interview questions)\b|(?:api[ -]?key|credential|config|token)[ -]?checker", re.I)
REPO_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")


class GitHubDiscoveryError(RuntimeError):
    pass


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise GitHubDiscoveryError("GitHub 发现时间窗必须包含时区。")
    return value.astimezone(timezone.utc)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _repo_name(value: Any) -> str:
    if not isinstance(value, str) or not REPO_NAME.fullmatch(value):
        return ""
    return value if value.split("/", 1)[1] not in {".", ".."} else ""


def _github_url(value: Any, full_name: str, *, fallback: str | None = None) -> str:
    if isinstance(value, str):
        try:
            parts = urlsplit(value)
            if parts.scheme == "https" and parts.hostname == "github.com" and not parts.username and not parts.password and parts.port in {None, 443}:
                if parts.path == "/" + full_name or parts.path.startswith("/" + full_name + "/"):
                    return value
        except ValueError:
            pass
    return fallback or "https://github.com/" + full_name


def _homepage(repo: dict, full_name: str) -> str:
    # The parent application's URL reader applies DNS/redirect safeguards.
    # Restrict the source-provided homepage syntactically here, falling back
    # to the actual public repository rather than guessing a product domain.
    value = repo.get("homepage")
    if isinstance(value, str):
        try:
            parts = urlsplit(value)
            if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password and parts.port in {None, 443}:
                host = parts.hostname.lower().rstrip(".")
                if host == "localhost" or host.endswith((".local", ".localhost", ".internal")):
                    return "https://github.com/" + full_name
                try:
                    if not ipaddress.ip_address(host).is_global:
                        return "https://github.com/" + full_name
                except ValueError:
                    pass
                if any(re.search(r"token|secret|password|api.?key|authorization", key, re.I) for key, _ in parse_qsl(parts.query)):
                    return "https://github.com/" + full_name
                return value
        except ValueError:
            pass
    return "https://github.com/" + full_name


def _product_repo(repo: Any) -> bool:
    if not isinstance(repo, dict) or not _repo_name(repo.get("full_name")) or repo.get("private") or repo.get("fork") or repo.get("archived") or repo.get("is_template"):
        return False
    description = str(repo.get("description") or "").strip()
    topics = repo.get("topics") if isinstance(repo.get("topics"), list) else []
    content = " ".join([str(repo.get("name") or ""), description, *[topic for topic in topics if isinstance(topic, str)]])
    return len(description) >= 25 and bool(AI.search(content)) and bool(TASK.search(content)) and not NON_PRODUCT.search(content)


def _metrics(repo: dict, event_time: str, fetched_at: str) -> dict:
    signal = {"source": "github", "created_at": event_time, "collected_at": fetched_at,
        "metrics_scope": "该 GitHub 仓库截至采集时的累积 star、fork 与原始 open_issues_count 计数；不是最近 48 小时增长、独立用户数或产品质量评分，也不是评论数。"}
    for source_key, target in (("stargazers_count", "stars"), ("forks_count", "forks"), ("open_issues_count", "open_issues")):
        value = repo.get(source_key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            signal[target] = value
    return signal


def _repo_source(repo: dict, fetched_at: str) -> dict:
    name = repo["full_name"]
    lines = [name]
    topics = repo.get("topics")
    if isinstance(topics, list):
        topics = [topic for topic in topics if isinstance(topic, str) and topic]
        if topics:
            lines.append("Repository-supplied topics: " + ", ".join(topics))
    lines.extend([str(repo.get("description") or ""), "Repository created_at: " + str(repo.get("created_at") or "unknown")])
    homepage = _homepage(repo, name)
    if homepage != "https://github.com/" + name:
        lines.append("Repository-supplied homepage: " + homepage)
    license = repo.get("license")
    if isinstance(license, dict) and license.get("spdx_id"):
        lines.append("Repository license identifier: " + str(license["spdx_id"]))
    return {"title": name + " · GitHub 仓库资料", "url": _github_url(repo.get("html_url"), name), "kind": "repository_metadata",
        "excerpt": "\n".join(lines)[:6000], "fetched_at": fetched_at}


def _lead(repo: dict, *, event_type: str, event_time: str, fetched_at: str, release: dict | None = None) -> dict:
    name = repo["full_name"]
    sources = [_repo_source(repo, fetched_at)]
    url = sources[0]["url"]
    identity = "github:repository:" + str(repo.get("id") or name)
    if release:
        tag = str(release.get("tag_name") or "")
        url = _github_url(release.get("html_url"), name, fallback="https://github.com/" + name + "/releases/tag/" + quote(tag, safe=""))
        sources.append({"title": name + " · " + (str(release.get("name") or tag)), "url": url, "kind": "release_notes",
            "excerpt": "\n".join(["Published release: " + tag, "published_at: " + event_time, str(release.get("body") or "")])[:6000], "fetched_at": fetched_at})
        identity = "github:release:" + str(release.get("id") or name + ":" + tag)
    description = str(repo.get("description") or "")
    return {"id": identity, "name": str(repo.get("name") or name), "tagline": description[:240], "description": description,
        "website": _homepage(repo, name), "url": url, "published_at": event_time, "event_type": event_type,
        "signals": [_metrics(repo, event_time, fetched_at)], "sources": sources, "feedback": []}


class GitHubDiscoverySource:
    def __init__(self, config: dict | None = None):
        self.config = config or {}

    def search(self, *, window_start: datetime, window_end: datetime, cancelled: Callable[[], bool]) -> dict:
        start, end = _utc(window_start), _utc(window_end)
        if start > end:
            raise GitHubDiscoveryError("GitHub 发现时间窗起点不能晚于终点。")
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "Insight-OS/1.0", "X-GitHub-Api-Version": "2022-11-28"}
        token = self.config.get("GITHUB_TOKEN")
        if isinstance(token, str) and token.strip():
            headers["Authorization"] = "Bearer " + token.strip()
        failures = []
        successes = 0
        valid_responses = 0
        received = 0
        leads = []
        repos = {}
        request_count = 0

        def check():
            if cancelled():
                raise GitHubDiscoveryError("GitHub 产品发现已取消。")

        def get(path: str):
            nonlocal successes, request_count
            check()
            request_count += 1
            try:
                payload = http.request("GET", API_ROOT + path, headers=headers, timeout=12, retries=1, max_429_retries=1)
                check()
                successes += 1
                return payload
            except http.HTTPError as exc:
                code = exc.status_code
                failures.append({"http_status": code, "message": f"GitHub 接口读取失败（HTTP {code}）。" if code else "GitHub 接口连接失败或超时。"})
                return None
            except GitHubDiscoveryError:
                raise
            except Exception as exc:
                failures.append({"http_status": None, "message": "GitHub 接口返回异常，未使用该次数据。", "exception_type": type(exc).__name__})
                return None

        # Full timestamp qualifier narrows the sample; the local comparison
        # below enforces the frozen caller-supplied window precisely.
        query = "topic:ai-agent created:>=" + start.replace(microsecond=0).isoformat().replace("+00:00", "Z") + " archived:false fork:false"
        data = get("/search/repositories?" + urlencode({"q": query, "sort": "stars", "order": "desc", "per_page": MAX_SEARCH_REPOS}))
        incomplete = False
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            valid_responses += 1
            incomplete = bool(data.get("incomplete_results"))
            received += len(data["items"])
            for repo in data["items"]:
                if not _product_repo(repo):
                    continue
                name = repo["full_name"]
                repos[name.lower()] = repo
                created = _time(repo.get("created_at"))
                if created and start <= created <= end:
                    fetched_at = _now()
                    leads.append(_lead(repo, event_type="repository_created", event_time=created.isoformat(), fetched_at=fetched_at))
        elif data is not None:
            failures.append({"http_status": None, "message": "GitHub 仓库搜索未返回有效列表。"})

        configured_watchlist = self.config.get("GITHUB_DISCOVERY_WATCHLIST")
        use_defaults = not isinstance(configured_watchlist, list)
        watchlist = list(DEFAULT_WATCHLIST) if use_defaults else configured_watchlist
        targets = list(dict.fromkeys([name for item in watchlist if (name := _repo_name(item))] + [repo["full_name"] for repo in repos.values()]))[:MAX_RELEASE_REPOS]
        for name in targets:
            check()
            repo = repos.get(name.lower())
            if repo is None:
                repo = get("/repos/" + name)
                if isinstance(repo, dict) and _repo_name(repo.get("full_name")):
                    received += 1
                    valid_responses += 1
                if not _product_repo(repo):
                    continue
            releases = get("/repos/" + name + "/releases?per_page=" + str(MAX_RELEASES_PER_REPO))
            if releases is None:
                continue
            if not isinstance(releases, list):
                failures.append({"http_status": None, "message": "GitHub Releases 未返回有效列表。"})
                continue
            valid_responses += 1
            received += len(releases)
            for release in releases:
                if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
                    continue
                published = _time(release.get("published_at"))
                if published and start <= published <= end:
                    leads.append(_lead(repo, event_type="release_published", event_time=published.isoformat(), fetched_at=_now(), release=release))
        check()
        if valid_responses == 0:
            status = next((item["http_status"] for item in failures if item["http_status"] is not None), None)
            if status:
                raise GitHubDiscoveryError(f"GitHub 产品来源读取失败（HTTP {status}），请稍后重试或检查已授权的访问配置。")
            raise GitHubDiscoveryError("GitHub 产品来源返回的数据格式无效，请稍后重试。" if successes else "GitHub 产品来源连接失败或超时，请稍后重试。")
        limitations = [
            "只取 topic:ai-agent 新仓库的最多 20 条样本，再核对最多 2 个明确关注或已发现产品仓库的各 5 条正式发布；不是全站新品或 release 扫描。",
            "新建仓库只证明公开仓库创建事件，不证明产品首次上线；近期 push、普通 tag、draft 和 prerelease 不计为正式发布。",
            "描述与发布说明来自维护者；本轮未读取 issue/discussion 评论，不伪造独立用户反馈或共识。",
            "公开仓库或开源许可证不代表托管或商业版免费；定价、免费额度与商业模式须另行核对。",
        ]
        if use_defaults:
            limitations.insert(1, "默认发布关注名单仅为 langgenius/dify、OpenHands/OpenHands；新建项目搜索独立执行，默认关注不代表全站 AI 产品覆盖或产品背书。")
        else:
            watched = list(dict.fromkeys(name for item in watchlist if (name := _repo_name(item))))[:MAX_RELEASE_REPOS]
            limitations.insert(1, "配置的发布关注名单：" + ("、".join(watched) if watched else "空") + "；显式列表覆盖默认名单，剩余名额仅核对已发现的相关产品仓库。")
        if incomplete:
            limitations.append("GitHub 搜索标记 incomplete_results，本次样本可能不完整。")
        if failures:
            limitations.append("部分 GitHub 请求失败，成功样本已保留；未用旧数据补足。")
        # Comparable event timestamps order the bounded sample. Repository
        # star ranking must not crowd an explicitly watched fresh release out.
        leads.sort(key=lambda lead: _time(lead["published_at"]), reverse=True)
        return {"leads": leads[:MAX_LEADS], "received_count": received, "transport": "github_rest_api", "limitations": limitations,
            "request_count": request_count, "partial": bool(failures) or incomplete, "errors": failures}
