from __future__ import annotations

import os
from pathlib import Path


CONFIG_DIR_ENV = "INSIGHT_OS_CONFIG_DIR"
CONFIG_DIR = Path(os.environ.get(CONFIG_DIR_ENV, Path.home() / ".config" / "insight-os" / "research"))
CONFIG_FILE = CONFIG_DIR / ".env"
LAST_RUN_DIR = CONFIG_DIR / "last_run"

CONFIG_KEYS = [
    # Insight OS native sources
    "GITHUB_TOKEN",
    # Shared / international last30days
    "OPENAI_API_KEY",
    "XAI_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_GENAI_API_KEY",
    "SCRAPECREATORS_API_KEY",
    "SCRAPE_CREATORS_API_KEY",
    "APIFY_API_TOKEN",
    "BSKY_HANDLE",
    "BSKY_APP_PASSWORD",
    "BSKY_SEARCH_HOST",
    "TRUTHSOCIAL_TOKEN",
    "BRAVE_API_KEY",
    "EXA_API_KEY",
    "SERPER_API_KEY",
    "OPENROUTER_API_KEY",
    "MINIMAX_API_KEY",
    "DEEPSEEK_API_KEY",
    "MINIMAX_API_BASE",
    "PARALLEL_API_KEY",
    "XQUIK_API_KEY",
    "PRODUCTHUNT_ACCESS_TOKEN",
    "PRODUCTHUNT_TOKEN",
    "XIAOHONGSHU_API_BASE",
    "LAST30DAYS_REASONING_PROVIDER",
    "LAST30DAYS_PLANNER_MODEL",
    "LAST30DAYS_RERANK_MODEL",
    "LAST30DAYS_X_MODEL",
    "LAST30DAYS_X_BACKEND",
    "LAST30DAYS_STORE",
    "OPENAI_MODEL_PIN",
    "XAI_MODEL_PIN",
    "FROM_BROWSER",
    "SETUP_COMPLETE",
    "INCLUDE_SOURCES",
    "EXCLUDE_SOURCES",
    "LAST30DAYS_YOUTUBE_SSH_HOST",
    "LAST30DAYS_TRANSCRIPT_TIMEOUT",
    # Optional regional providers
    "TIKHUB_API_KEY",
]


def load_env_file(path: Path = CONFIG_FILE) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if value and value[0] in ("'", '"') and value[-1:] == value[0]:
            value = value[1:-1]
        if key and value:
            values[key] = value
    return values


def get_research_config() -> dict[str, str]:
    file_values = load_env_file()
    return {
        key: os.environ.get(key) or file_values.get(key, "")
        for key in CONFIG_KEYS
        if os.environ.get(key) or file_values.get(key)
    }


def get_config_value(key: str, default: str = "") -> str:
    return os.environ.get(key) or load_env_file().get(key, default)


def engine_environment() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("WEWORK_WEBHOOK_URL", None)
    env.update(get_research_config())
    env["LAST30DAYS_CONFIG_DIR"] = str(CONFIG_DIR)
    return env


def ensure_config_template(path: Path = CONFIG_FILE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return path
    path.write_text(_template(), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def _template() -> str:
    lines = [
        "# Insight OS Research unified configuration",
        "",
        "# Native sources",
        "GITHUB_TOKEN=",
        "",
        "# International sources / reasoning / web",
        "OPENAI_API_KEY=",
        "XAI_API_KEY=",
        "GOOGLE_API_KEY=",
        "GEMINI_API_KEY=",
        "GOOGLE_GENAI_API_KEY=",
        "SCRAPECREATORS_API_KEY=",
        "APIFY_API_TOKEN=",
        "AUTH_TOKEN=",
        "CT0=",
        "BSKY_HANDLE=",
        "BSKY_APP_PASSWORD=",
        "TRUTHSOCIAL_TOKEN=",
        "BRAVE_API_KEY=",
        "EXA_API_KEY=",
        "SERPER_API_KEY=",
        "OPENROUTER_API_KEY=",
        "MINIMAX_API_KEY=",
        "DEEPSEEK_API_KEY=",
        "MINIMAX_API_BASE=https://api.minimaxi.com/anthropic",
        "PARALLEL_API_KEY=",
        "XQUIK_API_KEY=",
        "PRODUCTHUNT_ACCESS_TOKEN=",
        "INCLUDE_SOURCES=",
        "EXCLUDE_SOURCES=",
        "",
        "# China sources",
        "# TikHub-issued API key for Douyin search (billed by TikHub).",
        "# A Douyin platform key / DOUYIN_API_KEY is not used for this provider.",
        "TIKHUB_API_KEY=",
        "# Base URL of your logged-in xiaohongshu-mcp service, e.g. http://127.0.0.1:18060",
        "XIAOHONGSHU_API_BASE=",
        "",
    ]
    return "\n".join(lines)
