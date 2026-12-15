from __future__ import annotations

from insight_os.research.lib.schema import ResearchRun, SourceResult


def _source_summary(results: list[SourceResult]) -> str:
    labels = []
    for result in results:
        status = result.status
        if result.cache_hit:
            status = f"{status}, cached from {result.fetched_at}"
        labels.append(f"{result.source} ({status})")
    return ", ".join(labels)


def render_markdown(run: ResearchRun) -> str:
    lines = [
        f"# Research Brief: {run.query.topic}",
        "",
        f"- Window: last {run.query.days} days",
        f"- Sources: {_source_summary(run.results)}",
        "",
        "## Top Evidence",
        "",
    ]

    if not run.items:
        lines.append("No evidence items were returned.")
    for index, item in enumerate(run.items, start=1):
        published = item.provenance.published_at.isoformat() if item.provenance.published_at else "unknown date"
        lines.extend(
            [
                f"{index}. **{item.title}**",
                f"   - Source: {item.source} | Score: {item.score:.2f} | Published: {published}",
                f"   - Summary: {item.summary}",
                f"   - Provenance: {item.provenance.url}",
                "",
            ]
        )

    errors = [result for result in run.results if result.error]
    if errors:
        lines.extend(["## Source Errors", ""])
        for result in errors:
            lines.append(f"- {result.source}: {result.error}")

    return "\n".join(lines)


def render_daily_markdown(run: ResearchRun) -> str:
    lines = [
        "# Daily Products",
        "",
        f"- Window: last {run.query.days} day(s)",
        f"- Sources: {_source_summary(run.results)}",
        "",
        "## Products Worth Deep Insight",
        "",
    ]

    if not run.items:
        lines.append("No products were returned.")
    for index, item in enumerate(run.items, start=1):
        raw = item.provenance.raw or {}
        tagline = str(raw.get("tagline") or "").strip()
        votes = raw.get("votes_count")
        comments = raw.get("comments_count")
        daily_rank = raw.get("daily_rank")
        insight = (item.signals or {}).get("insight") or {}
        reasons = insight.get("reasons") or []

        title = f"{index}. **{item.title}**"
        if tagline:
            title += f" — {tagline}"
        lines.append(title)

        meta: list[str] = []
        if daily_rank is not None:
            meta.append(f"daily #{daily_rank}")
        if votes is not None:
            meta.append(f"{votes} votes")
        if comments is not None:
            meta.append(f"{comments} comments")
        lines.append(f"   - Insight: {item.score:.2f}" + (f" | {' · '.join(meta)}" if meta else ""))
        if reasons:
            lines.append(f"   - Why: {'; '.join(reasons)}")
        if item.summary:
            lines.append(f"   - Summary: {item.summary}")
        if item.provenance.url:
            lines.append(f"   - {item.provenance.url}")
        lines.append("")

    errors = [result for result in run.results if result.error]
    if errors:
        lines.extend(["## Source Errors", ""])
        for result in errors:
            lines.append(f"- {result.source}: {result.error}")

    return "\n".join(lines)
