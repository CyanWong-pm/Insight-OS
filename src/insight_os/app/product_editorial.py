"""Durable selection, research and independent release of daily product reports."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
import fcntl
import hashlib
import json
from time import time

from .product_board import is_product_entry
from .runtime import safe_error
from .store import dump, now, uid


def create_tables(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS product_editorial_items (
            edition_date TEXT NOT NULL, item_id TEXT NOT NULL, candidate_id TEXT,
            item TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'candidate',
            commission TEXT NOT NULL DEFAULT '{}', progress TEXT NOT NULL DEFAULT '[]',
            review TEXT NOT NULL DEFAULT '{}', checkpoint TEXT NOT NULL DEFAULT '{}',
            retry_at REAL NOT NULL DEFAULT 0, approved_revision_id TEXT, updated_at TEXT NOT NULL,
            PRIMARY KEY (edition_date,item_id)
        );
        CREATE INDEX IF NOT EXISTS editorial_candidate ON product_editorial_items(candidate_id,edition_date);
        CREATE TABLE IF NOT EXISTS product_editorial_reports (
            id TEXT PRIMARY KEY, edition_date TEXT NOT NULL, item_id TEXT NOT NULL,
            report TEXT NOT NULL, review TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS product_editorial_selection (
            edition_date TEXT PRIMARY KEY, shortlist TEXT NOT NULL, result TEXT,
            retry_at REAL NOT NULL DEFAULT 0, error TEXT, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS product_editorial_attempts (
            id TEXT PRIMARY KEY, edition_date TEXT NOT NULL, item_id TEXT NOT NULL,
            checkpoint TEXT NOT NULL, review TEXT NOT NULL, created_at TEXT NOT NULL
        );
    """)


def register_items(db, day, items):
    for item in items:
        db.execute("""INSERT OR IGNORE INTO product_editorial_items
                   (edition_date,item_id,candidate_id,item,updated_at) VALUES (?,?,?,?,?)""",
                   (str(day), item["id"], item.get("candidate_id") or item["id"], dump(item), now()))


def _public(row):
    return {**{key: row[key] for key in ("edition_date", "item_id", "state", "approved_revision_id", "updated_at")},
            **{key: json.loads(row[key]) for key in ("commission", "progress", "review")}}


def detail(store, day, item_id):
    with store.connection() as db:
        row = db.execute("""SELECT i.edition_date,i.item_id,i.state,i.commission,i.progress,i.review,
                         i.approved_revision_id,i.updated_at,r.report FROM product_editorial_items i
                         LEFT JOIN product_editorial_reports r ON r.id=i.approved_revision_id
                         WHERE i.edition_date=? AND i.item_id=?""", (str(day), item_id)).fetchone()
        if row is None:
            return None
        # Read only editorial decisions out of private revisions, never their draft body.
        history = db.execute("""WITH attempts AS (
                            SELECT checkpoint,created_at AS stamp FROM product_editorial_attempts
                            WHERE edition_date=? AND item_id=?
                            UNION ALL SELECT checkpoint,updated_at FROM product_editorial_items
                            WHERE edition_date=? AND item_id=?
                            ) SELECT json_extract(revision.value,'$.review') AS verdict
                            FROM attempts, json_each(attempts.checkpoint,'$.revisions') AS revision
                            WHERE json_type(revision.value,'$.review')='object'
                            ORDER BY stamp,CAST(revision.key AS INTEGER)""",
                             (str(day), item_id, str(day), item_id)).fetchall()
    decisions = [json.loads(r["verdict"]) for r in history]
    review_history = [{k: v.get(k) for k in ("decision","reason","issues","revision","reviewed_at")} for v in decisions]
    return {**_public(row), "review_history": review_history, "report": json.loads(row["report"]) if row["report"] else None}


def current_for_candidate(store, candidate_id, latest_day=None):
    with store.connection() as db:
        row = db.execute("""SELECT edition_date,item_id,state,commission,progress,review,approved_revision_id,updated_at
                         FROM product_editorial_items WHERE (candidate_id=? OR item_id=?) AND edition_date<=?
                         ORDER BY edition_date DESC LIMIT 1""", (candidate_id, candidate_id, str(latest_day or date.max))).fetchone()
    return _public(row) if row else None


def attach_states(store, day, board):
    with store.connection() as db:
        rows = db.execute("""SELECT item_id,state,approved_revision_id FROM product_editorial_items
                         WHERE edition_date=?""", (str(day),)).fetchall()
    states = {r["item_id"]: {"state": r["state"], "approved_revision_id": r["approved_revision_id"]} for r in rows}
    for item in board.get("items", []):
        if item["id"] in states:
            item["editorial"] = states[item["id"]]
            item["editorial_version"] = 1


@contextmanager
def _lock(store, day, key):
    directory = store.data_dir / "cache" / "product-editorial"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(dump([day, key]).encode()).hexdigest() + ".lock")
    with path.open("a+b") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def _choose(store, day, items, config, select):
    # One frozen shortlist per edition. New arrivals can be explicitly commissioned.
    with _lock(store, day, "selection") as locked:
        if not locked:
            return
        with store.connection(write=True) as db:
            row = db.execute("SELECT * FROM product_editorial_selection WHERE edition_date=?", (day,)).fetchone()
            if row and (row["result"] or row["retry_at"] > time()):
                return
            if row:
                items = [item for item in json.loads(row["shortlist"]) if is_product_entry(item)]
            else:
                # Freeze only the original passages the reader actually obtained,
                # never the reader's own summary or text from unapproved drafts.
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_domain_insights'").fetchone():
                    readings = {row[0]: json.loads(row[1]) for row in db.execute(
                        "SELECT item_id,payload FROM daily_domain_insights WHERE edition_date=? AND board='product_reading'",
                        (day,))}
                    items = [{**item, "primary_evidence": [
                        source for source in readings.get(item["id"], {}).get("sources", [])
                        if source.get("kind") in {"homepage", "docs", "pricing"}][:3]} for item in items]
                db.execute("INSERT INTO product_editorial_selection(edition_date,shortlist,updated_at) VALUES(?,?,?)",
                           (day, dump(items), now()))
            rows = db.execute("""SELECT item,commission FROM product_editorial_items WHERE edition_date<?
                              AND json_extract(commission,'$.question') IS NOT NULL
                              ORDER BY edition_date DESC LIMIT 24""", (day,)).fetchall()
        history = [{"title": json.loads(r["item"])["title"], "question": json.loads(r["commission"])["question"]} for r in rows]
        limit = max(0, min(6, int(config.get("product_editorial_limit", 2))))
        try:
            result = select(items, history, config=config, limit=limit)
        except Exception as error:
            with store.connection(write=True) as db:
                reason = safe_error(error, config)
                db.execute("UPDATE product_editorial_selection SET error=?,retry_at=?,updated_at=? WHERE edition_date=?",
                           (reason, time() + 900, now(), day))
                db.execute("""UPDATE product_editorial_items SET progress=?,updated_at=? WHERE edition_date=?
                           AND state='candidate' AND commission='{}'""", (dump(["深读安排待重试：" + reason]), now(), day))
            return
        with store.connection(write=True) as db:
            for group in ("selected", "deferred"):
                for decision in result[group]:
                    commission = {**decision, "origin": "leader"}
                    chosen = group == "selected"
                    db.execute("""UPDATE product_editorial_items SET state=?,commission=?,progress=?,updated_at=?
                               WHERE edition_date=? AND item_id=? AND state='candidate'""",
                               ("selected" if chosen else "candidate", dump(commission),
                                dump(["已安排深读，等待调研。" if chosen else "本期未安排深读，可按需补充调研。"]), now(), day, decision["item_id"]))
            db.execute("UPDATE product_editorial_selection SET result=?,error=NULL,retry_at=0,updated_at=? WHERE edition_date=?",
                       (dump(result), now(), day))


def _manual_commission(item):
    return {"origin": "user", "item_id": item["id"], "reason": "用户指定深读。", "unknowns": [],
            "question": f"{item['title']} 解决什么具体问题，实际使用步骤、成本和限制有哪些公开依据？"}


def _research_one(store, day, item, config, run, cancelled, *, manual=False, refresh=False):
    identity = (day, item["id"])
    with _lock(store, day, ["product", item["id"]]) as locked:
        if not locked:
            return "running"
        with store.connection(write=True) as db:
            row = db.execute("SELECT * FROM product_editorial_items WHERE edition_date=? AND item_id=?", identity).fetchone()
            state = row["state"]
            if state == "approved" and not (manual and refresh):
                return state
            if state in {"candidate", "needs_materials"} and not manual:
                return state
            if state == "retry" and row["retry_at"] > time() and not manual:
                return state
            checkpoint = json.loads(row["checkpoint"])
            commission = json.loads(row["commission"])
            if not commission.get("question"):
                commission = _manual_commission(item)
            if state in {"approved", "needs_materials"} and manual:
                db.execute("INSERT INTO product_editorial_attempts VALUES(?,?,?,?,?,?)",
                           (uid("attempt"), *identity, row["checkpoint"], row["review"], now()))
                old = json.loads(row["review"])
                if old:
                    commission["previous_review"] = old
                from .product_editorial_research import renewed_checkpoint
                checkpoint = renewed_checkpoint(checkpoint) if checkpoint else {}
            db.execute("""UPDATE product_editorial_items SET state='researching',commission=?,checkpoint=?,
                       progress=?,retry_at=0,updated_at=? WHERE edition_date=? AND item_id=?""",
                       (dump(commission), dump(checkpoint), dump(["研究员正在核对素材。"]), now(), *identity))

        def save(data):
            phase = data.get("phase")
            stage = phase if phase in {"reviewing", "revising"} else "researching"
            default = {"reviewing": "审稿人正在核对图文稿。", "revising": "研究员正在处理退回意见。",
                       "researching": "研究员正在调查、整理证据和撰写报告。"}
            progress = [s[:420] for s in data.get("progress", []) if isinstance(s, str)][-24:] or [default[stage]]
            with store.connection(write=True) as db:
                db.execute("""UPDATE product_editorial_items SET state=?,checkpoint=?,progress=?,updated_at=?
                           WHERE edition_date=? AND item_id=?""", (stage, dump(data), dump(progress), now(), *identity))
        try:
            result = run({**item, "edition_date": day}, commission, store=store, config=config, checkpoint=checkpoint, save=save, cancelled=cancelled)
            if cancelled():
                return "running"
            state = result["state"]
            review = result.get("review") or {}
            if state not in {"approved", "needs_materials", "retry"}:
                raise ValueError("研究任务未提交有效状态。")
            if state == "approved":
                from .product_editorial_research import report_fingerprint
                report = result.get("report")
                if not report or review.get("decision") != "approved" or review.get("report_fingerprint") != report_fingerprint(report):
                    raise ValueError("正式报告需要与本版图文完全匹配的独立审稿记录。")
            with store.connection(write=True) as db:
                revision = row["approved_revision_id"]
                if state == "approved":
                    revision = uid("reviewed")
                    report = {**result["report"], "status": "ready", "item_id": item["id"], "board": "products",
                              "edition_date": day, "approved_revision_id": revision, "updated_at": now()}
                    db.execute("INSERT INTO product_editorial_reports VALUES(?,?,?,?,?,?)",
                               (revision, *identity, dump(report), dump(review), now()))
                last = db.execute("SELECT progress FROM product_editorial_items WHERE edition_date=? AND item_id=?", identity).fetchone()
                lines = json.loads(last["progress"])
                reason = (result.get("reason") or review.get("reason") or "").strip()
                if state == "approved":
                    lines.append("审稿已通过，完整图文版本已保存。")
                elif reason:
                    lines.append(reason[:420])
                db.execute("""UPDATE product_editorial_items SET state=?,review=?,approved_revision_id=?,
                           retry_at=?,updated_at=?,progress=? WHERE edition_date=? AND item_id=?""",
                           (state, dump(review), revision, time() + 900 if state == "retry" else 0, now(), dump(lines[-24:]), *identity))
            return state
        except Exception as error:
            with store.connection(write=True) as db:
                db.execute("""UPDATE product_editorial_items SET state='retry',progress=?,retry_at=?,updated_at=?
                           WHERE edition_date=? AND item_id=?""",
                           (dump(["任务待重试：" + safe_error(error, config)]), time() + 900, now(), *identity))
            return "retry"


def prepare(store, day, items, config, *, item_id=None, refresh=False, cancelled=lambda: False, select=None, run=None):
    from .product_editorial_research import run_research
    from .product_editorial_selection import select_products

    day = date.fromisoformat(str(day)).isoformat()
    items = [item for item in items if is_product_entry(item)]
    with store.connection(write=True) as db:
        register_items(db, day, items)
    if not items or cancelled():
        return {}
    if item_id is None:
        from functools import partial
        _choose(store, day, items, config, select or partial(select_products, store=store))
        # Finish the frozen shortlist even if a source refresh reorders the board.
        with store.connection() as db:
            works = db.execute("SELECT item FROM product_editorial_items WHERE edition_date=? ORDER BY rowid", (day,)).fetchall()
        items = [item for row in works if is_product_entry(item := json.loads(row["item"]))]
    else:
        items = [item for item in items if item["id"] == item_id]
    def process(item):
        if cancelled():
            return "running"
        return _research_one(store, day, item, config, run or run_research, cancelled, manual=item_id is not None, refresh=refresh)
    counts = {}
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="product-research") as pool:
        for state in pool.map(process, items):
            counts[state] = counts.get(state, 0) + 1
    return counts
