from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from insight_os.research.lib.config import LAST_RUN_DIR, engine_environment
from insight_os.research.lib.normalize import normalize_vendor_item
from insight_os.research.lib.schema import EvidenceItem, Provenance, ResearchQuery, SourceResult, utc_now


REPO_ROOT = Path(__file__).resolve().parents[4]
VENDOR_ROOT = REPO_ROOT / "vendor"
OUTPUT_SOURCE_ALIASES = {
    "web": ("web", "grounding"),
    "xhs": ("xhs", "xiaohongshu"),
}


@dataclass(frozen=True)
class VendorEngine:
    name: str
    script_path: Path
    sources: tuple[str, ...]


INTERNATIONAL_ENGINE = VendorEngine(
    name="last30days",
    script_path=VENDOR_ROOT / "last30days-skill" / "skills" / "last30days" / "scripts" / "last30days.py",
    sources=(
        "reddit",
        "x",
        "youtube",
        "tiktok",
        "instagram",
        "hackernews",
        "polymarket",
        "digg",
        "threads",
        "pinterest",
        "bluesky",
        "perplexity",
        "web",
    ),
)

def search_vendor_source(engine: VendorEngine, source: str, query: ResearchQuery) -> SourceResult:
    if not engine.script_path.exists():
        return SourceResult(source=source, error=f"vendor engine missing: {engine.script_path}")
    interpreter = resolve_engine_python()
    if not interpreter:
        return SourceResult(
            source=source,
            error=(
                "vendor engine requires Python 3.12+; "
                "set LAST30DAYS_PYTHON to a compatible interpreter"
            ),
        )

    command = [
        interpreter,
        str(engine.script_path),
        query.topic,
        "--days",
        str(query.days),
        "--search",
        source,
        "--emit",
        "json",
    ]
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=360,
        check=False,
        env=engine_environment(),
    )
    if completed.returncode != 0:
        return SourceResult(
            source=source,
            error=f"{engine.name} failed: {completed.stderr.strip() or completed.stdout.strip()}",
        )

    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        _log_vendor_failure(engine.name, source, completed.stdout, completed.stderr, exc)
        return SourceResult(
            source=source,
            error=f"vendor {engine.name} returned invalid JSON for {source}: {exc}",
        )

    return SourceResult(source=source, items=items_from_payload(payload, source, engine.name, engine.script_path))


def items_from_payload(payload: dict[str, Any], source_filter: str, engine_name: str, script_path: Path) -> list[EvidenceItem]:
    candidates = extract_candidates(payload, source_filter, engine_name)
    return [item_from_dict(candidate, source_filter, engine_name, script_path) for candidate in candidates]


def extract_candidates(payload: dict[str, Any], source_filter: str, engine_name: str = "") -> list[dict[str, Any]]:
    # CN 引擎 (last30days-cn) Report.to_dict() 输出的顶层键是 weibo/xiaohongshu/bilibili/...，
    # 不是 items_by_source。这里是适配入口。
    if engine_name == "last30days-cn":
        cn_key = "xiaohongshu" if source_filter in {"xhs", "xiaohongshu"} else source_filter
        cn_value = payload.get(cn_key)
        if isinstance(cn_value, list):
            return [
                normalize_output_source(item, source_filter, cn_key)
                for item in cn_value
                if isinstance(item, dict)
            ]

    source_keys = OUTPUT_SOURCE_ALIASES.get(source_filter, (source_filter,))
    items_by_source = payload.get("items_by_source")
    if isinstance(items_by_source, dict):
        for source_key in source_keys:
            value = items_by_source.get(source_key)
            if isinstance(value, list):
                return [
                    normalize_output_source(item, source_filter, source_key)
                    for item in value
                    if isinstance(item, dict)
                ]

    direct = payload.get("items") or payload.get("results")
    if isinstance(direct, list):
        return [
            normalize_output_source(item, source_filter, str(item.get("source") or source_filter))
            for item in direct
            if isinstance(item, dict) and (not item.get("source") or item.get("source") in source_keys)
        ]
    for source_key in source_keys:
        value = payload.get(source_key)
        if isinstance(value, list):
            return [
                normalize_output_source(item, source_filter, source_key)
                for item in value
                if isinstance(item, dict)
            ]
    ranked = payload.get("ranked_candidates")
    if isinstance(ranked, list):
        candidates: list[dict[str, Any]] = []
        for candidate in ranked:
            if not isinstance(candidate, dict):
                continue
            source_items = candidate.get("source_items") or []
            if isinstance(source_items, list):
                candidates.extend(
                    normalize_output_source(item, source_filter, str(item.get("source") or source_filter))
                    for item in source_items
                    if isinstance(item, dict) and (not item.get("source") or item.get("source") in source_keys)
                )
            elif candidate.get("source") in source_keys:
                candidates.append(normalize_output_source(candidate, source_filter, str(candidate.get("source") or source_filter)))
        return candidates
    return []


def normalize_output_source(item: dict[str, Any], source_filter: str, raw_source: str) -> dict[str, Any]:
    if raw_source == source_filter:
        return item if item.get("source") else {**item, "source": source_filter}
    raw = dict(item.get("_vendor") or {})
    raw["source"] = raw_source
    return {**item, "source": source_filter, "_vendor": raw}


def item_from_dict(item: dict[str, Any], source_filter: str, engine_name: str, script_path: Path) -> EvidenceItem:
    return normalize_vendor_item(item, source_filter, engine_name, script_path)


def resolve_engine_python() -> str | None:
    if configured := os.getenv("LAST30DAYS_PYTHON"):
        return configured
    for executable in ("python3.13", "python3.12", "python3.11", "python3.10"):
        if path := shutil.which(executable):
            return path
    major, minor = sys.version_info[:2]
    if (major, minor) >= (3, 10):
        return sys.executable
    return None


def _log_vendor_failure(
    engine_name: str,
    source: str,
    stdout: str,
    stderr: str,
    exc: Exception | None = None,
) -> None:
    """Persist failed vendor subprocess output to LAST_RUN_DIR for debugging.

    Called when the vendor returned invalid JSON. Writes a single .log file with
    stdout, stderr, and the parse error so the run can be reproduced offline.
    """
    try:
        LAST_RUN_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    path = LAST_RUN_DIR / f"{engine_name}_{source}_{timestamp}.log"
    try:
        body = [
            f"# vendor failure: {engine_name} source={source}",
            f"# timestamp: {timestamp}",
        ]
        if exc is not None:
            body.append(f"# exception: {type(exc).__name__}: {exc}")
            body.append("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        body.append("\n## STDOUT\n")
        body.append(stdout)
        body.append("\n## STDERR\n")
        body.append(stderr)
        path.write_text("\n".join(body), encoding="utf-8", errors="replace")
    except OSError:
        # Best-effort logging; never raise from the failure handler.
        pass
