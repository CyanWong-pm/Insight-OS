"""Optional batch-scoped reader for public repository data via an existing gh login."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from threading import Lock

from .github_discovery import _repo_name
from .runtime import host_tool_environment

_ROUTE = re.compile(
    r"https://api\.github\.com/repos/([^/?#]+/[^/?#]+)"
    r"(/commits\?per_page=1|/(?:readme|contents)\?ref=[0-9a-f]{40}|/issues\?state=open&per_page=3)?"
)
# Strip account-dependent fields (permissions, etc.) inside the CLI, before
# returning even public metadata to the app. Never request a token from gh.
_METADATA = ('select(.private == false and .visibility == "public") | '
             '{full_name, private, visibility, language, license, archived, homepage}')


def _environment():
    host, _ = host_tool_environment()
    env = {k: host[k] for k in ("HOME", "GH_CONFIG_DIR", "XDG_CONFIG_HOME", "TMPDIR") if host.get(k)}
    env.update(PATH=os.defpath, GH_NO_UPDATE_NOTIFIER="1", GH_NO_EXTENSION_UPDATE_NOTIFIER="1",
               GH_PROMPT_DISABLED="1", NO_COLOR="1")
    # Keep only a local system proxy without credentials, as in community_media.
    proxy = host.get("HTTPS_PROXY") or host.get("https_proxy") or host.get("ALL_PROXY") or host.get("all_proxy") or ""
    if re.fullmatch(r"https?://(?:127\.0\.0\.1|localhost|\[::1\]):[0-9]{1,5}/?", proxy):
        env["HTTPS_PROXY"] = proxy
    return env


class PublicGitHub:
    """One instance per collection run. Absence of gh or a login is non-fatal to callers."""

    def __init__(self):
        self._cli = shutil.which("gh", path="/opt/homebrew/bin:/usr/local/bin:" + os.defpath)
        self._metadata: dict[str, bytes] = {}
        self._lock = Lock()

    def _get(self, path: str, *, metadata: bool = False) -> bytes:
        if not self._cli:
            raise OSError("未找到可用的 GitHub CLI 登录")
        args = [self._cli, "api", "--hostname", "github.com", "--method", "GET", path]
        if metadata:
            args.extend(["--jq", _METADATA])
        try:
            result = subprocess.run(args, cwd="/", env=_environment(), timeout=8, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise OSError("GitHub CLI 请求超时") from None
        if result.returncode:
            if result.returncode == 4:
                self._cli = None
            raise OSError("GitHub CLI 请求未完成")
        if not result.stdout.strip() or len(result.stdout) > 3_500_000:
            raise ValueError("GitHub 未返回可用的公开资料")
        return result.stdout

    def read_public_api(self, url: str) -> bytes:
        match = _ROUTE.fullmatch(url) if isinstance(url, str) else None
        if not match or not _repo_name(match[1]):
            raise ValueError("不支持此 GitHub 查询")
        repo, suffix = match.groups()
        path = "/repos/" + repo
        key = repo.lower()
        with self._lock:
            if key not in self._metadata:
                raw = self._get(path, metadata=True)
                record = json.loads(raw)
                if (not isinstance(record, dict) or record.get("private") is not False
                        or record.get("visibility", "public") != "public"
                        or _repo_name(record.get("full_name")).lower() != key):
                    raise ValueError("无法确认当前公开仓库的身份")
                self._metadata[key] = raw
            if not suffix:
                return self._metadata[key]
        return self._get(path + suffix)
