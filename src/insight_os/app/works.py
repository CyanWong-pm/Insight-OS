"""Local writing projects. Reading, composing and recording publication are separate actions."""
from __future__ import annotations

from datetime import date
import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .source_extraction import candidate_url
from .store import ConflictError, StateError, dump, now, uid


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceKey(Input):
    edition_date: date
    board: Literal["products", "github", "blogs", "paper"]
    item_id: str = Field(min_length=1, max_length=500)
    insight_ref: str = Field(min_length=1, max_length=100)


class StartWork(SourceKey):
    request_key: str = Field(min_length=1, max_length=200)


class EditWork(Input):
    base_revision: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=500)
    question: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=20000)
    sources: list[SourceKey] | None = Field(default=None, min_length=1, max_length=8)


class WriteWork(Input):
    base_revision: int = Field(ge=1)
    author_role: Literal["domain_editor", "practitioner", "technical"] = "domain_editor"
    request_key: str = Field(min_length=1, max_length=200)
    include_note: bool = Field(default=False, strict=True)


class RecordPublication(Input):
    draft_id: str = Field(min_length=1, max_length=200)
    revision: int = Field(ge=1)


def digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _identity(source):
    return {key: source[key] for key in ("edition_date", "board", "item_id")}


def snapshot(brief, day, board, item_id, result):
    """The reader sees an opaque content reference, never a mutable 'latest' pointer."""
    entry = brief.published_item(day, board, item_id, include_archived=True)
    origin = {"edition_date": day.isoformat(), "board": board, "item_id": item_id}
    report = result.get("insight") or {}
    if board != "products":
        # Refresh timers do not alter material already displayed to the reader.
        report = {k: report[k] for k in (
            "edition_date", "item_id", "board", "status", "reading_only", "title", "summary",
            "sections", "limitations", "sources", "assets", "commit", "blog_version",
            "figures", "provenance", "updated_at",
        ) if k in report}
    entry = {k: entry[k] for k in ("id", "title", "url", "source_url", "published_at",
                                   "content", "summary", "content_label", "archived_product", "stale_data_date")
             if k in entry}
    return {"origin": origin, "entry": entry, "report": report,
            "approval": (result.get("editorial") or {}).get("approved_revision_id"),
            "blog": result.get("blog")}


def _can_write(db, bundle):
    origin, report, entry = bundle["origin"], bundle["report"], bundle["entry"]
    if ("stale_data_date" in entry or entry.get("archived_product") or report.get("reading_only")
            or any(report.get(k, value) != value for k, value in origin.items())
            or not report.get("sections") or not any(
                s.get("kind") != "article_structure" and str(s.get("excerpt") or "").strip()
                and candidate_url(s.get("url"), "") for s in report.get("sources", []))):
        return False
    if origin["board"] != "products":
        return report.get("status") in {"ready", "partial"}
    revision = bundle["approval"]
    if not revision or revision != report.get("approved_revision_id"):
        return False
    row = db.execute("""SELECT report, review FROM product_editorial_reports
                        WHERE id=? AND edition_date=? AND item_id=?""",
                     (revision, origin["edition_date"], origin["item_id"])).fetchone()
    return bool(row and json.loads(row["report"]) == report
                and json.loads(row["review"]).get("decision") == "approved")


def load_materials(db, keys):
    """Use the same immutable material at enqueue, execution and retry, including secondary products."""
    materials = []
    for key in keys:
        row = db.execute("SELECT payload FROM work_materials WHERE ref=?", (key["insight_ref"],)).fetchone()
        if not row:
            raise StateError("所选版本的资料缺失，请重新选择来源。")
        bundle = json.loads(row[0])
        if digest(bundle) != key["insight_ref"] or bundle["origin"] != _identity(key):
            raise StateError("作品来源与所选版本不符，请重新核对。")
        if not _can_write(db, bundle):
            raise StateError("请先补齐每份来源的可引用洞察，产品还须通过独立审稿。")
        materials.append(bundle)
    return materials


def _source(db, clock, key):
    detail = clock.detail(key.edition_date, key.board, key.item_id)
    bundle = snapshot(clock.brief, key.edition_date, key.board, key.item_id, detail)
    if digest(bundle) != key.insight_ref:
        raise StateError("洞察已有变化，请刷新详情后再选择要采用的版本。")
    db.execute("INSERT OR IGNORE INTO work_materials(ref,payload) VALUES (?,?)", (key.insight_ref, dump(bundle)))
    return {**bundle["origin"], "insight_ref": key.insight_ref, "title": bundle["entry"]["title"],
            "summary": bundle["report"].get("summary") or bundle["entry"].get("summary") or "",
            "can_write": _can_write(db, bundle)}


def _work(db, work_id):
    row = db.execute("SELECT payload FROM works WHERE id=?", (work_id,)).fetchone()
    if not row:
        raise KeyError(work_id)
    return json.loads(row[0])


def _view(db, work):
    # Work IDs own a distinct candidate namespace. Previous single-item drafts
    # remain available through the existing library without guessing ownership.
    rows = db.execute("""SELECT d.id, json_extract(d.payload,'$.title') AS title,
                         json_extract(d.payload,'$.current_revision') AS revision,
                         json_extract(d.payload,'$.updated_at') AS updated,
                         (SELECT revision FROM work_publications WHERE draft_id=d.id
                          ORDER BY rowid DESC LIMIT 1) AS published
                         FROM drafts d WHERE d.candidate_id=? ORDER BY updated DESC""", (work["id"],)).fetchall()
    drafts = [{"id": row["id"], "title": row["title"], "revision": row["revision"],
               **({"published_revision": row["published"]} if row["published"] else {})} for row in rows]
    updated_at = max([work["updated_at"], *(row["updated"] or "" for row in rows)])
    return {**work, "updated_at": updated_at, "drafts": drafts}


def _replay(db, operation, key, signature):
    row = db.execute("SELECT signature, result FROM work_requests WHERE operation=? AND request_key=?",
                     (operation, key)).fetchone()
    if row and row["signature"] != signature:
        raise StateError("同一请求标识已用于其他材料或版本，请刷新后重试。")
    return row["result"] if row else None


def _record(db, operation, key, signature, result):
    db.execute("INSERT INTO work_requests VALUES(?,?,?,?)", (operation, key, signature, result))


def register(app, clock, worker, public_job):
    store = clock.brief.store
    with store.connection() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS works(
                id TEXT PRIMARY KEY, origin_key TEXT UNIQUE NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS work_materials(ref TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS work_requests(
                operation TEXT NOT NULL, request_key TEXT NOT NULL, signature TEXT NOT NULL,
                result TEXT NOT NULL, PRIMARY KEY(operation,request_key)
            );
            CREATE TABLE IF NOT EXISTS work_publications(
                work_id TEXT NOT NULL REFERENCES works(id), draft_id TEXT NOT NULL REFERENCES drafts(id),
                revision INTEGER NOT NULL, recorded_at TEXT NOT NULL, PRIMARY KEY(draft_id,revision)
            );
            CREATE INDEX IF NOT EXISTS drafts_by_work ON drafts(candidate_id);
        """)

    @app.get("/api/works")
    def list_works():
        with store.connection() as db:
            db.execute("BEGIN")
            works = [_view(db, json.loads(row[0])) for row in db.execute("SELECT payload FROM works")]
            return {"works": sorted(works, key=lambda w: w["updated_at"], reverse=True)}

    @app.get("/api/works/{work_id}")
    def get_work(work_id: str):
        with store.connection() as db:
            db.execute("BEGIN")
            return _view(db, _work(db, work_id))

    @app.post("/api/works")
    def start_work(value: StartWork):
        key = value.model_dump(mode="json", exclude={"request_key"})
        signature = digest(key)
        origin_key = digest(_identity(key))
        with store.connection(write=True) as db:
            existing = _replay(db, "create", value.request_key, signature)
            if existing:
                return _view(db, _work(db, existing))
            row = db.execute("SELECT id FROM works WHERE origin_key=?", (origin_key,)).fetchone()
            if row:
                work = _work(db, row[0])
                if work["sources"][0]["insight_ref"] != value.insight_ref:
                    # Confirm the incoming version exists without implicitly adopting it.
                    _source(db, clock, value)
            else:
                source = _source(db, clock, value)
                work = {"id": uid("work"), "title": source["title"][:500], "revision": 1, "note": "",
                        "question": "", "sources": [source], "updated_at": now()}
                db.execute("INSERT INTO works VALUES(?,?,?)", (work["id"], origin_key, dump(work)))
            _record(db, "create", value.request_key, signature, work["id"])
            return _view(db, work)

    @app.patch("/api/works/{work_id}")
    def edit_work(work_id: str, value: EditWork):
        with store.connection(write=True) as db:
            work = _work(db, work_id)
            if work["revision"] != value.base_revision:
                raise ConflictError(work["revision"])
            if value.title is not None and not value.title.strip():
                raise ValueError("作品标题不能为空。")
            if value.sources is not None:
                origins = [_identity(k.model_dump(mode="json")) for k in value.sources]
                if origins[0] != _identity(work["sources"][0]) or len(set(map(digest, origins))) != len(origins):
                    raise StateError("请保留作品的主来源，其他材料只添加一次。")
                saved = {s["insight_ref"]: s for s in work["sources"]}
                sources = []
                for origin, key in zip(origins, value.sources):
                    previous = saved.get(key.insight_ref)
                    if previous and _identity(previous) != origin:
                        raise StateError("来源版本与条目不匹配。")
                    sources.append(previous or _source(db, clock, key))
                work["sources"] = sources
            work.update(value.model_dump(exclude_none=True, exclude={"sources", "base_revision"}))
            work.update(revision=work["revision"] + 1, updated_at=now())
            db.execute("UPDATE works SET payload=? WHERE id=?", (dump(work), work_id))
            return _view(db, work)

    @app.post("/api/works/{work_id}/drafts")
    def draft_work(work_id: str, value: WriteWork):
        signature = digest([work_id, value.model_dump()])
        with store.connection(write=True) as db:
            existing = _replay(db, "draft", value.request_key, signature)
            if existing:
                return public_job(store._one(db, "jobs", existing))
            work = _work(db, work_id)
            if work["revision"] != value.base_revision:
                raise ConflictError(work["revision"])
            keys = [{**_identity(s), "insight_ref": s["insight_ref"]} for s in work["sources"]]
            primary = load_materials(db, keys)[0]
            origin = dict(primary["origin"])
            if origin["board"] == "products":
                origin["approved_revision_id"] = primary["approval"]
            frozen = {"work_id": work_id, "revision": work["revision"], "sources": keys, "question": work["question"]}
            if value.include_note:
                frozen["note"] = work["note"]
            options = {"platform": "wechat", "daily_origin": origin, "author_role": value.author_role,
                       "work_id": work_id, "work_revision": work["revision"], "include_note": value.include_note}
            job = store.create_job("research", candidate_id=work_id, regenerate=True,
                                   request_key=value.request_key, options=options, transaction=db,
                                   daily_entry={**primary["entry"], "_work": frozen})
            _record(db, "draft", value.request_key, signature, job["id"])
        worker.notify()
        return public_job(job)

    @app.post("/api/works/{work_id}/publications")
    def record_publication(work_id: str, value: RecordPublication):
        with store.connection(write=True) as db:
            work = _work(db, work_id)
            owned = db.execute("""SELECT 1 FROM drafts d JOIN revisions r ON d.id=r.draft_id
                                  WHERE d.candidate_id=? AND d.id=? AND r.revision=?""",
                               (work_id, value.draft_id, value.revision)).fetchone()
            if not owned:
                raise StateError("稿件或该修订不属于当前作品。")
            timestamp = now()
            added = db.execute("INSERT OR IGNORE INTO work_publications VALUES(?,?,?,?)",
                               (work_id, value.draft_id, value.revision, timestamp))
            if added.rowcount:
                work["updated_at"] = timestamp
                db.execute("UPDATE works SET payload=? WHERE id=?", (dump(work), work_id))
            return _view(db, work)
