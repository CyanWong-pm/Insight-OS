"""Bound daily reader calls across the scheduler and CLI. Store metadata, never prompts."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import fcntl
import hashlib
import json
from time import monotonic, sleep, time
from zoneinfo import ZoneInfo


class DailyCallPaused(RuntimeError):
    """No new provider request was made."""


@contextmanager
def _slot(store):
    # The OS releases these locks even if a process exits without closing the ledger.
    directory = store.data_dir / "cache" / "daily-model"
    directory.mkdir(exist_ok=True, parents=True)
    deadline = monotonic() + 120
    while monotonic() < deadline:
        for key in ("0", "1"):
            with (directory / key).open("a+b") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                yield
                return
        sleep(0.1)
    raise DailyCallPaused("日报模型正在处理其他任务，稍后再试。")


def request(store, config, runtime, phase, prompt, invoke, *, item_id="", media_hash=""):
    """Reserve before sending. Block identical uncertain attempts for the same Beijing day."""
    provider, model = getattr(runtime, "provider", ""), runtime.model
    digest = hashlib.sha256(json.dumps([provider, model, phase, item_id, prompt, media_hash],
                                       ensure_ascii=False).encode()).hexdigest()
    limit = max(0, int(config.get("daily_model_call_limit", 240)))
    with _slot(store):
        day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        with store.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS daily_model_calls (
                id INTEGER PRIMARY KEY, day TEXT NOT NULL, phase TEXT NOT NULL,
                provider TEXT NOT NULL, model TEXT NOT NULL, request_hash TEXT NOT NULL,
                started REAL NOT NULL, duration_ms INTEGER, status TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS daily_calls_day ON daily_model_calls(day, request_hash)")
            if db.execute("""SELECT 1 FROM daily_model_calls WHERE day=? AND request_hash=?
                             AND status IN ('reserved','unknown')""", (day, digest)).fetchone():
                raise DailyCallPaused("同一请求仍在执行或上次结果未知，本日暂停重复请求。")
            if db.execute("SELECT COUNT(*) FROM daily_model_calls WHERE day=?", (day,)).fetchone()[0] >= limit:
                raise DailyCallPaused("已到日报模型调用上限，待额度恢复后再试。")
            attempt = db.execute("""INSERT INTO daily_model_calls
                (day,phase,provider,model,request_hash,started,status) VALUES(?,?,?,?,?,?,'reserved')""",
                (day, phase, provider, model, digest, time())).lastrowid
        started = monotonic()
        status = "unknown"
        try:
            result = invoke()
            status = "received"
            return result
        except ValueError:
            # An unparsable response was received. Existing bounded format repair may proceed.
            status = "invalid"
            raise
        finally:
            with store.connection(write=True) as db:
                db.execute("UPDATE daily_model_calls SET duration_ms=?, status=? WHERE id=?",
                           (round((monotonic() - started) * 1000), status, attempt))


def generate(store, config, runtime, client, phase, prompt, item_id=""):
    return request(store, config, runtime, phase, prompt,
                   lambda: client.generate_json(runtime.model, prompt), item_id=item_id)
