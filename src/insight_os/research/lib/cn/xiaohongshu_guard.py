"""Persist the configured MCP search budget across workbench and CLI processes."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
import unicodedata
from typing import Callable, Iterator

from insight_os.research.lib.schema import CollectionStatus


MIN_INTERVAL_SECONDS = 5 * 60
WINDOW_SECONDS = 24 * 60 * 60
CACHE_TTL_SECONDS = WINDOW_SECONDS
MAX_SEARCHES = 10
UPSTREAM_COOLDOWN_SECONDS = WINDOW_SECONDS
# Cover login (35 s), search (90 s), and detail (35 s); recover abandoned processes.
_LEASE_SECONDS = 180


def usage_path() -> Path:
    checkout = Path(__file__).resolve().parents[5]
    if (checkout / "pyproject.toml").is_file() and (checkout / "src" / "insight_os").is_dir():
        return checkout / ".insight" / "app" / "xiaohongshu-usage.sqlite3"
    return Path.home() / ".config" / "insight-os" / "research" / "xiaohongshu-usage.sqlite3"


@dataclass
class SearchOutcome:
    items: list[dict] = field(default_factory=list)
    status: CollectionStatus = "ok"
    error: str | None = None
    fetched_at: datetime | None = None
    cache_hit: bool = False


class SearchHold(Exception):
    """Local policy declined the attempt before platform search."""


def _time_label(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).astimezone().strftime("%m-%d %H:%M:%S %Z")


class SearchGuard:
    def __init__(self, base: str, token: str, topic: str, *, path: Path | None = None,
                 clock: Callable[[], float] = time.time):
        self.path = path or usage_path()
        self.clock = clock
        # Only a digest is persisted; never store service addresses, keys, or query text.
        normalized = " ".join(unicodedata.normalize("NFKC", topic).casefold().split())
        cache_identity = json.dumps([base, token, normalized], ensure_ascii=False).encode()
        self.key = hashlib.sha256(cache_identity).hexdigest()
        self.owner = secrets.token_hex(16)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        db = sqlite3.connect(self.path, timeout=3)
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS gate (id INTEGER PRIMARY KEY, owner TEXT, expires REAL, stop_until REAL)")
            db.execute("INSERT OR IGNORE INTO gate VALUES (1, NULL, 0, 0)")
            db.execute("CREATE TABLE IF NOT EXISTS searches (started REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS snapshots (key TEXT PRIMARY KEY, fetched REAL NOT NULL, items TEXT NOT NULL)")
            yield db
            db.commit()
        finally:
            db.close()

    def claim(self, *, login_only: bool = False) -> SearchOutcome | None:
        """A cache hit incurs no provider call, including the login-status read."""
        with self.transaction() as db:
            now = self.clock()
            db.execute("DELETE FROM searches WHERE started <= ?", (now - WINDOW_SECONDS,))
            db.execute("DELETE FROM snapshots WHERE fetched <= ?", (now - CACHE_TTL_SECONDS,))
            row = db.execute("SELECT fetched, items FROM snapshots WHERE key = ?", (self.key,)).fetchone()
            if row and not login_only:
                saved = json.loads(row[1])
                if isinstance(saved, list):  # Snapshots from the original OK/empty-only format.
                    saved = {"items": saved, "status": "ok" if saved else "empty"}
                items, status = saved["items"], saved["status"]
                if not isinstance(items, list) or status not in {"ok", "empty", "partial"}:
                    raise ValueError("Invalid local search snapshot")
                return SearchOutcome(items, status, saved.get("error"), datetime.fromtimestamp(row[0], timezone.utc), True)
            owner, expires, stop_until = db.execute("SELECT owner, expires, stop_until FROM gate WHERE id = 1").fetchone()
            if stop_until > now:
                raise SearchHold(f"平台限流或验证后已暂停小红书查询，请在 {_time_label(stop_until)} 后手动再试。")
            if owner and expires > now:
                raise SearchHold("已有小红书查询正在进行，请等待本次查询结束。")
            if not login_only:
                count, oldest, latest = db.execute("SELECT COUNT(*), MIN(started), MAX(started) FROM searches").fetchone()
                if count >= MAX_SEARCHES:
                    raise SearchHold(f"本地低频策略已用完滚动 24 小时的 {MAX_SEARCHES} 次查询。请在 {_time_label(oldest + WINDOW_SECONDS)} 后再试。")
                if latest is not None and latest + MIN_INTERVAL_SECONDS > now:
                    raise SearchHold(f"本地低频策略要求两次搜索间隔至少 5 分钟，请在 {_time_label(latest + MIN_INTERVAL_SECONDS)} 后再试。")
            db.execute("UPDATE gate SET owner = ?, expires = ? WHERE id = 1", (self.owner, now + _LEASE_SECONDS))
            return None

    def reserve(self) -> None:
        """Count one real search just before dispatch, after the platform confirmed login."""
        with self.transaction() as db:
            now = self.clock()
            owner, expires, stop_until = db.execute("SELECT owner, expires, stop_until FROM gate WHERE id = 1").fetchone()
            if owner != self.owner or expires <= now or stop_until > now:
                raise SearchHold("本次小红书查询预留已失效，请稍后再试。")
            db.execute("INSERT INTO searches VALUES (?)", (now,))
            db.execute("UPDATE gate SET expires = ? WHERE id = 1", (now + _LEASE_SECONDS,))

    def finish(self, outcome: SearchOutcome | None = None, *, upstream_stop: bool = False) -> None:
        with self.transaction() as db:
            now = self.clock()
            if upstream_stop:
                db.execute("UPDATE gate SET stop_until = MAX(stop_until, ?) WHERE id = 1", (now + UPSTREAM_COOLDOWN_SECONDS,))
            released = db.execute("UPDATE gate SET owner = NULL, expires = 0 WHERE id = 1 AND owner = ?", (self.owner,))
            if outcome is None:
                return  # Login-only requests are neither metered nor cached.
            if released.rowcount and (outcome.status in {"ok", "empty"} or (outcome.status == "partial" and outcome.items)):
                snapshot = {"items": outcome.items, "status": outcome.status, "error": outcome.error}
                db.execute("INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?)",
                           (self.key, now, json.dumps(snapshot, ensure_ascii=False)))
            if outcome.status in {"ok", "empty", "partial"}:
                outcome.fetched_at = datetime.fromtimestamp(now, timezone.utc)
