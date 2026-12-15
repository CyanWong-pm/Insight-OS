"""Same-origin localhost API and production web application host."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
import hashlib
import ipaddress
from pathlib import Path
from threading import Lock
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .exports import canonical_content, export_revision, registered_export_file, wechat_document
from .daily_brief import DailyBrief, DailyScheduler, visible_date
from .daily_insight_clock import InsightClock
from . import product_editorial, works
from .runtime import get_public_settings, get_runtime_config, prepare_runtime, safe_error, write_runtime_config
from .store import AppStore, ConflictError, StateError, bound_revision, product_insight_retry_state
from .worker import AppWorker


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CollectInput(Input):
    days: int = Field(default=2, ge=1, le=30)


class CandidateInput(Input):
    read: bool | None = None
    disposition: Literal["inbox", "later", "ignored"] | None = None
    note: str | None = Field(default=None, max_length=10000)
    website: str | None = Field(default=None, max_length=2000)
    source_urls: list[str] | None = Field(default=None, max_length=5)

    @field_validator("website", "source_urls")
    @classmethod
    def public_links(cls, value):
        if value is None:
            return value
        urls = [value] if isinstance(value, str) else value
        for url in urls:
            parts = urlsplit(url)
            if len(url) > 2000 or parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
                raise ValueError("资料链接必须是有效的 HTTP(S) 地址。")
        return value


class ResearchInput(Input):
    regenerate: bool = False
    request_key: str | None = Field(default=None, max_length=200)
    platform: Literal["wechat", "xiaohongshu"] = "wechat"
    insight_revision_id: str | None = Field(default=None, min_length=1, max_length=250)


class DailyWechatInput(Input):
    edition_date: date
    board: Literal["products", "blogs", "github", "paper"]
    item_id: str = Field(min_length=1, max_length=500)
    author_role: Literal["domain_editor", "practitioner", "technical"] = "domain_editor"
    approved_revision_id: str | None = Field(default=None, min_length=1, max_length=250)
    regenerate: bool = False
    request_key: str | None = Field(default=None, min_length=1, max_length=200)


class InsightInput(Input):
    angle: str | None = Field(default=None, max_length=1000)
    source_urls: list[str] = Field(default_factory=list, max_length=5)
    requested_visuals: bool = False
    request_key: str | None = Field(default=None, max_length=200)

class InsightPinInput(Input):
    revision_id: str | None

class XSearchInput(Input):
    query: str = Field(min_length=2, max_length=480)
    translate: bool = True
    request_key: str | None = Field(default=None, max_length=200)

    @field_validator("query", mode="before")
    @classmethod
    def clean_query(cls, value):
        return value.strip() if isinstance(value, str) else value


class SocialSearchInput(Input):
    channel: Literal["xiaohongshu", "douyin_browser", "douyin_tikhub"]
    query: str = Field(min_length=1, max_length=120)
    allow_paid: bool = False

    @field_validator("query", mode="before")
    @classmethod
    def trim_query(cls, value):
        return value.strip() if isinstance(value, str) else value


class SaveInput(Input):
    base_revision: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=500)
    body_html: str = Field(max_length=2_000_000)
    review_status: Literal["needs_review", "reviewed"] = "needs_review"
    review_hash: str | None = Field(default=None, max_length=64)


class RestoreInput(Input):
    revision: int = Field(ge=1)
    base_revision: int = Field(ge=1)


class ExportInput(Input):
    revision: int = Field(ge=1)


class SettingsInput(Input):
    wework_webhook_url: str | None = Field(default=None, max_length=1000)
    wechat_daily_enabled: bool | None = None
    trend_keywords: list[str] | None = Field(default=None, max_length=64)
    tikhub_api_key: str | None = Field(default=None, max_length=4000)
    capture_public_pages: bool | None = None
    producthunt_token: str | None = Field(default=None, max_length=2000)
    reddit_api_key: str | None = Field(default=None, max_length=2000)
    x_bearer_token: str | None = Field(default=None, max_length=4000)
    provider: str | None = Field(default=None, max_length=100)
    model: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=2000)
    reader: str | None = Field(default=None, max_length=2000)
    days: int | None = Field(default=None, ge=1, le=7)
    direct: bool | None = None


class WeixinPollInput(Input):
    verify_code: str = Field(default="", max_length=12, pattern=r"^[0-9]*$")


PREFERENCE_KEYS = {"active_view", "selected_candidate_id", "selected_draft_id", "candidate_filter",
                   "library_filter", "search", "editor_tab", "sidebar_collapsed", "last_view",
                   "product_filter", "draft_filter", "active_candidate_id", "active_draft_id",
                   "active_job_id", "selected_source_id", "candidate_scroll", "candidate_scroll_filter"}


def _daily_origin_key(edition_date: str, board: str, item_id: str, approved_revision_id: str | None = None) -> str:
    identity = [edition_date, board, item_id]
    if approved_revision_id:
        identity.append(approved_revision_id)
    return hashlib.sha256("\n".join(identity).encode()).hexdigest()


def _legacy_product_drafts(store, edition, item_id, *, include_reviewed=False):
    candidate_id = "daily_" + _daily_origin_key(str(edition), "products", item_id)[:32]
    with store.connection() as db:
        rows = db.execute("""SELECT id, json_extract(payload,'$.options.author_role') AS role,
                           json_extract(payload,'$.result.draft_id') AS draft FROM jobs
                           WHERE (candidate_id=? OR (? AND json_extract(payload,'$.options.daily_origin.edition_date')=?
                                  AND json_extract(payload,'$.options.daily_origin.board')='products'
                                  AND json_extract(payload,'$.options.daily_origin.item_id')=?))
                           AND kind='research' AND status='completed'
                           AND json_extract(payload,'$.result.draft_id') IS NOT NULL
                           ORDER BY created_at""", (candidate_id, include_reviewed, str(edition), item_id)).fetchall()
    return {r["role"] or "domain_editor": {"job_id":r["id"],"draft_id":r["draft"]} for r in rows}


def public_candidate(candidate: dict) -> dict:
    from .product_board import is_product_entry
    return {**candidate, "product_list_eligible": is_product_entry(candidate)}


def public_job(job: dict) -> dict:
    """Keep raw pages and model responses in the durable worker checkpoint."""
    checkpoint = job.get("checkpoint") or {}
    public = {**job, "checkpoint": {"saved_stages": sorted(key for key in checkpoint if not key.startswith("_"))}}
    if job.get('kind') == 'product_insight':
        public.update(product_insight_retry_state(job))
    if (job.get("options") or {}).get("daily_origin"):
        _format_legacy_writing_failures(public)
    return public


_LEGACY_DNS_ERRORS = {
    "<urlopen error [Errno 8] nodename nor servname provided, or not known>",
    "<urlopen error [Errno -2] Name or service not known>",
    "<urlopen error [Errno -3] Temporary failure in name resolution>",
    "<urlopen error [Errno 11001] getaddrinfo failed>",
}
_WRITING_PHASES = {"planning": "策划文章大纲", "writing": "撰写公众号正文", "reviewing": "核查论文稿件"}


def _format_legacy_writing_failures(public: dict) -> None:
    """Explain previously stored urllib failures without rewriting the task history."""
    events = list(public.get("events") or [])
    for index in range(1, len(events)):
        event = events[index]
        stage = _WRITING_PHASES.get(events[index - 1].get("phase"))
        raw = event.get("message")
        if event.get("phase") != "failed" or not stage or raw not in _LEGACY_DNS_ERRORS:
            continue
        message = f"{stage}时无法解析写作服务的网络地址。请检查网络连接，再从已保存阶段重试。"
        events[index] = {**event, "message": message}
        if index == len(events) - 1 and public.get("status") == "failed":
            for field in ("error", "message"):
                if public.get(field) == raw:
                    public[field] = message
    public["events"] = events


def material_snapshot(job: dict, candidate: dict | None = None) -> dict:
    """Expose only saved public source fields, never the general checkpoint."""
    checkpoint = job.get("checkpoint") or {}
    existing = checkpoint.get("sources")
    raw_sources = existing if isinstance(existing, list) else checkpoint.get("pages", [])
    raw_sources = raw_sources if isinstance(raw_sources, list) else []
    sources = []
    for index, entry in enumerate(raw_sources, 1):
        if not isinstance(entry, dict):
            continue
        url = entry.get("url")
        if not isinstance(url, str):
            continue
        try:
            parsed = urlsplit(url)
            host = (parsed.hostname or "").lower().rstrip(".")
            if parsed.scheme not in {"http", "https"} or not host or parsed.username or parsed.password:
                continue
            if host == "localhost" or host.endswith((".local", ".localhost", ".internal")):
                continue
            try:
                if not ipaddress.ip_address(host).is_global:
                    continue
            except ValueError:
                pass
            if any(any(secret in key.casefold() for secret in ("token", "secret", "password", "api_key", "apikey", "authorization")) for key, _ in parse_qsl(parsed.query)):
                continue
        except ValueError:
            continue
        source = {"id": str(entry.get("id") or f"S{index}"), "url": url,
                  **{key: entry[key] if isinstance(entry.get(key), str) else "" for key in ("title", "excerpt", "kind", "fetched_at")}}
        if isinstance(entry.get("evidence_id"), str):
            source["evidence_id"] = entry["evidence_id"]
        if "truncated" in entry:
            source["truncated"] = bool(entry["truncated"])
        sources.append(source)
    if not isinstance(existing, list) and candidate and candidate.get("source") == "producthunt" and candidate.get("url"):
        # Candidate launch text is a saved API observation, distinct from a
        # fetched homepage. Reuse the whitelist for its URL as well.
        excerpt = "\n".join(str(candidate.get(key) or "") for key in ("name", "tagline", "description")).strip()
        if excerpt:
            launch = {"id": f"S{len(raw_sources) + 1}", "url": candidate["url"],
                      "title": f"{candidate.get('name', '')} · Product Hunt 发布记录", "excerpt": excerpt[:6000],
                      "kind": "launch_record", "fetched_at": candidate.get("collected_at") or ""}
            sources.extend(material_snapshot({"checkpoint": {"sources": [launch]}, "status": job["status"], "phase": job["phase"]})["sources"])
    result = {"sources": sources, "limitations": [entry for entry in checkpoint.get("page_limitations", []) if isinstance(entry, str)],
              "status": job["status"], "phase": job["phase"]}
    if isinstance(checkpoint.get("case_id"), str):
        result["case_id"] = checkpoint["case_id"]
    return result


def create_app(project_root: Path | None = None, start_worker: bool = True, *, schedule_daily: bool = False) -> FastAPI:
    root = Path(project_root or Path(__file__).resolve().parents[3]).resolve()
    data_dir = prepare_runtime(root)
    store = AppStore(data_dir)
    worker = AppWorker(store, lambda: get_runtime_config(root), error_formatter=safe_error)
    daily_brief = DailyBrief(store, lambda: get_runtime_config(root), project_root=root)
    daily_scheduler = DailyScheduler(daily_brief)
    insight_clock = InsightClock(daily_brief)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_worker:
            worker.start()
            if schedule_daily:
                daily_scheduler.start()
                insight_clock.start()
        try:
            yield
        finally:
            if start_worker:
                if schedule_daily:
                    insight_clock.stop()
                    daily_scheduler.stop()
                worker.stop()

    app = FastAPI(title="Insight OS", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.store = store
    app.state.worker = worker
    app.state.daily_brief = daily_brief
    app.state.insight_clock = insight_clock
    app.state.project_root = root
    works.register(app, insight_clock, worker, public_job)
    social_locks = {"xiaohongshu": Lock(), "douyin": Lock()}

    @app.middleware("http")
    async def localhost_same_origin(request: Request, call_next):
        if request.url.hostname not in {"127.0.0.1", "localhost", "::1"}:
            return JSONResponse({"detail": "应用仅接受 localhost 访问。"}, status_code=403)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            expected = f"{request.url.scheme}://{request.url.netloc}"
            if (origin is not None and origin != expected) or request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "只接受应用同源操作。"}, status_code=403)
            content_length = request.headers.get("content-length", "0")
            if content_length.isdigit() and int(content_length) > 2_100_000:
                return JSONResponse({"detail": "请求内容过大。"}, status_code=413)
        try:
            response = await call_next(request)
        except Exception as exc:
            response = JSONResponse({"detail": "操作失败，请重试。" + safe_error(exc, get_runtime_config(root))}, status_code=500)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(KeyError)
    async def missing(request: Request, exc: KeyError):
        return JSONResponse({"detail": "记录不存在。"}, status_code=404)

    @app.exception_handler(ConflictError)
    async def conflict(request: Request, exc: ConflictError):
        return JSONResponse({"detail": str(exc), "current_revision": exc.current_revision}, status_code=409)

    @app.exception_handler(StateError)
    async def state_error(request: Request, exc: StateError):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, exc: RequestValidationError):
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first["loc"] if part != "body")
        return JSONResponse({"detail": f"{location}: {first['msg']}"}, status_code=422)

    @app.exception_handler(ValueError)
    async def invalid_value(request: Request, exc: ValueError):
        return JSONResponse({"detail": safe_error(exc, get_runtime_config(root))}, status_code=400)

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.get("/api/daily/latest")
    def latest_brief(product_item: str | None = Query(default=None, min_length=1, max_length=500)):
        return daily_brief.view(product_item=product_item)

    @app.get("/api/daily/{edition_date}/insight/{board}")
    def daily_item_insight(edition_date: date, board: Literal["products", "blogs", "github", "paper"],
                           item_id: str = Query(min_length=1, max_length=500), legacy: bool = False):
        result = insight_clock.detail(edition_date, board, item_id, legacy=legacy and board == "products")
        result["insight_ref"] = works.digest(works.snapshot(daily_brief, edition_date, board, item_id, result))
        if board == "products":
            result["legacy_drafts"] = _legacy_product_drafts(store, edition_date, item_id,
                                                            include_reviewed=bool(result.get("archived_product")))
        return result

    @app.post("/api/daily/{edition_date}/insight/{board}", status_code=202)
    def prepare_item_insight(edition_date: date, board: Literal["products", "blogs", "github", "paper"],
                             item_id: str = Query(min_length=1, max_length=500), refresh: bool = False):
        insight_clock.request(edition_date, board, item_id, refresh=refresh and board == "products")
        return {"requested": True}

    @app.get("/api/daily/{edition_date}")
    def dated_brief(edition_date: date, product_item: str | None = Query(default=None, min_length=1, max_length=500)):
        return daily_brief.view(edition_date, product_item=product_item)

    @app.post("/api/daily/wechat")
    def daily_wechat(value: DailyWechatInput):
        entry = daily_brief.published_item(value.edition_date, value.board, value.item_id)
        origin = {"edition_date": value.edition_date.isoformat(), "board": value.board, "item_id": value.item_id}
        if value.board == "products":
            editorial = product_editorial.detail(store, origin["edition_date"], value.item_id)
            revision = (editorial or {}).get("approved_revision_id")
            report = (editorial or {}).get("report")
            if not revision or not report:
                if not value.approved_revision_id and not value.regenerate and not value.request_key:
                    saved = _legacy_product_drafts(store, value.edition_date, value.item_id).get(value.author_role)
                    if saved:
                        return public_job(store.get_job(saved["job_id"]))
                raise StateError("新稿需要已通过审稿的产品报告。请先在产品详情指定深读，或等待当前审稿完成。")
            if value.approved_revision_id and value.approved_revision_id != revision:
                raise StateError("产品报告已有新的通过版本，请刷新后查看本次写作采用的版本。")
            if (report.get("reading_only") or report.get("approved_revision_id") != revision
                    or any(report.get(k, v) != v for k, v in origin.items())):
                raise StateError("所选产品与已审报告不匹配，请重新核对。")
            origin["approved_revision_id"] = revision
            entry = {**entry, "_approved_product": {"revision_id": revision, "report": report}}
        elif value.approved_revision_id:
            raise StateError("只有产品条目可以指定产品审稿版本。")
        digest = _daily_origin_key(**origin)
        key = digest if value.author_role == "domain_editor" else digest + ":" + value.author_role
        if value.request_key:
            key = "request:" + value.request_key
        job = store.create_job("research", candidate_id="daily_" + digest[:32], regenerate=value.regenerate,
                               request_key=key if value.request_key or not value.regenerate else None,
                               options={"platform": "wechat", "daily_origin": origin, "author_role": value.author_role},
                               daily_entry=entry)
        worker.notify()
        return public_job(job)

    @app.get("/api/bootstrap")
    def bootstrap():
        from .daily_reading import apply_cached_reading
        with store.connection() as db:
            rows = db.execute("""SELECT e.candidate_id,e.item_id,e.edition_date,e.state,e.approved_revision_id,
                               json_extract(e.item,'$.title') AS title,json_extract(e.item,'$.content') AS intro,
                               json_extract(e.commission,'$.origin')='leader' AND
                               json_extract(e.commission,'$.question') IS NOT NULL AS leader_selected
                               FROM product_editorial_items e JOIN (
                                   SELECT candidate_id,max(edition_date) AS edition_date FROM product_editorial_items
                                   WHERE edition_date<=? GROUP BY candidate_id
                               ) latest USING(candidate_id,edition_date) JOIN candidates c ON c.id=e.candidate_id""",
                              (visible_date(daily_brief.clock()).isoformat(),)).fetchall()
        source_intros = [{"id":r["item_id"], "title":r["title"], "summary":r["intro"] or ""} for r in rows]
        apply_cached_reading(store, {"products":{"items":source_intros}})
        editions = {r["candidate_id"]:{**{k:r[k] for k in ("item_id","edition_date","state","approved_revision_id")},
                                       "intro":intro.get("summary_zh") or intro["summary"], "leader_selected":bool(r["leader_selected"])}
                    for r,intro in zip(rows,source_intros)}
        return {"candidates": [public_candidate(c) for c in store.list_candidates()], "jobs": [public_job(job) for job in store.list_jobs()], "drafts": store.list_drafts(),
                "product_editions": editions,
                "selected_candidate": store.selected_candidate(),
                "preferences": store.state("preferences", {}),
                "source_status": store.state("source_status", {"status": "never_collected", "last_success_at": None}),
                "settings": get_public_settings(root)}

    @app.post("/api/collect")
    def collect(value: CollectInput = CollectInput()):
        job = store.create_job("collect", options={"days": value.days})
        worker.notify()
        return public_job(job)

    @app.post("/api/x/searches")
    def start_x_search(value: XSearchInput):
        if not str(get_runtime_config(root).get("X_BEARER_TOKEN") or "").strip():
            raise HTTPException(status_code=409, detail="请先在设置中配置 X 官方 API Bearer Token。")
        end = (datetime.now(timezone.utc) - timedelta(seconds=30)).replace(microsecond=0)
        options = {"query": value.query, "translate": value.translate, "limit": 10,
                   "start_time": (end - timedelta(hours=48)).isoformat(), "end_time": end.isoformat()}
        job = store.create_job("x_search", regenerate=True, request_key=value.request_key, options=options)
        worker.notify()
        return public_job(job)

    @app.get("/api/x/searches")
    def x_searches():
        return store.list_x_searches()

    @app.get("/api/x/searches/{search_id}")
    def x_search(search_id: str):
        return store.get_x_search(search_id)

    @app.patch("/api/candidates/{candidate_id}")
    def patch_candidate(candidate_id: str, value: CandidateInput):
        return public_candidate(store.patch_candidate(candidate_id, value.model_dump(exclude_none=True)))

    @app.post("/api/candidates/{candidate_id}/select")
    def select_candidate(candidate_id: str):
        return public_candidate(store.select_candidate(candidate_id))

    @app.get("/api/candidates/{candidate_id}/insight")
    def insight(candidate_id: str):
        result = store.get_product_insight(candidate_id)
        editorial = product_editorial.current_for_candidate(store, candidate_id, latest_day=visible_date(daily_brief.clock()))
        if editorial:
            result["daily_editorial"] = {k: editorial.get(k) for k in ("edition_date","item_id","state","approved_revision_id")}
        return result

    @app.get("/api/candidates/{candidate_id}/insight/revisions")
    def insight_revisions(candidate_id: str):
        return store.list_product_insight_revisions(candidate_id)

    @app.get("/api/candidates/{candidate_id}/insight/revisions/{revision_id}")
    def insight_revision(candidate_id: str, revision_id: str):
        return store.get_product_insight_revision(candidate_id, revision_id)

    @app.get("/api/material-snapshots/{snapshot_id}")
    def get_material_snapshot(snapshot_id: str):
        return store.get_material_snapshot(snapshot_id)

    @app.post("/api/candidates/{candidate_id}/insight")
    def request_insight(candidate_id: str, value: InsightInput = InsightInput()):
        if not (value.angle or value.source_urls or value.requested_visuals):
            editorial = product_editorial.current_for_candidate(store, candidate_id, latest_day=visible_date(daily_brief.clock()))
            if editorial:
                raise StateError(f"请打开 {editorial['edition_date']} 期产品日报，使用「指定深读」或「更新洞察」。")
        job = store.create_product_insight_job(candidate_id, origin="user_requested", **value.model_dump())
        worker.notify()
        return public_job(job)

    @app.put("/api/candidates/{candidate_id}/insight/pin")
    def pin_insight(candidate_id: str, value: InsightPinInput):
        return store.pin_product_insight(candidate_id, value.revision_id)

    @app.post("/api/candidates/{candidate_id}/research")
    def research(candidate_id: str, value: ResearchInput = ResearchInput()):
        if value.platform == "wechat":
            editorial = product_editorial.current_for_candidate(store, candidate_id, latest_day=visible_date(daily_brief.clock()))
            if editorial:
                if value.insight_revision_id is not None:
                    raise StateError("指定的洞察版本与产品日报分开保存。请在产品日报核对并选择已审版本后起稿。")
                return daily_wechat(DailyWechatInput(edition_date=editorial["edition_date"], board="products",
                                                      item_id=editorial["item_id"], request_key=value.request_key,
                                                      regenerate=value.regenerate))
        job = store.create_job("research", candidate_id=candidate_id, regenerate=value.regenerate, request_key=value.request_key, options={"platform": value.platform, "insight_revision_id": value.insight_revision_id})
        worker.notify()
        return public_job(job)

    @app.post("/api/candidates/{candidate_id}/translate-feedback")
    def translate_feedback(candidate_id: str):
        job = store.create_job("translate_feedback", candidate_id=candidate_id, regenerate=True)
        worker.notify()
        return public_job(job)

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        return public_job(store.get_job(job_id))

    @app.get("/api/jobs/{job_id}/materials")
    def materials(job_id: str):
        value = store.get_job(job_id)
        candidate = store.get_candidate(value["candidate_id"]) if value.get("candidate_id") and not value["options"].get("daily_origin") else None
        return material_snapshot(value, candidate)

    @app.post("/api/jobs/{job_id}/retry")
    def retry(job_id: str):
        value = store.retry_job(job_id)
        worker.notify()
        return public_job(value)

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        return public_job(store.cancel_job(job_id))

    @app.get("/api/drafts/{draft_id}")
    def draft(draft_id: str):
        return store.get_draft(draft_id)

    @app.put("/api/drafts/{draft_id}")
    def save(draft_id: str, value: SaveInput):
        if not value.title.strip():
            raise HTTPException(status_code=422, detail="标题不能为空。")
        if value.review_status == "reviewed":
            # The transactional store verifies an exact match before copying any field.
            return store.save_draft(draft_id, base_revision=value.base_revision, title=value.title,
                                    body_html=value.body_html, body_md="", review_status="reviewed",
                                    expected_review_hash=value.review_hash)
        html, md = canonical_content(value.body_html)
        return store.save_draft(draft_id, base_revision=value.base_revision, title=value.title.strip(),
                                body_html=html, body_md=md, review_status=value.review_status)

    @app.post("/api/drafts/{draft_id}/restore")
    def restore(draft_id: str, value: RestoreInput):
        return store.restore_draft(draft_id, revision=value.revision, base_revision=value.base_revision)

    @app.post("/api/drafts/{draft_id}/export")
    def export(draft_id: str, value: ExportInput):
        return export_revision(store, draft_id, value.revision)

    @app.get("/api/drafts/{draft_id}/preview")
    def preview(draft_id: str, revision: int | None = Query(default=None, ge=1)):
        draft_value = store.get_draft(draft_id)
        version = store.get_revision(draft_id, revision or draft_value["current_revision"])
        if version.get("platform", draft_value.get("platform", "wechat")) == "xiaohongshu":
            from .publication_media import registered_asset, xiaohongshu_document
            def resolve_image(src: str) -> bytes:
                if not src.startswith("/api/assets/"):
                    raise ValueError("图片尚未入库，请使用已保存的项目素材后预览。")
                return registered_asset(store.data_dir, src.removeprefix("/api/assets/")).read_bytes()
            document = xiaohongshu_document(version["title"], version["body_html"], asset_resolver=resolve_image)
            return HTMLResponse(document, headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'; sandbox allow-same-origin",
            })
        return HTMLResponse(wechat_document(version["title"], version["body_html"]), headers={
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' https:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'; sandbox allow-same-origin",
        })

    @app.get("/api/drafts/{draft_id}/quality")
    def content_quality(draft_id: str, revision: int | None = Query(default=None, ge=1)):
        from .content_quality import evaluate_draft_quality
        draft_value = store.get_draft(draft_id)
        version = bound_revision(draft_value, revision or draft_value["current_revision"])
        return evaluate_draft_quality({**draft_value, "research": version.get("research", draft_value["research"])}, version)

    @app.get("/api/assets/{filename}")
    def publication_asset(filename: str):
        from .publication_media import registered_asset
        try:
            path = registered_asset(store.data_dir, filename)
        except (KeyError, ValueError, FileNotFoundError):
            raise HTTPException(status_code=404, detail="素材不存在。") from None
        return FileResponse(path, media_type="image/png")

    @app.patch("/api/preferences")
    def preferences(values: dict):
        unknown = values.keys() - PREFERENCE_KEYS
        if unknown:
            raise HTTPException(status_code=422, detail="包含不支持的界面偏好。")
        if any(not isinstance(value, (str, bool, int, type(None))) for value in values.values()):
            raise HTTPException(status_code=422, detail="界面偏好必须是简单值。")
        return store.patch_preferences(values)

    @app.get("/api/settings")
    def settings():
        return get_public_settings(root)

    @app.get("/api/settings/wechat/status")
    def wechat_status():
        from .wechat_delivery import delivery_status
        return delivery_status(store, visible_date(daily_brief.clock()))

    @app.post("/api/settings/wechat/test")
    def wechat_test():
        from .wechat_delivery import send_configured
        return send_configured(store, root)

    @app.post("/api/settings/wechat/send")
    def wechat_send():
        from .wechat_delivery import send_configured
        return send_configured(store, root, day=visible_date(daily_brief.clock()), retry=True)

    @app.get("/api/settings/wechat/personal/status")
    def personal_status():
        from . import personal_weixin
        result = personal_weixin.status(store)
        return {**result, "status": "verify_code"} if result["status"] == "need_pin" else result

    @app.post("/api/settings/wechat/personal/start")
    def personal_start():
        from . import personal_weixin
        result = personal_weixin.start(store)
        return {**result, "status": "verify_code"} if result["status"] == "need_pin" else result

    @app.post("/api/settings/wechat/personal/poll")
    def personal_poll(value: WeixinPollInput | None = None):
        from . import personal_weixin
        result = personal_weixin.poll(store, verify_code=value.verify_code if value else "")
        if result["status"] == "need_pin":
            result = {**result, "status": "verify_code"}
        return result

    @app.post("/api/social/search")
    def social_search(value: SocialSearchInput):
        from .social_search import run_search
        if value.channel == "douyin_tikhub" and not value.allow_paid:
            raise HTTPException(422, detail="请先确认使用 TikHub 额度。")
        lock = social_locks["xiaohongshu" if value.channel == "xiaohongshu" else "douyin"]
        if not lock.acquire(blocking=False):
            raise HTTPException(409, detail="此平台已有请求正在进行，请稍后再试。")
        try:
            return run_search(value.channel, value.query, get_runtime_config(root))
        finally:
            lock.release()

    @app.post("/api/social/xiaohongshu/login-qr")
    def social_login_qr():
        from insight_os.research.lib.cn.xiaohongshu import get_login_qr
        config = get_runtime_config(root)
        base = config.get("XIAOHONGSHU_API_BASE")
        if not base:
            raise HTTPException(409, detail="请先配置小红书 MCP 服务地址。")
        lock = social_locks["xiaohongshu"]
        if not lock.acquire(blocking=False):
            raise HTTPException(409, detail="小红书已有请求正在进行，请稍后再试。")
        try:
            return get_login_qr(base, config.get("XIAOHONGSHU_MCP_TOKEN") or "")
        except Exception:
            raise HTTPException(502, detail="小红书服务暂时无法提供二维码，请确认服务运行后再试。") from None
        finally:
            lock.release()

    @app.post("/api/social/douyin/login")
    def start_douyin_login():
        from .douyin_login import start_login
        return start_login()

    @app.get("/api/social/douyin/login")
    def check_douyin_login():
        from .douyin_login import login_status
        return login_status()

    @app.put("/api/settings")
    def update_settings(value: SettingsInput):
        return write_runtime_config(root, value.model_dump(exclude_none=True))

    @app.get("/api/files/{export_id}/{filename}")
    def exported_file(export_id: str, filename: str):
        path = registered_export_file(store, export_id, filename)
        return FileResponse(path, filename=filename)

    @app.get("/{path:path}")
    def static(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404, detail="接口不存在。")
        dist = (root / "web" / "dist").resolve()
        file = (dist / path).resolve()
        if not file.is_relative_to(dist):
            raise HTTPException(status_code=404, detail="文件不存在。")
        if file.is_file():
            return FileResponse(file, headers={"Cache-Control": "no-cache"} if file == dist / "index.html" else None)
        if path.startswith("assets/"):
            raise HTTPException(status_code=404, detail="文件不存在。")
        if (dist / "index.html").is_file():
            return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})
        return HTMLResponse("<h1>Insight OS</h1><p>请先在 web 目录构建前端，再启动应用。</p>", status_code=503)

    return app
