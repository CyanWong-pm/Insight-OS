"""SQLite application state with transactional jobs and immutable revisions."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import hashlib
import json
import re
import html
from pathlib import Path
import sqlite3
from typing import Any, Iterator
from urllib.parse import urlsplit
from uuid import uuid4


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def uid(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class ConflictError(ValueError):
    def __init__(self, current_revision: int):
        super().__init__("稿件已有新版本，请先核对后再保存。")
        self.current_revision = current_revision


class StateError(ValueError):
    pass


def review_hash(draft: dict) -> str:
    """Bind the review action to the saved text and evidence the reader saw."""
    fields = ("id", "platform", "current_revision", "title", "body_html", "body_md", "research")
    payload = json.dumps([draft.get(field) for field in fields], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def bound_revision(draft: dict, revision: int) -> dict:
    """Only the old all-shared format can use draft-level evidence for old text."""
    version = next((r for r in draft["revisions"] if r["revision"] == revision), None)
    if version is None:
        raise KeyError(revision)
    if version.get("research_unavailable"):
        raise StateError("这版的研究资料缺失，仍可预览正文。请勿使用其他版本的来源代替。")
    return version


def job_platform(job: dict) -> str:
    return str((job.get("options") or {}).get("platform") or "wechat") if job.get("kind") == "research" else ""


def normalize_job(job: dict) -> dict:
    if job.get("kind") == "research":
        job["options"] = {**(job.get("options") or {}), "platform": job_platform(job)}
    return job


def normalize_candidate(candidate: dict) -> dict:
    latest = dict(candidate.get("latest_draft_ids") or {})
    if candidate.get("latest_draft_id") and not latest:
        latest["wechat"] = candidate["latest_draft_id"]
    candidate["latest_draft_ids"] = latest
    for key in ("latest_material_snapshot_id", "latest_insight_revision_id", "pinned_insight_revision_id"):
        candidate.setdefault(key, None)
    candidate.setdefault("insight_pin_version", 0)
    candidate.setdefault("insight_summary", None)
    if isinstance(candidate.get("feedback"), list):
        from .feedback_translation import sanitize_feedback
        candidate["feedback"] = [sanitize_feedback(item) for item in candidate["feedback"] if isinstance(item, dict)]
    return candidate


def normalize_draft(draft: dict) -> dict:
    draft.setdefault("platform", "wechat")
    return draft


def same_job_scope(kind: str, first: dict, second: dict) -> bool:
    """Independent searches only share active work for the same request."""
    if kind == "product_insight":
        return all(first.get(key)==second.get(key) for key in ('material_snapshot_id','origin','angle','requested_visuals'))
    if kind == "research":
        if first.get("work_id") or second.get("work_id"):
            return first == second
        if first.get("daily_origin") or second.get("daily_origin"):
            return (first.get("daily_origin") == second.get("daily_origin")
                    and first.get("author_role", "domain_editor") == second.get("author_role", "domain_editor"))
        return first.get('insight_revision_id') == second.get('insight_revision_id')
    if kind != "x_search":
        return True
    return all(first.get(key, default) == second.get(key, default)
               for key, default in (("query", ""), ("translate", True), ("limit", 10)))


def product_insight_retry_state(job: dict) -> dict:
    """Public bounded progress and conservative retry authority, without artifacts."""
    from .product_insight_pipeline import DEFAULT_BUDGET
    checkpoint=job.get('checkpoint') or {}
    budget={**DEFAULT_BUDGET,**((job.get('options') or {}).get('budget') or {})}
    used=checkpoint.get('budget_used') or {}
    def number(value):
        return max(0,int(value)) if isinstance(value,(int,float)) else 0
    summary={key:{'used':number(used.get(key,0)),'limit':number(budget.get(limit))}
             for key,limit in (('model_calls','max_model_calls'),('page_requests','max_page_requests'),('media_download_requests','max_media_download_requests'),('screenshots','max_screenshots'))}
    uncertain=any(isinstance(row,dict) and row.get('status')=='reserved' for row in checkpoint.get('request_ledger',[]))
    uncertain=uncertain or any(isinstance(row,dict) and row.get('status')=='reserved' for row in checkpoint.get('model_calls',[]))
    gaps=[*(checkpoint.get('gaps') or []),*((checkpoint.get('result') or {}).get('gaps') or [])]
    exhausted=any(row['used']>=row['limit'] for row in summary.values()) or any(isinstance(gap,dict) and gap.get('reason_code')=='budget_exhausted' for gap in gaps) or (job.get('result') or {}).get('reason_code')=='budget_exhausted'
    finished=bool((checkpoint.get('published_milestones') or {}).get('media'))
    return {'retryable':job.get('status') in {'failed','cancelled'} and not finished and not exhausted and not uncertain,'budget_summary':summary}


class AppStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "app.sqlite3"
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS candidates (
                    id TEXT PRIMARY KEY, identity TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS candidate_identity ON candidates(identity);
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, candidate_id TEXT,
                    status TEXT NOT NULL, request_key TEXT, created_at TEXT NOT NULL,
                    payload TEXT NOT NULL, platform TEXT NOT NULL DEFAULT 'wechat'
                );
                CREATE INDEX IF NOT EXISTS active_jobs ON jobs(status,created_at);
                CREATE TABLE IF NOT EXISTS request_keys (
                    kind TEXT NOT NULL, candidate_id TEXT NOT NULL, platform TEXT NOT NULL DEFAULT 'wechat',
                    request_key TEXT NOT NULL, job_id TEXT NOT NULL,
                    PRIMARY KEY(kind,candidate_id,platform,request_key)
                );
                CREATE TABLE IF NOT EXISTS drafts (
                    id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS revisions (
                    draft_id TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(draft_id,revision)
                );
                CREATE TABLE IF NOT EXISTS exports (
                    id TEXT PRIMARY KEY, draft_id TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS x_searches (
                    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS daily_readings (
                    fingerprint TEXT PRIMARY KEY, title_zh TEXT, summary_zh TEXT, retry_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS product_insight_requests (
                    candidate_id TEXT NOT NULL,request_key TEXT NOT NULL,job_id TEXT NOT NULL,payload TEXT NOT NULL,
                    PRIMARY KEY(candidate_id,request_key)
                );
                CREATE TABLE IF NOT EXISTS material_snapshots (id TEXT PRIMARY KEY,candidate_id TEXT NOT NULL,created_at TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS product_insight_revisions (id TEXT PRIMARY KEY,candidate_id TEXT NOT NULL,revision INTEGER NOT NULL,job_id TEXT NOT NULL,milestone TEXT NOT NULL,created_at TEXT NOT NULL,payload TEXT NOT NULL,UNIQUE(candidate_id,revision),UNIQUE(job_id,milestone));
                CREATE TABLE IF NOT EXISTS app_state (key TEXT PRIMARY KEY,payload TEXT NOT NULL);
            """)
            from .product_editorial import create_tables
            create_tables(db)
        self._migrate_platforms()

    def _migrate_platforms(self) -> None:
        """Upgrade old app databases without losing jobs or request aliases."""
        with self.connection(write=True) as db:
            if "platform" not in {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}:
                db.execute("ALTER TABLE jobs ADD COLUMN platform TEXT NOT NULL DEFAULT 'wechat'")
            for row in db.execute("SELECT id,payload,platform FROM jobs").fetchall():
                job = normalize_job(json.loads(row["payload"]))
                platform = job_platform(job)
                if platform != row["platform"]:
                    db.execute("UPDATE jobs SET platform=? WHERE id=?", (platform, row["id"]))
            if "platform" not in {row["name"] for row in db.execute("PRAGMA table_info(request_keys)")}:
                db.execute("ALTER TABLE request_keys RENAME TO request_keys_legacy_platform")
                db.execute("CREATE TABLE request_keys (kind TEXT NOT NULL,candidate_id TEXT NOT NULL,platform TEXT NOT NULL DEFAULT 'wechat',request_key TEXT NOT NULL,job_id TEXT NOT NULL,PRIMARY KEY(kind,candidate_id,platform,request_key))")
                for row in db.execute("SELECT * FROM request_keys_legacy_platform").fetchall():
                    stored = db.execute("SELECT payload FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
                    if stored:
                        platform = job_platform(json.loads(stored[0]))
                        db.execute("INSERT INTO request_keys VALUES(?,?,?,?,?)", (row["kind"], row["candidate_id"], platform, row["request_key"], row["job_id"]))
                db.execute("DROP TABLE request_keys_legacy_platform")
            db.execute("DROP INDEX IF EXISTS job_request_key")
            db.execute("CREATE UNIQUE INDEX job_request_key ON jobs(kind,candidate_id,platform,request_key) WHERE request_key IS NOT NULL")
            from .daily_trends import create_table as create_trend_digest_table
            create_trend_digest_table(db)

    @contextmanager
    def connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _one(db: sqlite3.Connection, table: str, item_id: str) -> dict:
        row = db.execute(f"SELECT payload FROM {table} WHERE id=?", (item_id,)).fetchone()
        if row is None:
            raise KeyError(item_id)
        value = json.loads(row["payload"])
        return {"jobs": normalize_job, "candidates": normalize_candidate, "drafts": normalize_draft}.get(table, lambda item: item)(value)

    @staticmethod
    def _write_job(db: sqlite3.Connection, job: dict) -> None:
        db.execute("UPDATE jobs SET status=?,platform=?,payload=? WHERE id=?", (job["status"], job_platform(job), dump(job), job["id"]))

    @staticmethod
    def _event(job: dict, phase: str, message: str) -> None:
        job.update(phase=phase, message=message, updated_at=now())
        job["events"].append({"at": job["updated_at"], "phase": phase, "message": message})

    @staticmethod
    def _identity(item: dict) -> str:
        url = str(item.get("website") or item.get("url") or "")
        parts = urlsplit(url)
        if parts.hostname:
            path = parts.path.rstrip("/")
            return f"{parts.hostname.lower().removeprefix('www.')}{path}"
        return str(item.get("id") or item.get("name") or url).casefold()

    def _upsert_candidates(self, db: sqlite3.Connection, items: list[dict]) -> list[dict]:
        result = []
        for raw in items:
            identity = self._identity(raw)
            candidate_id = str(raw.get("id") or "candidate_" + hashlib.sha256(identity.encode()).hexdigest()[:20])
            row = db.execute("SELECT payload FROM candidates WHERE id=? OR identity=? LIMIT 1", (candidate_id, identity)).fetchone()
            previous = json.loads(row["payload"]) if row else {}
            if previous and previous.get('id') != candidate_id and raw.get('source_external_id') and previous.get('source_external_id') and (raw['source_external_id'], raw.get('source')) != (previous['source_external_id'], previous.get('source')):
                previous = {}
            candidate_id = previous.get("id", candidate_id)
            candidate = {"id": candidate_id, "name": "", "tagline": "", "description": "",
                         "url": "", "website": "", "source": "producthunt", "source_date": "",
                         "collected_at": now(), "score": 0, "recommended": False,
                         "recommendation_reason": "", "read": False, "disposition": "inbox",
                         "note": "", "selected": False, "current_batch": True, "stale": False, "stale_sources": [], **raw, "id": candidate_id}
            for key in ("read", "disposition", "note", "selected", "selected_at", "latest_draft_id", "latest_draft_ids", "website_override", "source_urls", "latest_material_snapshot_id", "latest_insight_revision_id", "pinned_insight_revision_id", "insight_pin_version"):
                if key in previous:
                    candidate[key] = previous[key]
            if candidate.get("website_override"):
                candidate["website"] = candidate["website_override"]
            if isinstance(candidate.get("feedback"), list):
                from .feedback_translation import merge_feedback_translations
                candidate["feedback"] = merge_feedback_translations(candidate["feedback"], previous.get("feedback") or [])
            normalize_candidate(candidate)
            db.execute("INSERT INTO candidates(id,identity,payload) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET identity=excluded.identity,payload=excluded.payload", (candidate_id, identity, dump(candidate)))
            result.append(self._with_insight_summary(db,candidate))
        return result

    def upsert_candidates(self, items: list[dict]) -> list[dict]:
        with self.connection(write=True) as db:
            return self._upsert_candidates(db, items)

    def list_candidates(self) -> list[dict]:
        with self.connection() as db:
            candidates = [self._with_insight_summary(db,normalize_candidate(json.loads(row[0]))) for row in db.execute("SELECT payload FROM candidates")]
        return sorted(candidates, key=lambda c: (str(c.get("source_date") or ""), float(c.get("score") or 0)), reverse=True)

    @staticmethod
    def _overview_excerpt(value: str) -> str:
        """Plain reading copy; evidence IDs remain in the full immutable revision."""
        text=re.sub(r'```[\s\S]*?```','',value)
        citation=r'(?:[SD]\d+(?:-Q\d+)?)(?:[\s,，、;；/]+[SD]\d+(?:-Q\d+)?)*'
        text=re.sub(r'`\s*'+citation+r'\s*`','',text)
        text=re.sub(r'[\[【（(]\s*'+citation+r'\s*[\]】）)](?:\([^)]*\))?','',text)
        text=re.sub(r'!\[[^]]*\]\([^)]*\)','',text)
        text=re.sub(r'\[([^]]+)\]\([^)]*\)',r'\1',text)
        text=re.sub(r'<[^>]*>','',text)
        text=html.unescape(text)
        text=re.sub(r'(?m)^\s*(?:#{1,6}\s+|[-*>]\s+|\d+[.)]\s+)','',text)
        text=re.sub(r'[`*_~]','',text)
        text=re.sub(r'[\x00-\x1f\x7f]',' ',text)
        return re.sub(r'\s+',' ',text).strip()

    @classmethod
    def _product_overview(cls, revision: dict) -> str:
        summary=revision.get('summary_zh')
        if isinstance(summary,str) and summary.strip():
            return cls._overview_excerpt(summary)[:320]
        first=next((block for block in revision.get('blocks',[]) if isinstance(block,dict) and isinstance(block.get('body_md'),str) and block['body_md'].strip()),{})
        intro=cls._overview_excerpt(first.get('body_md',''))
        meta=re.search(r'读完|看完|阅读(?:本文|本篇|后|目标|指南)|本文(?:将|会|旨在|帮助|介绍|分析|梳理)|你(?:将|会|可以|能)(?:了解|理解|判断|掌握)',intro)
        if first.get('kind') in {'text','scenario'} and len(intro)>=20 and len(re.findall(r'[\u4e00-\u9fff]',intro))>=4 and re.search(r'是|面向|提供|用于|帮助|支持|让|为',intro[:200]) and not meta:
            return intro[:320]
        return '公开资料已整理，打开查看产品拆解'

    def _with_insight_summary(self, db: sqlite3.Connection, candidate: dict) -> dict:
        revision_id=candidate.get('pinned_insight_revision_id') or candidate.get('latest_insight_revision_id')
        candidate['insight_summary']=None
        if revision_id:
            revision=self._one(db,'product_insight_revisions',revision_id)
            plan=revision.get('plan') or {}
            question=next((block.get('reader_question') for block in revision.get('blocks',[]) if block.get('reader_question')),None) or next(iter(plan.get('questions') or []),'')
            candidate['insight_summary']={
                'title':str(revision.get('title') or '')[:300],
                'summary':self._product_overview(revision),
                'reader_question':str(question)[:200],
                'reading_status':revision['reading_status'],'media_status':revision['media_status'],'created_at':revision['created_at']}
        return candidate

    def get_candidate(self, candidate_id: str) -> dict:
        with self.connection() as db:
            return self._with_insight_summary(db,self._one(db, "candidates", candidate_id))

    def patch_candidate(self, candidate_id: str, values: dict) -> dict:
        with self.connection(write=True) as db:
            candidate = self._one(db, "candidates", candidate_id)
            candidate.update(values)
            if "website" in values:
                candidate["website_override"] = values["website"]
            db.execute("UPDATE candidates SET payload=? WHERE id=?", (dump(candidate), candidate_id))
            return self._with_insight_summary(db,candidate)

    def _select_candidate(self, db: sqlite3.Connection, candidate_id: str, *, update_preferences: bool = True) -> dict:
        self._one(db, "candidates", candidate_id)
        selected = None
        for row in db.execute("SELECT id,payload FROM candidates").fetchall():
            candidate = normalize_candidate(json.loads(row["payload"]))
            candidate["selected"] = row["id"] == candidate_id
            if candidate["selected"]:
                candidate["selected_at"] = now()
                selected = candidate
            db.execute("UPDATE candidates SET payload=? WHERE id=?", (dump(candidate), row["id"]))
        if update_preferences:
            row = db.execute("SELECT payload FROM app_state WHERE key='preferences'").fetchone()
            preferences = json.loads(row[0]) if row else {}
            preferences.update(active_candidate_id=candidate_id, selected_candidate_id=candidate_id, active_draft_id=None, active_job_id=None)
            self._put_state(db, "preferences", preferences)
        return self._with_insight_summary(db,selected) if selected else None

    def select_candidate(self, candidate_id: str) -> dict:
        with self.connection(write=True) as db:
            return self._select_candidate(db, candidate_id)

    def selected_candidate(self) -> dict | None:
        return next((candidate for candidate in self.list_candidates() if candidate.get("selected")), None)

    def state(self, key: str, default: Any = None) -> Any:
        with self.connection() as db:
            row = db.execute("SELECT payload FROM app_state WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    @staticmethod
    def _put_state(db: sqlite3.Connection, key: str, value: Any) -> None:
        db.execute("INSERT INTO app_state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET payload=excluded.payload", (key, dump(value)))

    def patch_preferences(self, values: dict) -> dict:
        with self.connection(write=True) as db:
            row = db.execute("SELECT payload FROM app_state WHERE key='preferences'").fetchone()
            preferences = json.loads(row[0]) if row else {}
            preferences.update(values)
            self._put_state(db, "preferences", preferences)
            return preferences

    def create_job(self, kind: str, *, candidate_id: str | None = None, regenerate: bool = False,
                   request_key: str | None = None, options: dict | None = None, daily_entry: dict | None = None,
                   transaction: sqlite3.Connection | None = None) -> dict:
        options = dict(options or {})
        if kind == "x_search" and candidate_id is not None:
            raise ValueError("X 搜索不关联产品候选。")
        platform = str(options.get("platform") or "wechat") if kind == "research" else ""
        if kind == "research":
            if platform not in {"wechat", "xiaohongshu"}:
                raise ValueError("不支持的创作平台。")
            options["platform"] = platform
        # A work revision and its queued writing request must be bound atomically.
        with (nullcontext(transaction) if transaction is not None else self.connection(write=True)) as db:
            candidate = None
            if candidate_id and daily_entry is None:
                candidate = self._one(db, "candidates", candidate_id)
                if kind == "research":
                    options['insight_revision_id'] = options.get('insight_revision_id') or candidate.get('pinned_insight_revision_id') or candidate.get('latest_insight_revision_id')
                    if options['insight_revision_id'] and self._one(db,'product_insight_revisions',options['insight_revision_id'])['candidate_id'] != candidate_id:
                        raise KeyError(options['insight_revision_id'])
                    self._select_candidate(db, candidate_id, update_preferences=False)
            if request_key:
                alias = db.execute("SELECT job_id FROM request_keys WHERE kind=? AND candidate_id=? AND platform=? AND request_key=?", (kind, candidate_id or "", platform, request_key)).fetchone()
                if alias:
                    existing = self._one(db, "jobs", alias[0])
                    if not same_job_scope(kind, existing.get("options") or {}, options):
                        raise StateError("此请求标识已用于不同的 X 查询，请创建新搜索。" if kind == "x_search" else "此请求标识已用于不同输入，请创建新请求。")
                    return existing
                row = db.execute("SELECT payload FROM jobs WHERE kind=? AND candidate_id IS ? AND platform=? AND request_key=?", (kind, candidate_id, platform, request_key)).fetchone()
                if row:
                    existing = normalize_job(json.loads(row[0]))
                    if not same_job_scope(kind, existing.get("options") or {}, options):
                        raise StateError("此请求标识已用于不同的 X 查询，请创建新搜索。" if kind == "x_search" else "此请求标识已用于不同输入，请创建新请求。")
                    return existing
            statuses = ("queued", "running") if kind in {"collect", "translate_feedback", "x_search"} or regenerate else ("queued", "running", "completed")
            marks = ",".join("?" for _ in statuses)
            limit = "" if kind in {"x_search", "research"} else " LIMIT 1"
            rows = db.execute(f"SELECT payload FROM jobs WHERE kind=? AND candidate_id IS ? AND platform=? AND status IN ({marks}) ORDER BY created_at DESC{limit}", (kind, candidate_id, platform, *statuses)).fetchall()
            existing = next((value for row in rows if same_job_scope(kind, (value := normalize_job(json.loads(row[0]))).get("options") or {}, options)), None)
            if existing:
                if request_key:
                    db.execute("INSERT INTO request_keys VALUES(?,?,?,?,?)", (kind, candidate_id or "", platform, request_key, existing["id"]))
                return existing
            initial_checkpoint = {"daily_entry": daily_entry} if daily_entry is not None else {}
            if kind == "research" and daily_entry is None:
                from .product_brief import build_product_brief
                initial_checkpoint = {"product_brief_snapshot": build_product_brief(candidate or {}), "product_brief_frozen": True}
            if kind == "research" and daily_entry is None:
                revision_id=options.get('insight_revision_id') or (candidate or {}).get('pinned_insight_revision_id') or (candidate or {}).get('latest_insight_revision_id')
                revision=self._one(db,'product_insight_revisions',revision_id) if revision_id else None
                if revision and revision['candidate_id'] != candidate_id:
                    raise KeyError(revision_id)
                material=self._one(db,'material_snapshots',revision['material_snapshot_id']) if revision else None
                initial_checkpoint.update(product_insight_snapshot=revision,product_insight_material_snapshot=material,product_insight_candidate=material['candidate_public'] if material else None,product_insight_frozen=True,product_insight_revision_id=revision_id,material_snapshot_id=material['id'] if material else None,adopted_asset_ids=revision['adopted_asset_ids'] if revision else [])
            timestamp = now()
            job = {"id": uid("job"), "kind": kind, "candidate_id": candidate_id,
                   "status": "queued", "phase": "queued", "message": "等待处理", "error": None,
                   "events": [{"at": timestamp, "phase": "queued", "message": "等待处理"}],
                   "checkpoint": initial_checkpoint, "result": None, "options": options,
                   "attempt_id": None, "attempt_number": 0,
                   "created_at": timestamp, "updated_at": timestamp}
            db.execute("INSERT INTO jobs(id,kind,candidate_id,status,request_key,created_at,payload,platform) VALUES(?,?,?,?,?,?,?,?)", (job["id"], kind, candidate_id, job["status"], request_key, timestamp, dump(job), platform))
            if request_key:
                db.execute("INSERT INTO request_keys VALUES(?,?,?,?,?)", (kind, candidate_id or "", platform, request_key, job["id"]))
            return job

    def get_job(self, job_id: str) -> dict:
        with self.connection() as db:
            return self._one(db, "jobs", job_id)

    def list_jobs(self) -> list[dict]:
        with self.connection() as db:
            return [normalize_job(json.loads(row[0])) for row in db.execute("SELECT payload FROM jobs ORDER BY created_at DESC")]

    def recover_jobs(self) -> int:
        with self.connection(write=True) as db:
            rows = db.execute("SELECT payload FROM jobs WHERE status='running'").fetchall()
            for row in rows:
                job = normalize_job(json.loads(row[0]))
                job.update(status="queued", attempt_id=None)
                self._event(job, "resuming", "服务已重启，将从已保存阶段继续")
                self._write_job(db, job)
            return len(rows)

    def claim_job(self) -> dict | None:
        with self.connection(write=True) as db:
            row = db.execute("SELECT payload FROM jobs WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
            if not row:
                return None
            job = normalize_job(json.loads(row[0]))
            job.update(status="running", attempt_id=uid("attempt"), attempt_number=job.get("attempt_number", 0) + 1)
            self._event(job, "starting", "开始处理")
            self._write_job(db, job)
            return job

    @staticmethod
    def _matching_attempt(job: dict, expected_attempt_id: str | None) -> bool:
        return job["status"] == "running" and (expected_attempt_id is None or job.get("attempt_id") == expected_attempt_id)

    def is_attempt_active(self, job_id: str, attempt_id: str) -> bool:
        return self._matching_attempt(self.get_job(job_id), attempt_id)

    def update_job(self, job_id: str, *, phase: str | None = None, message: str = "", checkpoint: dict | None = None, expected_attempt_id: str | None = None) -> dict:
        with self.connection(write=True) as db:
            job = self._one(db, "jobs", job_id)
            if not self._matching_attempt(job, expected_attempt_id):
                return job
            if phase:
                self._event(job, phase, message)
            if checkpoint is not None:
                job["checkpoint"] = checkpoint
                job["updated_at"] = now()
            self._write_job(db, job)
            return job

    def cancel_job(self, job_id: str) -> dict:
        with self.connection(write=True) as db:
            job = self._one(db, "jobs", job_id)
            if job["status"] in {"queued", "running"}:
                job["status"] = "cancelled"
                self._event(job, "cancelled", "已取消；已保存的研究阶段可重试继续")
                self._write_job(db, job)
            return job

    def retry_job(self, job_id: str) -> dict:
        with self.connection(write=True) as db:
            job = self._one(db, "jobs", job_id)
            if job["status"] not in {"failed", "cancelled"}:
                return job
            if job['kind']=='product_insight' and not product_insight_retry_state(job)['retryable']:
                raise StateError('本轮预算已耗尽、已完成或存在未确认请求；请显式创建新一轮洞察。')
            rows = db.execute("SELECT payload FROM jobs WHERE kind=? AND candidate_id IS ? AND platform=? AND status IN ('queued','running') AND id<>? ORDER BY created_at DESC", (job["kind"], job["candidate_id"], job_platform(job), job_id)).fetchall()
            active = next((value for row in rows if same_job_scope(job["kind"], (value := normalize_job(json.loads(row[0]))).get("options") or {}, job.get("options") or {})), None)
            if active:
                return active
            job.update(status="queued", error=None, attempt_id=None)
            self._event(job, "queued", "从已保存阶段重试")
            self._write_job(db, job)
            return job

    @staticmethod
    def _merge_source_status(previous: dict, raw: dict, *, count: int = 0, window_start: str | None = None, window_end: str | None = None, failure: str | None = None) -> dict:
        timestamp = now()
        old_sources = {key: value for key, value in previous.items() if isinstance(value, dict) and "status" in value}
        new_sources = {key: value for key, value in raw.items() if isinstance(value, dict) and "status" in value}
        if not new_sources and (raw or not old_sources or set(old_sources) == {"producthunt"}):
            new_sources = {"producthunt": {**raw, "status": "failed" if failure else raw.get("status", "ok" if count else "empty")}}
            if failure:
                new_sources["producthunt"].update(error=failure, message=failure)
        sources = {}
        successful = []
        for key in old_sources.keys() | new_sources.keys():
            incoming = new_sources.get(key, {})
            # A new successful snapshot replaces the old source contract;
            # legacy ranking rules/counters must not describe fresh results.
            current = dict(incoming) if incoming.get("status") in {"ok", "empty"} else {**old_sources.get(key, {}), **incoming}
            if key not in new_sources:
                current.update(status="stale", stale=True, message="本次未完成该来源更新，保留上次成功资料。")
            elif current.get("status") in {"ok", "empty"}:
                current["last_success_at"] = new_sources[key].get("last_success_at") or new_sources[key].get("collected_at") or timestamp
                for field in ("error", "message"):
                    if field not in new_sources[key]:
                        current.pop(field, None)
                current["stale"] = False
                successful.append(current["last_success_at"])
            else:
                current["stale"] = bool(current.get("last_success_at"))
            sources[key] = current
        statuses = {value.get("status") for value in sources.values()}
        overall = "failed" if failure else ("partial" if statuses - {"ok", "empty"} else "ok" if count else "empty")
        status = {"status": overall, "last_attempt_at": timestamp, **sources}
        last_success = max(successful) if successful else previous.get("last_success_at")
        if last_success:
            status["last_success_at"] = last_success
        for key, explicit in (("window_start", window_start), ("window_end", window_end)):
            value = explicit or raw.get(key) or previous.get(key)
            if value:
                status[key] = value
        # Keep the old single-source metadata usable while multi-source
        # consumers read each independent SourceState.
        if set(sources) == {"producthunt"}:
            for key in ("snapshot_id", "provider", "limitations"):
                if key in sources["producthunt"]:
                    status[key] = sources["producthunt"][key]
        if failure:
            status["error"] = failure
        return status

    @staticmethod
    def _candidate_sources(candidate: dict) -> set[str]:
        sources = {str(candidate.get("source") or "")}
        sources.update(key for key, present in (candidate.get("source_coverage") or {}).items() if present)
        sources.update(str(value.get("source") or "") for value in candidate.get("sources", []) if isinstance(value, dict))
        return sources

    def fail_job(self, job_id: str, error: str, *, expected_attempt_id: str | None = None) -> dict:
        with self.connection(write=True) as db:
            job = self._one(db, "jobs", job_id)
            if not self._matching_attempt(job, expected_attempt_id):
                return job
            job.update(status="failed", error=error)
            self._event(job, "failed", error)
            self._write_job(db, job)
            if job["kind"] == "collect":
                row = db.execute("SELECT payload FROM app_state WHERE key='source_status'").fetchone()
                previous = json.loads(row[0]) if row else {}
                checkpoint = job.get("checkpoint") or {}
                status = self._merge_source_status(previous, checkpoint.get("source_status") or {}, failure=error,
                                                   window_start=checkpoint.get("window_start"), window_end=checkpoint.get("window_end"))
                for key in ("candidate_ids", "cached_candidate_ids"):
                    if key in previous:
                        status[key] = previous[key]
                self._put_state(db, "source_status", status)
            return job

    def complete_collect(self, job_id: str, result: dict, *, expected_attempt_id: str | None = None) -> dict:
        with self.connection(write=True) as db:
            job = self._one(db, "jobs", job_id)
            if not self._matching_attempt(job, expected_attempt_id):
                return job
            row = db.execute("SELECT payload FROM app_state WHERE key='source_status'").fetchone()
            previous_status = json.loads(row[0]) if row else {}
            raw_status = result.get("source_status", {})
            failed_sources = {key for key, value in raw_status.items() if isinstance(value, dict) and value.get("status") not in {"ok", "empty"}}
            cached_candidate_ids = []
            for row in db.execute("SELECT id,payload FROM candidates").fetchall():
                candidate = json.loads(row["payload"])
                stale_sources = sorted(self._candidate_sources(candidate) & failed_sources)
                candidate.update(current_batch=False, recommended=False, stale=bool(stale_sources), stale_sources=stale_sources)
                if stale_sources:
                    cached_candidate_ids.append(candidate["id"])
                db.execute("UPDATE candidates SET payload=? WHERE id=?", (dump(candidate), row["id"]))
            candidates = self._upsert_candidates(db, result["candidates"])
            for candidate in candidates[:6]:
                self._initial_snapshot(db,candidate,collection_job_id=job_id,window={'start':result.get('window_start'),'end':result.get('window_end')})
            fresh_ids = {item["id"] for item in candidates}
            status = self._merge_source_status(previous_status, raw_status, count=len(candidates),
                                               window_start=result.get("window_start"), window_end=result.get("window_end"))
            status.update(candidate_ids=[item["id"] for item in candidates], cached_candidate_ids=[item_id for item_id in cached_candidate_ids if item_id not in fresh_ids])
            self._put_state(db, "source_status", status)
            job.update(status="completed", result={"count": len(candidates), **{key: result[key] for key in ("window_start", "window_end") if key in result}}, error=None)
            self._event(job, "completed", f"已更新 {len(candidates)} 个产品")
            self._write_job(db, job)
            return job

    def complete_research(self, job_id: str, result: dict, *, expected_attempt_id: str | None = None) -> dict:
        with self.connection(write=True) as db:
            job = self._one(db, "jobs", job_id)
            if not self._matching_attempt(job, expected_attempt_id):
                return job
            daily = job["checkpoint"].get("daily_entry")
            candidate = None if daily else self._one(db, "candidates", job["candidate_id"])
            platform = job_platform(job)
            if result.get("platform", platform) != platform:
                raise StateError("生成结果的平台与任务不一致，请重试。")
            timestamp = now()
            draft = {"id": uid("draft"), "candidate_id": job["candidate_id"], "product_name": (daily.get("title_zh") or daily["title"]) if daily else candidate["name"],
                     "title": result["title"], "current_revision": 1, "review_status": "needs_review",
                     "body_html": result["body_html"], "body_md": result["body_md"],
                     "research": result["research"], "platform": platform, "created_at": timestamp, "updated_at": timestamp}
            for key in ("content_plan", "xhs_pages"):
                if key in result:
                    draft[key] = result[key]
            db.execute("INSERT INTO drafts VALUES(?,?,?)", (draft["id"], job["candidate_id"], dump(draft)))
            revision = self._revision(draft, "generated")
            db.execute("INSERT INTO revisions VALUES(?,?,?)", (draft["id"], 1, dump(revision)))
            if candidate:
                candidate["latest_draft_id"] = draft["id"]
                candidate.setdefault("latest_draft_ids", {})[platform] = draft["id"]
                db.execute("UPDATE candidates SET payload=? WHERE id=?", (dump(candidate), candidate["id"]))
            job.update(status="completed", result={"draft_id": draft["id"], "platform": platform}, error=None)
            self._event(job, "completed", "研究和初稿已保存，待核对")
            self._write_job(db, job)
            return job

    def complete_feedback_translation(self, job_id: str, result: dict, *, expected_attempt_id: str | None = None) -> dict:
        from .feedback_translation import merge_feedback_translations, translated_feedback_ready

        with self.connection(write=True) as db:
            job = self._one(db, "jobs", job_id)
            if not self._matching_attempt(job, expected_attempt_id):
                return job
            if job["kind"] != "translate_feedback":
                raise StateError("任务类型不匹配。")
            candidate = self._one(db, "candidates", job["candidate_id"])
            # Re-read under the same write transaction: notes, selection and
            # newly collected raw comments must never come from an old job.
            current = candidate.get("feedback") or []
            incoming = result.get("feedback") or []
            candidate["feedback"] = merge_feedback_translations(current, incoming)
            db.execute("UPDATE candidates SET payload=? WHERE id=?", (dump(candidate), candidate["id"]))
            ready_count = sum(translated_feedback_ready(item) for item in candidate["feedback"])
            total = len(candidate["feedback"])
            remaining = total - ready_count
            job.update(status="failed" if remaining else "completed", result={"candidate_id": candidate["id"], "count": ready_count,
                       "translated_count": ready_count, "feedback_count": total, "remaining_count": remaining},
                       error="部分评论翻译未完成，请重试。" if remaining else None)
            self._event(job, job["status"], f"已翻译 {ready_count}/{total} 条，其余可重试。" if remaining else f"社区评论翻译已保存，{ready_count}/{total} 条可阅读中文。")
            self._write_job(db, job)
            return job

    def complete_x_search(self, job_id: str, result: dict, *, expected_attempt_id: str | None = None) -> dict:
        """Persist posts and finish their matching attempt in one transaction."""
        with self.connection(write=True) as db:
            job = self._one(db, "jobs", job_id)
            if not self._matching_attempt(job, expected_attempt_id):
                return job
            if job["kind"] != "x_search":
                raise StateError("任务类型不匹配。")
            options = job.get("options") or {}
            payload = {**result, "id": job_id, "created_at": job["created_at"],
                       **{key: options[key] for key in ("query", "translate", "limit", "start_time", "end_time") if key in options}}
            for stored, option in (("window_start", "start_time"), ("window_end", "end_time")):
                if option in options:
                    payload[stored] = options[option]
            payload["post_count"] = len(payload.get("posts") or [])
            db.execute("INSERT INTO x_searches VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                       (job_id, job["created_at"], dump(payload)))
            translation_pending = payload.get("translation_status") in {"partial", "failed"}
            job.update(status="failed" if translation_pending else "completed", result={"search_id": job_id},
                       error="部分中文翻译未完成，可从已保存阶段重试。" if translation_pending else None)
            message = "X 搜索结果已保存；部分来源资料有缺口，请查看说明。" if payload.get("status") == "partial" else "X 搜索结果已保存。"
            self._event(job, job["status"], job["error"] or message)
            self._write_job(db, job)
            return job

    def get_x_search(self, search_id: str) -> dict:
        with self.connection() as db:
            return self._one(db, "x_searches", search_id)

    def list_x_searches(self) -> list[dict]:
        """Small history summaries; originals are only returned by detail."""
        keys = ("id", "query", "created_at", "window_start", "window_end", "status", "post_count",
                "translation_status", "has_more", "count", "translated_count", "remaining_count", "translate", "limit")
        with self.connection() as db:
            payloads = [json.loads(row[0]) for row in db.execute("SELECT payload FROM x_searches ORDER BY created_at DESC,id DESC LIMIT 30")]
        return [{key: value[key] for key in keys if key in value} for value in payloads]

    @staticmethod
    def _revision(draft: dict, reason: str) -> dict:
        return {"revision": draft["current_revision"], "title": draft["title"], "platform": draft.get("platform", "wechat"),
                "body_html": draft["body_html"], "body_md": draft["body_md"],
                "review_status": draft["review_status"], "created_at": draft["updated_at"], "reason": reason,
                **{key: draft[key] for key in ("content_plan", "xhs_pages") if key in draft}}

    def list_drafts(self) -> list[dict]:
        with self.connection() as db:
            drafts = [normalize_draft(json.loads(row[0])) for row in db.execute("SELECT payload FROM drafts")]
        keys = ("id", "candidate_id", "product_name", "title", "platform", "current_revision", "review_status", "created_at", "updated_at", "content_plan", "xhs_pages")
        return [{key: draft[key] for key in keys if key in draft} for draft in sorted(drafts, key=lambda d: d["updated_at"], reverse=True)]

    def get_draft(self, draft_id: str) -> dict:
        with self.connection() as db:
            db.execute("BEGIN")
            draft = self._one(db, "drafts", draft_id)
            versions = [json.loads(row[0]) for row in db.execute("SELECT payload FROM revisions WHERE draft_id=? ORDER BY revision DESC", (draft_id,))]
            any_bound = any("research" in version for version in versions)
            for version in versions:
                version.setdefault("platform", draft["platform"])
                if any_bound and not isinstance(version.get("research"), dict):
                    version["research_unavailable"] = True
            draft["revisions"] = versions
            draft["review_hash"] = review_hash(draft)
            draft["exports"] = [json.loads(row[0]) for row in db.execute("SELECT payload FROM exports WHERE draft_id=?", (draft_id,))]
            return draft

    def get_revision(self, draft_id: str, revision: int) -> dict:
        with self.connection() as db:
            row = db.execute("SELECT payload FROM revisions WHERE draft_id=? AND revision=?", (draft_id, revision)).fetchone()
            if not row:
                raise KeyError(f"{draft_id}/{revision}")
            return normalize_draft(json.loads(row[0]))

    def save_draft(self, draft_id: str, *, base_revision: int, title: str, body_html: str, body_md: str,
                   review_status: str = "needs_review", reason: str = "edited",
                   restored_metadata: dict | None = None, expected_review_hash: str | None = None) -> dict:
        with self.connection(write=True) as db:
            draft = self._one(db, "drafts", draft_id)
            if draft["current_revision"] != base_revision:
                raise ConflictError(draft["current_revision"])
            previous = json.loads(db.execute("SELECT payload FROM revisions WHERE draft_id=? AND revision=?",
                                             (draft_id, base_revision)).fetchone()[0])
            if review_status == "reviewed":
                if (restored_metadata is not None or expected_review_hash != review_hash(draft)
                        or title != draft["title"] or body_html != draft["body_html"]
                        or previous.get("research", draft["research"]) != draft["research"]
                        or any(previous.get(k) != draft[k] for k in ("title", "body_html", "body_md"))):
                    raise StateError("审阅内容与保存版本不一致，请重新打开稿件并核对当前版本。")
                # Mark the exact saved document, without re-rendering edited markdown.
                body_md = previous["body_md"]
                reason = "reviewed"
            if "research" not in previous and db.execute(
                "SELECT 1 FROM revisions WHERE draft_id=? AND json_type(payload,'$.research') IS NOT NULL LIMIT 1",
                (draft_id,),
            ).fetchone():
                raise StateError("当前版本缺少独立的研究资料，无法确认引用来源。")
            if restored_metadata is not None and "research" in restored_metadata:
                if "research" not in previous:
                    previous["research"] = draft["research"]
                    # Older drafts shared one immutable research dossier. Bind
                    # that original to every pre-review revision before replacement.
                    db.execute("""UPDATE revisions SET payload=json_set(payload,'$.research',json(?))
                               WHERE draft_id=? AND json_type(payload,'$.research') IS NULL""", (dump(draft["research"]), draft_id))
                draft["research"] = restored_metadata["research"]
            draft.update(title=title, body_html=body_html, body_md=body_md,
                         review_status=review_status, current_revision=base_revision + 1, updated_at=now())
            if restored_metadata is not None:
                for key in ("content_plan", "xhs_pages"):
                    draft.pop(key, None)
                    if key in restored_metadata:
                        draft[key] = restored_metadata[key]
            revision = self._revision(draft, reason)
            if review_status == "reviewed":
                revision.update(reviewed_revision=base_revision, reviewed_hash=expected_review_hash)
            if "research" in previous:
                revision["research"] = draft["research"]
            db.execute("INSERT INTO revisions VALUES(?,?,?)", (draft_id, draft["current_revision"], dump(revision)))
            db.execute("UPDATE drafts SET payload=? WHERE id=?", (dump(draft), draft_id))
        return self.get_draft(draft_id)

    def restore_draft(self, draft_id: str, *, revision: int, base_revision: int) -> dict:
        target = bound_revision(self.get_draft(draft_id), revision)
        return self.save_draft(draft_id, base_revision=base_revision, title=target["title"],
                               body_html=target["body_html"], body_md=target["body_md"],
                               review_status="needs_review", reason=f"restored:{revision}",
                               restored_metadata={key: target[key] for key in ("content_plan", "xhs_pages", "research") if key in target})

    def record_export(self, draft_id: str, value: dict) -> None:
        with self.connection(write=True) as db:
            self._one(db, "drafts", draft_id)
            db.execute("INSERT INTO exports VALUES(?,?,?)", (value["id"], draft_id, dump(value)))

    def get_export(self, export_id: str) -> dict:
        with self.connection() as db:
            return self._one(db, "exports", export_id)

    @staticmethod
    def _public_insight(value: Any) -> Any:
        # Persisted public contracts only; response artifacts stay private.
        if isinstance(value, list):
            return [AppStore._public_insight(item) for item in value]
        if isinstance(value, dict):
            schemas = (
                ('candidate_public', 'id candidate_id collection_job_id parent_snapshot_id created_at discovery_window product_type candidate_public canonical_homepage sources source_reads asset_candidates limitations reference_repairs fingerprint web_research'),
                ('milestone', 'id candidate_id revision job_id milestone material_snapshot_id source_fingerprint title summary_zh plan blocks assets adopted_asset_ids gaps provenance origin reading_status media_status created_at'),
                ('block_plan', 'schema_version id candidate_id material_snapshot_id angle reader goal reader_promise questions preliminary_claims block_plan followup_tasks visual_tasks omissions gaps input_fingerprint provenance'),
                ('model_calls', 'job_id input_snapshot_id input_fingerprint method_version prompt_version reader_fingerprint model_calls budget budget_used reference_repairs source_ref_map scope_note'),
                ('output_path', 'id stage provider model input_sha256 output_path created_at status'),
                ('content_sha256', 'id title url requested_url kind excerpt passages fetched_at source_date truncated redirects content_sha256 attribution visual_media visual_links visual_discovery_error rendered_media_checked'),
                ('verification_status', 'id candidate_id kind content_role origin_asset_url origin_page_url source_refs verification_status adoption_status filename url sha256 width height captured_at purpose caption_zh alt_zh rights_note limitations failure_reason inspection capture capture_intent'),
                ('body_md', 'id kind title reader_question purpose body_md source_refs claim_refs asset_refs limitations visual_state omission_reason'),
                ('file_sha256', 'id asset_id reviewer_type model_or_host reviewed_at result reasons file_sha256 source_fingerprint content_role caption_zh alt_zh frame_state'),
            )
            allowed = next((set(keys.split()) for marker, keys in schemas if marker in value), None)
            return {key: (None if key == 'output_path' else AppStore._public_insight(item))
                    for key, item in value.items()
                    if (allowed is None or key in allowed) and key not in {'prompt', 'model_response', 'api_key', 'note', 'checkpoint', 'response', 'raw_response', 'secret', 'token', 'password'}}
        return value

    @staticmethod
    def _insert_snapshot(db: sqlite3.Connection, snapshot: dict) -> dict:
        from .source_contracts import validate_snapshot
        errors = validate_snapshot(snapshot)
        if errors:
            raise ValueError('; '.join(errors))
        existing = db.execute('SELECT payload FROM material_snapshots WHERE id=?', (snapshot['id'],)).fetchone()
        if existing:
            if json.loads(existing[0]) != snapshot:
                raise ValueError('不可变资料快照内容冲突。')
            return json.loads(existing[0])
        db.execute('INSERT INTO material_snapshots VALUES(?,?,?,?)', (snapshot['id'], snapshot['candidate_id'], snapshot['created_at'], dump(snapshot)))
        return snapshot

    def _initial_snapshot(self, db: sqlite3.Connection, candidate: dict, *, collection_job_id: str | None = None, window: dict | None = None, source_urls: list[str] | None = None) -> dict:
        from .source_contracts import resolve_homepage, snapshot_fingerprint
        from .quotations import source_passages
        snapshot_id = uid('material')
        sources = []
        for index, raw in enumerate(candidate.get('sources') or []):
            source_id = str(raw.get('id') or f'S{index + 1}')
            excerpt = str(raw.get('excerpt') or '')
            sources.append({'id': source_id, 'title': str(raw.get('title') or ''), 'url': str(raw.get('url') or ''),
                            'requested_url': str(raw.get('requested_url') or raw.get('url') or ''),
                            'kind': raw.get('kind') or 'source_announcement', 'excerpt': excerpt,
                            'passages': source_passages(source_id, excerpt), 'fetched_at': raw.get('fetched_at') or now(),
                            'source_date': raw.get('source_date'), 'truncated': bool(raw.get('truncated')), 'redirects': raw.get('redirects') or [],
                            'content_sha256': hashlib.sha256(excerpt.encode()).hexdigest(), 'attribution': raw.get('attribution') or 'unknown'})
            if raw.get('visual_media'):
                sources[-1]['visual_media'] = raw['visual_media']
        public = {key: candidate.get(key, '') for key in ('name','tagline','description','website','url','source')}
        public.update(source_urls=list(dict.fromkeys([*(candidate.get('source_urls') or []), *(source_urls or [])])), source_event_type=candidate.get('source_event_type'))
        snapshot = {'id':snapshot_id,'candidate_id':candidate['id'],'collection_job_id':collection_job_id,
                    'parent_snapshot_id':candidate.get('latest_material_snapshot_id'),'created_at':now(),
                    'discovery_window':window or {'start':None,'end':None},'product_type':candidate.get('product_type') or 'unknown',
                    'candidate_public':public,'canonical_homepage':resolve_homepage(candidate,sources,material_snapshot_id=snapshot_id),
                    'sources':sources,'source_reads':candidate.get('source_reads') or [],'asset_candidates':[],
                    'limitations':candidate.get('limitations') or [],'reference_repairs':[]}
        snapshot['fingerprint'] = snapshot_fingerprint(snapshot)
        self._insert_snapshot(db,snapshot)
        candidate['latest_material_snapshot_id'] = snapshot_id
        db.execute('UPDATE candidates SET payload=? WHERE id=?',(dump(candidate),candidate['id']))
        return snapshot

    def get_material_snapshot(self, snapshot_id: str) -> dict:
        with self.connection() as db:
            return self._public_insight(self._one(db,'material_snapshots',snapshot_id))

    def save_material_snapshot(self, snapshot: dict, *, job_id: str, expected_attempt_id: str) -> dict:
        from .source_contracts import validate_snapshot
        with self.connection(write=True) as db:
            job = self._one(db,'jobs',job_id)
            if not expected_attempt_id or not self._matching_attempt(job,expected_attempt_id):
                raise StateError('任务已停止或执行版本已变化。')
            if snapshot['candidate_id'] != job['candidate_id']:
                raise ValueError('资料快照不属于该候选。')
            errors=validate_snapshot(snapshot)
            if errors:
                raise ValueError('; '.join(errors))
            return self._insert_snapshot(db,snapshot)

    @staticmethod
    def _summary(revision: dict) -> dict:
        return {key:revision[key] for key in ('id','revision','title','milestone','origin','reading_status','media_status','created_at')}

    def list_product_insight_revisions(self, candidate_id: str) -> list[dict]:
        with self.connection() as db:
            self._one(db,'candidates',candidate_id)
            return [self._summary(json.loads(row[0])) for row in db.execute('SELECT payload FROM product_insight_revisions WHERE candidate_id=? ORDER BY revision DESC',(candidate_id,))]

    def get_product_insight_revision(self, candidate_id: str, revision_id: str) -> dict:
        with self.connection() as db:
            revision=self._one(db,'product_insight_revisions',revision_id)
            if revision['candidate_id'] != candidate_id:
                raise KeyError(revision_id)
            return self._public_insight(revision)

    def get_product_insight(self, candidate_id: str) -> dict:
        with self.connection() as db:
            candidate=self._one(db,'candidates',candidate_id)
            current_id=candidate.get('pinned_insight_revision_id') or candidate.get('latest_insight_revision_id')
            active=db.execute("SELECT id FROM jobs WHERE kind='product_insight' AND candidate_id=? AND status IN ('queued','running') ORDER BY created_at DESC LIMIT 1",(candidate_id,)).fetchone()
            return {'current':self._public_insight(self._one(db,'product_insight_revisions',current_id)) if current_id else None,
                    'pinned_revision_id':candidate.get('pinned_insight_revision_id'),
                    'available':[self._summary(json.loads(row[0])) for row in db.execute('SELECT payload FROM product_insight_revisions WHERE candidate_id=? ORDER BY revision DESC',(candidate_id,))],
                    'active_job_id':active[0] if active else None,'legacy_only':bool(candidate.get('breakdown')) and not current_id}

    def pin_product_insight(self, candidate_id: str, revision_id: str | None) -> dict:
        with self.connection(write=True) as db:
            candidate=self._one(db,'candidates',candidate_id)
            if revision_id and self._one(db,'product_insight_revisions',revision_id)['candidate_id'] != candidate_id:
                raise KeyError(revision_id)
            candidate.update(pinned_insight_revision_id=revision_id,insight_pin_version=candidate.get('insight_pin_version',0)+1)
            db.execute('UPDATE candidates SET payload=? WHERE id=?',(dump(candidate),candidate_id))
        return self.get_product_insight(candidate_id)

    def _enqueue_insight(self, db: sqlite3.Connection, candidate: dict, *, origin: str, angle: str | None, source_urls: list[str], requested_visuals: bool, request_key: str | None) -> dict:
        from .product_insight_pipeline import DEFAULT_BUDGET
        request = {'origin':origin,'angle':angle,'source_urls':source_urls,'requested_visuals':requested_visuals}
        if request_key:
            alias=db.execute('SELECT job_id,payload FROM product_insight_requests WHERE candidate_id=? AND request_key=?',(candidate['id'],request_key)).fetchone()
            if alias:
                if json.loads(alias['payload']) != request:
                    raise StateError('此请求标识已用于不同的洞察输入。')
                return self._one(db,'jobs',alias['job_id'])
            row=db.execute("SELECT j.payload FROM jobs j LEFT JOIN request_keys r ON r.job_id=j.id AND r.kind='product_insight' WHERE j.kind='product_insight' AND j.candidate_id=? AND (j.request_key=? OR r.request_key=?)",(candidate['id'],request_key,request_key)).fetchone()
            if row:
                existing=json.loads(row[0])
                if existing.get('request_input') != request:
                    raise StateError('此请求标识已用于不同的洞察输入。')
                db.execute('INSERT INTO product_insight_requests VALUES(?,?,?,?)',(candidate['id'],request_key,existing['id'],dump(request)))
                return existing
        if not candidate.get('latest_material_snapshot_id'):
            self._initial_snapshot(db,candidate)
        snapshot=self._one(db,'material_snapshots',candidate['latest_material_snapshot_id'])
        if source_urls and any(url not in snapshot['candidate_public']['source_urls'] for url in source_urls):
            previous_id=snapshot['id']
            snapshot=json.loads(dump(snapshot))
            snapshot.update(id=uid('material'),parent_snapshot_id=previous_id,created_at=now())
            snapshot['candidate_public']['source_urls']=list(dict.fromkeys([*snapshot['candidate_public']['source_urls'],*source_urls]))
            def rebind(value):
                if isinstance(value,dict):
                    for key,item in value.items():
                        if key=='material_snapshot_id' and item==previous_id:
                            value[key]=snapshot['id']
                        else:
                            rebind(item)
                elif isinstance(value,list):
                    for item in value: rebind(item)
            rebind(snapshot)
            from .source_contracts import snapshot_fingerprint
            snapshot['fingerprint']=snapshot_fingerprint(snapshot)
            self._insert_snapshot(db,snapshot)
            candidate['latest_material_snapshot_id']=snapshot['id']
            db.execute('UPDATE candidates SET payload=? WHERE id=?',(dump(candidate),candidate['id']))
        options={**request,'material_snapshot_id':snapshot['id'],'budget':dict(DEFAULT_BUDGET),'input_pin_version':candidate.get('insight_pin_version',0)}
        for row in db.execute("SELECT payload FROM jobs WHERE kind='product_insight' AND candidate_id=? AND status IN ('queued','running')",(candidate['id'],)):
            existing=json.loads(row[0])
            if all(existing['options'].get(key)==options.get(key) for key in ('material_snapshot_id','angle','requested_visuals','origin')):
                if request_key:
                    db.execute('INSERT INTO product_insight_requests VALUES(?,?,?,?)',(candidate['id'],request_key,existing['id'],dump(request)))
                return existing
        timestamp=now()
        job={'id':uid('job'),'kind':'product_insight','candidate_id':candidate['id'],'status':'queued','phase':'queued','message':'等待产品洞察','error':None,'events':[],'checkpoint':{},'result':None,'options':options,'request_input':request,'attempt_id':None,'attempt_number':0,'created_at':timestamp,'updated_at':timestamp}
        db.execute('INSERT INTO jobs(id,kind,candidate_id,status,request_key,created_at,payload,platform) VALUES(?,?,?,?,?,?,?,?)',(job['id'],job['kind'],candidate['id'],'queued',request_key,timestamp,dump(job),''))
        if request_key:
            db.execute('INSERT INTO product_insight_requests VALUES(?,?,?,?)',(candidate['id'],request_key,job['id'],dump(request)))
        return job

    def create_product_insight_job(self, candidate_id: str, *, origin: str, angle: str | None, source_urls: list[str], requested_visuals: bool, request_key: str | None) -> dict:
        import ipaddress
        from urllib.parse import parse_qsl
        import re
        if origin not in {'automatic','user_requested'} or (angle is not None and len(angle)>1000) or len(source_urls)>5:
            raise ValueError('洞察输入无效。')
        for url in source_urls:
            if len(url)>2000:
                raise ValueError('资料链接过长。')
            parts=urlsplit(url)
            if parts.scheme not in {'http','https'} or not parts.hostname or parts.username or parts.password or parts.port not in {None,80,443}:
                raise ValueError('资料链接必须是公开 HTTP(S) 地址。')
            if any(re.search(r'(token|secret|password|api.?key|authorization)',key,re.I) for key,_ in parse_qsl(parts.query)):
                raise ValueError('资料链接不能含凭据。')
            host=(urlsplit(url).hostname or '').rstrip('.').lower()
            if host=='localhost' or host.endswith(('.local','.internal','.localhost')):
                raise ValueError('只允许公开资料链接。')
            try:
                address=ipaddress.ip_address(host)
            except ValueError:
                address=None
            if address is not None and not address.is_global:
                raise ValueError('只允许公开资料链接。')
        with self.connection(write=True) as db:
            return self._enqueue_insight(db,self._one(db,'candidates',candidate_id),origin=origin,angle=angle,source_urls=source_urls,requested_visuals=requested_visuals,request_key=request_key)

    def _publish_insight(self, db: sqlite3.Connection, job: dict, result: dict, milestone: str, expected_attempt_id: str) -> dict:
        from .source_contracts import validate_insight
        if not expected_attempt_id or not self._matching_attempt(job,expected_attempt_id):
            raise StateError('任务已停止或执行版本已变化。')
        if job.get('kind') != 'product_insight':
            raise ValueError('只有产品洞察任务可以发布洞察版本。')
        if result.get('reading_status') not in {'ready','partial','needs_materials'} or result.get('media_status') not in {'not_needed','pending','ready','partial','unavailable'}:
            raise ValueError('洞察阅读或媒体状态无效。')
        if milestone not in {'text','media'} or (milestone=='media' and result.get('media_status')=='pending'):
            raise ValueError('最终洞察不能仍在等待媒体。')
        existing=db.execute('SELECT payload FROM product_insight_revisions WHERE job_id=? AND milestone=?',(job['id'],milestone)).fetchone()
        if existing:
            return json.loads(existing[0])
        if 'summary_zh' in result and not isinstance(result['summary_zh'],str):
            raise ValueError('产品简介必须是文本。')
        errors=validate_insight(result)
        if errors:
            raise ValueError('; '.join(errors))
        snapshot=result['material_snapshot']
        if snapshot['candidate_id']!=job['candidate_id']:
            raise ValueError('洞察资料不属于该候选。')
        self._insert_snapshot(db,snapshot)
        candidate=self._one(db,'candidates',job['candidate_id'])
        revision_number=db.execute('SELECT COALESCE(MAX(revision),0)+1 FROM product_insight_revisions WHERE candidate_id=?',(candidate['id'],)).fetchone()[0]
        revision={key:result[key] for key in ('title','plan','blocks','assets','gaps','provenance','reading_status','media_status')}
        if 'summary_zh' in result:
            revision['summary_zh']=result['summary_zh']
        revision['provenance'] = {**revision['provenance'], 'job_id':job['id']}
        revision.update(id=uid('insight'),candidate_id=candidate['id'],revision=revision_number,job_id=job['id'],milestone=milestone,material_snapshot_id=snapshot['id'],source_fingerprint=snapshot['fingerprint'],origin=job['options']['origin'],created_at=now(),adopted_asset_ids=list(dict.fromkeys(asset_id for block in result['blocks'] for asset_id in block.get('asset_refs',[]))))
        db.execute('INSERT INTO product_insight_revisions VALUES(?,?,?,?,?,?,?)',(revision['id'],candidate['id'],revision_number,job['id'],milestone,revision['created_at'],dump(revision)))
        candidate['latest_insight_revision_id']=revision['id']
        current_material=candidate.get('latest_material_snapshot_id')
        ancestor=snapshot
        visited=set()
        while ancestor and ancestor['id'] not in visited:
            visited.add(ancestor['id'])
            if current_material == ancestor['id']:
                break
            parent_id=ancestor.get('parent_snapshot_id')
            ancestor=self._one(db,'material_snapshots',parent_id) if parent_id else None
        if not current_material or current_material in visited:
            candidate['latest_material_snapshot_id']=snapshot['id']
        if job['options']['origin']=='user_requested' and candidate.get('insight_pin_version',0)==job['options']['input_pin_version']:
            candidate['pinned_insight_revision_id']=revision['id']
        db.execute('UPDATE candidates SET payload=? WHERE id=?',(dump(candidate),candidate['id']))
        job['checkpoint'].setdefault('published_milestones',{})[milestone]=revision['id']
        self._write_job(db,job)
        return revision

    def publish_product_insight(self, job_id: str, result: dict, *, milestone: str, expected_attempt_id: str) -> dict:
        with self.connection(write=True) as db:
            return self._public_insight(self._publish_insight(db,self._one(db,'jobs',job_id),result,milestone,expected_attempt_id))

    def complete_product_insight(self, job_id: str, result: dict, *, expected_attempt_id: str) -> dict:
        with self.connection(write=True) as db:
            job=self._one(db,'jobs',job_id)
            if not expected_attempt_id or not self._matching_attempt(job,expected_attempt_id):
                return job
            revision=self._publish_insight(db,job,result,'media',expected_attempt_id)
            job.update(status='completed',error=None,result={'insight_revision_id':revision['id'],'candidate_id':job['candidate_id'],'reading_status':revision['reading_status'],'media_status':revision['media_status'],'reason_code':'budget_exhausted' if any(gap.get('reason_code')=='budget_exhausted' for gap in revision['gaps']) else None})
            self._event(job,'completed','产品洞察已保存')
            self._write_job(db,job)
            return job
