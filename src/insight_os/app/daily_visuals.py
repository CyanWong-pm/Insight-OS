"""Plan source-based visuals and attach reviewed files to the sections they illustrate."""
from __future__ import annotations

import hashlib
import logging
import re
from urllib.parse import urlsplit

from .source_extraction import candidate_url
from .publication_media import registered_asset
from .source_assets import source_fingerprint


VERSION = "daily-visuals-4"
MAX_ASSETS = 3
MAX_ATTEMPTS = 5
LOGGER = logging.getLogger(__name__)


def image_key(url):
    if "/wp-content/uploads/" in url:
        return re.sub(r"-(?:[0-9]{2,5}x[0-9]{2,5}|scaled)(?=\.[A-Za-z]+(?:\?|$))","",url)
    return url


def gather(work, discover, cancelled):
    """Inspect only pages named by source research. Process publisher-declared media without re-fetching the listing."""
    if work.extra.get("overview_only"):
        return
    discovered_pages = 0
    for page in work.media_pages:
        if cancelled():
            return
        source, url, role = page["source_id"], page["url"], page["role"]
        media = list(page["media"])
        if not page["publisher"] and discover and discovered_pages < 2 and not any(m.get("kind") in {"video","embed"} for m in media):
            discovered_pages += 1
            try:
                media += list(discover(url, cancelled=cancelled))
            except Exception as exc:
                work.extra["visual_discovery_incomplete"] = True
                LOGGER.info("来源页媒体清单暂不可读 (%s)", type(exc).__name__)
        # An individually identified source video is eligible for a real decoded frame.
        for m in media:
            link = candidate_url(m.get("url"),url)
            if not link or m.get("kind") not in {"video","embed"}:
                continue
            label = str(m.get("label") or "")[:180]
            target, ref = url, source
            if page["publisher"]:
                target = link
                ref = work.add(role, work.item["title"]+" · 发布者演示视频", target,
                               f"发布者在 {url} 列出的演示视频，标题为 {label or work.item['title']}。", kind="publisher_video")
            work.visual(target, label or work.item["title"], "说明发布者演示中可见的操作、过程或结果",
                        "从实际播放画面识别与条目相关的操作、过程或展示结果；只依据当前画面。", [ref,source] if page["publisher"] else ref,
                        target_kind="video_frame",media_url=link,role=role,origin="source",
                        publisher_page_url=url if page["publisher"] else "",
                        media_provenance="publisher_launch_media" if page["publisher"] and m.get("discovered_via")=="publisher_gallery" else "")
            break
        prefix = "发布方" if page["publisher"] else "来源页"
        if work.board == "paper" and any(b["origin"]=="section" and b.get("asset_url") for b in work.visuals):
            continue  # Prefer the paper's figures with an actual numbered caption and per-figure permalink.
        existing = {image_key(b["asset_url"]) for b in work.visuals if b.get("asset_url")}
        count = 0
        for m in (m for m in media if m.get("kind")=="image"):
            image = candidate_url(m.get("url"),url)
            if not image or image_key(image) in existing:
                continue
            label = str(m.get("label") or "")[:240]
            if (re.search(r"\b(avatar|logo|badge|tracking pixel|favicon|headshot|portrait)\b|头像|徽章|网站标识",label,re.I)
                    or re.search(r"(?:/|[-_])(?:avatar|headshot|profile\d*)(?:[_.-]|/)",urlsplit(image).path,re.I)
                    or (label and label.lower() in (urlsplit(url).hostname or "").lower().split("."))):
                continue
            work.visual(url, label or work.item["title"],prefix+"图像中与正文有关的可见细节",
                        f"图片显示与「{work.item['title']}」有关的具体内容或界面，读者可从图中识别对象，排除通用装饰。",
                        source,image,role=role,origin="source",publisher_page_url=url if page["publisher"] else "")
            existing.add(image_key(image))
            count += 1
            if count >= 3:
                break
        if work.board == "products" and not page["publisher"] and any(
            s["id"] == source and s["kind"] == "homepage" for s in work.sources
        ):
            work.visual(url,"主页首屏","识别官网展示的产品与主界面",
                        f"展示「{work.item['title']}」的产品介绍、可辨界面、演示或使用场景。",source,
                        target_kind="hero",role=role,origin="source")


def section_for(report, refs, brief, heading=None):
    sections = report["sections"]
    matches = [s for s in sections if set(refs).intersection(s.get("source_ids", []))]
    anchor = brief.get("paragraph_source_id")
    if anchor:
        chapter = next((s for s in sections if anchor in s.get("illustrated_passages",[])),None)
        if chapter:
            return chapter.get("id")
    if heading:
        exact = [s for s in sections if s.get("heading") == heading]
        if len(exact)==1:
            return exact[0].get("id")
    if report.get("board") in {"paper","github"}:
        # A document-level discovery establishes provenance, not which paragraph it illustrates.
        if brief.get("origin")=="source":
            return None
        label = brief.get("target") or ""
        number = re.match(r"^(Figure|Fig\.?|Table)\s*(\d+)(?!\d)",label,re.I)
        if number:
            kind = r"(?:fig(?:ure)?\.?|图)" if number[1].lower().startswith("fig") else r"(?:table|表)"
            pattern = kind+r"\s*"+number[2]+r"(?!\d)"
            mentioned = [s for s in sections if re.search(pattern,s["heading"]+" "+s["body"],re.I)]
            if len(mentioned)==1:
                return mentioned[0].get("id")
        if report.get("board")=="github" and brief.get("target_kind")!="section" and label:
            named = [s for s in matches if len(label)>=5 and label.casefold() in (s["heading"]+" "+s["body"]).casefold()]
            return named[0].get("id") if len(named)==1 else None
    role_matches = [s for s in matches if s.get("role")==brief.get("role")]
    if role_matches:
        return role_matches[0].get("id")
    return matches[0].get("id") if matches else None


def media_facts(asset):
    captured = asset.get("capture") or {}
    timestamp = captured.get("timestamp_seconds")
    frame = isinstance(timestamp,(int,float)) and timestamp>=0
    return {"media_kind": "video_frame" if frame else "official_image" if asset.get("origin_asset_url") else "page_capture",
            "timestamp_seconds":timestamp if frame else None,
            "media_url":captured.get("video_url") if frame else asset.get("origin_asset_url"),
            "publisher_page_url":asset.get("publisher_page_url")}


def reviewed_file(data_dir, asset):
    """Both a daily insight and its exported article must use the pixels that were inspected."""
    if (asset.get("capture") or {}).get("capture_method") == "browser_video_frame":
        return False
    review = asset.get("inspection") or {}
    digest = asset.get("sha256")
    if (not digest or asset.get("verification_status") != "verified" or asset.get("adoption_status") not in {"selected","embedded"}
            or review.get("result") != "accepted" or review.get("file_sha256") != digest
            or review.get("source_fingerprint") != source_fingerprint(asset)):
        return False
    try:
        path = registered_asset(data_dir, asset["filename"])
        return hashlib.sha256(path.read_bytes()).hexdigest() == digest
    except (KeyError, OSError, TypeError, ValueError):
        return False


def visual_caption(asset):
    caption = str(asset.get("caption_zh") or "").strip()
    inspected = str((asset.get("inspection") or {}).get("caption_zh") or "").strip()
    if inspected and inspected not in caption:
        return inspected
    if caption and caption not in {"官方公开素材，非作者实测","官网首页截图",asset.get("purpose")}:
        return caption
    reasons = (asset.get("inspection") or {}).get("reasons") or []
    visible = next((str(s)[:220] for s in reasons if isinstance(s,str) and s.strip()),"")
    return inspected or visible or "来源页公开展示的画面"


def keep_previous_assets(report, previous):
    """Remap a prior review only when its original source remains in this item's new research."""
    by_origin = {s["url"]:s["id"] for s in report["sources"]}
    for page in report.get("media_pages",[]):
        by_origin.setdefault(page["url"],page["source_id"])
    by_passage = {(s["url"],s["excerpt"]):s["id"] for s in report["sources"]}
    previous_sources = {s["id"]:(s["url"],s["excerpt"]) for s in previous.get("sources", [])}
    previous_sections = {s.get("id"):s.get("heading") for s in previous.get("sections", [])}
    for asset in previous.get("assets", []):
        parent = asset.get("origin_page_url")
        if parent not in by_origin:
            continue
        refs = [by_passage[previous_sources[i]] for i in asset.get("source_ids",[]) if previous_sources.get(i) in by_passage]
        old_heading = previous_sections.get(asset.get("section_id"))
        if previous.get("visual_version") != VERSION:
            image = asset.get("origin_asset_url")
            clip = (asset.get("capture") or {}).get("video_url")
            intent = (asset.get("capture_intent") or {}).get("target") or (asset.get("capture") or {}).get("target")
            match = next((b for b in report.get("visual_tasks",[]) if b["page_url"] == parent
                          and ((image and b.get("asset_url")==image) or (clip and b.get("media_url")==clip)
                               or (not image and not clip and intent and b.get("target")==intent))),None)
            if not match:
                continue
            refs = match["source_ids"]
            old_heading = match.get("section_heading")
        report.setdefault("assets", []).append({**asset, "source_ids":list(dict.fromkeys(refs)) or [by_origin[parent]],
                                              "section_heading":old_heading})


def _order(tasks):
    # Reserve the first attempts for the chapter request and independent video/still discovery.
    specific = [b for b in tasks if b["origin"] == "section"]
    commissioned = [b for b in tasks if b["origin"] == "commission"]
    videos = [b for b in tasks if b["target_kind"] == "video_frame"]
    first_images = [b for b in tasks if b.get("asset_url") and b["origin"] == "source"]
    hero = [b for b in tasks if b["target_kind"] == "hero"]
    article_figures = [b for b in specific if b.get("paragraph_source_id")]
    result = []
    for brief in commissioned[:1] + videos[:1] + specific[:1] + article_figures + first_images[:1] + hero[:1] + tasks:
        if brief not in result:
            result.append(brief)
    return result


def attach(report, acquire, cancelled, data_dir):
    sections = report["sections"]
    for index, section in enumerate(sections,1):
        section["id"] = f"sec{index}"
    known, report["assets"] = report.get("assets", []), []
    raw_figures, report["figures"] = report["figures"], []
    seen = set()

    def add(asset, brief):
        digest = asset.get("sha256")
        if not digest or digest in seen or not reviewed_file(data_dir,asset):
            return False
        ids = asset.get("source_ids") or brief.get("source_ids") or []
        if not ids:
            ids = [s["id"] for s in report["sources"] if s["url"] == asset.get("origin_page_url")]
        if not ids:
            return False
        seen.add(digest)
        section_id = section_for(report, ids, brief, asset.get("section_heading") or brief.get("section_heading"))
        caption = visual_caption(asset)
        label = brief.get("target") or asset.get("target_label")
        reviewed = {**asset,"source_ids":ids,"section_id":section_id,"caption_zh":caption,"target_label":label}
        if brief.get("publisher_page_url"):
            reviewed["publisher_page_url"] = brief["publisher_page_url"]
        facts = media_facts(reviewed)
        report["assets"].append(reviewed)
        report["figures"].append({"url":asset["url"],"caption":caption,"source_ids":ids,"section_id":section_id,
                                  "target_label":label,
                                  "source_url":asset.get("origin_page_url") or brief.get("page_url"),
                                  "status":"verified",**facts})
        return True

    for asset in known:
        if len(report["assets"]) >= MAX_ASSETS:
            break
        image = asset.get("origin_asset_url")
        target = (asset.get("capture_intent") or {}).get("target")
        brief = next((b for b in report["visual_tasks"] if b["page_url"]==asset.get("origin_page_url")
                      and ((image and image==b.get("asset_url"))
                           or (not image and (target==b["target"] or b["purpose"]==asset.get("purpose"))))),{})
        add(asset,brief)
    attempts = 0
    for brief in _order(report["visual_tasks"]):
        brief["section_id"] = section_for(report,brief["source_ids"],brief,brief.get("section_heading"))
        if not acquire or cancelled():
            continue
        if any((a.get("purpose")==brief["purpose"] and a.get("origin_page_url")==brief["page_url"]
                and not brief.get("media_url") and not brief.get("asset_url"))
               or (brief.get("media_url") and (a.get("capture") or {}).get("video_url")==brief["media_url"])
               or (brief.get("asset_url") and a.get("origin_asset_url")==brief["asset_url"]) for a in report["assets"]):
            brief["status"]="verified"
            continue
        if len(report["assets"]) >= MAX_ASSETS or attempts >= MAX_ATTEMPTS:
            brief["status"]="deferred"
            continue
        attempts += 1
        try:
            result = acquire(brief)
            brief["attempts"] = result.get("attempts", [])
            asset = result.get("asset")
            if asset and add(asset,brief):
                brief["status"]="verified"
            elif asset and (asset.get("sha256") or asset.get("url")) in seen:
                brief["status"]="duplicate"
            else:
                brief.update(status="missing",reason=result.get("reason") or "目标画面未通过核对。")
        except Exception as exc:
            LOGGER.warning("领域配图暂不可用 (%s)",type(exc).__name__)
            brief.update(status="missing",reason="本轮浏览器或读图工具未能完成此配图任务。")
    originals = {a.get("origin_asset_url") for a in report["assets"]}
    for figure in raw_figures:
        if figure.get("status")!="verified" and figure["url"] not in originals and not any(f["url"] == figure["url"] for f in report["figures"]):
            report["figures"].append(figure)
    report["visual_version"] = VERSION
