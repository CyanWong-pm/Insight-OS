"""Project-local runtime and write-only credential configuration for the app."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

_LOCK = threading.RLock()
_PROXIES = {k: v for k, v in os.environ.items() if k.lower().endswith("_proxy")}
_HOST_PATH_KEYS = ("TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")
_HOST_PATHS = {key: os.environ[key] for key in _HOST_PATH_KEYS if key in os.environ}
_HOST_TEMP_DIR = tempfile.gettempdir()
_SECRET_KEYS = (
    "PRODUCTHUNT_ACCESS_TOKEN", "PRODUCTHUNT_TOKEN", "OPENAI_API_KEY",
    "XAI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "MINIMAX_API_KEY",
    "DEEPSEEK_API_KEY",
    "SCRAPECREATORS_API_KEY", "SCRAPE_CREATORS_API_KEY",
    "X_BEARER_TOKEN", "TIKHUB_API_KEY", "XIAOHONGSHU_MCP_TOKEN",
)
_CONFIG_KEYS = _SECRET_KEYS + (
    "LAST30DAYS_REASONING_PROVIDER", "LAST30DAYS_PLANNER_MODEL", "MINIMAX_API_BASE", "XIAOHONGSHU_API_BASE",
)
_PROVIDERS = {
    "minimax": ("MINIMAX_API_KEY", "MiniMax-M3"),
    "openai": ("OPENAI_API_KEY", "gpt-5.4-nano"),
    "gemini": ("GOOGLE_API_KEY", "gemini-3.1-flash-lite"),
    "xai": ("XAI_API_KEY", "grok-4-1-fast"),
    "openrouter": ("OPENROUTER_API_KEY", "google/gemini-3.1-flash-lite-preview"),
    "deepseek": ("DEEPSEEK_API_KEY", "deepseek-flash"),
}
DEFAULT_READER = "AI 产品人、创业者和业务负责人"


def _provider_name(value: str) -> str:
    name = value.strip().lower()
    return "local" if name in {"off", "none", "local"} else name


def _macos_proxy_environment() -> dict[str, str]:
    if sys.platform != "darwin":
        return {}
    # urllib's macOS backend reads SystemConfiguration, independently of the
    # application process's current NO_PROXY and environment.
    try:
        from _scproxy import _get_proxies, _get_proxy_settings
        proxies = _get_proxies() or {}
        settings = _get_proxy_settings() or {}
    except (ImportError, OSError):
        return {}
    env = {protocol.upper() + "_PROXY": proxies[protocol]
           for protocol in ("http", "https") if proxies.get(protocol)}
    if proxies.get("socks"):
        env["ALL_PROXY"] = proxies["socks"].replace("socks://", "socks5h://", 1)
    if env and settings.get("exceptions"):
        env["NO_PROXY"] = ",".join(settings["exceptions"])
    return env


def host_proxy_environment() -> dict[str, str]:
    """Effective shell/launchd proxy settings for explicitly host-routed calls."""
    inherited = {k: v for k, v in _PROXIES.items() if v and v.strip()}
    if any(k.lower() in {"http_proxy", "https_proxy", "all_proxy"} for k in inherited):
        return inherited
    system = _macos_proxy_environment()
    # An explicit caller bypass still wins over the system's exception list.
    if any(k.lower() == "no_proxy" for k in inherited):
        system.pop("NO_PROXY", None)
    return {**system, **inherited}


def host_tool_environment() -> tuple[dict[str, str], str]:
    """Recreate the host network and user paths for a separate Codex process."""
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy") and k not in _HOST_PATH_KEYS}
    env.update(_HOST_PATHS)
    env.pop("WEWORK_WEBHOOK_URL", None)
    env.update(host_proxy_environment())
    return env, _HOST_TEMP_DIR


def _paths(project_root: Path) -> tuple[Path, Path, Path]:
    root = Path(project_root).resolve()
    data = (root / ".insight" / "app").resolve()
    if not data.is_relative_to(root):
        raise ValueError("应用目录必须位于项目内")
    return data, data / "config" / ".env", data / "config" / "settings.json"


def _env_file(path: Path) -> dict[str, str]:
    return _read_env_keys(path, _CONFIG_KEYS)


def _read_env_keys(path: Path, keys: tuple[str, ...]) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if not sep or key.strip() not in keys:
            continue
        value = value.strip()
        if value.startswith('"') and value.endswith('"'):
            try:
                value = json.loads(value)
            except (ValueError, TypeError):
                value = value[1:-1]
        elif value.startswith("'") and value.endswith("'"):
            value = value[1:-1]
        if value:
            values[key.strip()] = str(value)
    return values


def _settings(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (ValueError, OSError):
        return {}


def get_runtime_config(project_root: Path) -> dict[str, Any]:
    """Read existing credentials into memory; never copy the user's config."""
    _, env_path, settings_path = _paths(project_root)
    config: dict[str, Any] = {}
    for layer in (_env_file(Path.home() / ".config/insight-os/research/.env"),
                  _env_file(env_path), {k: os.environ[k] for k in _CONFIG_KEYS if os.environ.get(k)}):
        if layer.get("XIAOHONGSHU_API_BASE", config.get("XIAOHONGSHU_API_BASE")) != config.get("XIAOHONGSHU_API_BASE"):
            config.pop("XIAOHONGSHU_MCP_TOKEN", None)
        config.update(layer)
    settings = _settings(settings_path)
    from .trend_sources import DEFAULT_TREND_KEYWORDS
    provider = _provider_name(str(settings.get("provider") or config.get("LAST30DAYS_REASONING_PROVIDER") or ""))
    if provider and provider not in _PROVIDERS and provider not in {"local", "auto"}:
        raise ValueError("不支持的模型服务商。请在设置中选择 DeepSeek、MiniMax、OpenAI、Google Gemini、xAI 或 OpenRouter。")
    if provider in {"", "auto"}:
        provider = next((p for p, (key, _) in _PROVIDERS.items() if config.get(key)), "minimax")
    model = "" if provider == "local" else (
        settings.get("model") or config.get("LAST30DAYS_PLANNER_MODEL") or _PROVIDERS[provider][1]
    )
    config.update(
        provider=provider, model=model, LAST30DAYS_REASONING_PROVIDER=provider,
        reader=settings.get("reader") or DEFAULT_READER,
        days=max(1, min(7, int(settings.get("days", 2)))),
        direct=os.environ.get("INSIGHT_APP_DIRECT", str(settings.get("direct", True))).lower() in {"1", "true", "yes"},
        capture_public_pages=settings.get("capture_public_pages") is True,
        codex_web_search=provider != "local" and settings.get("codex_web_search", True) is True,
        trend_keywords=settings.get("trend_keywords", list(DEFAULT_TREND_KEYWORDS)),
        trend_newsnow_url=settings.get("trend_newsnow_url", ""),
        wechat_daily_enabled=settings.get("wechat_daily_enabled") is True,
        daily_paper_limit=max(1, min(5, int(settings.get("daily_paper_limit", 3)))),
        daily_community=settings.get("daily_community", True) is True,
        daily_model_call_limit=max(0, int(settings.get("daily_model_call_limit", 240))),
        product_editorial_limit=max(0, min(6, int(settings.get("product_editorial_limit", 2)))),
        product_editorial_rework_limit=max(0, min(4, int(settings.get("product_editorial_rework_limit", 2)))),
    )
    config["APP_DIRECT"] = config["direct"]
    return config


def get_wechat_webhook(project_root: Path) -> str:
    _, local, _ = _paths(project_root)
    key = "WEWORK_WEBHOOK_URL"
    private = local.with_name("wechat-webhook")
    if private.is_file() and not private.is_symlink():
        return private.read_text(encoding="utf-8").strip()
    return (_read_env_keys(local, (key,)).get(key) or os.environ.get(key)
            or _read_env_keys(Path.home() / ".config/insight-os/research/.env", (key,)).get(key) or "")


def _connection_mode(direct: bool) -> None:
    # Changes affect this app process only. The user's shell/OS settings stay intact.
    for key in list(os.environ):
        if key.lower().endswith("_proxy"):
            os.environ.pop(key, None)
    if direct:
        os.environ["NO_PROXY"] = "*"
    else:
        os.environ.update(_PROXIES)


def prepare_runtime(project_root: Path) -> Path:
    root = Path(project_root).resolve()
    data, _, _ = _paths(root)
    for sub in ("config", "tmp", "cache", "snapshots", "runs", "pages", "cases", "exports", "logs"):
        destination = data / sub
        if not destination.resolve().is_relative_to(data):
            raise ValueError("应用运行目录必须位于本项目内")
        destination.mkdir(parents=True, exist_ok=True)
    for key, sub in {
        "TMPDIR": "tmp", "XDG_CACHE_HOME": "cache", "XDG_CONFIG_HOME": "config/xdg",
        "XDG_DATA_HOME": "data", "XDG_STATE_HOME": "state", "INSIGHT_OS_CONFIG_DIR": "config",
    }.items():
        destination = data / sub
        if not destination.resolve().is_relative_to(data):
            raise ValueError("应用缓存目录必须位于本项目内")
        destination.mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(destination)
    tempfile.tempdir = str(data / "tmp")
    os.environ["PYTHONPYCACHEPREFIX"] = str(data / "cache" / "pycache")
    _connection_mode(get_runtime_config(root)["direct"])
    return data


def get_public_settings(project_root: Path) -> dict[str, Any]:
    from insight_os.research.lib.cn import xiaohongshu_guard as xhs
    from .personal_weixin import status as personal_status
    config = get_runtime_config(project_root)
    provider = config["provider"]
    personal = personal_status(_paths(project_root)[0])
    return {
        "source": {"provider": "producthunt", "configured": bool(config.get("PRODUCTHUNT_ACCESS_TOKEN") or config.get("PRODUCTHUNT_TOKEN"))},
        "model": {"provider": provider, "model": config["model"],
                  "configured": provider != "local" and bool(config.get(_PROVIDERS[provider][0]))},
        "reader": config["reader"], "days": config["days"], "direct": config["direct"],
        "capture_public_pages": config["capture_public_pages"],
        "wechat_delivery": {"configured": bool(get_wechat_webhook(project_root)), "enabled": config["wechat_daily_enabled"],
                            "personal_bound": personal["bound"], "personal_connected": personal["status"] == "connected"},
        "trend_keywords": config["trend_keywords"],
        "sources": {"reddit": {"configured": bool(config.get("SCRAPECREATORS_API_KEY") or config.get("SCRAPE_CREATORS_API_KEY")), "provider": "scrapecreators" if config.get("SCRAPECREATORS_API_KEY") or config.get("SCRAPE_CREATORS_API_KEY") else "public"},
                    "hackernews": {"provider": "public", "requires_key": False},
                    "github": {"provider": "public", "requires_key": False},
                    "x": {"provider": "x_official", "requires_key": True, "configured": bool(config.get("X_BEARER_TOKEN"))},
                    "xiaohongshu": {"provider": "xiaohongshu-mcp", "configured": bool(config.get("XIAOHONGSHU_API_BASE")),
                                    "interval_minutes": xhs.MIN_INTERVAL_SECONDS // 60, "max_searches": xhs.MAX_SEARCHES,
                                    "window_hours": xhs.WINDOW_SECONDS // 3600, "cache_hours": xhs.CACHE_TTL_SECONDS // 3600},
                    "douyin": {"provider": "tikhub", "configured": bool(config.get("TIKHUB_API_KEY"))}},
        "data_dir": str(_paths(project_root)[0]),
    }


def _atomic_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("配置文件不能是符号链接")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            os.chmod(temporary, 0o600)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    temporary.replace(path)


def write_runtime_config(project_root: Path, values: dict[str, Any]) -> dict[str, Any]:
    """Update only project files. Blank credential fields mean keep existing."""
    with _LOCK:
        data, env_path, settings_path = _paths(project_root)
        if not env_path.parent.resolve().is_relative_to(data):
            raise ValueError("配置目录必须位于项目内")
        settings = _settings(settings_path)
        provider = _provider_name(str(values.get("provider") or get_runtime_config(project_root)["provider"]))
        if provider not in _PROVIDERS and provider != "local":
            raise ValueError("不支持的模型服务商")
        if provider == "local" and values.get("api_key"):
            raise ValueError("模型已关闭，请先选择服务商再填写密钥。")
        if provider != settings.get("provider"):
            settings.pop("model", None)
        settings["provider"] = provider
        for key in ("model", "reader"):
            if key == "model" and provider == "local":
                continue
            if key in values:
                value = str(values[key]).strip()
                if not value or len(value) > (120 if key == "model" else 1000):
                    raise ValueError(f"{key} 不能为空或过长")
                settings[key] = value
        if "days" in values:
            days = int(values["days"])
            if days < 1 or days > 7:
                raise ValueError("采集窗口应为 1–7 天")
            settings["days"] = days
        if "direct" in values:
            if not isinstance(values["direct"], bool):
                raise ValueError("直连选项必须是布尔值")
            settings["direct"] = values["direct"]
        if "capture_public_pages" in values:
            if not isinstance(values["capture_public_pages"], bool):
                raise ValueError("公开网页截图选项必须是布尔值")
            settings["capture_public_pages"] = values["capture_public_pages"]
        updates: dict[str, str] = {}
        if "trend_keywords" in values:
            keywords = values["trend_keywords"]
            if not isinstance(keywords, list) or not 1 <= len(keywords) <= 64 or any(
                not isinstance(term, str) or not term.strip() or len(term.strip()) > 60 for term in keywords
            ):
                raise ValueError("请填写 1 至 64 个关注词，每个不超过 60 个字符。")
            settings["trend_keywords"] = list(dict.fromkeys(term.strip() for term in keywords))
        webhook = ""
        if values.get("wework_webhook_url"):
            from .wechat_delivery import validate_webhook
            webhook = validate_webhook(values["wework_webhook_url"])
        if "wechat_daily_enabled" in values:
            from .personal_weixin import status as personal_status
            enabled = values["wechat_daily_enabled"]
            if not isinstance(enabled, bool) or (enabled and not (webhook or get_wechat_webhook(project_root) or personal_status(data)["bound"])):
                raise ValueError("启用微信日报前请先扫码连接个人微信。")
            settings["wechat_daily_enabled"] = enabled
        api_key_name = _PROVIDERS[provider][0] if provider != "local" else ""
        for public_key, private_key in (("producthunt_token", "PRODUCTHUNT_ACCESS_TOKEN"), ("api_key", api_key_name), ("reddit_api_key", "SCRAPECREATORS_API_KEY"), ("x_bearer_token", "X_BEARER_TOKEN"), ("tikhub_api_key", "TIKHUB_API_KEY")):
            value = str(values.get(public_key) or "").strip()
            if value:
                if len(value) > 8192 or "\n" in value or "\r" in value:
                    raise ValueError("密钥格式无效")
                updates[private_key] = value
        if updates:
            # This .env is also used by research adapters with their own keys.
            lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else [
                "# Project-local credentials; never served by the app."
            ]
            lines = [line for line in lines if line.partition("=")[0].strip() not in updates]
            lines.extend(f"{key}={json.dumps(value)}" for key, value in updates.items())
            _atomic_private(env_path, "\n".join(lines) + "\n")
        if webhook:
            _atomic_private(env_path.with_name("wechat-webhook"), webhook + "\n")
        _atomic_private(settings_path, json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
        _connection_mode(get_runtime_config(project_root)["direct"])
        return get_public_settings(project_root)


def safe_error(error: BaseException | str, config: dict[str, Any] | None = None) -> str:
    text = str(error)
    for key, value in (config or {}).items():
        if ("KEY" in key or "TOKEN" in key) and isinstance(value, str) and value:
            text = text.replace(value, "[已隐藏]")
    text = re.sub(r"(?i)(bearer\s+)[^\s\"']+", r"\1[已隐藏]", text)
    text = re.sub(r"(?i)([?&](?:key|token|api_key)=)[^&\s]+", r"\1[已隐藏]", text)
    return text[:1500] or type(error).__name__
