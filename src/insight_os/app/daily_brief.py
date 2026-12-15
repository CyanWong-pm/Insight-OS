"""Atomic Beijing morning editions, shared by the local app and scheduled CLI."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time, timedelta
from itertools import chain
import fcntl
import json
import logging
from pathlib import Path
from threading import Event, Thread
from typing import Callable
from zoneinfo import ZoneInfo

from .runtime import get_runtime_config, prepare_runtime, safe_error
from .store import AppStore, dump
from .product_board import is_product_entry
from .daily_repositories import annotate_discoveries, board_entries, repository_history, select_supplements

BEIJING = ZoneInfo("Asia/Shanghai")
PREFETCH = time(4, 45)
PREPARE = time(5, 30)
INSIGHT_START = time(6)
RELEASE = time(6, 30)
RETRIES = (time(6, 10), time(7), time(12))
BOARDS = ("products", "blogs", "github", "paper")
PRODUCT_SOURCES = {"producthunt": "Product Hunt", "reddit": "Reddit", "hackernews": "Hacker News", "github": "GitHub"}
METHOD = "汇总最近 48 小时的产品发布线索，按来源轮流取样，最多展示六款。GitHub 仓库与版本记录可作为对应产品的补充资料。"
PH_METHOD = ("按太平洋时间读取 Product Hunt 当日精选榜前 50 项，保留其中符合 AI 方向的产品。"
             "按平台公布的日排名展示，未公布名次的排在已排名产品之后，按票数排序。"
             "关联仓库、发布者说明和社区讨论仅用于补充资料。")


def visible_date(now: datetime) -> date:
    local = now.astimezone(BEIJING)
    return local.date() if local.time() >= RELEASE else local.date() - timedelta(days=1)


def _release(day: date) -> datetime:
    return datetime.combine(day, RELEASE, BEIJING)


def _source_intro(item):
    # Older editions sometimes copied a V3 report into the candidate teaser.
    # Current editorial items use only the source introduction (and its own translation).
    if item.get("editorial_version") == 1 and "content" in item and item.get("summary") != item["content"]:
        item["summary"] = item["content"]
        item.pop("summary_zh", None)
    return item


def _edition_boards(edition, day):
    from .daily_repositories import attach_discovered_repositories
    boards = edition.get("boards", {})
    products = boards.get("products")
    stale_products = products and products.get("status") == "stale" and products.get("data_date") != str(day)
    # The Trending feed has its own collection clock. Never label a repository
    # found only in a previous day's fallback as a discovery from this edition.
    if stale_products:
        fresh = products.get("discovered_repositories", []) if products.get("repositories_date") == str(day) else []
        attach_discovered_repositories({**boards, "products": {"discovered_repositories": fresh}})
    else:
        attach_discovered_repositories(boards)
    if products:
        products["items"] = [item for item in products.get("items", []) if is_product_entry(item)]
        products.pop("discovered_repositories", None)
        products["method"] = PH_METHOD if products.get("product_day") else METHOD
        if not products["items"] and products.get("status") == "ok":
            products["status"] = "empty"
    return boards


def _product_rows(board):
    products = []
    repositories = list(board.get("discovered_repositories", []))
    for item in board.get("items", []):
        if is_product_entry(item):
            products.append(item)
        else:
            repositories.append(item)
    return products, repositories


class DailyBrief:
    def __init__(self, store: AppStore, config: Callable[[], dict], *, project_root: Path | None = None,
                 clock=None, collect=None):
        self.store = store
        self.config = config
        self.project_root = project_root
        self.clock = clock or (lambda: datetime.now(BEIJING))
        self.collect = collect or self._collect
        with store.connection(write=True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS daily_editions (edition_date TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS daily_prefetch (edition_date TEXT PRIMARY KEY, payload TEXT NOT NULL)")

    def view(self, day: date | None = None, *, product_item: str | None = None) -> dict:
        target = visible_date(self.clock())
        with self.store.connection() as db:
            available = [row[0] for row in db.execute("SELECT edition_date FROM daily_editions WHERE edition_date <= ? ORDER BY edition_date DESC", (target.isoformat(),))]
            requested = day.isoformat() if day else (available[0] if available else None)
            if requested and requested not in available:
                raise KeyError("这一天的日报尚未发布")
            row = db.execute("SELECT payload FROM daily_editions WHERE edition_date=?", (requested,)).fetchone()
        edition = json.loads(row[0]) if row else {}
        archived = self._archived_product(requested, edition, product_item) if edition and product_item else None
        boards = _edition_boards(edition, requested)
        if requested and boards.get("github"):
            from .daily_trends import attach_github_changes
            with self.store.connection() as db:
                attach_github_changes(db, requested, boards["github"])
                annotate_discoveries(db, requested, boards["github"])
        self._editorial_intros(requested, boards)
        if boards and self.project_root:
            from .daily_reading import apply_cached_reading
            apply_cached_reading(self.store, boards)
        if not edition:
            status = "waiting"
        elif not day and requested != target.isoformat():
            status = "stale"
        else:
            status = "ready" if all(board["status"] in {"ok", "empty"} for board in boards.values()) else "partial"
        return {"date": requested, "target_date": target.isoformat(), "status": status, "available_dates": available,
                "release_at": _release(date.fromisoformat(requested) if requested else target).isoformat(),
                "collected_at": edition.get("collected_at"), "boards": boards, "trends": None,
                **({"archived_product": archived} if archived else {})}

    def _archived_product(self, day, edition, item_id):
        # An earlier edition may still contain the entry; after a refresh its
        # original introduction and any approved report remain in the editorial store.
        product_board = edition.get("boards", {}).get("products") or {}
        item = next((p for p in product_board.get("items", []) if p["id"] == item_id), None)
        removed = item is None
        if removed:
            with self.store.connection() as db:
                row = db.execute("SELECT item FROM product_editorial_items WHERE edition_date=? AND item_id=?",
                                 (str(day), item_id)).fetchone()
            item = json.loads(row[0]) if row else None
        if item and (removed or not is_product_entry(item)):
            return {**_source_intro(item), "archived_product": True}
        return None

    def _editorial_intros(self, day, boards):
        product_board = boards.get("products")
        if product_board:
            from .product_editorial import attach_states
            attach_states(self.store, day, product_board)
            for item in product_board["items"]:
                _source_intro(item)

    def published_item(self, edition_date: date, board: str, item_id: str, *, include_archived=False) -> dict:
        if board not in BOARDS or edition_date > visible_date(self.clock()):
            raise KeyError("日报条目尚未发布")
        with self.store.connection() as db:
            row = db.execute("SELECT payload FROM daily_editions WHERE edition_date=?", (edition_date.isoformat(),)).fetchone()
        if row:
            edition = json.loads(row[0])
            if include_archived and board == "products":
                archived = self._archived_product(edition_date, edition, item_id)
                if archived:
                    return archived
            bundle = _edition_boards(edition, edition_date).get(board, {})
            items = board_entries(board, bundle)
            for item in items:
                if item.get("id") == item_id:
                    if board == "products":
                        from .product_editorial import attach_states
                        attach_states(self.store, edition_date, {"items": [item]})
                        _source_intro(item)
                    if bundle.get("status") == "stale" and item.get("listing_kind") != "discovered":
                        item["stale_data_date"] = bundle.get("data_date")
                    return item
        raise KeyError("日报条目不存在")

    @staticmethod
    def _due(key: str, prior: dict | None, last: str | None, current: datetime, retry_failed: bool) -> bool:
        if not prior or not last:
            return True
        checked = datetime.fromisoformat(last)
        if key == "blogs" and current.time() >= RELEASE and current - checked >= timedelta(hours=1):
            return True
        if prior["status"] in {"ok", "empty"} or (key == "paper" and prior["status"] == "partial" and prior["items"]):
            return False
        if retry_failed:
            return True
        return any(checked < datetime.combine(current.date(), slot, BEIJING) <= current for slot in RETRIES)

    def prepare(self, *, retry_failed: bool = False, retry_board: str | None = None) -> dict:
        result = self._prepare(retry_failed or bool(retry_board), retry_board)
        if self.project_root and self.clock().astimezone(BEIJING).time() >= INSIGHT_START and result["state"] in {"prepared", "current"}:
            # The edition already exists and readers can open it during enrichment.
            with self.store.connection() as db:
                row = db.execute("SELECT payload FROM daily_editions WHERE edition_date=?", (result["date"],)).fetchone()
            if row:
                from .daily_reading import enrich_daily_reading
                try:
                    boards = _edition_boards(json.loads(row[0]), result["date"])
                    self._editorial_intros(result["date"], boards)
                    enrich_daily_reading(self.store, self.project_root, boards)
                except Exception:
                    logging.getLogger(__name__).exception("日报中文导读暂未补齐")
        return result

    def _prepare(self, retry_failed: bool, retry_board: str | None = None) -> dict:
        current = self.clock().astimezone(BEIJING)
        if current.time() < PREFETCH:
            return {"state": "not_due", "date": current.date().isoformat()}
        day = current.date().isoformat()
        with (self.store.data_dir / "daily-edition.lock").open("a+") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"state": "running", "date": day}
            with self.store.connection() as db:
                cached = db.execute("SELECT payload FROM daily_prefetch WHERE edition_date=?", (day,)).fetchone()
                prefetch = json.loads(cached[0]) if cached else {}
                early = current.time() < PREPARE
                if early and {"blogs", "paper"}.issubset(prefetch):
                    return {"state": "prefetched", "date": day}
                row = db.execute("SELECT payload FROM daily_editions WHERE edition_date=?", (day,)).fetchone()
                edition = json.loads(row[0]) if row else {"boards": {}, "checked": {}}
                staging = early or row is None
                keys = ("blogs", "paper") if early else BOARDS
                due = [k for k in keys if self._due(k, edition["boards"].get(k), edition["checked"].get(k), current, retry_failed)]
                if row and retry_board is not None:
                    due = [key for key in due if key == retry_board]
                if not due:
                    return {"state": "current", "date": day}
                last = db.execute("SELECT payload FROM daily_editions WHERE edition_date < ? ORDER BY edition_date DESC LIMIT 1", (day,)).fetchone()
                old = json.loads(last[0])["boards"] if last else {}
                repo_history = repository_history(db, day) if "github" in due else {}
                seen_papers = set()
                if "paper" in due:
                    for row in db.execute("SELECT json_extract(payload,'$.boards.paper.items') FROM daily_editions WHERE edition_date < ?", (day,)):
                        seen_papers.update(item["id"] for item in json.loads(row[0] or "[]") if item.get("id"))
            config = self.config()
            with ThreadPoolExecutor(max_workers=len(due), thread_name_prefix="daily-source") as pool:
                reused = {key: prefetch[key] for key in due if key not in edition["checked"] and key in prefetch
                          and prefetch[key]["status"] in {"ok", "partial"} and prefetch[key]["items"]}
                pending = {key: pool.submit(self.collect, key, current, seen_papers, config, key not in edition["checked"]) for key in due if key not in reused}
                # Fill the staging snapshot in completion order. Readers still switch atomically.
                by_future = {future: key for key, future in pending.items()}
                ready = (by_future[future] for future in as_completed(by_future))
                for key in chain(reused, ready):
                    try:
                        result = reused[key] if key in reused else pending[key].result()
                    except Exception as exc:
                        result = {"status": "failed", "items": [], "sources": [], "method": METHOD if key == "products" else "",
                                  "message": safe_error(exc, config)}
                    checked = self.clock().astimezone(BEIJING).isoformat()
                    previous = edition["boards"].get(key) or old.get(key) or {}
                    result = self._merge_board(key, result, previous, day, checked)
                    if key == "github":
                        select_supplements(result, day, repo_history)
                    edition["boards"][key] = result
                    edition["checked"][key] = checked
                    if staging:
                        with self.store.connection(write=True) as db:
                            db.execute("INSERT OR REPLACE INTO daily_prefetch VALUES (?,?)",
                                       (day, dump(edition["boards"])))
            edition["boards"] = {key: edition["boards"][key] for key in BOARDS if key in edition["boards"]}
            edition["collected_at"] = self.clock().astimezone(BEIJING).isoformat()
            with self.store.connection(write=True) as db:
                if early:
                    db.execute("INSERT OR REPLACE INTO daily_prefetch VALUES (?,?)", (day, dump(edition["boards"])))
                    return {"state": "prefetched", "date": day, "updated": due}
                if "products" in due:
                    product_board = edition["boards"]["products"]
                    if product_board.get("data_date") == day and product_board.get("items"):
                        from .product_editorial import register_items
                        product_board["editorial_version"] = 1
                        for item in product_board["items"]:
                            item["editorial_version"] = 1
                        register_items(db, day, product_board["items"])
                db.execute("INSERT INTO daily_editions(edition_date,payload) VALUES (?,?) ON CONFLICT(edition_date) DO UPDATE SET payload=excluded.payload", (day, dump(edition)))
                db.execute("DELETE FROM daily_prefetch WHERE edition_date<=?", (day,))
            return {"state": "prepared", "date": day, "updated": due,
                    "boards": {k: {"status": v["status"], "count": len(v["items"])} for k, v in edition["boards"].items()}}

    @staticmethod
    def _merge_board(key, result, previous, day, checked):
        result = {**result, "data_date": day, "collected_at": result.get("collected_at") or checked,
                  "checked_at": checked}
        if key == "products":
            # Filter both snapshots before fallbacks and rank preservation so a
            # retired repository cannot reserve a product slot on every refresh.
            retained, prior_repos = _product_rows(previous)
            result["items"], fresh_repos = _product_rows(result)
            if previous.get("data_date") == day:
                fresh_repos = prior_repos + fresh_repos
            if fresh_repos:
                result["discovered_repositories"] = list({item["id"]: item for item in fresh_repos}.values())
            previous = {**previous, "items": retained}
            if result.get("product_day"):
                # Preserve the ordered snapshot of a single PH day. A failed PH
                # request cannot turn an earlier cross-platform board into a Top list.
                result["repositories_date"] = day
                if not previous.get("product_day"):
                    previous = {}
                if not result["items"] and previous.get("items") and (
                    result["status"] == "failed" or previous["product_day"] == result["product_day"]
                ):
                    result.update(status="stale", items=previous["items"], product_day=previous["product_day"],
                                  collected_at=previous["collected_at"], data_date=previous["data_date"],
                                  message="本次未取得有效日榜，保留上次成功读取的 Product Hunt 榜单。")
                return result
            if not result["items"] and result["status"] == "ok":
                result["status"] = "empty"
        if result["status"] == "failed" and previous.get("items"):
            return {**result, "status": "stale", "items": previous["items"], "method": previous["method"],
                    "data_date": previous["data_date"], "collected_at": previous["collected_at"],
                    "message": "本次读取失败，展示上次取得的内容。" + (result.get("message") or "")}
        if key == "products" and previous.get("data_date") == day and previous.get("items"):
            from .discovery import MAX_PRODUCTS
            # Keep an edition's existing links and rank. A retry may update evidence
            # or fill a vacant slot; its source coverage describes this actual attempt.
            fresh = {row["id"]: row for row in result["items"]}
            ordered = []
            for item in previous["items"]:
                update = fresh.pop(item["id"], None)
                retained = update or {**item, "discovery_as_of": item.get("discovery_as_of") or previous.get("collected_at")}
                ordered.append(_source_intro({**retained, "editorial_version": 1}))
            result["items"] = (ordered + list(fresh.values()))[:MAX_PRODUCTS]
            if result["status"] == "empty":
                result["status"] = "partial"
                result["message"] = "本轮未取得新候选，保留本期已入榜的产品。"
        if key == "blogs" and result["status"] in {"ok", "empty", "partial"}:
            old_items = {item["id"]: item for item in previous.get("items", [])}
            merged = old_items.copy() if previous.get("data_date") == day else {}
            for item in result["items"]:
                saved = old_items.get(item["id"], {})
                if not item.get("content") and saved.get("content"):
                    item = {**item, "content": saved["content"], "summary": saved.get("summary", ""),
                            "content_label": saved.get("content_label", "来源摘要"),
                            "content_as_of": saved.get("content_as_of") or previous.get("collected_at")}
                merged[item["id"]] = item
            result["items"] = sorted(merged.values(), key=lambda item: item.get("published_at") or "", reverse=True)
            if result["items"] and result["status"] == "empty":
                result["status"] = "ok"
        return result

    def _collect(self, key, current, excluded_papers, config, initial):
        if key != "products":
            from .daily_sources import collect_board
            return collect_board(key, now=current, excluded_papers=excluded_papers,
                                 paper_limit=int(config.get("daily_paper_limit", 3)))
        return self._products(current, {**config, "daily_product_top": True, "daily_product_now": current,
                                        "codex_web_search": False}, initial)

    def _products(self, current, config, initial):
        from .pipeline import PipelineError, collect_products
        from .product_board import discovered_repositories, is_product_entry, select_product_candidates
        discovered = None
        top = config.get("daily_product_top")
        if initial and not top:
            # A recent workbench refresh already performed precisely this discovery.
            with self.store.connection() as db:
                row = db.execute("""SELECT json_extract(payload,'$.checkpoint.collection_result'),
                                    json_extract(payload,'$.checkpoint.source_items')
                                    FROM jobs WHERE kind='collect' AND status='completed' ORDER BY created_at DESC LIMIT 1""").fetchone()
            if row and row[0]:
                cached = json.loads(row[0])
                end = datetime.fromisoformat(cached["window_end"]).astimezone(BEIJING)
                has_sources = not config.get("codex_web_search") or "codex_live" in cached.get("source_status", {})
                if has_sources and end.date() == current.date() and timedelta(0) <= current - end <= timedelta(hours=2):
                    discovered = cached
                    if "discovered_repositories" not in cached and row[1]:
                        streams = json.loads(row[1])
                        if streams:
                            discovered = {**cached, "candidates": select_product_candidates(streams),
                                          "discovered_repositories": discovered_repositories(streams)}
        if discovered is None:
            source_status = {}
            def remember_sources(checkpoint):
                source_status.update(checkpoint.get("source_status", {}))
            try:
                discovered = collect_products(data_dir=self.store.data_dir, config=config, progress=lambda *_: None,
                                              checkpoint=remember_sources, saved_checkpoint={}, cancelled=lambda: False)
            except PipelineError:
                if not source_status:
                    raise
                discovered = {"candidates": [], "source_status": source_status, "window_end": current.isoformat()}
        sources = []
        source_names = dict(PRODUCT_SOURCES)
        if not top and (config.get("codex_web_search") or "codex_live" in discovered["source_status"]):
            source_names["codex_live"] = "Codex 实时搜索"
        for key, name in source_names.items():
            source = discovered["source_status"].get(key, {})
            sources.append({"name": name, "status": "partial" if source.get("partial") else source.get("status", "failed"),
                            "count": source.get("candidate_count", 0), "message": source.get("message", ""),
                            **({k: source[k] for k in ("window_start", "window_end", "received_count") if k in source}
                               if key == "producthunt" and top else {}),
                            **({"attempts": source.get("attempts", []), "search_count": source.get("search_count", 0)}
                               if key == "codex_live" else {})})
        items = [self._product_entry(candidate) for candidate in discovered["candidates"] if is_product_entry(candidate)]
        repositories = discovered.get("discovered_repositories")
        if repositories is None:
            repositories = [c for c in discovered["candidates"] if not is_product_entry(c)]
        status = "partial" if any(s["status"] not in {"ok", "empty"} for s in sources) else ("ok" if items else "empty")
        if not items and all(s["status"] not in {"ok", "empty", "partial"} for s in sources):
            status = "failed"
        extra = {}
        if top:
            ph = discovered["source_status"].get("producthunt", {})
            items = [item for item in items if item["source"] == "Product Hunt"]
            if ph.get("status") not in {"ok", "empty", "partial"}:
                status = "failed"
            elif ph.get("partial") or ph.get("status") == "partial":
                status = "partial"
            else:
                # A Reddit outage should not re-fetch the entire launch board
                # or change its research shortlist on each retry slot.
                status = "ok" if items else "empty"
            extra = {"product_day": discovered.get("product_day") or current.astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat(),
                     "product_limit": discovered.get("product_limit", 50)}
        return {"status": status, "items": items, "sources": sources, "method": PH_METHOD if top else METHOD,
                **extra, "editorial_version": 1,
                "discovered_repositories": [self._product_entry(candidate) for candidate in repositories],
                "collected_at": discovered["window_end"]}

    def _product_entry(self, candidate):
        key = candidate["id"]
        try:
            existing = self.store.get_candidate(key)
        except KeyError:
            existing = {}
        original = candidate.get("description") or candidate.get("tagline") or ""
        names = {**PRODUCT_SOURCES, "codex_live": "Codex 实时搜索"}
        evidence = candidate.get("sources") or []
        rank = next((s["rank"] for s in candidate.get("signals", []) if s.get("source") == "producthunt"
                     and type(s.get("rank")) is int and s["rank"] > 0), None)
        if len(evidence) > 12:
            # Preserve both the original launch and matched technical sources when
            # many community excerpts compete for space in the frozen handoff.
            evidence = [evidence[0], *sorted(evidence[1:], key=lambda row: row.get("kind") not in {"repository", "release_note"})]
        return {"id": key, "candidate_id": existing.get("id"), "title": candidate["name"],
                **({"product_rank": rank} if rank else {}),
                "editorial_version": 1, "signals": candidate.get("signals", []),
                "url": candidate.get("website") or candidate["url"], "source": names.get(candidate["source"], candidate["source"]),
                "published_at": candidate.get("source_date") or "", "summary": original, "content": original,
                "source_url": candidate.get("url"),
                "discovery_sources": [{k: source[k] for k in ("title", "url", "kind", "excerpt", "source_date",
                                                              "fetched_at", "version", "visual_media", "links",
                                                              "author", "author_role") if k in source}
                                      for source in evidence[:12]]}


class DailyScheduler:
    def __init__(self, brief: DailyBrief):
        self.brief = brief
        self.stopped = Event()
        self.thread = None
        self.supplement_thread = None

    def start(self):
        self.stopped.clear()
        self.thread = Thread(target=self._run, name="daily-edition-scheduler", daemon=True)
        self.thread.start()
        self.supplement_thread = Thread(target=self._supplements, name="daily-delivery", daemon=True)
        self.supplement_thread.start()

    def _supplements(self):
        while not self.stopped.is_set():
            try:
                run_supplements(self.brief)
            except Exception:
                logging.getLogger(__name__).exception("微信晨报任务下轮继续")
            self.stopped.wait(60)

    def _run(self):
        while not self.stopped.is_set():
            try:
                self.brief.prepare()
            except Exception:
                logging.getLogger(__name__).exception("每日榜单准备失败")
            self.stopped.wait(60)

    def stop(self):
        self.stopped.set()
        if self.thread:
            self.thread.join(timeout=1)
        if self.supplement_thread:
            self.supplement_thread.join(timeout=1)


def run_supplements(brief):
    from .wechat_delivery import send_configured
    current = brief.clock().astimezone(BEIJING)
    if current.time() < RELEASE or not brief.project_root:
        return
    if brief.config().get("wechat_daily_enabled"):
        try:
            send_configured(brief.store, brief.project_root, day=current.date())
        except (ValueError, OSError):
            logging.getLogger(__name__).warning("微信日报暂未发送，请检查本机微信配置。")


def run_daily(project_root: Path, *, retry_failed: bool = False, retry_board: str | None = None) -> dict:
    data_dir = prepare_runtime(project_root)
    brief = DailyBrief(AppStore(data_dir), lambda: get_runtime_config(project_root), project_root=project_root)
    result = brief.prepare(retry_failed=retry_failed, retry_board=retry_board)
    run_supplements(brief)
    return result


def main():
    parser = argparse.ArgumentParser(description="按北京时间预采或补齐每日四榜")
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[3])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--if-due", action="store_true", help="仅处理到期采集，默认行为")
    mode.add_argument("--insights-if-due", action="store_true", help="北京时间 06:00 后补查当期领域洞察")
    mode.add_argument("--retry-failed", action="store_true", help="立即重试当日未完成的榜单")
    mode.add_argument("--retry-board", choices=BOARDS, help="已有当期日报时，仅补查指定的未完成榜单")
    args = parser.parse_args()
    root = args.project_root.resolve()
    if args.insights_if_due:
        from .daily_insight_clock import InsightClock
        brief = DailyBrief(AppStore(prepare_runtime(root)), lambda: get_runtime_config(root), project_root=root)
        clock = InsightClock(brief)
        result = clock.run_morning()
        if result.get("state") == "waiting_for_sources":
            brief.prepare()
            result = clock.run_morning()
    else:
        result = run_daily(root, retry_failed=args.retry_failed, retry_board=args.retry_board)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
