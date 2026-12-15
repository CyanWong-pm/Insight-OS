from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from insight_os.research.lib.schema import ResearchRun, isoformat, utc_now


RUNS_DIR_ENV = "INSIGHT_OS_RUNS_DIR"
DEFAULT_RUNS_DIR = Path.cwd() / ".insight" / "runs"


@dataclass(frozen=True)
class StoredRun:
    run_id: str
    stored_at: str
    path: Path

    def to_dict(self) -> dict[str, str]:
        return {
            "run_id": self.run_id,
            "stored_at": self.stored_at,
            "path": str(self.path),
        }


def build_run_record(run: ResearchRun, *, stored_at: Any | None = None) -> dict[str, Any]:
    stored_at = stored_at or utc_now()
    payload = run.to_dict()
    stored_at_text = isoformat(stored_at) or ""
    record = {
        "run_id": _run_id(payload, stored_at_text),
        "stored_at": stored_at_text,
    }
    record.update(payload)
    return record


def save_run(
    run: ResearchRun,
    root: str | Path | None = None,
    *,
    stored_at: Any | None = None,
) -> StoredRun:
    root_path = Path(root) if root is not None else default_runs_dir()
    record = build_run_record(run, stored_at=stored_at)
    shard = _shard_name(record["stored_at"])
    path = root_path / shard
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.write("\n")
    return StoredRun(run_id=record["run_id"], stored_at=record["stored_at"], path=path)


def iter_run_records(root: str | Path | None = None) -> Iterator[dict[str, Any]]:
    root_path = Path(root) if root is not None else default_runs_dir()
    if not root_path.exists():
        return
    for path in sorted(root_path.glob("*.jsonl")):
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    yield json.loads(line)


def default_runs_dir() -> Path:
    return Path(os.environ.get(RUNS_DIR_ENV, DEFAULT_RUNS_DIR))


def _run_id(payload: dict[str, Any], stored_at: str) -> str:
    topic = payload.get("query", {}).get("topic", "")
    seed = json.dumps(
        {"stored_at": stored_at, "topic": topic, "payload": payload},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]
    timestamp = stored_at.replace("-", "").replace(":", "").replace("+00:00", "Z")
    timestamp = "".join(ch for ch in timestamp if ch.isalnum() or ch == "Z")[:24]
    return f"run_{timestamp}_{digest}"


def _shard_name(stored_at: str) -> str:
    return f"{stored_at[:10]}.jsonl" if len(stored_at) >= 10 else "runs.jsonl"
