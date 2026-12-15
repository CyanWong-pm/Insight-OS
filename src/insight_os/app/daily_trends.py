"""Sample discovery feeds independently of morning publication and freeze each day's latest view."""
from __future__ import annotations

from datetime import datetime, timedelta
import fcntl
import json
import re

from .store import dump


def create_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS daily_trend_digest (
        edition_date TEXT PRIMARY KEY, observed_at TEXT NOT NULL, interests TEXT NOT NULL, payload TEXT NOT NULL)""")


def read_digest(db, day):
    row = db.execute("SELECT payload FROM daily_trend_digest WHERE edition_date=?", (str(day),)).fetchone()
    return json.loads(row[0]) if row else None


def refresh_digest(store, current: datetime, config: dict, *, collect=None):
    from .trend_observations import update_observations
    from .trend_sources import collect_trend_sources

    day = current.date().isoformat()
    interests = dump(sorted({term.casefold() for term in config.get("trend_keywords", [])}))
    with (store.data_dir / "daily-trends.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with store.connection() as db:
            row = db.execute("SELECT observed_at, interests FROM daily_trend_digest WHERE edition_date=?", (day,)).fetchone()
        if row and interests == row["interests"] and current - datetime.fromisoformat(row["observed_at"]) < timedelta(hours=1):
            return
        batches = (collect or collect_trend_sources)(config)
        batches = [{**batch, "batch_id": current.replace(minute=0, second=0, microsecond=0).isoformat(),
                    "scope": dump([interests, batch.get("scope") or batch.get("transport", "")])}
                   for batch in batches]
        result = update_observations(store, batches, observed_at=current)
        with store.connection(write=True) as db:
            db.execute("""INSERT INTO daily_trend_digest VALUES(?,?,?,?)
                ON CONFLICT(edition_date) DO UPDATE SET observed_at=excluded.observed_at,
                interests=excluded.interests, payload=excluded.payload""",
                       (day, current.isoformat(), interests, dump(result)))


def attach_github_changes(db, day, board):
    from .daily_repositories import repository_key
    if not board or board.get("status") != "ok" or board.get("data_date") != day:
        return
    row = db.execute("""SELECT edition_date,json_extract(payload,'$.boards.github.items')
        FROM daily_editions WHERE edition_date < ? AND json_extract(payload,'$.boards.github.status')='ok'
        AND json_extract(payload,'$.boards.github.data_date')=edition_date ORDER BY edition_date DESC LIMIT 1""",
                     (day,)).fetchone()
    if not row or not row[1]:
        return
    ranks = {repository_key(item): item["rank"] for item in json.loads(row[1]) if item.get("rank")}
    if not ranks:
        return
    board["compared_date"] = row[0]
    for item in board.get("items", []):
        if not item.get("rank"):
            continue
        previous = ranks.get(repository_key(item))
        if previous is None:
            item["change_label"] = "新进本次榜单"
        elif previous == item["rank"]:
            item["change_label"] = "名次持平"
        else:
            item["change_label"] = f"第 {previous} → {item['rank']} 名"


def add_editorial_signals(items, digest):
    """Associate a named mention with a research question; it supplies no launch evidence."""
    if not digest:
        return items
    result = []
    for item in items:
        name = (item.get("title") or "").strip()
        if len(name) < 3:
            result.append(item)
            continue
        edges = r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])"
        related = [{"source": row["source"], "title": row["title"], "url": row["url"],
                    "change": row["change_label"], "observed_at": row["observed_at"],
                    "metrics_scope": "标题提及同名产品，产品身份与原文内容待核实。"}
                   for row in digest["items"] if re.search(edges, row["title"], re.I)][:2]
        result.append({**item, "trend_mentions": related} if related else item)
    return result
