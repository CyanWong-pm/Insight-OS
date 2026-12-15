"""Public reactions to existing entries. Independent from primary evidence and author approvals."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import logging
from threading import Lock

from . import community_sources as sources
from . import community_threads
from .community_media import search_term
from .daily_analyzers import overview_only, official_bytes
from .daily_repositories import board_entries
from .store import dump


def create_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS daily_community (
        edition_date TEXT, board TEXT, item_id TEXT, next_check REAL NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(edition_date, board, item_id))""")


def get_community(store, day, board, item_id):
    with store.connection() as db:
        row = db.execute("SELECT payload FROM daily_community WHERE edition_date=? AND board=? AND item_id=?",
                         (str(day), board, item_id)).fetchone()
    return json.loads(row[0]) if row else None


class PublicDiscussion:
    """One run, shared feed snapshots, at most three simultaneous item lookups."""
    def __init__(self, store, *, now=None, get=None, media=None):
        self.store = store
        self.now = now or datetime.now(timezone.utc)
        self.get = get or sources.get_bytes
        if media is None:
            from .community_media import digg, youtube
            media = {"YouTube": youtube, "Digg": digg}
        self.media = media
        self.feeds = {}
        self.down = set()
        self.locks = {key: Lock() for key in ("Reddit", "Digg", "YouTube", sources.DEV, sources.TECHMEME)}
        self.failures = {}
        self.issue_pages = {}
        self.issue_lock = Lock()
        self.github = None
        if get is None:
            from .public_github import PublicGitHub
            self.github = PublicGitHub()
        with store.connection(write=True) as db:
            create_table(db)

    def primary_fetch(self, url):
        """The GitHub reader and discussion panel need the same public page."""
        def read(fallback):
            if self.github and url.startswith("https://api.github.com/repos/"):
                try:
                    return self.github.read_public_api(url)
                except (OSError, ValueError):
                    pass
            return fallback(url)

        if not url.endswith("/issues?state=open&per_page=3"):
            return read(official_bytes)
        with self.issue_lock:
            if url not in self.issue_pages:
                self.issue_pages[url] = read(self.get)
            return self.issue_pages[url]

    def shared(self, name, task, *, once=False):
        # Don't retry denied public access or start dozens of timed-out CLIs.
        with self.locks[name]:
            if name in self.down:
                raise OSError("该来源本轮暂停")
            if name in self.feeds:
                return self.feeds[name]
            try:
                result = list(task())
            except Exception:
                self.failures[name] = self.failures.get(name, 0) + 1
                if once or name == "Reddit" or self.failures[name] >= 2:
                    self.down.add(name)
                raise
            if once:
                self.feeds[name] = result
            return result

    def collect(self, board, item, *, extra=False, previous=None):
        samples, coverage, seen = [], [], set()

        def query(name, lookup, limit=3):
            try:
                rows = [sources.sample(row, name, self.now) for row in lookup()]
                status = "ok"
            except Exception as exc:
                logging.getLogger(__name__).debug("讨论来源 %s 暂不可用 (%s)", name, type(exc).__name__)
                rows = [r for r in (previous or {}).get("items", []) if r["platform"] == name
                        and r.get("published_at") and sources.sample(r, name, self.now)]
                status = "partial" if rows else "failed"
            count = 0
            for row in rows:
                if not row or row["url"] in seen:
                    continue
                seen.add(row["url"])
                samples.append(row)
                count += 1
                if count == limit:
                    break
            coverage.append({"name": name, "count": count, "status": "empty" if status == "ok" and not count else status})

        if board == "products" and item.get("source") == "Product Hunt":
            query("Product Hunt", lambda: sources.launch_feedback(item), 10)
        if board == "paper":
            query("Hugging Face", lambda: community_threads.paper_comments(item, self.get))
        if board == "github":
            query("GitHub Issues", lambda: community_threads.repository_issues(item, self.primary_fetch))
        query("Hacker News", lambda: sources.hacker_news(item, self.get, self.now))
        query("Reddit", lambda: self.shared("Reddit", lambda: sources.reddit(item, self.get)))
        for name, link in (("DEV Community", sources.DEV), ("Techmeme", sources.TECHMEME)):
            def match(feed=link):
                entries = self.shared(feed, lambda: sources.articles(feed, self.get), once=True)
                return sources.related_articles(item, entries)
            query(name, match, 2)
        if extra and search_term(item):
            public = {k: item.get(k) or "" for k in ("title", "id", "url", "source_url")}
            for name, search in self.media.items():
                query(name, lambda: self.shared(name, lambda: search(public, self.store.data_dir)), 2)
        # Put one sample from each platform before additional replies from the same thread.
        visible, more, represented = [], [], set()
        for row in samples:
            (more if row["platform"] in represented else visible).append(row)
            represented.add(row["platform"])
        return {"checked_at": self.now.isoformat(), "days": sources.WINDOW, "sources": coverage,
                "items": visible + more}

    def run(self, day, boards, *, cancelled=lambda: False):
        with self.store.connection() as db:
            cached = {(row["board"], row["item_id"]) for row in db.execute(
                "SELECT board,item_id FROM daily_community WHERE edition_date=? AND next_check>?",
                (str(day), self.now.timestamp()))}
        jobs = []
        for board, bundle in boards.items():
            entries = [entry for entry in board_entries(board, bundle)
                       if entry.get("listing_kind") == "discovered" or bundle.get("status") != "stale"]
            if board == "github":
                entries.sort(key=lambda item: item.get("discovery_state") == "repeat")
            for index, item in enumerate(entries):
                if board == "github" and overview_only(item):
                    continue
                if (board, item["id"]) not in cached:
                    jobs.append((index, board, item))

        def update(job):
            if cancelled():
                return
            index, board, item = job
            key = (str(day), board, item["id"])
            try:
                previous = get_community(self.store, *key)
                if board == "products":
                    from .daily_insights import get_insight
                    report = get_insight(self.store, *key) or {}
                    homepage = next((s["url"] for s in report.get("sources", []) if s.get("kind") == "homepage"), None)
                    if homepage:
                        item = {**item, "url": homepage}
                packet = self.collect(board, item, extra=index < 3, previous=previous)
                with self.store.connection(write=True) as db:
                    db.execute("INSERT OR REPLACE INTO daily_community VALUES(?,?,?,?,?)",
                               (*key, (self.now + timedelta(hours=6)).timestamp(), dump(packet)))
            except Exception:
                logging.getLogger(__name__).exception("单条讨论检索中断，保留原文和上次记录")

        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="public-discussion") as pool:
            list(pool.map(update, sorted(jobs, key=lambda job: job[0])))
