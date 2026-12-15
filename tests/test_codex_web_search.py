import io
import json
import os
import sys

from insight_os.app import codex_web_search as search
from insight_os.app import runtime


def transcript(rows, *, searched=True, completion="turn.completed"):
    events = []
    if searched:
        events.append({"type": "item.completed", "item": {"type": "web_search", "query": "demo"}})
    events.append({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps({"results": rows})}})
    events.append({"type": completion})
    return "\n".join(json.dumps(event) for event in events)


def test_requires_completed_search_and_original_public_links():
    rows = [{"title": "Release", "snippet": "Official notes", "url": url} for url in (
        "https://news.example.com/release", "https://news.example.com/release#top",
        "https://example.com.evil.invalid/fake", "http://127.0.0.1/private", "data:text/html,skip")]
    result = search._read_run(io.StringIO(transcript(rows)), ("example.com",), 3)
    assert result["status"] == "ok"
    assert result["results"] == [rows[0]]
    ungrounded = search._read_run(io.StringIO(transcript(rows, searched=False)), (), 3)
    assert ungrounded["status"] == "failed"
    incomplete = search._read_run(io.StringIO(transcript(rows, completion="turn.started")), (), 3)
    assert incomplete["status"] == "failed"
    assert search._read_run(io.StringIO(transcript([])), (), 3)["status"] == "empty"


def test_cli_forces_live_search_and_distinguishes_failures(tmp_path, monkeypatch):
    binary = tmp_path / "codex"
    result = {"title": "Verified site", "url": "https://example.com/posts/example", "snippet": "Candidate only"}
    binary.write_text(f"""#!{sys.executable}
import json, os, pathlib, sys, time
args = sys.argv
assert 'web_search="live"' in args and args[args.index('--sandbox')+1] == 'read-only'
assert '--ignore-user-config' in args and '--ephemeral' in args and args[-1] == '-'
assert os.environ['NO_PROXY'] == 'localhost' and os.environ['HTTPS_PROXY'] == 'http://original.invalid'
schema = json.loads(pathlib.Path(args[args.index('--output-schema')+1]).read_text())
assert schema["properties"]["results"]["items"]["required"] == ["title","url","snippet"]
query = json.loads(sys.stdin.read().splitlines()[-1])['query']
if query == 'slow':
    time.sleep(5)
if query == 'no-auth':
    print('401 Unauthorized; non-public diagnostic info',file=sys.stderr)
    sys.exit(1)
print({transcript([result])!r})
""", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv("INSIGHT_CODEX_BIN", str(binary))
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(runtime, "_PROXIES", {"HTTPS_PROXY": "http://original.invalid", "NO_PROXY": "localhost"})
    response = search.search_web("example", allowed_domains=("example.com",))
    assert response["provider"] == "codex_live" and response["status"] == "ok"
    assert response["search_count"] == 1 and response["results"] == [result]
    assert response["searched_at"]
    auth = search.search_web("no-auth")
    assert auth["status"] == "failed" and "登录" in auth["error"] and "non-public" not in auth["error"]
    timeout = search.search_web("slow", timeout=0.3)
    assert timeout["status"] == "failed" and "超时" in timeout["error"]


def test_codex_child_restores_host_environment_after_direct_mode(tmp_path, monkeypatch):
    inherited = {"https_proxy": "http://user-proxy.invalid:8181", "NO_PROXY": "localhost"}
    monkeypatch.setattr(runtime, "_PROXIES", inherited)
    monkeypatch.setattr(runtime, "_HOST_PATHS", {"TMPDIR": str(tmp_path)})
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("TMPDIR", "/tmp/app-private")
    monkeypatch.setenv("XDG_CONFIG_HOME", "/tmp/app-private/xdg")
    env, _ = runtime.host_tool_environment()
    assert env["https_proxy"] == inherited["https_proxy"]
    assert env["NO_PROXY"] == "localhost" and env["TMPDIR"] == str(tmp_path)
    assert "XDG_CONFIG_HOME" not in env
    assert os.environ["NO_PROXY"] == "*" and os.environ["TMPDIR"] == "/tmp/app-private"


def test_launchd_with_blank_proxy_entries_uses_macos_settings(monkeypatch):
    monkeypatch.setattr(runtime, "_PROXIES", {"HTTP_PROXY": "", "https_proxy": ""})
    system = {"HTTPS_PROXY": "http://system-proxy.invalid:8181", "NO_PROXY": "localhost"}
    monkeypatch.setattr(runtime, "_macos_proxy_environment", lambda: system.copy())
    assert runtime.host_proxy_environment() == system
    monkeypatch.setattr(runtime, "_PROXIES", {"no_proxy": "*"})
    assert runtime.host_proxy_environment() == {"HTTPS_PROXY": system["HTTPS_PROXY"], "no_proxy": "*"}


def test_product_discovery_requires_product_identity_and_keeps_completed_search_on_timeout():
    lead = {"title": "Example release", "url": "https://example.org/news/launch", "snippet": "A source clue",
            "product_name": "Example AI", "product_url": "https://example.org/"}
    invalid = {**lead, "url":"https://example.org/news/unrelated", "product_url":"http://127.0.0.1/"}
    result = search._read_run(io.StringIO(transcript([lead, invalid])), (), 2, product_events=True)
    assert result["results"] == [lead]
    progress = search._timeout_progress(io.StringIO(transcript([lead], completion="turn.started").splitlines()[0]))
    assert progress == {"timeout_stage": "web_search", "search_count": 1}
