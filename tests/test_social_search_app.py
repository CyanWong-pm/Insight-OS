"""Workbench boundary checks for platform credentials and truthful search status."""
from pathlib import Path

from fastapi.testclient import TestClient

from insight_os.app import api, runtime
from insight_os.app.social_search import run_search
from insight_os.research.lib.cn.douyin import DouyinSource
from insight_os.research.lib.cn.xiaohongshu import XiaohongshuSource
from insight_os.research.lib.source_adapter import raw_items_to_result


def test_search_public_projection(monkeypatch):
    def search(self, query, *, api_base, mcp_token):
        assert (query.topic, query.limit, api_base, mcp_token) == ("试用", 5, "http://localhost:18060", "private-bearer")
        return raw_items_to_result(
            source="xiaohongshu", module_path=__file__, status="partial", error="一项详情未读到",
            raw_items=[{"id": "abc", "title": "笔记", "desc": "正文", "content_kind": "detail",
                        "author_name": "作者", "credential": "private-field",
                        "url": "https://www.xiaohongshu.com/explore/abc?xsec_token=private-note-token"}])
    monkeypatch.setattr(XiaohongshuSource, "search_configured", search)
    response = run_search("xiaohongshu", "试用", {"XIAOHONGSHU_API_BASE": "http://localhost:18060",
                                                 "XIAOHONGSHU_MCP_TOKEN": "private-bearer"})
    assert response["status"] == "partial" and response["message"]
    assert response["items"] == [{"title": "笔记", "summary": "正文", "url": "https://www.xiaohongshu.com/explore/abc",
                                  "kind": "detail", "author": "作者", "published_at": None}]
    assert "private" not in repr(response)


def test_paid_search_requires_confirmation_and_correct_key(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "prepare_runtime", lambda root: tmp_path / "data")
    monkeypatch.setattr(api, "get_runtime_config", lambda root: {"DOUYIN_API_KEY": "wrong-issuer"})
    sources = []
    def search(self, query, *, api_key):
        sources.append(api_key)
        return raw_items_to_result(source="douyin", raw_items=[], module_path=__file__,
                                   status="not_configured", error="请配置 TikHub 密钥。")
    monkeypatch.setattr(DouyinSource, "search_configured", search)
    with TestClient(api.create_app(tmp_path, start_worker=False), base_url="http://127.0.0.1") as client:
        request = {"channel": "douyin_tikhub", "query": "测试"}
        assert client.post("/api/social/search", json=request).status_code == 422
        assert not sources
        response = client.post("/api/social/search", json={**request, "allow_paid": True})
        assert response.json()["status"] == "not_configured" and sources == [""]
        assert response.headers["cache-control"] == "no-store"
        assert client.post("/api/social/search", json={**request, "query":"   "}).status_code == 422
        assert client.post("/api/social/douyin/login", headers={"origin": "https://example.org"}).status_code == 403


def test_tikhub_write_only_and_mcp_token_origin(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    for key in ("TIKHUB_API_KEY", "XIAOHONGSHU_MCP_TOKEN", "XIAOHONGSHU_API_BASE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(runtime, "_connection_mode", lambda direct: None)
    personal = fake_home / ".config/insight-os/research/.env"
    personal.parent.mkdir(parents=True)
    personal.write_text("XIAOHONGSHU_API_BASE=https://first.example\nXIAOHONGSHU_MCP_TOKEN=first-secret\n")
    root = tmp_path / "project"
    _, env, _ = runtime._paths(root)
    env.parent.mkdir(parents=True)
    env.write_text("XIAOHONGSHU_API_BASE=http://127.0.0.1:18060\nWECHAT_API_KEY=other-source\n")
    public = runtime.write_runtime_config(root, {"tikhub_api_key":"tikhub-secret"})
    assert public["sources"]["douyin"]["configured"]
    assert all(s not in repr(public) for s in ("tikhub-secret","first-secret"))
    config = runtime.get_runtime_config(root)
    assert config["TIKHUB_API_KEY"] == "tikhub-secret" and not config.get("XIAOHONGSHU_MCP_TOKEN")
    assert "WECHAT_API_KEY=other-source" in env.read_text()
