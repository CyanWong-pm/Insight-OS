"""Structured insight-report schema for single-product deep insight.

This is the "unified intermediate artifact": produced by the analysis engine
(``product/analyze.py``) and consumed by per-channel renderers
(WeChat, Xiaohongshu, ...).

Every field is tagged with a *layer* so provenance is explicit:

- ``fact``    — filled deterministically from an ``EvidenceItem``'s raw payload.
               The LLM never touches these, which structurally prevents invented
               numbers.
- ``analysis`` — filled by an LLM, grounded in the fact layer.
- ``opinion`` — filled by an LLM and MUST carry :class:`EvidenceRef` citations.

The evidence-slot mechanism is the provenance backbone: ``from_evidence_item``
enumerates the raw facts into a numbered ``E1..En`` table, the LLM cites those
slots in its claims, and :func:`validate` rejects any claim that cites a slot
that does not exist.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from insight_os.research.lib.schema import EvidenceItem

Layer = Literal["fact", "analysis", "opinion"]


@dataclass
class EvidenceRef:
    """A provenance pointer from a claim back to a numbered evidence slot."""

    slot: str  # "E1"
    kind: str  # "metric" | "comment" | "field"
    label: str  # human-readable, e.g. "reviews_rating = 4.94 (78 reviews)"
    url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"slot": self.slot, "kind": self.kind, "label": self.label, "url": self.url}


@dataclass
class Claim:
    """An opinionated takeaway: a judgment plus the evidence that supports it."""

    claim: str
    evidence: list[EvidenceRef] = field(default_factory=list)
    layer: Layer = "opinion"

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "claim": self.claim,
            "evidence": [ref.to_dict() for ref in self.evidence],
        }


@dataclass
class InsightReport:
    # --- fact layer (deterministic) ---
    meta: dict[str, Any] = field(default_factory=dict)
    what_it_is: str = ""
    what_it_is_zh: str = ""  # localized summary (LLM/host); falls back to what_it_is
    traction: dict[str, Any] = field(default_factory=dict)
    evidence: list[EvidenceRef] = field(default_factory=list)

    # --- analysis layer (LLM) ---
    target_user: str = ""
    traction_read: str = ""
    risk: str = ""
    who_should_read: str = ""
    action_items: list[str] = field(default_factory=list)

    # --- opinion layer (LLM, must carry EvidenceRefs) ---
    thesis: str = ""
    takeaways: list[Claim] = field(default_factory=list)
    contrarian: Claim | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "meta": self.meta,
            "thesis": self.thesis,
            "what_it_is": self.what_it_is,
            "what_it_is_zh": self.what_it_is_zh,
            "target_user": self.target_user,
            "traction": self.traction,
            "traction_read": self.traction_read,
            "takeaways": [takeaway.to_dict() for takeaway in self.takeaways],
            "contrarian": self.contrarian.to_dict() if self.contrarian else None,
            "risk": self.risk,
            "who_should_read": self.who_should_read,
            "action_items": list(self.action_items),
            "evidence": [ref.to_dict() for ref in self.evidence],
        }


def from_evidence_item(item: EvidenceItem) -> InsightReport:
    """Fill the fact layer from an EvidenceItem and enumerate evidence slots.

    Opinion/analysis fields are left empty — the analysis engine fills them.
    """
    raw = item.provenance.raw or {}
    report = InsightReport()
    report.meta = {
        "name": item.title,
        "url": item.provenance.url,
        "source": item.source,
        "external_id": item.provenance.external_id,
        "retrieved_at": item.provenance.retrieved_at.isoformat() if item.provenance.retrieved_at else None,
    }
    report.what_it_is = _build_what_it_is(raw)
    report.traction = _build_traction(raw)
    report.evidence = _build_evidence_slots(raw)
    screenshots = ((raw.get("browser") or {}).get("summary") or {}).get("screenshots") or []
    if screenshots:
        report.meta["screenshots"] = screenshots
    return report


def render_evidence_context(report: InsightReport) -> str:
    """Render the numbered evidence table fed to the LLM as context."""
    return "\n".join(f"[{ref.slot}] {ref.label}" for ref in report.evidence)


def validate(report: InsightReport) -> list[str]:
    """Return provenance violations (empty list means valid).

    Every claim's EvidenceRef must point at a slot present in
    ``report.evidence``; an unknown slot means the LLM invented a citation.
    """
    valid_slots = {ref.slot for ref in report.evidence}
    errors: list[str] = []

    def check(claim: Claim | None, where: str) -> None:
        if claim is None:
            return
        for ref in claim.evidence:
            if ref.slot not in valid_slots:
                errors.append(f"{where}: unknown evidence slot {ref.slot!r}")

    for index, takeaway in enumerate(report.takeaways, start=1):
        check(takeaway, f"takeaways[{index}]")
    check(report.contrarian, "contrarian")
    return errors


def _build_what_it_is(raw: dict[str, Any]) -> str:
    tagline = str(raw.get("tagline") or "").strip()
    description = str(raw.get("description") or "").strip()
    return " ".join(part for part in (tagline, description) if part).strip()


def _build_traction(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "votes": raw.get("votes_count"),
        "comments": raw.get("comments_count"),
        "reviews": raw.get("reviews_count"),
        "rating": raw.get("reviews_rating"),
        "daily_rank": raw.get("daily_rank"),
        "weekly_rank": raw.get("weekly_rank"),
        "monthly_rank": raw.get("monthly_rank"),
    }


def _build_evidence_slots(raw: dict[str, Any]) -> list[EvidenceRef]:
    slots: list[EvidenceRef] = []

    def add(kind: str, label: str, url: str | None = None) -> None:
        slots.append(EvidenceRef(slot=f"E{len(slots) + 1}", kind=kind, label=label, url=url))

    for key, name in (
        ("votes_count", "votes"),
        ("comments_count", "comments"),
        ("reviews_count", "reviews"),
        ("reviews_rating", "rating"),
        ("daily_rank", "daily_rank"),
        ("weekly_rank", "weekly_rank"),
        ("monthly_rank", "monthly_rank"),
    ):
        value = raw.get(key)
        if value is not None:
            add("metric", f"{name} = {value}")

    for topic in raw.get("topics") or []:
        if isinstance(topic, dict):
            name = topic.get("name") or topic.get("slug")
            if name:
                add("field", f"topic: {name}")

    for maker in raw.get("makers") or []:
        if isinstance(maker, dict):
            name = maker.get("name") or maker.get("username")
            if name:
                add("field", f"maker: {name}")

    if raw.get("description"):
        add("field", f"description: {_snippet(raw['description'], 200)}")

    for comment in raw.get("comments") or []:
        if isinstance(comment, dict) and comment.get("body"):
            author = ((comment.get("user") or {}).get("username")) or "user"
            add("comment", f"comment@{author}: {_snippet(comment['body'], 160)}", url=comment.get("url"))

    browser = raw.get("browser") or {}
    if isinstance(browser, dict):
        for page in (browser.get("summary") or {}).get("pages") or []:
            if not isinstance(page, dict):
                continue
            title = str(page.get("title") or "").strip()
            snippet = str(page.get("snippet") or "").strip()
            label = f"browser: {title or 'page'}"
            if snippet:
                label += f" — {_snippet(snippet, 140)}"
            add("field", label, url=page.get("url"))

    return slots


def _snippet(value: str, limit: int) -> str:
    value = " ".join(str(value).split())
    if len(value) <= limit:
        return value
    return value[: max(limit - 3, 0)].rstrip() + "..."
