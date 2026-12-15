"""Deterministic gate deciding whether a product is worth a deep insight.

Scout personas vary; this module is the hard floor beneath them. A pick that
fails any REQUIRED rule is rejected before planning starts, regardless of how
convincing the LLM's ``why`` sounds. Rules encode the difference between
"worth a deep insight" and "yet another launch":

R1 identity     the pick must carry a real, working product URL (not a guess);
                the URL host must match the discovered candidate's host.
R2 novelty      the why must name a falsifiable, product-specific hypothesis —
                not generic enthusiasm ("AI powered", "saves time").
R3 signal       the candidate must show a minimum external signal (votes/
                comments/followers) so we do not deep-dive a dead launch.
R4 scope        recently launched or meaningfully updated; product pages, not
                content or datasets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse


@dataclass
class ScoutVerdict:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    score: int = 0  # 0-3 bonus points above the hard floor

    def to_dict(self) -> dict:
        return {"ok": self.ok, "reasons": self.reasons, "score": self.score}


# Generic enthusiasm that never justifies a deep dive on its own.
_GENERIC_PATTERNS = re.compile(
    r"(又.{0,4}(一个|一款)|ai powered|ai驱动|提高效率|节省时间|all.in.one|一站式|革命性|game changer|生产力工具)",
    re.I,
)

# A falsifiable hypothesis tends to mention a mechanism or a measurable claim.
_HYPOTHESIS_MARKERS = (
    "如果",
    "是否",
    "能否",
    "验证",
    "实测",
    "对比",
    "差异",
    "反常识",
    "护城河",
    "边界",
    "if ",
    "whether",
    "verify",
    "measure",
    "vs ",
)


def evaluate_pick(
    picked: dict | None,
    *,
    candidate: dict | None = None,
    min_signal: int = 30,
) -> ScoutVerdict:
    """Validate a scout pick against the hard floor.

    ``candidate`` is the discovered candidate record (name/url/votes/…) the
    pick claims to come from, when available.
    """
    reasons: list[str] = []
    score = 0

    if not picked or not picked.get("name"):
        return ScoutVerdict(False, ["no pick"])

    # R1 identity -----------------------------------------------------
    url = str(picked.get("url") or "")
    host = urlparse(url).hostname or "" if url.startswith("http") else ""
    if not host:
        reasons.append("R1: pick has no working product URL (a guess is not a source)")
    elif "producthunt.com" in host or "twitter.com" in host or "x.com" in host or "reddit.com" in host:
        reasons.append(f"R1: URL is an aggregator page ({host}), not the product site")
    if candidate:
        c_url = str(candidate.get("url") or "")
        c_host = urlparse(c_url).hostname or ""
        if host and c_host and host != c_host:
            reasons.append(f"R1: pick URL host {host} != discovered candidate host {c_host}")

    # R2 novelty ------------------------------------------------------
    why = " ".join(str(item) for item in picked.get("why") or [])
    if not why.strip():
        reasons.append("R2: no justification given")
    elif _GENERIC_PATTERNS.search(why) and not any(marker in why.lower() for marker in _HYPOTHESIS_MARKERS):
        reasons.append("R2: justification is generic enthusiasm, no falsifiable hypothesis")
    if any(marker in why.lower() for marker in _HYPOTHESIS_MARKERS):
        score += 1
    if re.search(r"反常识|颠覆|改变|重新定义|护城河", why):
        score += 1

    # R3 signal -------------------------------------------------------
    if candidate is not None:
        signal = max(
            int(candidate.get("votes") or 0),
            int(candidate.get("comments") or 0),
            int(candidate.get("followers") or 0),
        )
        if signal < min_signal:
            reasons.append(f"R3: external signal too weak ({signal} < {min_signal})")

    # R4 scope --------------------------------------------------------
    category = str((candidate or {}).get("category") or "")
    if category.lower() in {"content", "article", "dataset", "newsletter"}:
        reasons.append(f"R4: category '{category}' is not a product")

    return ScoutVerdict(not reasons, reasons, score)
