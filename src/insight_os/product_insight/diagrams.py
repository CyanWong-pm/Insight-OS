"""Deterministic, evidence-linked diagrams for editorial Product Insight reports."""

from __future__ import annotations

import html
import textwrap
from pathlib import Path
from typing import Any


def render_flow_diagram(specification: dict[str, Any], destination: str | Path) -> str:
    """Render a simple product-mechanism diagram without inventing visual facts."""
    nodes = list(specification.get("nodes") or [])[:5]
    if len(nodes) < 2:
        raise ValueError("a flow diagram needs at least two nodes")

    width = 1440
    height = 520
    margin = 72
    gap = 28
    node_width = (width - (margin * 2) - gap * (len(nodes) - 1)) / len(nodes)
    node_height = 220
    node_y = 172
    accent = "#1768e5"
    ink = "#111827"
    muted = "#5d6675"
    line = "#ccd3dd"
    paper = "#f7f8fa"

    title = _escape(specification.get("title") or "产品机制")
    subtitle = _escape(specification.get("subtitle") or "根据公开证据整理")
    svg: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">',
        f'<title id="title">{title}</title>',
        f'<desc id="desc">{subtitle}</desc>',
        f'<rect width="{width}" height="{height}" fill="{paper}"/>',
        '<defs><marker id="arrow" markerWidth="10" markerHeight="10" refX="8" refY="5" orient="auto" markerUnits="strokeWidth"><path d="M 0 0 L 10 5 L 0 10 z" fill="#94a0b0"/></marker></defs>',
        f'<text x="{margin}" y="64" fill="{ink}" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,PingFang SC,sans-serif" font-size="30" font-weight="700">{title}</text>',
        f'<text x="{margin}" y="100" fill="{muted}" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,PingFang SC,sans-serif" font-size="17">{subtitle}</text>',
    ]

    for index, node in enumerate(nodes):
        x = margin + index * (node_width + gap)
        if index:
            previous_x = margin + (index - 1) * (node_width + gap)
            svg.append(
                f'<line x1="{previous_x + node_width + 6:.1f}" y1="{node_y + node_height / 2:.1f}" '
                f'x2="{x - 10:.1f}" y2="{node_y + node_height / 2:.1f}" stroke="#94a0b0" stroke-width="2" marker-end="url(#arrow)"/>'
            )
        svg.append(
            f'<rect x="{x:.1f}" y="{node_y}" width="{node_width:.1f}" height="{node_height}" rx="4" fill="#ffffff" stroke="{line}"/>'
        )
        svg.append(
            f'<rect x="{x:.1f}" y="{node_y}" width="6" height="{node_height}" rx="3" fill="{accent}"/>'
        )
        svg.extend(_text_lines(str(node.get("title") or ""), x + 28, node_y + 48, node_width - 52, 22, 700, ink, 2))
        svg.extend(_text_lines(str(node.get("detail") or ""), x + 28, node_y + 106, node_width - 52, 16, 400, muted, 3))
        status = _escape(node.get("status") or "")
        if status:
            svg.append(
                f'<text x="{x + 28:.1f}" y="{node_y + node_height - 24}" fill="{accent}" '
                'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,PingFang SC,sans-serif" font-size="14" font-weight="600">'
                f'{status}</text>'
            )

    caption = _escape(specification.get("caption") or "")
    if caption:
        svg.append(
            f'<text x="{margin}" y="466" fill="{muted}" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,PingFang SC,sans-serif" font-size="16">{caption}</text>'
        )
    svg.append("</svg>")

    destination_path = Path(destination)
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    destination_path.write_text("\n".join(svg) + "\n", encoding="utf-8")
    return str(destination_path.resolve())


def _text_lines(
    value: str,
    x: float,
    y: float,
    available_width: float,
    font_size: int,
    weight: int,
    color: str,
    maximum_lines: int,
) -> list[str]:
    approximate_characters = max(7, int(available_width / (font_size * 0.82)))
    lines = textwrap.wrap(value, width=approximate_characters, break_long_words=False)[:maximum_lines]
    return [
        f'<text x="{x:.1f}" y="{y + line_index * (font_size + 9):.1f}" fill="{color}" '
        'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,PingFang SC,sans-serif" '
        f'font-size="{font_size}" font-weight="{weight}">{_escape(line)}</text>'
        for line_index, line in enumerate(lines)
    ]


def _escape(value: Any) -> str:
    return html.escape(str(value).replace("—", "-").replace("–", "-"), quote=True)
