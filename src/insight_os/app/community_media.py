"""Keyless, metadata-only references to one public board entry."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlencode

from . import community_sources as sources
from .daily_sources import _date
from .runtime import host_proxy_environment

_TOOLS = Path(__file__).resolve().parents[3]
_GENERIC = set("a an and the with for new open source to of how in ai ml llm llms gpt tools tool models model "
               "agent agents agentic machine learning language large code coding assistant search workflow "
               "platform video deep research technology best introducing launch release update "
               "development programming applications automation".split())
_REPO = re.compile(r"[\w.-]+/[\w.-]+", re.ASCII)
_LINK = re.compile(r'https?://[^\s<>()"]+', re.I)


def _run(name, data_dir, *args):
    paths = (data_dir / "bin", _TOOLS / ".insight/app/bin", _TOOLS / ".venv/bin")
    executable = next((str(folder / name) for folder in paths if os.access(folder / name, os.X_OK)), None)
    executable = executable or shutil.which(name)
    if not executable:
        raise FileNotFoundError(name)
    # No inherited tokens, project config, browser sessions or plugin directories.
    env = {"HOME": "/dev/null", "PATH": os.defpath, "LANG": "en_US.UTF-8",
           "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    proxies = {k.lower(): v for k, v in host_proxy_environment().items()}
    proxy = proxies.get("https_proxy") or proxies.get("all_proxy") or ""
    if re.fullmatch(r"https?://(?:127\.0\.0\.1|localhost|\[::1\]):\d{1,5}/?", proxy):
        env["HTTPS_PROXY"] = proxy
    result = subprocess.run([os.path.abspath(executable), *args], env=env, cwd="/", timeout=9,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode or len(result.stdout) > 1_000_000:
        raise RuntimeError(f"{name} 检索未完成")
    payload = json.loads(result.stdout)
    if (not isinstance(payload, dict) or payload.get("error") or not isinstance(payload.get("meta", {}), dict)
            or payload.get("meta", {}).get("error")):
        raise ValueError(f"{name} 未返回可用的公开检索结果")
    return payload


def search_term(item):
    title = " ".join(str(item.get("title") or "").split())
    if not title or title.startswith("-") or "\0" in title:
        return ""
    words = re.findall(r"\w+", title.casefold())
    if _REPO.fullmatch(title):
        return title if 7 <= len(title) <= 120 and set(words) - _GENERIC else ""
    if len("".join(words)) < 9 or not any(len(w) >= 4 and w not in _GENERIC for w in words):
        return ""
    # The search term may be shortened to the CLI limit, the identity check never is.
    return title[:120]


def _matches(item, title, excerpt):
    original = " ".join(item["title"].split())
    keys = {sources._key(item.get("url"))}
    launch = sources._key(item.get("source_url"))
    if launch.startswith(("producthunt.com/posts/", "producthunt.com/products/")):
        keys.add(launch)
    keys.discard("")
    text = f"{title} {excerpt}"
    if any(sources._key(link.rstrip(".,;")) in keys for link in _LINK.findall(text)):
        return True
    # Don't match a repository name in some other site's path, a shorter
    # substring of a fork's name, or words accidentally joined across fields.
    pattern = re.compile(r"(?<![\w./-])" + re.escape(original) + r"(?![\w/-]|\.\w)", re.I)
    # Descriptions may mention unrelated products in passing. Accept a full
    # owner/repo there, but require other names in the headline itself.
    fields = (title, excerpt) if _REPO.fullmatch(original) else (title,)
    return any(pattern.search(_LINK.sub(" ", field)) for field in fields)


def _text(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def digg(item: dict, data_dir: Path) -> list[dict]:
    topic = search_term(item)
    if not topic:
        return []
    result = _run("digg-pp-cli", data_dir, "search", "--data-source", "live", "--no-input", "--no-cache",
                  "--json", "--timeout", "6s", "--since", "30d", "--limit", "5", "--", topic)
    if not isinstance(result.get("results"), list):
        raise ValueError("Digg 未返回文章列表")
    rows = {}
    for story in result["results"][:5]:
        if not isinstance(story, dict):
            continue
        url = _text(story.get("url"))
        if not re.fullmatch(r"https://(?:www\.)?(?:digg\.com|di\.gg)/[a-z-]+/[\w-]+/?", url):
            continue
        stamp = _date(story.get("publishedAt"))
        title, excerpt = _text(story.get("title")), _text(story.get("tldr"))
        if title and stamp and _matches(item, title, excerpt):
            rows[url] = {"kind": "article", "title": title, "excerpt": excerpt, "url": url,
                         "published_at": stamp.isoformat()}
    return list(rows.values())[:3]


def youtube(item: dict, data_dir: Path) -> list[dict]:
    topic = search_term(item)
    if not topic:
        return []
    # New yt-dlp uses YouTube search URLs in place of ytsearchdate. Request
    # date ordering and video results only. We never open a video or channel.
    url = "https://www.youtube.com/results?" + urlencode({"search_query": topic, "sp": "CAISAhAB"})
    result = _run("yt-dlp", data_dir, "--ignore-config", "--no-plugin-dirs", "--no-cookies", "--no-cache-dir",
                  "--skip-download", "--flat-playlist", "--no-playlist", "--extractor-retries", "0", "--retries", "0",
                  "--socket-timeout", "5", "--extractor-args", "youtubetab:approximate_date",
                  "--dump-single-json", "--playlist-end", "5", "--", url)
    if not isinstance(result.get("entries"), list):
        raise ValueError("YouTube 未返回视频列表")
    rows = {}
    for video in result["entries"][:5]:
        if not isinstance(video, dict) or video.get("live_status") in {"is_live", "is_upcoming"}:
            continue
        ident = _text(video.get("id"))
        if not re.fullmatch(r"[\w-]{11}", ident, re.ASCII):
            continue
        stamp = sources._stamp(video.get("timestamp"))
        title, excerpt = _text(video.get("title")), _text(video.get("description"))
        if title and stamp and _matches(item, title, excerpt):
            rows[ident] = {"kind": "video", "title": title, "excerpt": excerpt,
                           "url": "https://www.youtube.com/watch?v=" + ident,
                           "author": _text(video.get("channel") or video.get("uploader")),
                           "published_at": stamp, "approximate": True}
    return list(rows.values())[:3]
