"""Freeze reading context and map its scoped evidence into a platform article."""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path

from .quotations import source_passages


def frozen_reading_inputs(state: dict, candidate: dict) -> tuple[dict, list[dict]] | None:
    revision = state.get("product_insight_snapshot")
    if not revision:
        return None
    material = state.get("product_insight_material_snapshot")
    if (not isinstance(revision, dict) or not isinstance(material, dict)
            or revision.get("candidate_id") != candidate.get("id")
            or material.get("candidate_id") != candidate.get("id")
            or material.get("id") != revision.get("material_snapshot_id")):
        raise ValueError("洞察版本与候选材料快照不一致，不能继续生成文章。")
    sources = material.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("采用的产品洞察缺少已保存的原文材料。")
    pages = []
    for source in sources:
        if not isinstance(source, dict) or not all(source.get(key) for key in ("id", "url", "excerpt", "fetched_at")):
            raise ValueError("洞察材料快照包含无法核对的来源。")
        pages.append({key: copy.deepcopy(source.get(key)) for key in
                      ("url", "title", "excerpt", "kind", "fetched_at", "source_date", "truncated", "redirects", "attribution")})
        pages[-1]["title"] = pages[-1]["title"] or "已保存公开资料"
        pages[-1]["kind"] = pages[-1]["kind"] or "supplement"
    frozen = material.get("candidate_public") or state.get("product_insight_candidate")
    if not isinstance(frozen, dict):
        raise ValueError("洞察快照缺少冻结的产品身份。")
    # Missing fields in the frozen identity remain missing. Merging the live
    # row would change signatures on resume and could discard frozen pages.
    effective = {**copy.deepcopy(frozen), "id": candidate["id"]}
    # A later live collection cannot inject new sources/feedback into an old job.
    effective["sources"], effective["feedback"] = [], []
    return effective, pages


def insight_reference(revision: dict | None) -> dict | None:
    if not isinstance(revision, dict) or not revision.get("id"):
        return None
    plan = revision.get("plan") or {}
    return {"revision_id": revision["id"], "material_snapshot_id": revision.get("material_snapshot_id"),
            "angle": plan.get("angle"), "reader_promise": plan.get("reader_promise"),
            "questions": copy.deepcopy(plan.get("questions", [])),
            "reading_blocks": copy.deepcopy(revision.get("blocks", [])),
            "gaps": copy.deepcopy(revision.get("gaps", [])),
            "scope": "冻结的选题阅读参考，不是独立证据；文章须重新核对当前提供的原文编号。"}


def article_source_map(material: dict, sources: list[dict]) -> list[dict]:
    result = []
    for original in material.get("sources", []):
        matched = next((source for source in sources if source.get("url") == original.get("url")
                        and source.get("excerpt") == original.get("excerpt")
                        and source.get("kind") == original.get("kind")), None)
        if matched is None:
            continue
        old_passages = original.get("passages") or source_passages(original["id"], original["excerpt"])
        current = source_passages(matched["id"], matched["excerpt"])
        result.append({"from": {"material_snapshot_id": material["id"], "source_id": original["id"], "passage_id": None},
                       "article_source_id": matched["id"], "article_passage_id": None})
        for passage in old_passages:
            same = next((item for item in current if item["text"] == passage.get("text")), None)
            if same:
                result.append({"from": {"material_snapshot_id": material["id"], "source_id": original["id"], "passage_id": passage["id"]},
                               "article_source_id": matched["id"], "article_passage_id": same["id"]})
    return result


def adopted_article_assets(research: dict, data_dir: Path) -> list[dict]:
    """Only verified, hash-matched assets explicitly adopted by this revision."""
    from .publication_media import registered_asset
    from .source_assets import source_fingerprint
    revision = research.get("product_insight_snapshot") or {}
    adopted = set(revision.get("adopted_asset_ids") or [])
    mapping = research.get("insight_source_map") or []
    inventory = []
    for asset in revision.get("assets", []):
        if (asset.get("capture") or {}).get("capture_method") == "browser_video_frame":
            # Early screenshots of playing video could drift from the recorded timestamp.
            continue
        inspection = asset.get("inspection") or {}
        if (asset.get("id") not in adopted or asset.get("verification_status") != "verified"
                or inspection.get("result") != "accepted" or not asset.get("filename")):
            continue
        try:
            path = registered_asset(data_dir, asset["filename"])
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except (KeyError, ValueError, OSError):
            continue
        if digest != asset.get("sha256") or digest != inspection.get("file_sha256"):
            continue
        if inspection.get("source_fingerprint") != source_fingerprint(asset):
            continue
        source_ids = []
        for reference in asset.get("source_refs", []):
            source_ids.extend(entry["article_source_id"] for entry in mapping
                              if entry.get("from", {}).get("material_snapshot_id") == reference.get("material_snapshot_id")
                              and entry.get("from", {}).get("source_id") == reference.get("source_id"))
        source_ids = list(dict.fromkeys(source_ids))
        if not source_ids:
            continue
        inventory.append({**copy.deepcopy(asset), "path": str(path), "source_id": source_ids[0],
                          "source_ids": source_ids, "available": True, "verified": True,
                          "status": "verified", "url": "/api/assets/" + asset["filename"]})
    return inventory
