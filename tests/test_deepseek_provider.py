from pathlib import Path
from unittest.mock import patch

import pytest

from insight_os.app.runtime import get_public_settings, get_runtime_config, write_runtime_config
from insight_os.research.lib.llm.providers import resolve_runtime


def test_deepseek_resolves_selected_flash_model_and_json_transport():
    runtime, client = resolve_runtime({"LAST30DAYS_REASONING_PROVIDER": "deepseek", "LAST30DAYS_PLANNER_MODEL": "deepseek-flash", "DEEPSEEK_API_KEY": "test-only-key"})
    assert runtime.provider == "deepseek"
    assert runtime.model == "deepseek-flash"
    assert client is not None
    assert client.name == "deepseek"
    with patch("insight_os.research.lib.llm.providers._post_json", return_value={"choices": [{"message": {"content": '{"status":"ok"}'}}]}) as post:
        assert client.generate_json(runtime.model, "Output JSON with status ok") == {"status": "ok"}
    assert post.call_args.args[0] == "https://api.deepseek.com/chat/completions"
    payload = post.call_args.args[1]
    assert payload["model"] == "deepseek-flash"
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["max_tokens"] == 8192
    assert payload["response_format"] == {"type": "json_object"}
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer test-only-key"


def test_deepseek_invalid_json_is_rejected_instead_of_accepted_as_connected():
    _, client = resolve_runtime({"provider": "deepseek", "DEEPSEEK_API_KEY": "test-only-key"})
    assert client is not None
    with patch("insight_os.research.lib.llm.providers._post_json", return_value={"choices": [{"message": {"content": '{"ok":invalid}'}}]}):
        with pytest.raises(ValueError):
            client.generate_json("deepseek-flash", "Return JSON")


def test_project_deepseek_config_overrides_existing_minimax_without_secret_leak(tmp_path, monkeypatch):
    user = tmp_path / "user"
    monkeypatch.setattr(Path, "home", lambda: user)
    for key in ("DEEPSEEK_API_KEY", "LAST30DAYS_REASONING_PROVIDER", "LAST30DAYS_PLANNER_MODEL"):
        monkeypatch.delenv(key, raising=False)
    old = user / ".config/insight-os/research/.env"
    old.parent.mkdir(parents=True)
    old.write_text("MINIMAX_API_KEY=old-key\nLAST30DAYS_REASONING_PROVIDER=minimax\n")
    project = tmp_path / "project"
    config_file = project / ".insight/app/config/.env"
    config_file.parent.mkdir(parents=True)
    config_file.write_text("LAST30DAYS_REASONING_PROVIDER=deepseek\nLAST30DAYS_PLANNER_MODEL=deepseek-flash\nDEEPSEEK_API_KEY=project-secret\n")
    config = get_runtime_config(project)
    assert config["provider"] == "deepseek"
    assert config["model"] == "deepseek-flash"
    assert config["DEEPSEEK_API_KEY"] == "project-secret"
    public = get_public_settings(project)
    assert public["model"] == {"provider": "deepseek", "model": "deepseek-flash", "configured": True}
    assert "project-secret" not in str(public)
    assert write_runtime_config(project, {"provider": "deepseek", "model": "deepseek-flash", "api_key": ""})["model"]["configured"]
    assert get_runtime_config(project)["DEEPSEEK_API_KEY"] == "project-secret"


def test_app_runtime_rejects_unsupported_explicit_provider(tmp_path):
    with patch("insight_os.app.runtime._env_file", return_value={
        "LAST30DAYS_REASONING_PROVIDER": "unsupported", "DEEPSEEK_API_KEY": "test-only-key",
    }), patch.dict("os.environ", {}, clear=True):
        with pytest.raises(ValueError, match="不支持的模型服务商"):
            get_runtime_config(tmp_path)


@pytest.mark.parametrize("provider", ["local", "off", "none"])
def test_app_runtime_explicit_disable_wins_over_model_key(tmp_path, provider):
    with patch("insight_os.app.runtime._env_file", return_value={
        "LAST30DAYS_REASONING_PROVIDER": provider, "DEEPSEEK_API_KEY": "test-only-key",
    }), patch.dict("os.environ", {}, clear=True):
        config = get_runtime_config(tmp_path)
    assert config["provider"] == "local" and config["model"] == ""
    assert resolve_runtime(config)[1] is None


def test_app_runtime_normalizes_explicit_deepseek_provider(tmp_path):
    with patch("insight_os.app.runtime._env_file", return_value={
        "LAST30DAYS_REASONING_PROVIDER": " DeepSeek ", "DEEPSEEK_API_KEY": "test-only-key",
    }), patch.dict("os.environ", {}, clear=True):
        config = get_runtime_config(tmp_path)
    assert config["provider"] == "deepseek"
    assert config["model"] == "deepseek-flash"


def test_app_runtime_implicit_provider_preserves_minimax_preference(tmp_path):
    with patch("insight_os.app.runtime._env_file", return_value={
        "MINIMAX_API_KEY": "test-minimax-key", "DEEPSEEK_API_KEY": "test-deepseek-key",
    }), patch.dict("os.environ", {}, clear=True):
        config = get_runtime_config(tmp_path)
    assert config["provider"] == "minimax"
    assert config["model"] == "MiniMax-M3"
