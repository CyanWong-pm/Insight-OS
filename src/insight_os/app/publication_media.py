"""Local editorial diagrams and revision-derived social cards, with no image API."""
from __future__ import annotations

import hashlib
from html import escape
import json
from pathlib import Path
import re
import tempfile
from functools import lru_cache
from typing import Any

from bs4 import BeautifulSoup


@lru_cache(maxsize=16)
def _font(size: int):
    from PIL import ImageFont
    for path in ("/System/Library/Fonts/STHeiti Light.ttc", "/Library/Fonts/Arial Unicode.ttf",
                 "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"):
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    raise ValueError("图片排版需要可用的中文字体。请安装中文字体后重新导出。")


def _wrap(text: str, font, width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        current = ""
        for char in paragraph:
            if current and font.getlength(current + char) > width:
                lines.append(current)
                current = ""
            current += char
        lines.append(current)
    return lines


def _draw_text(draw, text: str, xy: tuple[int, int], *, size: int, width: int,
               color: str = "#233449", line_height: int | None = None) -> int:
    font = _font(size)
    x, y = xy
    for line in _wrap(text, font, width):
        draw.text((x, y), line, font=font, fill=color)
        y += line_height or int(size * 1.55)
    return y


def registered_asset(data_dir: Path, filename: str) -> Path:
    if not re.fullmatch(r"a_[a-f0-9]{64}\.png", filename):
        raise KeyError(filename)
    root = (Path(data_dir) / "assets").resolve()
    if not root.is_relative_to(Path(data_dir).resolve()):
        raise KeyError(filename)
    raw_image = root / filename
    meta = root / filename.replace(".png", ".json")
    if raw_image.is_symlink() or meta.is_symlink():
        raise KeyError(filename)
    image = raw_image.resolve()
    if image.parent != root or not image.is_file() or not meta.is_file() or meta.resolve().parent != root:
        raise KeyError(filename)
    value = json.loads(meta.read_text())
    payload = image.read_bytes()
    provenance = json.dumps(value.get("spec"), ensure_ascii=False, sort_keys=True).encode()
    if value.get("filename") != filename or hashlib.sha256(payload).hexdigest() != value.get("sha256") or hashlib.sha256(payload + provenance).hexdigest() != filename[2:-4]:
        raise KeyError(filename)
    return image


def render_diagram(spec: dict, data_dir: Path) -> dict:
    """Render accurate editable labels as a phone-readable vertical diagram."""
    from PIL import Image, ImageDraw
    nodes = spec.get("nodes")
    if not isinstance(nodes, list) or not 2 <= len(nodes) <= 8:
        raise ValueError("机制图需要 2–8 个有来源的节点。")
    title = str(spec.get("title") or "机制示意")
    if len(title) > 80:
        raise ValueError("机制图标题过长。")
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("title"), str) or not isinstance(node.get("detail"), str):
            raise ValueError("机制图节点无效。")
        if len(node["title"]) > 40 or len(node["detail"]) > 180:
            raise ValueError("机制图节点过密，请简化表达。")
    title_lines = _wrap(title, _font(48), 900)
    y = 70 + len(title_lines) * 72 + 100
    heights = [60 + len(_wrap(node["title"], _font(36), 824)) * 56 + len(_wrap(node["detail"], _font(32), 824)) * 50 for node in nodes]
    height = y + sum(heights) + (len(nodes) - 1) * 58 + 170
    image = Image.new("RGB", (1080, height), "#f4f7fb")
    draw = ImageDraw.Draw(image)
    _draw_text(draw, title, (70, 58), size=48, width=900)
    _draw_text(draw, "依据公开资料整理 · 编辑示意 · 非本次实测", (70, y - 70), size=24, width=900, color="#63758c")
    for index, (node, box_height) in enumerate(zip(nodes, heights)):
        is_note = node.get("role") == "note" or node["title"].startswith(("边界", "限制", "待核对", "未验证"))
        draw.rounded_rectangle((70, y, 1010, y + box_height), radius=12, fill="white", outline="#d3dfed", width=2)
        draw.rectangle((70, y + 10, 77, y + box_height - 10), fill="#8190a3" if is_note else "#2868b4")
        after = _draw_text(draw, node["title"], (112, y + 28), size=36, width=824)
        _draw_text(draw, node["detail"], (112, after + 12), size=32, width=824, color="#52667f")
        y += box_height
        if index < len(nodes) - 1:
            next_node = nodes[index + 1]
            next_note = next_node.get("role") == "note" or next_node["title"].startswith(("边界", "限制", "待核对", "未验证"))
            if not is_note and not next_note:
                draw.line((540, y + 12, 540, y + 43), fill="#7c94b1", width=4)
                draw.polygon([(530, y + 34), (550, y + 34), (540, y + 46)], fill="#7c94b1")
            y += 58
    caption = "来源：" + "、".join(spec.get("source_ids") or []) + "；示意不代表产品实际运行结果。"
    _draw_text(draw, caption, (70, y + 45), size=24, width=900, color="#63758c")
    root = (Path(data_dir) / "assets").resolve()
    if not root.is_relative_to(Path(data_dir).resolve()):
        raise ValueError("素材目录必须位于项目内。")
    root.mkdir(parents=True, exist_ok=True)
    import io
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    payload = buffer.getvalue()
    provenance = json.dumps(spec, ensure_ascii=False, sort_keys=True).encode()
    filename = "a_" + hashlib.sha256(payload + provenance).hexdigest() + ".png"
    asset = {"filename": filename, "url": "/api/assets/" + filename, "kind": "editorial_diagram",
             "source_ids": spec.get("source_ids", []), "claim_ids": spec.get("claim_ids", []),
             "spec": spec, "sha256": hashlib.sha256(payload).hexdigest(), "width": image.width, "height": image.height}
    destination = root / filename
    if destination.is_symlink() or (root / filename.replace(".png", ".json")).is_symlink():
        raise ValueError("素材文件不能是符号链接。")
    # Repair an interrupted PNG/sidecar pair from deterministic inputs. Both
    # files are atomically replaced so a restart cannot preserve a half asset.
    for path, content in ((destination, payload), (root / filename.replace(".png", ".json"), json.dumps(asset, ensure_ascii=False, indent=2).encode())):
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
        temporary.replace(path)
    return asset


def social_sections(body_html: str) -> list[dict]:
    """Derive pages from the selected edited revision, never stale model metadata."""
    soup = BeautifulSoup(body_html, "html.parser")
    pages: list[dict] = []
    current = {"title": "内容", "html": ""}
    for node in soup.children:
        if getattr(node, "name", None) in ("h2", "h3"):
            if current["html"].strip():
                pages.append(current)
            current = {"title": node.get_text(" ", strip=True), "html": ""}
        else:
            current["html"] += str(node)
    if current["html"].strip():
        pages.append(current)
    return pages or [{"title": "内容", "html": ""}]


def xiaohongshu_document(title: str, body_html: str, *, asset_resolver=None) -> str:
    """Return the finalized static preview shared with PNG exports.

    asset_resolver accepts only /api/assets/<registered filename> references
    and returns validated PNG bytes. Complete article HTML is exported separately.
    """
    from .social_cards import finalize_social_layout
    return finalize_social_layout(title, body_html, asset_resolver=asset_resolver).document


def render_social_cards(title: str, body_html: str, destination: Path, *, asset_resolver=None) -> list[str]:
    """Render the same finalized HTML used by xiaohongshu_document."""
    from .social_cards import finalize_social_layout, render_layout_pngs
    layout = finalize_social_layout(title, body_html, asset_resolver=asset_resolver)
    return render_layout_pngs(layout, destination)
