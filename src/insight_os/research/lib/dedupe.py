from __future__ import annotations

import re
from difflib import SequenceMatcher
from urllib.parse import urlparse

from insight_os.research.lib.schema import EvidenceItem


def canonical_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/")
    return f"{host}{path}".lower()


def text_key(text: str) -> str:
    text = re.sub(r"https?://\S+", "", text or "")
    text = re.sub(r"[^\w\u4e00-\u9fff]+", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()


def fusion_key(item: EvidenceItem) -> str:
    url_key = canonical_url(item.provenance.url)
    if url_key:
        return url_key
    return text_key(f"{item.title} {item.summary}")[:160]


def dedupe_items(items: list[EvidenceItem], title_threshold: float = 0.92) -> list[EvidenceItem]:
    kept: list[EvidenceItem] = []
    seen_urls: dict[str, EvidenceItem] = {}
    for item in sorted(items, key=lambda candidate: candidate.score, reverse=True):
        # If the cross-source fusion step (postprocess.fuse_cross_source_items) has
        # already grouped this item under a representative, leave it alone: it is
        # already a known duplicate, and we want to keep it in the kept list so its
        # identity stays queryable via the `duplicate_of` pointer.
        if item.duplicate_of:
            kept.append(item)
            continue
        item.fusion_key = fusion_key(item)
        url_key = canonical_url(item.provenance.url)
        if url_key and url_key in seen_urls:
            item.duplicate_of = seen_urls[url_key].identity()
            seen_urls[url_key].cross_refs.append(item.provenance.url)
            continue

        item_text = text_key(item.title)
        duplicate = None
        for existing in kept:
            if item.source != existing.source:
                continue
            if SequenceMatcher(None, item_text, text_key(existing.title)).ratio() >= title_threshold:
                duplicate = existing
                break
        if duplicate:
            item.duplicate_of = duplicate.identity()
            duplicate.cross_refs.append(item.provenance.url)
            continue

        kept.append(item)
        if url_key:
            seen_urls[url_key] = item
    return kept
