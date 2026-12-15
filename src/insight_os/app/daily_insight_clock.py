"""Morning analysis and user-requested reading share the same persisted insights."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import fcntl
import json
import logging
from threading import Event, Thread
from time import time

from .daily_brief import BEIJING, INSIGHT_START, PREFETCH, _edition_boards
from .daily_community import PublicDiscussion, create_table, get_community


class InsightClock:
    def __init__(self, brief):
        self.brief = brief
        self.stopped = Event()
        self.wake = Event()
        self.threads = []
        with brief.store.connection(write=True) as db:
            create_table(db)
            db.execute("""CREATE TABLE IF NOT EXISTS daily_read_requests (
                edition_date TEXT, board TEXT, item_id TEXT, requested_at TEXT NOT NULL,
                error TEXT, PRIMARY KEY(edition_date,board,item_id))""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(daily_read_requests)")}
            for name, default in (("next_at", 0), ("translated", -1), ("stalled", 0), ("refresh_product", 0)):
                if name not in columns:
                    db.execute(f"ALTER TABLE daily_read_requests ADD COLUMN {name} INTEGER NOT NULL DEFAULT {default}")

    def request(self, day: date, board: str, item_id: str, *, refresh=False):
        self.brief.published_item(day, board, item_id)
        with self.brief.store.connection(write=True) as db:
            db.execute("""INSERT INTO daily_read_requests(edition_date, board, item_id, requested_at, refresh_product)
                VALUES(?,?,?,?,?) ON CONFLICT(edition_date,board,item_id) DO UPDATE
                SET error=NULL, stalled=0, next_at=0, refresh_product=excluded.refresh_product WHERE error IS NOT NULL""",
                       (day.isoformat(), board, item_id, datetime.now(BEIJING).isoformat(), int(refresh and board == "products")))
        self.wake.set()

    def detail(self, day: date, board: str, item_id: str, *, legacy=False) -> dict:
        from .daily_insights import get_insight
        item = self.brief.published_item(day, board, item_id, include_archived=True)
        from . import product_editorial
        editorial = product_editorial.detail(self.brief.store, day, item_id) if board == "products" else None
        insight = editorial.pop("report") if editorial is not None else None
        if not insight:
            insight = get_insight(self.brief.store, day.isoformat(), "product_reading" if editorial is not None else board, item_id)
        origin_day = item.get("stale_data_date")
        if not insight and origin_day and origin_day < day.isoformat():
            previous_insight = get_insight(self.brief.store, origin_day, board, item_id)
            if previous_insight and previous_insight.get("status") in {"ready", "partial"}:
                insight = {**previous_insight, "reused_from": origin_day, "reading_only": True}
                insight.pop("approved_revision_id", None)
        with self.brief.store.connection() as db:
            request = db.execute("SELECT error FROM daily_read_requests WHERE edition_date=? AND board=? AND item_id=?",
                                 (day.isoformat(), board, item_id)).fetchone()
            previous = None
            if editorial is not None and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_domain_insights'").fetchone():
                field = "payload" if legacy else "1"
                previous = db.execute(f"SELECT {field} FROM daily_domain_insights WHERE edition_date=? AND board=? AND item_id=?",
                                      (day.isoformat(), board, item_id)).fetchone()
        history = {"has_legacy_report": bool(previous)}
        if item.get("archived_product"):
            history["archived_product"] = True
        if legacy and previous:
            history["legacy_insight"] = json.loads(previous[0])
        article = None
        if board == "blogs" and insight and insight.get("blog_version"):
            from .daily_blog import read_blog
            article = read_blog(self.brief.store, item["id"], version=insight["blog_version"])
        if item.get("archived_product"):
            request = None
        return {**history, "insight": insight, "editorial": editorial, "blog": article,
                "community": get_community(self.brief.store, day, board, item_id),
                "requested": bool(request and not request[0]),
                "error": request[0] if request else None}

    def run_morning(self, *, include_staged=False) -> dict:
        current = self.brief.clock().astimezone(BEIJING)
        day = current.date().isoformat()
        if current.time() < (PREFETCH if include_staged else INSIGHT_START):
            return {"state": "not_due", "date": day}
        with self.brief.store.connection() as db:
            row = db.execute("SELECT payload FROM daily_editions WHERE edition_date=?", (day,)).fetchone()
            staging = db.execute("SELECT payload FROM daily_prefetch WHERE edition_date=?", (day,)).fetchone() if include_staged and not row else None
        if not row and not staging:
            return {"state": "waiting_for_sources", "date": day}
        edition = json.loads(row[0]) if row else {"boards": json.loads(staging[0])}
        boards = _edition_boards(edition, day)
        if boards.get("github"):
            from .daily_repositories import annotate_discoveries
            with self.brief.store.connection() as db:
                annotate_discoveries(db, day, boards["github"])
        with (self.brief.store.data_dir / "daily-morning-insights.lock").open("a+") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"state": "running", "date": day}
            from .daily_insights import prepare_insights
            options = {"cancelled": self.stopped.is_set, "editorial_products": True}
            if not self.brief.config().get("daily_community"):
                return prepare_insights(self.brief.store, self.brief.project_root, day, boards, **options)
            # The page can read either result as soon as it is saved. An optional
            # index outage must never delay the beginning of primary-source reading.
            batch = PublicDiscussion(self.brief.store)
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="discussion-batch") as worker:
                discussion = worker.submit(batch.run, day, boards, cancelled=self.stopped.is_set)
                primary = prepare_insights(self.brief.store, self.brief.project_root, day, boards,
                                           fetch=batch.primary_fetch, **options)
                try:
                    discussion.result()
                except Exception:
                    logging.getLogger(__name__).exception("本轮公开讨论未完成，保留四榜原文")
                return primary

    def run_request(self):
        from .daily_insights import get_insight, prepare_insights
        with (self.brief.store.data_dir / "daily-read-requests.lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            with self.brief.store.connection() as db:
                row = db.execute("""SELECT edition_date,board,item_id,translated,stalled,refresh_product FROM daily_read_requests
                                    WHERE error IS NULL AND next_at<=? ORDER BY requested_at LIMIT 1""", (time(),)).fetchone()
            if not row:
                return False
            day, board, item_id, previous, stalled, refresh = row
            identity = (day, board, item_id)
            try:
                item = self.brief.published_item(date.fromisoformat(day), board, item_id, include_archived=True)
                if item.get("archived_product"):
                    with self.brief.store.connection(write=True) as db:
                        db.execute("DELETE FROM daily_read_requests WHERE edition_date=? AND board=? AND item_id=?", identity)
                    return True
                result = prepare_insights(self.brief.store, self.brief.project_root, day, {board: {"items": [item]}},
                                          board=board, item_id=item_id, cancelled=self.stopped.is_set,
                                          continue_translation=True, editorial_products=board == "products", refresh_product=bool(refresh))
                if self.stopped.is_set():
                    return False
                report = get_insight(self.brief.store, day, board, item_id) or {}
                translation = report.get("translation", {})
                with self.brief.store.connection(write=True) as db:
                    if result.get(board, {}).get("running"):
                        db.execute("UPDATE daily_read_requests SET next_at=? WHERE edition_date=? AND board=? AND item_id=?",
                                   (time() + 30, *identity))
                    elif translation.get("pending"):
                        count = translation.get("translated", 0)
                        stalled = stalled + 1 if count == previous else 0
                        error = "译文连续多次没有进展，已保留译好的段落，可重新准备。" if stalled >= 5 else None
                        retry_at = max(time() + 30, report.get("next_retry_at") or 0)
                        db.execute("""UPDATE daily_read_requests SET translated=?,stalled=?,error=?,next_at=?
                                      WHERE edition_date=? AND board=? AND item_id=?""",
                                   (count, stalled, error, retry_at, *identity))
                    else:
                        db.execute("DELETE FROM daily_read_requests WHERE edition_date=? AND board=? AND item_id=?", identity)
            except Exception:
                logging.getLogger(__name__).exception("所选条目洞察未能完成")
                with self.brief.store.connection(write=True) as db:
                    db.execute("UPDATE daily_read_requests SET error=? WHERE edition_date=? AND board=? AND item_id=?",
                               ("本轮洞察中断，可重新准备。", day, board, item_id))
            return True

    def start(self):
        self.stopped.clear()
        self.threads = [Thread(target=self._loop, args=(manual,), name=name, daemon=True)
                        for manual, name in [(False, "daily-domain-leaders"), (True, "daily-selected-reading")]]
        for thread in self.threads:
            thread.start()

    def _loop(self, manual):
        while not self.stopped.is_set():
            try:
                if manual:
                    self.wake.clear()
                    if self.run_request():
                        continue
                else:
                    self.run_morning(include_staged=True)
            except Exception:
                logging.getLogger(__name__).exception("日报洞察调度等待下轮恢复")
            if manual:
                self.wake.wait(30)
            else:
                self.stopped.wait(60 - self.brief.clock().second)

    def stop(self):
        self.stopped.set()
        self.wake.set()
        for thread in self.threads:
            thread.join(timeout=1)
