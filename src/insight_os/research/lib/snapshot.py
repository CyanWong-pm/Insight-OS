from __future__ import annotations

import gzip
import hashlib
import html
import json
import os
import re
import ssl
import tarfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable

import certifi

from insight_os.research.lib.schema import EvidenceItem, isoformat, utc_now


SNAPSHOT_DIR_ENV = "INSIGHT_OS_SNAPSHOT_DIR"
DEFAULT_SNAPSHOT_DIR = Path.cwd() / ".insight" / "snapshots"
FULLTEXT_SOURCES = {"xiaohongshu", "wechat", "arxiv"}
MAX_TEXT_CHARS = 200_000
MAX_SOURCE_BYTES = 8_000_000


@dataclass
class SnapshotContent:
    source: str
    url: str
    title: str
    text: str
    status: str = "ok"
    content_type: str = "text/plain"
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    fetched_at: datetime | None = None


@dataclass(frozen=True)
class SnapshotRecord:
    snapshot_id: str
    path: Path
    status: str
    text_chars: int

    def to_ref(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "path": str(self.path),
            "status": self.status,
            "text_chars": self.text_chars,
        }


def default_snapshot_dir() -> Path:
    return Path(os.environ.get(SNAPSHOT_DIR_ENV, DEFAULT_SNAPSHOT_DIR))


def enrich_results_with_snapshots(
    results: Iterable[Any],
    *,
    root: str | Path | None = None,
    sources: set[str] | None = None,
    per_source_limit: int = 10,
) -> None:
    root_path = Path(root) if root is not None else default_snapshot_dir()
    target_sources = sources or FULLTEXT_SOURCES
    selected: list[EvidenceItem] = []
    for result in results:
        source = getattr(result, "source", "")
        if source not in target_sources:
            continue
        items = [
            item
            for item in getattr(result, "items", [])
            if isinstance(item, EvidenceItem) and not item.duplicate_of
        ]
        items.sort(key=lambda item: item.score, reverse=True)
        selected.extend(items[:per_source_limit])
    if not selected:
        return
    with ThreadPoolExecutor(max_workers=min(4, len(selected))) as executor:
        futures = {executor.submit(attach_snapshot, item, root=root_path): item for item in selected}
        for future in as_completed(futures):
            try:
                future.result()
            except Exception:
                # attach_snapshot is designed to save partial/error records.
                # This guard keeps snapshot failures from failing research runs.
                continue


def attach_snapshot(item: EvidenceItem, *, root: str | Path | None = None) -> SnapshotRecord:
    root_path = Path(root) if root is not None else default_snapshot_dir()
    content = fetch_snapshot_content(item)
    record = save_snapshot(content, root_path, item=item)
    item.provenance.snapshot_id = record.snapshot_id
    raw = dict(item.provenance.raw or {})
    raw["snapshot"] = record.to_ref()
    if content.error:
        raw["snapshot"]["error"] = content.error
    item.provenance.raw = raw
    return record


def fetch_snapshot_content(item: EvidenceItem) -> SnapshotContent:
    source = item.source.lower()
    try:
        if source == "arxiv":
            return _fetch_arxiv_snapshot(item)
        if source == "wechat":
            return _fetch_html_snapshot(item, source="wechat")
        if source == "xiaohongshu":
            return _xiaohongshu_snapshot(item)
        return _fetch_html_snapshot(item, source=source)
    except Exception as exc:
        return _fallback_snapshot(item, status="error", error=f"{type(exc).__name__}: {exc}")


def save_snapshot(
    content: SnapshotContent,
    root: str | Path | None = None,
    *,
    item: EvidenceItem | None = None,
) -> SnapshotRecord:
    root_path = Path(root) if root is not None else default_snapshot_dir()
    root_path.mkdir(parents=True, exist_ok=True)
    text = _limit_text(content.text)
    text_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    seed = json.dumps(
        {
            "source": content.source,
            "url": content.url,
            "text_hash": text_hash,
            "external_id": item.provenance.external_id if item else "",
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    snapshot_id = f"sha256:{digest}"
    path = root_path / f"{digest}.json"
    record = {
        "snapshot_id": snapshot_id,
        "source": content.source,
        "url": content.url,
        "external_id": item.provenance.external_id if item else None,
        "title": content.title,
        "fetched_at": isoformat(content.fetched_at or utc_now()),
        "content_type": content.content_type,
        "status": content.status,
        "error": content.error,
        "text": text,
        "text_hash": text_hash,
        "text_chars": len(text),
        "truncated": len(content.text) > len(text),
        "metadata": content.metadata,
    }
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return SnapshotRecord(snapshot_id=snapshot_id, path=path, status=content.status, text_chars=len(text))


def _xiaohongshu_snapshot(item: EvidenceItem) -> SnapshotContent:
    # The source controls the search/detail request budget; snapshotting only archives what it returned.
    payload = item.provenance.raw.get("payload") or {}
    body = payload.get("desc")
    has_detail = payload.get("content_kind") == "detail" and isinstance(body, str) and bool(body.strip())
    text = body if isinstance(body, str) and body.strip() else item.summary or item.title
    return SnapshotContent(
        source=item.source, url=item.provenance.url, title=item.title, text=text,
        status="ok" if has_detail else "partial",
        metadata={"strategy": "xiaohongshu_source_payload", "content_kind": "detail" if has_detail else "search_card"},
        fetched_at=item.provenance.retrieved_at,
    )


def _fetch_html_snapshot(item: EvidenceItem, *, source: str) -> SnapshotContent:
    if not item.provenance.url:
        return _fallback_snapshot(item, status="partial", error="missing url")
    html_text = _read_url_text(item.provenance.url, timeout=15)
    title = extract_html_title(html_text) or item.title
    text = extract_article_text(html_text)
    if not text:
        return _fallback_snapshot(item, status="partial", error="html fetched but no readable text extracted")
    return SnapshotContent(
        source=source,
        url=item.provenance.url,
        title=title,
        text=text,
        status="ok",
        content_type="text/html",
        metadata={"strategy": "html_text"},
    )


def _fetch_arxiv_snapshot(item: EvidenceItem) -> SnapshotContent:
    arxiv_id = item.provenance.external_id or _arxiv_id_from_url(item.provenance.url)
    pdf_url = (item.provenance.raw or {}).get("pdf_url")
    if not arxiv_id:
        return _fallback_snapshot(item, status="partial", error="missing arxiv id")
    try:
        source_url = f"https://export.arxiv.org/e-print/{arxiv_id}"
        data = _read_url_bytes(source_url, timeout=30, max_bytes=MAX_SOURCE_BYTES)
        text = extract_arxiv_source_text(data)
        if not text:
            raise ValueError("arxiv source archive did not contain readable text")
        return SnapshotContent(
            source=item.source,
            url=item.provenance.url,
            title=item.title,
            text=text,
            status="ok",
            content_type="application/x-tex",
            metadata={
                "strategy": "arxiv_eprint_source",
                "arxiv_id": arxiv_id,
                "source_url": source_url,
                "pdf_url": pdf_url,
            },
        )
    except Exception as exc:
        return _fallback_snapshot(
            item,
            status="partial",
            error=f"arxiv source fetch failed: {type(exc).__name__}: {exc}",
            metadata={"strategy": "arxiv_abstract_fallback", "arxiv_id": arxiv_id, "pdf_url": pdf_url},
        )


def extract_arxiv_source_text(data: bytes) -> str:
    chunks: list[str] = []
    try:
        with tarfile.open(fileobj=BytesIO(data), mode="r:*") as archive:
            members = [
                member
                for member in archive.getmembers()
                if member.isfile() and _looks_like_text_source(member.name)
            ]
            members.sort(key=lambda member: (0 if member.name.endswith(".tex") else 1, member.name))
            for member in members:
                extracted = archive.extractfile(member)
                if extracted is None:
                    continue
                text = _decode_text_bytes(extracted.read())
                if text:
                    chunks.append(f"\n\n% --- {member.name} ---\n{text}")
    except tarfile.TarError:
        try:
            chunks.append(_decode_text_bytes(gzip.decompress(data)))
        except (OSError, EOFError):
            chunks.append(_decode_text_bytes(data))
    return _limit_text("\n".join(chunk for chunk in chunks if chunk.strip()))


def extract_html_title(html_text: str) -> str:
    match = re.search(r"<title[^>]*>([\s\S]*?)</title>", html_text, re.I)
    return _collapse_text(html.unescape(match.group(1))) if match else ""


def extract_article_text(html_text: str) -> str:
    candidates = []
    for pattern in (
        r'<div[^>]+id=["\']js_content["\'][^>]*>([\s\S]*?)</div>\s*</div>',
        r'<div[^>]+class=["\'][^"\']*rich_media_content[^"\']*["\'][^>]*>([\s\S]*?)</div>',
        r"<article[^>]*>([\s\S]*?)</article>",
        r"<main[^>]*>([\s\S]*?)</main>",
        r"<body[^>]*>([\s\S]*?)</body>",
    ):
        match = re.search(pattern, html_text, re.I)
        if match:
            candidates.append(_html_fragment_to_text(match.group(1)))
    candidates.append(_html_fragment_to_text(html_text))
    candidates = [candidate for candidate in candidates if candidate]
    return max(candidates, key=len, default="")


def _html_fragment_to_text(fragment: str) -> str:
    fragment = re.sub(r"<(script|style|noscript|svg|canvas|iframe)[^>]*>[\s\S]*?</\1>", " ", fragment, flags=re.I)
    fragment = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    fragment = re.sub(r"</(p|div|section|article|h[1-6]|li|blockquote)>", "\n", fragment, flags=re.I)
    fragment = re.sub(r"<[^>]+>", " ", fragment)
    return _collapse_text(html.unescape(fragment))


def _collapse_text(value: str) -> str:
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in value.splitlines()]
    lines = [line for line in lines if line]
    return "\n".join(lines)


def _fallback_snapshot(
    item: EvidenceItem,
    *,
    text: str | None = None,
    status: str,
    error: str,
    metadata: dict[str, Any] | None = None,
) -> SnapshotContent:
    return SnapshotContent(
        source=item.source,
        url=item.provenance.url,
        title=item.title,
        text=text if text is not None else _joined_existing_text(item),
        status=status,
        content_type="text/plain",
        error=error,
        metadata=metadata or {"strategy": "existing_payload_fallback"},
    )


def _joined_existing_text(item: EvidenceItem) -> str:
    raw_payload = (item.provenance.raw or {}).get("payload") or {}
    parts = [
        item.title,
        item.summary,
        str(raw_payload.get("desc") or ""),
        str(raw_payload.get("description") or ""),
        str(raw_payload.get("snippet") or ""),
        str(raw_payload.get("content") or ""),
        str(raw_payload.get("text") or ""),
        str(raw_payload.get("abstract") or ""),
    ]
    return _collapse_text("\n".join(part for part in parts if part))


def _limit_text(value: str) -> str:
    return value[:MAX_TEXT_CHARS]


def _looks_like_text_source(name: str) -> bool:
    lowered = name.lower()
    return lowered.endswith((".tex", ".bbl", ".txt", ".md", ".ltx"))


def _decode_text_bytes(data: bytes) -> str:
    for encoding in ("utf-8", "latin-1"):
        try:
            return data.decode(encoding, errors="replace")
        except LookupError:
            continue
    return data.decode("utf-8", errors="replace")


def _arxiv_id_from_url(url: str) -> str:
    match = re.search(r"arxiv\.org/(?:abs|pdf)/([^/?#]+)", url or "")
    return match.group(1).removesuffix(".pdf") if match else ""


def _read_url_text(url: str, *, timeout: int) -> str:
    data = _read_url_bytes(url, timeout=timeout, max_bytes=MAX_SOURCE_BYTES)
    return _decode_text_bytes(data)


def _read_url_bytes(url: str, *, timeout: int, max_bytes: int) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Insight-OS/0.1 (+snapshot)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,*/*;q=0.5",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
    )
    context = ssl.create_default_context(cafile=certifi.where())
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            return response.read(max_bytes + 1)[:max_bytes]
    except urllib.error.HTTPError as exc:
        body = exc.read(800).decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {exc.reason}; {body[:200]}") from exc
