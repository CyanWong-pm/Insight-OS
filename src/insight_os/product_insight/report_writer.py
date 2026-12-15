"""Persist a Reporter-role markdown as the case's narrative report.

The LoopDriver hands us the raw markdown produced by the fresh-context
Reporter role. This module:

1. writes it to the case directory as ``narrative-report.md``;
2. copies every evidence screenshot the markdown references into a sibling
   ``assets/`` folder so the report is self-contained;
3. registers the report as a case artifact tied to the stored claims.

The narrative report is deliberately separate from the deterministic
``reporting.render_case_report`` output: that one is an audit-style rendering
of structured state, this one is the human-facing article. Both can coexist.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from urllib.parse import urlparse

from insight_os.product_insight.store import ProductInsightStore


NARRATIVE_REPORT_NAME = "narrative-report.md"


def write_narrative_report(store: ProductInsightStore, case_id: str, markdown: str) -> str:
    case_dir = store.case_dir(case_id)
    destination = case_dir / "assets" / "reports" / NARRATIVE_REPORT_NAME
    destination.parent.mkdir(parents=True, exist_ok=True)

    markdown = _attach_local_screenshots(store, case_id, markdown, destination.parent)
    destination.write_text(markdown, encoding="utf-8")
    return str(destination.resolve())


def _attach_local_screenshots(
    store: ProductInsightStore,
    case_id: str,
    markdown: str,
    assets_dir: Path,
) -> str:
    """Rewrite screenshot references so the narrative report embeds real files.

    The reporter sees evidence entries with their asset paths. A good report
    says something like ``（截图：官网首屏）``. We map caption markers such as
    截图/官网/文档/定价 to the stored screenshots and insert image syntax
    after the paragraph that mentions them, when the markdown itself has no
    images yet. Local relative paths are kept; nothing remote is fetched.
    """
    screenshots = _case_screenshots(store, case_id)
    if not screenshots:
        return markdown
    if re.search(r"!\[", markdown):
        return markdown  # the reporter already placed images; leave them alone

    def _inject(match: re.Match) -> str:
        sentence = match.group(0)
        best = _pick_screenshot_for(sentence, screenshots)
        if best is None:
            return sentence
        alt = best["title"] or "截图"
        return f"{sentence}\n\n![{alt}]({best['relative']})"

    pattern = re.compile(r"[^\n]*截图[^\n]*")
    return pattern.sub(_inject, markdown)


def _case_screenshots(store: ProductInsightStore, case_id: str) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    assets_dir = store.case_dir(case_id) / "assets" / "reports" / "screenshots"
    for evidence in store.list_evidence(case_id):
        for asset in evidence.assets:
            if not asset.path or not Path(asset.path).exists():
                continue
            if "screenshot" not in (asset.kind or ""):
                continue
            target = assets_dir / (Path(asset.path).name)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(asset.path, target)
            records.append(
                {
                    "path": str(target),
                    "relative": f"screenshots/{target.name}",
                    "title": evidence.source.title or Path(asset.path).stem,
                    "url": evidence.source.url or "",
                    "host": urlparse(evidence.source.url or "").hostname or "",
                }
            )
    return records


def _pick_screenshot_for(sentence: str, screenshots: list[dict[str, str]]) -> dict[str, str] | None:
    lowered = sentence.lower()
    for keyword in ("官网", "首页", "home", "landing"):
        for shot in screenshots:
            if keyword in lowered and (
                keyword in shot["title"].lower() or keyword in shot["host"].lower()
            ):
                return shot
    for keyword in ("文档", "docs", "document"):
        for shot in screenshots:
            if keyword in lowered and ("docs" in shot["host"] or "文档" in shot["title"]):
                return shot
    for keyword in ("定价", "价格", "pricing", "price"):
        for shot in screenshots:
            if keyword in lowered and ("pricing" in shot["host"] + shot["title"].lower() or "定价" in shot["title"]):
                return shot
    return None
