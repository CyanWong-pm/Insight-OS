from __future__ import annotations

import shutil
from dataclasses import dataclass, field

from insight_os.research.lib.config import CONFIG_FILE, get_research_config
from insight_os.research.lib.source import ResearchSource
from insight_os.research.lib.vendor_runner import resolve_engine_python
from insight_os.research.lib.vendor_source import VendorSource


@dataclass
class SourceDiagnostic:
    source: str
    status: str
    message: str
    engine: str = "native"
    required_config: list[str] = field(default_factory=list)
    optional_config: list[str] = field(default_factory=list)
    missing_config: list[str] = field(default_factory=list)
    missing_dependencies: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "status": self.status,
            "message": self.message,
            "engine": self.engine,
            "required_config": self.required_config,
            "optional_config": self.optional_config,
            "missing_config": self.missing_config,
            "missing_dependencies": self.missing_dependencies,
        }


SOURCE_REQUIREMENTS: dict[str, dict[str, list[str]]] = {
    "github": {"optional": ["GITHUB_TOKEN"]},
    "arxiv": {},
    "reddit": {"any": ["SCRAPECREATORS_API_KEY", "SCRAPE_CREATORS_API_KEY"]},
    "x": {"any": ["XAI_API_KEY"]},
    "youtube": {"any_dependency": ["yt-dlp"], "any": ["SCRAPECREATORS_API_KEY", "SCRAPE_CREATORS_API_KEY"]},
    "tiktok": {"any": ["SCRAPECREATORS_API_KEY", "SCRAPE_CREATORS_API_KEY"]},
    "instagram": {"any": ["SCRAPECREATORS_API_KEY", "SCRAPE_CREATORS_API_KEY"]},
    "hackernews": {},
    "polymarket": {},
    "producthunt": {"required_any": ["PRODUCTHUNT_ACCESS_TOKEN", "PRODUCTHUNT_TOKEN"]},
    "digg": {"dependencies": ["digg-pp-cli"]},
    "threads": {"any": ["SCRAPECREATORS_API_KEY", "SCRAPE_CREATORS_API_KEY"]},
    "pinterest": {"any": ["SCRAPECREATORS_API_KEY", "SCRAPE_CREATORS_API_KEY"]},
    "bluesky": {"required": ["BSKY_HANDLE", "BSKY_APP_PASSWORD"]},
    "perplexity": {"required": ["OPENROUTER_API_KEY"]},
    "web": {"any": ["BRAVE_API_KEY", "EXA_API_KEY", "SERPER_API_KEY", "PARALLEL_API_KEY"]},
    "xiaohongshu": {"any": ["XIAOHONGSHU_API_BASE"]},
    "douyin": {"any": ["TIKHUB_API_KEY"]},
}


def diagnose_sources(
    registry: dict[str, ResearchSource],
    requested_sources: list[str] | None = None,
) -> list[SourceDiagnostic]:
    config = get_research_config()
    selected = requested_sources or sorted(registry)
    return [diagnose_source(name, registry.get(name), config) for name in selected]


def diagnose_source(
    name: str,
    source: ResearchSource | None,
    config: dict[str, str],
) -> SourceDiagnostic:
    if source is None:
        return SourceDiagnostic(source=name, status="unknown", message="source is not registered")

    engine = "native"
    if isinstance(source, VendorSource):
        engine = source.engine.name
        if not source.engine.script_path.exists():
            return SourceDiagnostic(
                source=name,
                status="error",
                message=f"vendor script missing: {source.engine.script_path}",
                engine=engine,
            )
        if not resolve_engine_python():
            return SourceDiagnostic(
                source=name,
                status="error",
                message="vendor engine requires Python 3.10+; set LAST30DAYS_PYTHON if needed",
                engine=engine,
                missing_dependencies=["python3.10+"],
            )

    requirements = SOURCE_REQUIREMENTS.get(name, {})
    required = requirements.get("required", [])
    optional = requirements.get("optional", [])
    missing_required = [key for key in required if not config.get(key)]
    required_any = requirements.get("required_any", [])
    missing_required_any = required_any if required_any and not any(config.get(key) for key in required_any) else []
    missing_dependencies = [dep for dep in requirements.get("dependencies", []) if shutil.which(dep) is None]
    any_keys = requirements.get("any", [])
    missing_any = any_keys if any_keys and not any(config.get(key) for key in any_keys) else []
    any_deps = requirements.get("any_dependency", [])
    has_any_dep = any(shutil.which(dep) for dep in any_deps)
    has_any_key = any(config.get(key) for key in any_keys)
    if any_deps and any_keys and not has_any_dep and not has_any_key:
        missing_dependencies.extend(any_deps)
        missing_any = any_keys

    missing_config = missing_required + missing_required_any + missing_any
    if missing_required or missing_required_any or missing_dependencies:
        return SourceDiagnostic(
            source=name,
            status="error",
            message="required config or dependency is missing",
            engine=engine,
            required_config=required + required_any,
            optional_config=optional,
            missing_config=missing_config,
            missing_dependencies=missing_dependencies,
        )
    if missing_any:
        messages = {
            "xiaohongshu": "XIAOHONGSHU_API_BASE is unset; the MCP search and detail provider is not configured",
            "douyin": "TIKHUB_API_KEY is unset; authenticated TikHub search is not configured",
        }
        return SourceDiagnostic(
            source=name,
            status="degraded",
            message=messages.get(name, f"no preferred credential found in {CONFIG_FILE}; source may need login, cookies, or fallback scraping"),
            engine=engine,
            required_config=required + required_any,
            optional_config=optional,
            missing_config=missing_config,
        )
    if name in {"xiaohongshu", "douyin"}:
        message = (
            "MCP address configured; service reachability and login have not been checked"
            if name == "xiaohongshu" else
            "TikHub credential configured; validity, quota and search have not been checked"
        )
        return SourceDiagnostic(source=name, status="ok", message=message, engine=engine, optional_config=any_keys)
    if name == "github" and not config.get("GITHUB_TOKEN"):
        return SourceDiagnostic(
            source=name,
            status="degraded",
            message="GitHub works unauthenticated but rate limits are lower; set GITHUB_TOKEN for reliability",
            engine=engine,
            optional_config=optional,
        )
    return SourceDiagnostic(
        source=name,
        status="ok",
        message="source is registered and local prerequisites are satisfied",
        engine=engine,
        required_config=required + required_any,
        optional_config=optional,
    )


def render_diagnostics_markdown(diagnostics: list[SourceDiagnostic]) -> str:
    lines = ["# Research Source Diagnostics", ""]
    for diagnostic in diagnostics:
        lines.append(f"- **{diagnostic.source}** `{diagnostic.status}` ({diagnostic.engine}): {diagnostic.message}")
        if diagnostic.missing_config:
            lines.append(f"  - missing config: {', '.join(diagnostic.missing_config)}")
        if diagnostic.missing_dependencies:
            lines.append(f"  - missing dependencies: {', '.join(diagnostic.missing_dependencies)}")
    return "\n".join(lines)
