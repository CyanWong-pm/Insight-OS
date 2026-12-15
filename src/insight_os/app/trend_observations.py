"""Store source samples and compare like-for-like observations for the daily brief."""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from math import sqrt
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .store import AppStore, dump


# A retry can improve an incomplete sample. A completed slot is immutable.
QUALITY = {"failed": 0, "cache": 1, "partial": 2, "ok": 3, "empty": 3}
PRIORITY = {"new": 0, "up": 0, "returning": 0, "retitled": 0,
            "baseline": 1, "down": 2, "steady": 2, "seen": 2,
            "partial": 3, "cache": 3}


def _stamp(value: datetime | str) -> str:
    moment = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("观测时间需要带时区")
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _article_url(value: str) -> str:
    """Drop tracking parameters while preserving article IDs and query order."""
    try:
        parts = urlsplit(value)
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.port not in {None, 80, 443} or "\\" in value
                or any(ord(char) < 32 for char in value)):
            return ""
        params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                  if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}]
        return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", urlencode(params), ""))
    except ValueError:
        return ""


def _normalize(batch: dict) -> list[dict]:
    rows = []
    ids, urls = set(), set()
    for raw in batch.get("items", ()):
        title = str(raw.get("title") or "").strip()
        url = _article_url(str(raw.get("url") or "").strip())
        item_id = str(raw.get("id") or url)
        if item_id.startswith(("http://", "https://")):
            item_id = _article_url(item_id) or url
        if not title or not url or item_id in ids or url in urls:
            continue
        ids.add(item_id)
        urls.add(url)
        rank = raw.get("rank")
        row = {k: raw[k] for k in ("matched_keywords", "published_at", "updated_at", "source_url", "summary")
               if k in raw}
        rows.append({**row, "item_id": item_id, "title": title, "url": url,
                     "rank": rank if batch["kind"] == "ranked" and type(rank) is int and rank > 0 else None})
    if batch["kind"] == "ranked":
        rows.sort(key=lambda row: (row["rank"] is None, row["rank"] or 0))
    return rows


def _create_tables(db):
    # Individual statements preserve AppStore's BEGIN IMMEDIATE transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS trend_samples (
        source_id TEXT NOT NULL, scope TEXT NOT NULL, batch_id TEXT NOT NULL, observed_at TEXT NOT NULL,
        kind TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(source_id, scope, batch_id))""")
    db.execute("""CREATE INDEX IF NOT EXISTS trend_samples_history
                  ON trend_samples(source_id,scope,kind,observed_at)""")
    db.execute("""CREATE TABLE IF NOT EXISTS trend_first_seen (
        source_id TEXT NOT NULL, scope TEXT NOT NULL, kind TEXT NOT NULL, item_id TEXT NOT NULL, first_at TEXT NOT NULL,
        PRIMARY KEY(source_id, scope, kind, item_id))""")


def _save(db, batch: dict, observed_at: str) -> dict:
    source = batch["source_id"]
    scope = str(batch.get("scope") or "")
    batch_id = str(batch.get("batch_id") or observed_at)
    status = batch["status"]
    kind = batch["kind"]
    if status not in QUALITY or kind not in {"ranked", "feed"}:
        raise ValueError("不支持的榜单状态或类型")
    previous = db.execute("SELECT status,payload FROM trend_samples WHERE source_id=? AND scope=? AND batch_id=?",
                          (source, scope, batch_id)).fetchone()
    if previous and QUALITY[previous["status"]] >= QUALITY[status]:
        return json.loads(previous["payload"])

    rows = [] if status in {"failed", "empty"} else _normalize(batch)
    sample = {"source_id": source, "scope": scope, "batch_id": batch_id, "kind": kind, "status": status,
              "source_name": batch.get("source_name") or source, "observed_at": observed_at,
              "message": batch.get("message") or "", "items": rows}
    # This measures the sampled titles and their ordering, not the upstream publication date.
    signature = [(r["item_id"], r["url"], r["rank"], r["title"]) for r in rows]
    sample["fingerprint"] = sha256(dump(signature).encode()).hexdigest()
    for key in ("provider", "source_url", "upstream_updated_at", "nodes", "received_count", "matched_count"):
        if batch.get(key) is not None:
            sample[key] = batch[key]
    db.execute("""INSERT INTO trend_samples(source_id,scope,batch_id,observed_at,kind,status,payload)
                  VALUES (?,?,?,?,?,?,?) ON CONFLICT(source_id,scope,batch_id) DO UPDATE SET
                  observed_at=excluded.observed_at,kind=excluded.kind,status=excluded.status,payload=excluded.payload""",
               (source, scope, batch_id, observed_at, kind, status, dump(sample)))
    if status == "ok":
        db.executemany("""INSERT INTO trend_first_seen VALUES (?,?,?,?,?)
                          ON CONFLICT(source_id,scope,kind,item_id) DO UPDATE SET first_at=min(first_at,excluded.first_at)""",
                       ((source, scope, kind, row["item_id"], observed_at) for row in rows))
    return sample


def _change(sample, row, previous, old, first_at):
    status = sample["status"]
    if status == "cache":
        return "cache", "上游缓存"
    if status == "partial":
        return "partial", "本次采样不完整"
    if previous is None:
        return "baseline", "首次采样"
    if old is None:
        if first_at and first_at < sample["observed_at"]:
            return "returning", "再次进入本次样本"
        return "new", "新进本次榜单" if sample["kind"] == "ranked" else "新见分享"
    rank, was = row["rank"], old["rank"]
    if rank is not None and was is not None and rank != was:
        return ("up" if rank < was else "down"), f"第 {was} → 第 {rank}"
    if row["title"] != old["title"]:
        return "retitled", "标题更新"
    if rank is not None and was == rank:
        return "steady", "名次持平"
    return "seen", "已见"


def _ranking_window(db, sample):
    """At most 12 distinct confirmed rank snapshots in the preceding seven days."""
    if sample["kind"] != "ranked" or sample["status"] not in {"ok", "empty"}:
        return []
    stamp = sample["observed_at"]
    start = _stamp(datetime.fromisoformat(stamp) - timedelta(days=7))
    history = db.execute("""SELECT payload FROM trend_samples WHERE source_id=? AND scope=?
        AND kind='ranked' AND status IN ('ok','empty') AND observed_at BETWEEN ? AND ?
        ORDER BY observed_at DESC,batch_id DESC""", (sample["source_id"], sample["scope"], start, stamp))
    distinct = set()
    snapshots = []
    for record in history:
        items = json.loads(record[0])["items"]
        # A headline edit or another fetch of the same ordering supplies no new rank evidence.
        signature = tuple((row["item_id"], row["rank"]) for row in items)
        if signature in distinct:
            continue
        distinct.add(signature)
        by_id = {row["item_id"]: row["rank"] for row in items}
        by_url = {row["url"]: row["rank"] for row in items}
        snapshots.append((by_id, by_url))
        if len(snapshots) == 12:
            break
    return snapshots


def _rank_metrics(row, window):
    ranks = [by_id.get(row["item_id"], by_url.get(row["url"])) for by_id, by_url in window]
    observed = [rank for rank in ranks if rank is not None]
    high = sum(rank <= 5 for rank in observed)
    score = None
    if observed and row["rank"] is not None:
        strength = sum(1 / sqrt(rank) for rank in observed) / len(observed)
        coverage = len(observed) / len(window)
        score = round(100 * (0.6 * strength + 0.3 * coverage + 0.1 * high / len(observed)), 2)
    return {"trend_score": score, "sample_count": len(window),
            "appearance_count": len(observed), "high_rank_count": high}


def _compare(db, sample: dict) -> tuple[list, dict]:
    source, kind, stamp = sample["source_id"], sample["kind"], sample["observed_at"]
    previous_row = db.execute("""SELECT payload FROM trend_samples WHERE source_id=? AND scope=? AND kind=?
        AND status IN ('ok','empty') AND observed_at < ? ORDER BY observed_at DESC,batch_id DESC LIMIT 1""",
                              (source, sample["scope"], kind, stamp)).fetchone()
    previous = json.loads(previous_row[0]) if previous_row else None
    prior = previous["items"] if previous else []
    by_id = {item["item_id"]: item for item in prior}
    by_url = {item["url"]: item for item in prior}
    window = _ranking_window(db, sample)
    rows = []
    for row in sample["items"]:
        old = by_id.get(row["item_id"]) or by_url.get(row["url"])
        first = db.execute("""SELECT first_at FROM trend_first_seen WHERE source_id=? AND scope=? AND kind=?
                              AND item_id=? AND first_at<=?""",
                           (source, sample["scope"], kind, row["item_id"], stamp)).fetchone()
        first_at = first[0] if first else None
        change, label = _change(sample, row, previous, old, first_at)
        identity = sha256(row["url"].encode()).hexdigest()[:24]
        rows.append({**row, "id": f"trend:{identity}", "source": sample["source_name"], "source_id": source,
                     "kind": kind, "change": change, "change_label": label, "first_seen_at": first_at,
                     "observed_at": stamp, "previous_rank": old["rank"] if old else None,
                     **_rank_metrics(row, window)})
    if kind == "ranked":
        rows.sort(key=lambda row: (PRIORITY[row["change"]], -(row["trend_score"] or 0)))
    summary = {k: v for k, v in sample.items() if k != "items"}
    summary.update(id=source, name=sample["source_name"], count=len(rows),
                   previous_observed_at=previous["observed_at"] if previous else None)
    comparable = sample["status"] in {"ok", "empty"} and previous is not None
    summary["unchanged"] = sample["fingerprint"] == previous["fingerprint"] if comparable else None
    if comparable and kind == "ranked":
        current_ids = {row["item_id"] for row in rows}
        current_urls = {row["url"] for row in rows}
        summary["absent_from_sample"] = [row for row in prior
                                          if row["item_id"] not in current_ids and row["url"] not in current_urls]
    return rows, summary


def _merge_sources(groups: list[list[dict]]) -> list[dict]:
    """Prioritize changes, rotate sources within a tier and retain each platform's order."""
    # Taking only queue heads keeps a chronological feed in its original order.
    queues = deque(deque(group) for group in groups if group)
    merged = {}
    while queues:
        best = min(PRIORITY[group[0]["change"]] for group in queues)
        while PRIORITY[queues[0][0]["change"]] != best:
            queues.rotate(-1)
        group = queues.popleft()
        row = group.popleft()
        if group:
            queues.append(group)
        entry = merged.setdefault(row["url"], {**row, "sources": []})
        entry["sources"].append({key: row[key] for key in
                                 ("source_id", "source", "item_id", "rank", "previous_rank",
                                  "change", "change_label", "observed_at", "trend_score",
                                  "sample_count", "appearance_count", "high_rank_count")})
    return list(merged.values())


def update_observations(store: AppStore, batches: list[dict], *, observed_at: datetime | str) -> dict:
    """Store this poll and return ranked leads and source coverage for these batches."""
    stamp = _stamp(observed_at)
    groups, sources = [], []
    with store.connection(write=True) as db:
        _create_tables(db)
        for batch in batches:
            sample = _save(db, batch, stamp)
            items, source = _compare(db, sample)
            groups.append(items)
            sources.append(source)
    return {"items": _merge_sources(groups), "sources": sources, "observed_at": stamp}
