"""Freeze the discovery brief and keep its citations separate from research."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .quotations import source_passages


def compute_brief_source_hash(sources: list[dict]) -> str:
    return hashlib.sha256(json.dumps(sources, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def build_product_brief(candidate: dict) -> dict | None:
    brief = candidate.get("breakdown") or {}
    sources = candidate.get("sources") or []
    if not isinstance(brief, dict) or brief.get("status") != "ready" or brief.get("schema_version") != 3 or not isinstance(sources, list) or not sources:
        return None
    if any(not isinstance(s, dict) or not isinstance(s.get("id"), str)
           or not re.fullmatch(r"S\d+", s["id"]) or not isinstance(s.get("excerpt"), str)
           or not isinstance(s.get("url"), str) for s in sources):
        return None
    if len({s["id"] for s in sources}) != len(sources):
        return None
    if brief.get("source_fingerprint") != compute_brief_source_hash(sources):
        return None
    if any(not isinstance(brief.get(key), str) or not brief[key].strip() for key in ("summary", "audience", "core_mechanism", "conclusion")):
        return None
    if not isinstance(brief.get("pain_points"), list) or not brief["pain_points"] or any(not isinstance(p, str) or not p.strip() for p in brief["pain_points"]):
        return None
    id_map = {s["id"]: "D" + str(i + 1) for i, s in enumerate(sources)}
    passages = {s["id"]: source_passages(s["id"], s["excerpt"][:3500]) for s in sources}
    passage_ids = {p["id"] for items in passages.values() for p in items}

    def source_ref(ref):
        sid = ref.split("-", 1)[0]
        if sid not in id_map or ("-Q" in ref and ref not in passage_ids):
            raise ValueError("Unknown discovery reference")
        return id_map[sid] + ref[len(sid):]

    def remap(value):
        if isinstance(value, str):
            if re.fullmatch(r"S\d+(?:-Q\d+)?", value):
                return source_ref(value)
            return re.sub(r"\[(S\d+(?:-Q\d+)?)\]", lambda m: "[" + source_ref(m[1]) + "]", value)
        if isinstance(value, dict):
            return {key: remap(item) for key, item in value.items()}
        if isinstance(value, list):
            return [remap(item) for item in value]
        return copy.deepcopy(value)
    try:
        # Validate even the discovery indexes that are not copied into the
        # writing reference; a ready snapshot must not hide unresolved IDs.
        remap(brief.get("source_ids", []))
        remap(brief.get("feedback_source_ids", []))
        result = {"schema_version": 3, "candidate_id": candidate.get("id"), "product_name": candidate.get("name"),
                  "generated_at": brief.get("generated_at"), "source_fingerprint": brief["source_fingerprint"],
                  "overview": remap(brief["summary"]), "selection_reason": remap(brief.get("recommendation_reason", ""))}
        for key in ("pain_points", "core_mechanism", "audience", "usage", "form", "recent_change", "commercialization", "feedback_summary", "conclusion", "limitations", "grounding"):
            result[key] = remap(brief.get(key))
    except ValueError:
        return None
    result["source_refs"] = [{"id": id_map[s["id"]], "discovery_source_id": s["id"],
                              **{key: s.get(key) for key in ("url", "title", "kind", "fetched_at")},
                              "excerpt": s["excerpt"][:3500],
                              "passages": [{"id": source_ref(p["id"]), "text": p["text"]} for p in passages[s["id"]]]}
                             for s in sources]
    return result


def _url_key(url: str) -> str:
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith("utm_")]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), urlencode(query), parts.fragment))


def brief_research_reference(brief: dict | None, sources: list[dict]) -> dict | None:
    if not brief:
        return None
    result = copy.deepcopy(brief)
    result["research_source_map"] = {
        ref["id"]: [source["id"] for source in sources if _url_key(str(source.get("url") or "")) == _url_key(str(ref.get("url") or ""))]
        for ref in brief.get("source_refs", [])}
    result["usage_rule"] = ("这是用户选题时的发现阶段底稿，只用于确定研究问题与表达重点，不是独立证据。"
        "D编号只引用发现快照，不能直接作为文章S编号；即使URL相同，也须依据当前sources原文重新核对事实。"
        "无法核对或相冲突时缩小/修正判断；不用固定的底稿标题套文章。")
    return result


def product_brief_markdown(brief: dict) -> str:
    lines = ["# " + str(brief.get("product_name") or "产品") + " · 产品底稿", "",
             "发现阶段快照，供学习与内容策划参考；D编号与文章研究S编号分别保存。", "",
             "## 产品概述", str(brief.get("overview") or "未说明"), "", "## 解决的痛点"]
    lines.extend("- " + p for p in brief.get("pain_points") or [])
    for title, key in (("核心原理", "core_mechanism"), ("适用人群", "audience"), ("总结", "conclusion"), ("选题推荐理由", "selection_reason")):
        lines.extend(["", "## " + title, str(brief.get(key) or "未说明")])
    for title, key in (("使用方式", "usage"), ("产品形态", "form"), ("近期变化", "recent_change"), ("商业化", "commercialization"), ("反馈摘要", "feedback_summary"), ("限制", "limitations")):
        value = brief.get(key)
        lines.extend(["", "## " + title, json.dumps(value, ensure_ascii=False, indent=2) if isinstance(value, (dict, list)) else str(value or "未说明")])
    lines.extend(["", "## 来源快照"])
    for ref in brief.get("source_refs") or []:
        lines.append(f"- [{ref['id']}] {ref.get('title') or ''}：{ref.get('url') or ''}（读取：{ref.get('fetched_at') or '未记录'}）")
        for passage in ref.get("passages") or []:
            lines.extend(["", f"  [{passage['id']}] {passage['text']}"])
    return "\n".join(lines) + "\n"
