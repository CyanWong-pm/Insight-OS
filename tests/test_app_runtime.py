from pathlib import Path
import json

import pytest

from insight_os.app.runtime import (
    get_public_settings, get_runtime_config, safe_error, write_runtime_config,
)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    user = tmp_path / "user"
    monkeypatch.setattr(Path, "home", lambda: user)
    for key in (
        "MINIMAX_API_KEY", "DEEPSEEK_API_KEY", "PRODUCTHUNT_TOKEN", "PRODUCTHUNT_ACCESS_TOKEN",
        "LAST30DAYS_REASONING_PROVIDER", "LAST30DAYS_PLANNER_MODEL", "INSIGHT_APP_DIRECT",
        "X_BEARER_TOKEN", "XAI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    project = tmp_path / "project"
    project.mkdir()
    return project, user


def test_reuses_existing_credentials_without_copy_or_public_leak(isolated):
    project, user = isolated
    old = user / ".config/insight-os/research/.env"
    old.parent.mkdir(parents=True)
    old.write_text("MINIMAX_API_KEY=private-model-key\nPRODUCTHUNT_TOKEN=private-source-key\n")
    assert get_runtime_config(project)["MINIMAX_API_KEY"] == "private-model-key"
    public = get_public_settings(project)
    assert public["source"]["configured"]
    assert public["model"]["configured"]
    assert "private-model-key" not in json.dumps(public)
    assert "private-source-key" not in json.dumps(public)
    assert not (project / ".insight/app/config/.env").exists()


def test_x_bearer_is_separate_from_xai_and_remains_write_only(isolated):
    project, user = isolated
    inherited = user / ".config/insight-os/research/.env"
    inherited.parent.mkdir(parents=True, exist_ok=True)
    inherited.write_text("XAI_API_KEY=private-xai-model-key\n")
    assert get_public_settings(project)["sources"]["x"]["configured"] is False
    public = write_runtime_config(project, {"x_bearer_token": "private-x-data-token"})
    assert public["sources"]["x"]["configured"] is True
    assert public["sources"]["x"]["provider"] == "x_official"
    assert "private-x-data-token" not in json.dumps(public)
    assert "private-xai-model-key" not in json.dumps(public)
    config = get_runtime_config(project)
    assert config["X_BEARER_TOKEN"] == "private-x-data-token"
    assert config["XAI_API_KEY"] == "private-xai-model-key"
    assert "private-x-data-token" not in safe_error("failed private-x-data-token", config)
    write_runtime_config(project, {"x_bearer_token": ""})
    assert get_runtime_config(project)["X_BEARER_TOKEN"] == "private-x-data-token"
    env = project / ".insight/app/config/.env"
    assert env.stat().st_mode & 0o777 == 0o600
    assert "XAI_API_KEY" not in env.read_text()


def test_saved_wechat_recipient_is_private_and_overrides_environment(isolated, monkeypatch):
    from insight_os.app.runtime import get_wechat_webhook, host_tool_environment
    from insight_os.research.lib.config import engine_environment
    project, _ = isolated
    base = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key="
    monkeypatch.setenv("WEWORK_WEBHOOK_URL", base + "old-recipient")
    public = write_runtime_config(project, {"wework_webhook_url": base + "new-recipient", "wechat_daily_enabled": True})
    assert public["wechat_delivery"]["enabled"] and public["wechat_delivery"]["configured"]
    assert all(secret not in json.dumps(public) for secret in ("old-recipient", "new-recipient"))
    assert get_wechat_webhook(project) == base + "new-recipient"
    assert all("WEWORK_WEBHOOK_URL" not in env for env in
               (get_runtime_config(project), host_tool_environment()[0], engine_environment()))
    assert (project / ".insight/app/config/wechat-webhook").stat().st_mode & 0o777 == 0o600


def test_settings_roundtrip_keeps_blank_secrets_and_private_mode(isolated):
    project, _ = isolated
    write_runtime_config(project, {"provider": "minimax", "api_key": "test-key", "producthunt_token": "test-ph", "reader": "产品人", "days": 3})
    public = write_runtime_config(project, {"api_key": "", "producthunt_token": "", "model": "MiniMax-M3"})
    config = get_runtime_config(project)
    assert config["MINIMAX_API_KEY"] == "test-key"
    assert config["PRODUCTHUNT_ACCESS_TOKEN"] == "test-ph"
    assert public["reader"] == "产品人"
    assert public["days"] == 3
    assert "test-key" not in json.dumps(public)
    assert (project / ".insight/app/config/.env").stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError):
        write_runtime_config(project, {"provider": "unknown"})
    with pytest.raises(ValueError):
        write_runtime_config(project, {"days": 0})


def test_runtime_rejects_data_directory_symlink_outside_project(isolated, tmp_path):
    project, _ = isolated
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / ".insight").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        write_runtime_config(project, {"reader": "产品人"})


@pytest.mark.parametrize("disabled", ["local", "none", "off"])
def test_workbench_can_disable_and_reenable_without_erasing_credentials(isolated, disabled):
    from insight_os.research.lib.llm.providers import resolve_runtime

    project, _ = isolated
    write_runtime_config(project, {"provider": "openai", "api_key": "test-key"})
    public = write_runtime_config(project, {"provider": disabled, "model": "", "api_key": ""})
    assert public["model"] == {"provider": "local", "model": "", "configured": False}
    current = get_runtime_config(project)
    assert resolve_runtime(current)[1] is None
    assert not current["codex_web_search"]
    assert write_runtime_config(project, {"reader": "工程师"})["model"] == public["model"]
    assert write_runtime_config(project, {"provider": "openai"})["model"]["configured"]


def test_error_redacts_configured_secrets_and_url_tokens():
    result = safe_error("failure private-key Bearer xyz https://a.test/?key=urlkey", {"MINIMAX_API_KEY": "private-key"})
    assert "private-key" not in result
    assert "xyz" not in result
    assert "urlkey" not in result
