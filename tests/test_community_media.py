from datetime import datetime, timezone
import json
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest

from insight_os.app import community_media as media
from insight_os.app.community_sources import sample


ITEM = {"title": "Claude Managed Agents", "url": "https://publisher.example/managed"}
TIME = "2026-12-09T10:00:00+00:00"


@pytest.mark.parametrize("title", ["", "Weaver", "AI tools", "Machine Learning", "AI agents", "--config /tmp/x"])
def test_skip_ambiguous_or_option_titles_before_any_command(monkeypatch, tmp_path, title):
    monkeypatch.setattr(media, "_run", lambda *_: pytest.fail("unsafe query"))
    assert media.youtube({"title": title}, tmp_path) == []
    assert media.digg({"title": title}, tmp_path) == []


def test_digg_uses_dated_exact_matches_not_popularity_or_lookalike_urls(monkeypatch, tmp_path):
    def story(ident, title, tldr="", **extras):
        return {"title": title, "url": "https://digg.com/ai/" + ident, "tldr": tldr, "publishedAt": TIME, **extras}

    rows = [
        story("aa", "Other Claude models", "Also mentioned Claude Managed Agents.", diggScore=10000),
        story("bb", "Announcement", "See https://publisher.example/managed-other"),
        story("cc", "Detailed review of Claude Managed Agents", "Tool comparison"),
        story("dd", "Pricing changes", "See https://publisher.example/managed?utm_source=social"),
        story("ee", ITEM["title"], url="https://digg.com.evil.example/ai/ee"),
    ]
    monkeypatch.setattr(media, "_run", lambda *_: {"results": rows})
    a, b = media.digg(ITEM, tmp_path)
    assert a == {"title": rows[2]["title"], "excerpt": "Tool comparison", "kind": "article",
                 "published_at": TIME, "url": rows[2]["url"]}
    assert b["url"] == rows[3]["url"]


def test_repo_needs_full_name_and_video_time_is_only_for_filtering(monkeypatch, tmp_path):
    item = {"title": "org/AgentViz", "url": "https://github.com/org/AgentViz"}
    def video(ident, desc):
        return {"id": ident, "title": "A review of AgentViz", "description": desc, "channel": "Review",
                "url": "https://elsewhere.example/", "timestamp": int(datetime.fromisoformat(TIME).timestamp())}

    videos = [video("aBcd12345_0", "org/AgentViz-Plus"), video("aBcd12345_1", "org/agentviz in practice"),
              video("aBcd12345_2", "https://fake.example/org/AgentViz"), video("invalid", item["title"]),
              video("aBcd12345_4", "otherorg/AgentViz")]
    monkeypatch.setattr(media, "_run", lambda *_: {"entries": videos})
    hit, = media.youtube(item, tmp_path)
    assert hit["url"] == "https://www.youtube.com/watch?v=aBcd12345_1"
    assert hit["approximate"] and hit["author"] == "Review" and hit["kind"] == "video"
    assert "published_at" not in sample(hit, "YouTube", datetime(2026, 12, 14, tzinfo=timezone.utc))
    assert sample(hit, "YouTube", datetime(2027, 1, 15, tzinfo=timezone.utc)) is None


@pytest.mark.parametrize("proxy", ["http://localhost:3128", "http://alice:key@localhost:3128", "https://other.example:80"])
def test_fixed_commands_use_only_public_query_and_credential_free_environment(monkeypatch, tmp_path, proxy):
    monkeypatch.setenv("SOME_API_KEY", "private")
    monkeypatch.setattr(media, "host_proxy_environment", lambda: {"HTTPS_PROXY": proxy, "ALL_PROXY": "private"})
    (tmp_path / "bin").mkdir()
    calls = []
    for tool in ("yt-dlp", "digg-pp-cli"):
        binary = tmp_path / "bin" / tool
        binary.touch(mode=0o700)
    def run(args, **kwargs):
        calls.append(args)
        env = kwargs["env"]
        assert not kwargs.get("shell") and kwargs["timeout"] <= 10
        assert env["HOME"] == "/dev/null" and "private" not in env.values()
        assert env.get("HTTPS_PROXY") == (proxy if proxy == "http://localhost:3128" else None)
        return subprocess.CompletedProcess(args, 0, json.dumps({"entries": [], "results": []}).encode())
    monkeypatch.setattr(subprocess, "run", run)
    title = "Interesting Research & sp=ignored --config /tmp/private"
    assert media.youtube({"title": title}, tmp_path) == []
    assert media.digg({"title": title}, tmp_path) == []
    youtube, digg = calls
    assert youtube[0] == str(tmp_path / "bin" / "yt-dlp")
    assert {"--ignore-config", "--no-cookies", "--no-plugin-dirs", "--skip-download",
            "--flat-playlist", "--no-cache-dir", "--playlist-end"} <= set(youtube)
    assert parse_qs(urlsplit(youtube[-1]).query) == {"search_query": [title], "sp": ["CAISAhAB"]}
    assert digg[-2:] == ["--", title] and "--limit" in digg


def test_missing_failed_and_malformed_tools_distinguished_from_zero_matches(monkeypatch, tmp_path):
    monkeypatch.setattr(media, "_TOOLS", tmp_path)
    monkeypatch.setattr(media.shutil, "which", lambda _: None)
    with pytest.raises(FileNotFoundError):
        media.digg(ITEM, tmp_path)
    monkeypatch.setattr(media.shutil, "which", lambda _: "/usr/bin/digg-pp-cli")
    for code, output in [(5, b"{}"), (0, b'{"meta":{"error":"timed out"},"results":[]}'), (0, b'{"results":null}')]:
        monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, code, output))
        with pytest.raises((RuntimeError, ValueError)):
            media.digg(ITEM, tmp_path)
