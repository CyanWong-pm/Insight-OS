"""SQLite index plus inspectable files for resumable Product Insight cases."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from insight_os.product_insight.models import (
    Artifact,
    ArtifactPlan,
    Evidence,
    Experiment,
    InsightClaim,
    Product,
    ProductCase,
    ResearchPlan,
    utc_now_iso,
)


DATA_DIR_ENV = "INSIGHT_OS_PRODUCT_DATA_DIR"
DEFAULT_DATA_DIR = Path.cwd() / ".insight" / "product-insight"


class CaseNotFoundError(KeyError):
    pass


class ProductInsightStore:
    """Durable case repository.

    SQLite provides identity, idempotency, and cross-case lookup.  Every case
    is also mirrored into human-readable JSON/JSONL files so a host agent can
    checkpoint, inspect, or resume it without reconstructing hidden context.
    """

    def __init__(self, root: str | Path | None = None) -> None:
        configured = os.environ.get(DATA_DIR_ENV)
        self.root = Path(root or configured or DEFAULT_DATA_DIR)
        self.products_root = self.root / "products"
        self.db_path = self.root / "product-insight.sqlite3"
        self.root.mkdir(parents=True, exist_ok=True)
        self.products_root.mkdir(parents=True, exist_ok=True)
        self._migrate()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path), timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = NORMAL")
        return connection

    def _migrate(self) -> None:
        schema = """
        CREATE TABLE IF NOT EXISTS products (
            id TEXT PRIMARY KEY,
            slug TEXT NOT NULL,
            url TEXT NOT NULL,
            payload TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_products_url ON products(url) WHERE url <> '';
        CREATE INDEX IF NOT EXISTS idx_products_slug ON products(slug);

        CREATE TABLE IF NOT EXISTS cases (
            id TEXT PRIMARY KEY,
            product_id TEXT NOT NULL REFERENCES products(id),
            product_slug TEXT NOT NULL,
            status TEXT NOT NULL,
            payload TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_cases_product ON cases(product_id, updated_at DESC);

        CREATE TABLE IF NOT EXISTS plans (
            case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(case_id, version)
        );

        CREATE TABLE IF NOT EXISTS evidence (
            id TEXT PRIMARY KEY,
            case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            stable_key TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(case_id, stable_key)
        );
        CREATE INDEX IF NOT EXISTS idx_evidence_case_kind ON evidence(case_id, kind);

        CREATE TABLE IF NOT EXISTS experiments (
            id TEXT PRIMARY KEY,
            case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS insights (
            id TEXT NOT NULL,
            case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(case_id, id)
        );
        CREATE INDEX IF NOT EXISTS idx_insights_case ON insights(case_id);

        CREATE TABLE IF NOT EXISTS artifact_plans (
            case_id TEXT PRIMARY KEY REFERENCES cases(id) ON DELETE CASCADE,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS artifacts (
            id TEXT PRIMARY KEY,
            case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
            stable_key TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(case_id, stable_key)
        );

        CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY,
            case_id TEXT REFERENCES cases(id) ON DELETE SET NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS trajectory (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_trajectory_case ON trajectory(case_id, seq);
        """
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(schema)
            self._migrate_insights_case_scoped_ids(connection)

    @staticmethod
    def _migrate_insights_case_scoped_ids(connection: sqlite3.Connection) -> None:
        """Upgrade the original global claim ID key to a case-scoped key."""
        columns = connection.execute("PRAGMA table_info(insights)").fetchall()
        primary_key = [
            row["name"]
            for row in sorted((row for row in columns if row["pk"]), key=lambda row: row["pk"])
        ]
        if primary_key == ["case_id", "id"]:
            return
        connection.executescript(
            """
            ALTER TABLE insights RENAME TO insights_legacy_global_id;
            CREATE TABLE insights (
                id TEXT NOT NULL,
                case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY(case_id, id)
            );
            INSERT INTO insights(id, case_id, payload, created_at)
            SELECT id, case_id, payload, created_at FROM insights_legacy_global_id;
            DROP TABLE insights_legacy_global_id;
            CREATE INDEX IF NOT EXISTS idx_insights_case ON insights(case_id);
            """
        )

    # ------------------------------------------------------------------
    # Product + case lifecycle
    # ------------------------------------------------------------------

    def find_product(self, *, url: str = "", slug: str = "") -> Product | None:
        with self._connect() as connection:
            if url:
                row = connection.execute("SELECT payload FROM products WHERE url = ?", (url,)).fetchone()
                if row:
                    return Product.from_dict(json.loads(row["payload"]))
            if slug:
                row = connection.execute(
                    "SELECT payload FROM products WHERE slug = ? ORDER BY updated_at DESC LIMIT 1",
                    (slug,),
                ).fetchone()
                if row:
                    return Product.from_dict(json.loads(row["payload"]))
        return None

    def upsert_product(self, product: Product) -> Product:
        existing = self.find_product(url=product.url, slug=product.slug)
        if existing and existing.id != product.id:
            product.id = existing.id
            product.created_at = existing.created_at
        product.updated_at = utc_now_iso()
        payload = _json(product.to_dict())
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO products(id, slug, url, payload, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     slug = excluded.slug, url = excluded.url,
                     payload = excluded.payload, updated_at = excluded.updated_at""",
                (product.id, product.slug, product.url, payload, product.updated_at),
            )
        return product

    def get_product(self, product_id: str) -> Product:
        with self._connect() as connection:
            row = connection.execute("SELECT payload FROM products WHERE id = ?", (product_id,)).fetchone()
        if not row:
            raise KeyError(f"unknown product: {product_id}")
        return Product.from_dict(json.loads(row["payload"]))

    def create_case(self, case: ProductCase) -> ProductCase:
        payload = _json(case.to_dict())
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO cases(id, product_id, product_slug, status, payload, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (case.id, case.product_id, case.product_slug, case.status, payload, case.updated_at),
            )
        self._ensure_case_layout(case)
        self._write_json(self.case_dir(case.id) / "case.json", case.to_dict())
        self.append_trajectory(case.id, "case.created", {"objective": case.objective})
        return case

    def update_case(self, case: ProductCase, *, event_type: str = "case.checkpoint", event: dict[str, Any] | None = None) -> ProductCase:
        self._require_case(case.id)
        case.updated_at = utc_now_iso()
        if case.status == "complete" and not case.completed_at:
            case.completed_at = case.updated_at
        payload = _json(case.to_dict())
        with self._connect() as connection:
            connection.execute(
                "UPDATE cases SET status = ?, payload = ?, updated_at = ? WHERE id = ?",
                (case.status, payload, case.updated_at, case.id),
            )
        self._write_json(self.case_dir(case.id) / "case.json", case.to_dict())
        self.append_trajectory(case.id, event_type, event or {"status": case.status})
        return case

    def load_case(self, case_id: str) -> ProductCase:
        with self._connect() as connection:
            row = connection.execute("SELECT payload FROM cases WHERE id = ?", (case_id,)).fetchone()
        if not row:
            raise CaseNotFoundError(case_id)
        return ProductCase.from_dict(json.loads(row["payload"]))

    def list_cases(self, *, status: str | None = None) -> list[ProductCase]:
        sql = "SELECT payload FROM cases"
        params: tuple[Any, ...] = ()
        if status:
            sql += " WHERE status = ?"
            params = (status,)
        sql += " ORDER BY updated_at DESC"
        with self._connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        return [ProductCase.from_dict(json.loads(row["payload"])) for row in rows]

    # ------------------------------------------------------------------
    # Plans + evidence + experiments
    # ------------------------------------------------------------------

    def save_plan(self, case_id: str, plan: ResearchPlan, *, reason: str = "plan.created") -> ResearchPlan:
        case = self.load_case(case_id)
        plan.created_at = utc_now_iso()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(MAX(version), 0) AS version FROM plans WHERE case_id = ?",
                (case_id,),
            ).fetchone()
            plan.version = int(row["version"]) + 1
            connection.execute(
                "INSERT INTO plans(case_id, version, payload, created_at) VALUES (?, ?, ?, ?)",
                (case_id, plan.version, _json(plan.to_dict()), plan.created_at),
            )
        case.current_plan_version = plan.version
        self.update_case(case, event_type=reason, event={"plan_version": plan.version, "rationale": plan.rationale})
        self._write_json(self.case_dir(case_id) / "plans" / f"plan-v{plan.version}.json", plan.to_dict())
        return plan

    def load_plan(self, case_id: str, version: int | None = None) -> ResearchPlan | None:
        sql = "SELECT payload FROM plans WHERE case_id = ?"
        params: tuple[Any, ...]
        if version is None:
            sql += " ORDER BY version DESC LIMIT 1"
            params = (case_id,)
        else:
            sql += " AND version = ?"
            params = (case_id, version)
        with self._connect() as connection:
            row = connection.execute(sql, params).fetchone()
        return ResearchPlan.from_dict(json.loads(row["payload"])) if row else None

    def add_evidence(self, evidence: Evidence) -> tuple[Evidence, bool]:
        self._require_case(evidence.case_id)
        if not evidence.stable_key:
            evidence.stable_key = evidence_stable_key(evidence)
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT payload FROM evidence WHERE case_id = ? AND stable_key = ?",
                (evidence.case_id, evidence.stable_key),
            ).fetchone()
            if existing:
                return Evidence.from_dict(json.loads(existing["payload"])), False
            connection.execute(
                "INSERT INTO evidence(id, case_id, kind, stable_key, payload, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    evidence.id,
                    evidence.case_id,
                    evidence.kind,
                    evidence.stable_key,
                    _json(evidence.to_dict()),
                    utc_now_iso(),
                ),
            )
        self._rewrite_jsonl(evidence.case_id, "evidence.jsonl", "evidence")
        self.append_trajectory(
            evidence.case_id,
            "evidence.added",
            {"evidence_id": evidence.id, "kind": evidence.kind, "supports": evidence.supports},
        )
        return evidence, True

    def update_evidence(self, evidence: Evidence) -> Evidence:
        """Update a known evidence record while preserving its stable identity."""
        self._require_case(evidence.case_id)
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE evidence SET kind = ?, stable_key = ?, payload = ? WHERE id = ? AND case_id = ?",
                (
                    evidence.kind,
                    evidence.stable_key,
                    _json(evidence.to_dict()),
                    evidence.id,
                    evidence.case_id,
                ),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"unknown evidence: {evidence.id}")
        self._rewrite_jsonl(evidence.case_id, "evidence.jsonl", "evidence")
        self.append_trajectory(
            evidence.case_id,
            "evidence.updated",
            {"evidence_id": evidence.id, "kind": evidence.kind},
        )
        return evidence

    def list_evidence(self, case_id: str, *, kind: str | None = None, text: str = "") -> list[Evidence]:
        self._require_case(case_id)
        sql = "SELECT payload FROM evidence WHERE case_id = ?"
        params: list[Any] = [case_id]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        if text:
            sql += " AND lower(payload) LIKE ?"
            params.append(f"%{text.lower()}%")
        sql += " ORDER BY created_at, id"
        with self._connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        return [Evidence.from_dict(json.loads(row["payload"])) for row in rows]

    def add_experiment(self, experiment: Experiment) -> Experiment:
        self._require_case(experiment.case_id)
        with self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO experiments(id, case_id, payload, created_at) VALUES (?, ?, ?, ?)",
                (experiment.id, experiment.case_id, _json(experiment.to_dict()), experiment.created_at),
            )
        self._rewrite_jsonl(experiment.case_id, "experiments.jsonl", "experiments")
        self.append_trajectory(
            experiment.case_id,
            "experiment.recorded",
            {"experiment_id": experiment.id, "status": experiment.status, "claim_id": experiment.claim_id},
        )
        return experiment

    def list_experiments(self, case_id: str) -> list[Experiment]:
        self._require_case(case_id)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM experiments WHERE case_id = ? ORDER BY created_at, id",
                (case_id,),
            ).fetchall()
        return [Experiment.from_dict(json.loads(row["payload"])) for row in rows]

    # ------------------------------------------------------------------
    # Insights + artifacts + memory
    # ------------------------------------------------------------------

    def save_insights(self, case_id: str, insights: list[InsightClaim]) -> list[InsightClaim]:
        self._require_case(case_id)
        with self._connect() as connection:
            connection.execute("DELETE FROM insights WHERE case_id = ?", (case_id,))
            connection.executemany(
                "INSERT INTO insights(id, case_id, payload, created_at) VALUES (?, ?, ?, ?)",
                [(item.id, case_id, _json(item.to_dict()), utc_now_iso()) for item in insights],
            )
        self._write_json(self.case_dir(case_id) / "insights.json", [item.to_dict() for item in insights])
        self.append_trajectory(case_id, "insights.synthesized", {"count": len(insights)})
        return insights

    def list_insights(self, case_id: str) -> list[InsightClaim]:
        self._require_case(case_id)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM insights WHERE case_id = ? ORDER BY created_at, id",
                (case_id,),
            ).fetchall()
        return [InsightClaim.from_dict(json.loads(row["payload"])) for row in rows]

    def save_artifact_plan(self, case_id: str, plan: ArtifactPlan) -> ArtifactPlan:
        self._require_case(case_id)
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO artifact_plans(case_id, payload, created_at) VALUES (?, ?, ?)
                   ON CONFLICT(case_id) DO UPDATE SET payload = excluded.payload, created_at = excluded.created_at""",
                (case_id, _json(plan.to_dict()), plan.created_at),
            )
        self._write_json(self.case_dir(case_id) / "artifact-plan.json", plan.to_dict())
        self.append_trajectory(
            case_id,
            "artifact.plan.created",
            {"deliverables": [item.kind for item in plan.deliverables]},
        )
        return plan

    def load_artifact_plan(self, case_id: str) -> ArtifactPlan | None:
        self._require_case(case_id)
        with self._connect() as connection:
            row = connection.execute("SELECT payload FROM artifact_plans WHERE case_id = ?", (case_id,)).fetchone()
        return ArtifactPlan.from_dict(json.loads(row["payload"])) if row else None

    def register_artifact(self, artifact: Artifact) -> tuple[Artifact, bool]:
        self._require_case(artifact.case_id)
        if not artifact.stable_key:
            artifact.stable_key = _stable_hash(
                artifact.case_id,
                artifact.kind,
                artifact.file_ref,
                ",".join(sorted(artifact.source_claim_ids)),
            )
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT payload FROM artifacts WHERE case_id = ? AND stable_key = ?",
                (artifact.case_id, artifact.stable_key),
            ).fetchone()
            if existing:
                return Artifact.from_dict(json.loads(existing["payload"])), False
            connection.execute(
                "INSERT INTO artifacts(id, case_id, stable_key, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                (artifact.id, artifact.case_id, artifact.stable_key, _json(artifact.to_dict()), artifact.created_at),
            )
        self._rewrite_jsonl(artifact.case_id, "artifacts.jsonl", "artifacts")
        self.append_trajectory(
            artifact.case_id,
            "artifact.registered",
            {"artifact_id": artifact.id, "kind": artifact.kind},
        )
        return artifact, True

    def list_artifacts(self, case_id: str) -> list[Artifact]:
        self._require_case(case_id)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM artifacts WHERE case_id = ? ORDER BY created_at, id",
                (case_id,),
            ).fetchall()
        return [Artifact.from_dict(json.loads(row["payload"])) for row in rows]

    def related_products(self, product_id: str, *, limit: int = 5) -> list[dict[str, Any]]:
        target = self.get_product(product_id)
        target_tokens = _product_tokens(target)
        with self._connect() as connection:
            rows = connection.execute("SELECT payload FROM products WHERE id <> ?", (product_id,)).fetchall()
        ranked: list[tuple[float, Product]] = []
        for row in rows:
            candidate = Product.from_dict(json.loads(row["payload"]))
            tokens = _product_tokens(candidate)
            union = target_tokens | tokens
            overlap = len(target_tokens & tokens) / len(union) if union else 0.0
            if target.category and target.category.lower() == candidate.category.lower():
                overlap += 0.35
            if overlap > 0:
                ranked.append((round(min(overlap, 1.0), 3), candidate))
        ranked.sort(key=lambda item: (-item[0], item[1].name.lower()))
        return [{"score": score, "product": product.to_dict()} for score, product in ranked[:limit]]

    # ------------------------------------------------------------------
    # Run + trajectory + composite state
    # ------------------------------------------------------------------

    def record_run(self, run_id: str, payload: dict[str, Any], *, case_id: str | None = None) -> None:
        if case_id:
            self._require_case(case_id)
        with self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO runs(id, case_id, payload, created_at) VALUES (?, ?, ?, ?)",
                (run_id, case_id, _json(payload), utc_now_iso()),
            )
        if case_id:
            self.append_trajectory(case_id, "run.recorded", {"run_id": run_id})

    def append_trajectory(self, case_id: str, event_type: str, payload: dict[str, Any]) -> None:
        created_at = utc_now_iso()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO trajectory(case_id, event_type, payload, created_at) VALUES (?, ?, ?, ?)",
                (case_id, event_type, _json(payload), created_at),
            )
        self._rewrite_trajectory(case_id)

    def load_state(self, case_id: str) -> dict[str, Any]:
        case = self.load_case(case_id)
        plan = self.load_plan(case_id)
        artifact_plan = self.load_artifact_plan(case_id)
        return {
            "product": self.get_product(case.product_id).to_dict(),
            "case": case.to_dict(),
            "plan": plan.to_dict() if plan else None,
            "evidence": [item.to_dict() for item in self.list_evidence(case_id)],
            "experiments": [item.to_dict() for item in self.list_experiments(case_id)],
            "insights": [item.to_dict() for item in self.list_insights(case_id)],
            "artifact_plan": artifact_plan.to_dict() if artifact_plan else None,
            "artifacts": [item.to_dict() for item in self.list_artifacts(case_id)],
            "case_dir": str(self.case_dir(case_id)),
        }

    def case_dir(self, case_id: str) -> Path:
        case = self.load_case(case_id)
        return self.products_root / case.product_slug / case.id

    # ------------------------------------------------------------------
    # File mirror internals
    # ------------------------------------------------------------------

    def _require_case(self, case_id: str) -> None:
        self.load_case(case_id)

    def _ensure_case_layout(self, case: ProductCase) -> None:
        base = self.products_root / case.product_slug / case.id
        for path in (
            base / "plans",
            base / "assets" / "screenshots",
            base / "assets" / "generated",
            base / "assets" / "tables",
            base / "assets" / "reports",
        ):
            path.mkdir(parents=True, exist_ok=True)

    def _rewrite_jsonl(self, case_id: str, filename: str, table: str) -> None:
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT payload FROM {table} WHERE case_id = ? ORDER BY created_at, id",
                (case_id,),
            ).fetchall()
        text = "".join(_json(json.loads(row["payload"])) + "\n" for row in rows)
        self._atomic_write(self.case_dir(case_id) / filename, text)

    def _rewrite_trajectory(self, case_id: str) -> None:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT seq, event_type, payload, created_at FROM trajectory WHERE case_id = ? ORDER BY seq",
                (case_id,),
            ).fetchall()
        values = [
            {
                "seq": row["seq"],
                "event": row["event_type"],
                "created_at": row["created_at"],
                "payload": json.loads(row["payload"]),
            }
            for row in rows
        ]
        text = "".join(_json(value) + "\n" for value in values)
        self._atomic_write(self.case_dir(case_id) / "trajectory.jsonl", text)

    def _write_json(self, path: Path, value: Any) -> None:
        self._atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_path = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent), text=True)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(text)
            os.replace(temp_path, path)
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)


def evidence_stable_key(evidence: Evidence) -> str:
    return _stable_hash(
        evidence.case_id,
        evidence.kind,
        evidence.source.url or "",
        evidence.source.title or "",
        evidence.excerpt,
        evidence.observation,
        ",".join(sorted(evidence.supports)),
        ",".join(sorted(evidence.contradicts)),
    )


def _stable_hash(*parts: str) -> str:
    value = "\x1f".join(str(part).strip() for part in parts)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _product_tokens(product: Product) -> set[str]:
    text = " ".join([product.name, product.tagline, product.category, *product.aliases]).lower()
    return {token for token in _tokenize(text) if len(token) > 1}


def _tokenize(value: str) -> list[str]:
    token = ""
    tokens: list[str] = []
    for char in value:
        if char.isalnum() or "\u4e00" <= char <= "\u9fff":
            token += char
        elif token:
            tokens.append(token)
            token = ""
    if token:
        tokens.append(token)
    return tokens


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
