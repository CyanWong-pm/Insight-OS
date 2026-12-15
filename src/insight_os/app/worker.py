"""One project-local background worker, with restartable persistent jobs."""
from __future__ import annotations

import fcntl
from importlib import import_module
from threading import Event, Thread
from typing import Callable

from .exports import canonical_content
from .runtime import safe_error
from .store import AppStore


class AppWorker:
    def __init__(self, store: AppStore, config: Callable[[], dict], *, error_formatter: Callable[[BaseException | str, dict], str] | None = None):
        self.store = store
        self.config = config
        self.error_formatter = error_formatter or safe_error
        self._stop = Event()
        self._wake = Event()
        self._thread: Thread | None = None
        self._lock_file = None

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return True
        lock_file = (self.store.data_dir / "worker.lock").open("a+")
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock_file.close()
            return False
        self._lock_file = lock_file
        self._stop.clear()
        self.store.recover_jobs()
        self._thread = Thread(target=self._loop, name="insight-app-worker", daemon=True)
        self._thread.start()
        return True

    def notify(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _loop(self) -> None:
        try:
            while not self._stop.is_set():
                if not self.run_once():
                    self._wake.wait(0.8)
                    self._wake.clear()
        finally:
            if self._lock_file:
                fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_UN)
                self._lock_file.close()
                self._lock_file = None

    def run_once(self) -> bool:
        job = self.store.claim_job()
        if job is None:
            return False
        config: dict = {}
        attempt_id = job["attempt_id"]
        try:
            config = self.config()
            if "days" in job.get("options", {}):
                config = {**config, "days": job["options"]["days"]}
            arguments = {"data_dir": self.store.data_dir, "config": config,
                         "progress": lambda phase, message: self.store.update_job(job["id"], phase=phase, message=self.error_formatter(message, config), expected_attempt_id=attempt_id),
                         "checkpoint": lambda value: self.store.update_job(job["id"], checkpoint=value, expected_attempt_id=attempt_id),
                         "saved_checkpoint": job["checkpoint"],
                         "cancelled": lambda: self._stop.is_set() or not self.store.is_attempt_active(job["id"], attempt_id)}
            if job["kind"] == "collect":
                pipeline = import_module("insight_os.app.pipeline")
                result = pipeline.collect_products(**arguments)
                if not self._stop.is_set():
                    self.store.complete_collect(job["id"], result, expected_attempt_id=attempt_id)
            elif job["kind"] == "product_insight":
                pipeline = import_module("insight_os.app.product_insight_pipeline")
                assets = import_module("insight_os.app.source_assets")
                result = pipeline.run_product_insight(
                    candidate=self.store.get_candidate(job["candidate_id"]), job_id=job["id"],
                    snapshot=self.store.get_material_snapshot(job["options"]["material_snapshot_id"]),
                    options=job["options"],
                    publish=lambda result, milestone: self.store.publish_product_insight(job["id"], result, milestone=milestone, expected_attempt_id=attempt_id),
                    inspect_image=assets.make_image_inspector(config, self.store.data_dir),
                    capture_page=assets.capture_public_page if config.get("capture_public_pages") is True else None,
                    **arguments)
                if not self._stop.is_set():
                    self.store.complete_product_insight(job["id"], result, expected_attempt_id=attempt_id)
            elif job["kind"] == "research":
                if job["options"].get("daily_origin"):
                    from .daily_publication import write_daily_wechat
                    result = write_daily_wechat(store=self.store, job_id=job["id"],
                                                origin=job["options"]["daily_origin"],
                                                author_role=job["options"].get("author_role", "domain_editor"),
                                                attempt_number=job["attempt_number"], **arguments)
                else:
                    pipeline = import_module("insight_os.app.pipeline")
                    result = pipeline.research_product(candidate=self.store.get_candidate(job["candidate_id"]), job_id=job["id"], platform=job["options"].get("platform", "wechat"), **arguments)
                result["body_html"], result["body_md"] = canonical_content(result["body_html"])
                if not self._stop.is_set():
                    self.store.complete_research(job["id"], result, expected_attempt_id=attempt_id)
            elif job["kind"] == "translate_feedback":
                translation = import_module("insight_os.app.feedback_translation")
                result = translation.translate_feedback(candidate=self.store.get_candidate(job["candidate_id"]), **arguments)
                if not self._stop.is_set():
                    self.store.complete_feedback_translation(job["id"], result, expected_attempt_id=attempt_id)
            elif job["kind"] == "x_search":
                search = import_module("insight_os.app.x_search")
                result = search.run_x_search(**arguments, options=job["options"])
                if not self._stop.is_set():
                    self.store.complete_x_search(job["id"], result, expected_attempt_id=attempt_id)
            else:
                raise ValueError("不支持的任务类型")
        except Exception as exc:
            if not self._stop.is_set():
                self.store.fail_job(job["id"], self.error_formatter(exc, config), expected_attempt_id=attempt_id)
        return True
