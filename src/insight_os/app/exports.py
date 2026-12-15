"""Safe editor content and project-local exports of a specific revision."""
from __future__ import annotations

from html import escape
import json
from pathlib import Path
import shutil
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

import bleach
from bs4 import BeautifulSoup
from markdownify import markdownify

from .store import AppStore, bound_revision, now, uid
from .wewrite_adapter import render_wewrite_variant
from .publication_media import registered_asset
from .social_cards import finalize_social_layout, render_layout_pngs
from .product_brief import product_brief_markdown


EDITOR_TAGS = {"p", "br", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "b", "em", "i", "u",
               "s", "del", "blockquote", "ul", "ol", "li", "a", "hr", "code", "pre", "img",
               "table", "thead", "tbody", "tr", "th", "td", "sup", "sub", "span", "section"}


def sanitize_html(value: str) -> str:
    soup = BeautifulSoup(value, "html.parser")
    for element in soup.find_all(["script", "style", "iframe", "object", "embed", "form", "input", "button", "svg", "math", "template", "noscript", "link", "meta", "base"]):
        element.decompose()
    return bleach.clean(str(soup), tags=EDITOR_TAGS,
                        attributes={"a": ["href", "title", "data-source-id"], "img": ["src", "alt", "title", "width", "height"],
                                    "ol": ["start"], "th": ["colspan", "rowspan"], "td": ["colspan", "rowspan"],
                                    "*": ["id"]}, protocols={"http", "https", "mailto"}, strip=True,
                        strip_comments=True).strip()


def canonical_content(value: str) -> tuple[str, str]:
    html = sanitize_html(value)
    return html, markdownify(html, heading_style="ATX", bullets="-").strip() + "\n"


def wechat_document(title: str, body_html: str) -> str:
    """Inline a small, deterministic WeChat-compatible semantic theme."""
    soup = BeautifulSoup(sanitize_html(body_html), "html.parser")
    styles = {
        "p": "margin:0 0 20px;line-height:1.85;color:#29313b;font-size:16px;",
        "h1": "font-size:28px;line-height:1.4;font-weight:700;margin:32px 0 20px;color:#142a38;",
        "h2": "font-size:22px;line-height:1.5;font-weight:700;margin:32px 0 16px;color:#142a38;",
        "h3": "font-size:19px;line-height:1.55;font-weight:700;margin:26px 0 14px;color:#142a38;",
        "blockquote": "font-size:16px;line-height:1.85;margin:24px 0;padding:14px 18px;border-left:3px solid #739b8d;background:#f3f7f5;color:#53645c;",
        "ul": "font-size:16px;margin:0 0 20px;padding-left:26px;line-height:1.85;", "ol": "font-size:16px;margin:0 0 20px;padding-left:26px;line-height:1.85;",
        "li": "font-size:16px;line-height:1.85;margin-bottom:8px;", "a": "color:#267764;text-decoration:underline;word-break:break-all;",
        "img": "max-width:100%;height:auto;display:block;margin:24px auto;",
        "pre": "white-space:pre-wrap;word-break:break-word;background:#f3f5f6;padding:16px;margin:20px 0;font-size:16px;line-height:1.85;",
        "table": "display:block;max-width:100%;overflow-x:auto;border-collapse:collapse;width:100%;margin:24px 0;font-size:16px;line-height:1.85;", "td": "font-size:16px;line-height:1.85;min-width:120px;overflow-wrap:anywhere;padding:12px 10px;border:1px solid #dfe5e2;vertical-align:top;",
        "th": "font-size:16px;line-height:1.85;font-weight:600;min-width:120px;overflow-wrap:anywhere;padding:12px 10px;border:1px solid #dfe5e2;background:#f3f7f5;text-align:left;vertical-align:top;",
        "hr": "border:0;border-top:1px solid #dfe5e2;margin:32px 0;",
    }
    for tag in soup.find_all(True):
        if tag.name in styles:
            tag["style"] = styles[tag.name]
    return ("<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{escape(title)}</title></head><body style=\"margin:0;padding:24px;background:#fff;font-size:16px;line-height:1.85;\">"
            "<section style=\"max-width:680px;margin:auto;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;font-size:16px;line-height:1.85;color:#29313b;overflow-wrap:break-word;\">"
            f"<h1 style=\"font-size:28px;line-height:1.4;font-weight:700;margin:0 0 28px;color:#142a38;\">{escape(title)}</h1>"
            f"{soup}</section></body></html>")


def export_revision(store: AppStore, draft_id: str, revision_number: int) -> dict:
    draft = store.get_draft(draft_id)
    revision = bound_revision(draft, revision_number)
    export_id = uid("export")
    export_root = (store.data_dir / "exports").resolve()
    if not export_root.is_relative_to(store.data_dir):
        raise ValueError("导出目录必须位于项目内。")
    export_root.mkdir(parents=True, exist_ok=True)
    destination = export_root / export_id
    created_at = now()
    manifest = {"draft_id": draft_id, "revision": revision_number, "title": revision["title"],
                "product_name": draft["product_name"], "review_status": revision["review_status"], "created_at": created_at}
    platform = revision.get("platform") or draft.get("platform") or "wechat"
    manifest["platform"] = platform
    research = revision.get("research", draft["research"])
    # Resolve only image references in the selected immutable revision. Later
    # draft metadata or regenerated assets cannot change an old export.
    assets = {}
    body_html, body_md = revision["body_html"], revision["body_md"]
    for image in BeautifulSoup(body_html, "html.parser").find_all("img"):
        src = image.get("src", "")
        if src.startswith("/api/assets/"):
            filename = src.removeprefix("/api/assets/")
            path = registered_asset(store.data_dir, filename)
            assets[filename] = path
            body_html = body_html.replace(src, filename)
            body_md = body_md.replace(src, filename)
        else:
            raise ValueError("稿件包含尚未入库的图片，无法生成完整的离线图文包。请移除该图片或使用已保存的项目素材。")
    manifest["assets"] = [{"file": name, **json.loads(path.with_suffix(".json").read_text())} for name, path in assets.items()]
    if revision.get("content_plan"):
        manifest["content_plan"] = revision["content_plan"]
    files = {
        "article.md": f"# {revision['title']}\n\n{body_md}",
        "article.html": wechat_document(revision["title"], body_html),
        "research.md": str(research.get("report_md", "")),
        "research.json": json.dumps(research, ensure_ascii=False, indent=2),
        "sources.json": json.dumps(research.get("sources", []), ensure_ascii=False, indent=2),
        "manifest.json": json.dumps(manifest, ensure_ascii=False, indent=2),
    }
    if research.get("product_brief"):
        brief = research["product_brief"]
        files["product-brief.json"] = json.dumps(brief, ensure_ascii=False, indent=2)
        files["product-brief.md"] = product_brief_markdown(brief)
        manifest["product_brief"] = {key: brief.get(key) for key in ("schema_version", "candidate_id", "generated_at", "source_fingerprint")}
    if research.get("product_insight_snapshot"):
        insight = research["product_insight_snapshot"]
        files["product-insight.json"] = json.dumps(insight, ensure_ascii=False, indent=2)
        files["material-snapshot.json"] = json.dumps(research.get("product_insight_material_snapshot", {}), ensure_ascii=False, indent=2)
        manifest["product_insight"] = {"revision_id": insight.get("id"), "revision": insight.get("revision"),
                                       "material_snapshot_id": insight.get("material_snapshot_id"),
                                       "adopted_asset_ids": insight.get("adopted_asset_ids", []),
                                       "source_map": research.get("insight_source_map", [])}
    with tempfile.TemporaryDirectory(prefix=".building-", dir=export_root) as temp:
        temp_path = Path(temp)
        for name, content in files.items():
            (temp_path / name).write_text(content, encoding="utf-8")
        for name, path in assets.items():
            shutil.copyfile(path, temp_path / name)
            files[name] = None
        if platform == "xiaohongshu":
            # Use original immutable revision references, exactly like preview.
            # The resolver revalidates registration and bytes on every call.
            layout = finalize_social_layout(
                revision["title"], revision["body_html"],
                asset_resolver=lambda src: registered_asset(store.data_dir, src.removeprefix("/api/assets/")).read_bytes(),
            )
            files["cards.html"] = layout.document
            (temp_path / "cards.html").write_text(layout.document, encoding="utf-8")
            for name in render_layout_pngs(layout, temp_path):
                files[name] = None
            manifest["cards"] = {**layout.provenance, "preview_file": "cards.html",
                                 "files": [name for name in files if name.startswith("page-")]}
        if platform == "wechat" and render_wewrite_variant(store.data_dir, temp_path / "article.md", temp_path / "wechat.html"):
            files["wechat.html"] = (temp_path / "wechat.html").read_text(encoding="utf-8")
            manifest["styled_variant"] = {"file": "wechat.html", "renderer": "WeWrite", "version": "4.2.1", "theme": "insight-evidence", "note": "公众号粘贴排版版；原始选定版本为 article.md / article.html"}
        (temp_path / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        with ZipFile(temp_path / "publication.zip", "w", compression=ZIP_DEFLATED) as archive:
            for name in files:
                archive.write(temp_path / name, arcname=name)
        temp_path.rename(destination)
    record = {"id": export_id, "revision": revision_number, "path": str(destination), "created_at": created_at,
              "files": [{"name": name, "url": f"/api/files/{export_id}/{name}"} for name in [*files, "publication.zip"]]}
    try:
        store.record_export(draft_id, record)
    except BaseException:
        shutil.rmtree(destination)
        raise
    return record


def registered_export_file(store: AppStore, export_id: str, filename: str) -> Path:
    record = store.get_export(export_id)
    if filename not in {entry["name"] for entry in record["files"]}:
        raise KeyError(filename)
    expected_root = (store.data_dir / "exports" / export_id).resolve()
    path = (Path(record["path"]) / filename).resolve()
    if path.parent != expected_root or not expected_root.is_relative_to(store.data_dir) or not path.is_file():
        raise KeyError(filename)
    return path
