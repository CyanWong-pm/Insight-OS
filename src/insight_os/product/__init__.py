"""Legacy single-item insight and channel-rendering adapters.

New resumable product research lives in :mod:`insight_os.product_insight`;
this package remains the compatibility layer for ``insight report``.
"""

from insight_os.product.analyze import analyze_item, build_prompt, sanitize
from insight_os.product.render import render_report_markdown, render_wechat
from insight_os.product.schema import (
    Claim,
    EvidenceRef,
    InsightReport,
    from_evidence_item,
    render_evidence_context,
    validate,
)

__all__ = [
    "Claim",
    "EvidenceRef",
    "InsightReport",
    "analyze_item",
    "build_prompt",
    "from_evidence_item",
    "render_evidence_context",
    "render_report_markdown",
    "render_wechat",
    "sanitize",
    "validate",
]
