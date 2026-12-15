from concurrent.futures import ThreadPoolExecutor
import json
import subprocess

import pytest

from insight_os.app import public_github as github

BASE = "https://api.github.com/repos/example/Paper-Reader"
SHA = "a1" * 20
META = {"private": False, "visibility": "public", "full_name": "Example/paper-reader"}
CLI = "/usr/local/bin/gh"


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(github.shutil, "which", lambda *a, **kw: CLI)
    monkeypatch.setattr(github, "host_tool_environment", lambda: ({
        "HOME": "/home/test", "XDG_CONFIG_HOME": "/home/test/.config", "TMPDIR": "/tmp",
        "GH_TOKEN": "never-send", "GITHUB_TOKEN": "never-send", "MINIMAX_API_KEY": "never-send",
        "GH_DEBUG": "never-send", "GH_HOST": "example.com", "GH_REPO": "other/proj",
        "WEWORK_WEBHOOK_URL": "never-send", "HTTPS_PROXY": "http://127.0.0.1:8080",
    }, "/tmp"))
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        body = json.dumps(META).encode() if "--jq" in args else b"[]"
        return subprocess.CompletedProcess(args, 0, stdout=body)
    monkeypatch.setattr(github.subprocess, "run", run)
    return calls


def test_fixed_read_routes_share_one_public_identity_gate_per_run(offline):
    session = github.PublicGitHub()
    suffixes = ["/commits?per_page=1", "/readme?ref=" + SHA, "/contents?ref=" + SHA,
                "/issues?state=open&per_page=3"]
    for suffix in suffixes:
        assert session.read_public_api(BASE + suffix) == b"[]"
    assert json.loads(session.read_public_api(BASE.lower())) == META
    assert len(offline) == 5
    for (args, kwargs), suffix in zip(offline, ["", *suffixes]):
        assert args[:7] == [CLI, "api", "--hostname", "github.com", "--method", "GET",
                            "/repos/example/Paper-Reader" + suffix]
        if not suffix:
            assert args[7] == "--jq" and ".private == false" in args[8]
        else:
            assert len(args) == 7
        assert kwargs["cwd"] == "/" and kwargs["timeout"] <= 10
        assert kwargs["stdin"] == kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["stdout"] == subprocess.PIPE
        env = kwargs["env"]
        assert "never-send" not in repr(env)
        assert "GH_HOST" not in env and "GH_REPO" not in env
        assert env["XDG_CONFIG_HOME"] == "/home/test/.config" and env["GH_PROMPT_DISABLED"] == "1"
        assert env["HTTPS_PROXY"] == "http://127.0.0.1:8080"
    assert json.loads(github.PublicGitHub().read_public_api(BASE)) == META
    assert len(offline) == 6


def test_concurrent_readers_share_metadata(offline):
    session = github.PublicGitHub()
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert all(list(pool.map(session.read_public_api, [BASE] * 8)))
    assert len(offline) == 1


@pytest.mark.parametrize("url", [
    "http://api.github.com/repos/example/reader", "https://api.github.com.evil/repos/example/reader",
    "https://api.github.com@evil.test/repos/example/reader", "https://api.github.com/user/repos",
    "https://api.github.com/repos/example/..", "https://api.github.com/repos/example/a%2fb",
    "https://api.github.com/repos/{owner}/{repo}", BASE + "/topics", BASE + "/issues",
    BASE + "/commits?per_page=1&extra=x", BASE + "/issues?state=open&per_page=3#private",
    BASE + "/contents/secrets?ref=" + SHA, BASE + "/readme?ref=main", BASE + "/readme?ref=" + SHA + "\n",
    BASE + "/contents?ref=" + "0" * 41, BASE + "?token=x", BASE + "/releases", None,
])
def test_no_gh_on_other_hosts_routes_or_queries(url, offline):
    with pytest.raises(ValueError):
        github.PublicGitHub().read_public_api(url)
    assert not offline


@pytest.mark.parametrize("record", [dict(META, private=True), dict(META, private=0), dict(META, visibility="internal"),
                                    dict(META, full_name="OTHER/example"), {"full_name": "example/Paper-Reader"},
                                    {"private": False}, None, []])
def test_private_unverified_or_mismatched_metadata_stops_at_repo(monkeypatch, offline, record):
    def run(args, **kwargs):
        offline.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(record).encode())
    monkeypatch.setattr(github.subprocess, "run", run)
    with pytest.raises(ValueError):
        github.PublicGitHub().read_public_api(BASE + "/issues?state=open&per_page=3")
    assert len(offline) == 1 and offline[0][6] == "/repos/example/Paper-Reader"


def test_missing_cli_or_expired_login_stays_non_interactive(monkeypatch, offline):
    session = github.PublicGitHub()
    monkeypatch.setattr(github.shutil, "which", lambda *a, **kw: None)
    with pytest.raises(OSError):
        github.PublicGitHub().read_public_api(BASE)
    assert not offline
    def denied(args, **kwargs):
        offline.append(args)
        return subprocess.CompletedProcess(args, 4, stdout=b"private-data", stderr=b"private-data")
    monkeypatch.setattr(github.subprocess, "run", denied)
    for _ in range(2):
        with pytest.raises(OSError) as err:
            session.read_public_api(BASE)
        assert "private-data" not in str(err.value)
    assert len(offline) == 1


def test_timeout_and_invalid_response_allow_outer_fallback(monkeypatch, offline):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("private-data", 8)
    monkeypatch.setattr(github.subprocess, "run", timeout)
    with pytest.raises(OSError) as err:
        github.PublicGitHub().read_public_api(BASE)
    assert "private-data" not in str(err.value)
    for data in (b"", b"invalid", b"0" * 3_500_001):
        monkeypatch.setattr(github.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout=data))
        with pytest.raises(ValueError):
            github.PublicGitHub().read_public_api(BASE)


def test_proxy_credentials_and_debug_paths_not_inherited(monkeypatch):
    monkeypatch.setattr(github, "host_tool_environment", lambda: ({
        "HTTPS_PROXY": "http://name:never-send@localhost:3128", "GH_DEBUG": "api",
        "PATH": "/unsafe", "CUSTOM_PROXY": "never-send",
    }, "/tmp"))
    env = github._environment()
    assert "never-send" not in repr(env) and "GH_DEBUG" not in env and "/unsafe" not in repr(env)
