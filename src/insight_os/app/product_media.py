"""Discover product-owned pages and retain the attribution of publisher galleries."""
from __future__ import annotations

import hashlib
import re
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from .discovery import _is_ph_url, product_url
from .source_contracts import _matches, resolve_homepage
from .source_extraction import candidate_url


def _fields(page):
    return page if isinstance(page, dict) else vars(page)


def is_repository_url(url):
    parts = urlsplit(url)
    path = parts.path.strip("/").split("/")
    return parts.hostname == "github.com" and len(path) >= 2 and path[0] not in {"features","topics","orgs","users","about"}


def _brand_url(candidate, url):
    if not product_url(url) or _is_ph_url(url):
        return False
    parts = urlsplit(url)
    host = parts.hostname or ""
    return _matches(candidate, host + (parts.path if is_repository_url(url) else ""))


def homepage_targets(candidate, source_urls=()):
    """Order explicit, source-linked addresses. No domain guessing."""
    resolution = candidate.get("website_resolution") or {}
    saved = resolve_homepage(candidate, candidate.get("sources", []), material_snapshot_id="")
    explicit = list(source_urls) + list(candidate.get("source_urls") or [])
    verified = resolution.get("canonical_url") if resolution.get("status") == "resolved" else None
    ordered = [verified, *(url for url in explicit if _brand_url(candidate, url)),
               saved.get("canonical_url"), resolution.get("canonical_url"), candidate.get("website")]
    return list(dict.fromkeys(clean for url in ordered if (clean := product_url(url or ""))))


def directory_homepage_links(candidate, page):
    data = _fields(page)
    host = (urlsplit(data.get("url", "")).hostname or "").removeprefix("www.")
    if host not in {"producthunt.com", "github.com", "news.ycombinator.com", "reddit.com"}:
        return []
    return list(dict.fromkeys(url for url in data.get("links", []) if _brand_url(candidate, url)
                              and urlsplit(url).hostname != urlsplit(data["url"]).hostname))[:3]


def is_product_homepage(candidate, page):
    data = _fields(page)
    url = data.get("url", "")
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    if not product_url(url) or _is_ph_url(url) or host in {"news.ycombinator.com", "github.com"}:
        return False
    if not _matches(candidate, data.get("title", "") + " " + (data.get("excerpt") or "")[:4500]):
        return False
    declared = [candidate.get("website") or ""]
    resolution = candidate.get("website_resolution") or {}
    if resolution.get("status") == "resolved":
        declared.append(resolution.get("canonical_url") or "")
    targets = [product_url(u) for u in declared if product_url(u)]
    identities = {urlsplit(u).hostname for u in targets if not _is_ph_url(u)}
    if urlsplit(url).hostname in identities or _brand_url(candidate, url):
        return True
    return any(product_url(u) in targets for u in data.get("redirects", []))


def belongs_to_site(url, homepage):
    child = (urlsplit(url).hostname or "").removeprefix("www.")
    root = (urlsplit(homepage).hostname or "").removeprefix("www.")
    if root == "github.com":
        repo = urlsplit(homepage).path.strip("/").split("/")[:2]
        return child == root and len(repo) == 2 and urlsplit(url).path.strip("/").split("/")[:2] == repo
    return bool(root and (child == root or child.endswith("." + root)))


def publisher_gallery(records, page):
    """The video's thumbnail and the video's actual URL are different evidence."""
    catalog = []
    seen = set()
    for row in records if isinstance(records, list) else []:
        if not isinstance(row, dict):
            continue
        is_video = str(row.get("type", "")).lower() == "video"
        url = candidate_url(row.get("videoUrl") if is_video else row.get("url"), page)
        if not url or url in seen or url == page:
            continue
        seen.add(url)
        host = (urlsplit(url).hostname or "").lower()
        embedded = host in {"youtu.be", "youtube.com", "www.youtube.com", "player.vimeo.com", "vimeo.com"}
        kind = ("embed" if embedded else "video") if is_video else "image"
        catalog.append({"kind": kind, "url": url, "page_url": page, "label": "发布方演示视频" if is_video else "发布方产品展示图",
                        "discovered_via":"publisher_gallery"})
    return catalog[:12]


_gallery_cache = {}
_gallery_lock = Lock()


def launch_media(candidate, config):
    """Read an existing gallery first; backfill older PH records from its public API."""
    if candidate.get("source") != "producthunt":
        return []
    for source in candidate.get("sources", []):
        if source.get("kind") == "launch_record" and "visual_media" in source:
            return source["visual_media"]
    post_id = str(candidate.get("source_external_id") or "")
    page = str(candidate.get("url") or "")
    if not post_id.isdigit() or not _is_ph_url(page):
        return []
    from insight_os.research.lib.http import HTTPError, post
    from insight_os.research.lib.intl.producthunt import PRODUCTHUNT_GRAPHQL_URL, _access_token
    token = config.get("PRODUCTHUNT_ACCESS_TOKEN") or config.get("PRODUCTHUNT_TOKEN") or _access_token()
    if not token:
        return []
    cache_key = (post_id, page)
    with _gallery_lock:
        hit = _gallery_cache.get(cache_key)
        if hit and hit[0] > monotonic():
            return hit[1]
    query = "query LaunchGallery($id:ID!) { post(id:$id) { id media { type url videoUrl } } }"
    try:
        response = post(PRODUCTHUNT_GRAPHQL_URL, json_data={"query":query, "variables":{"id":post_id}},
                        headers={"Authorization":"Bearer "+token}, timeout=8, retries=1, max_429_retries=0)
        record = (response.get("data") or {}).get("post") or {}
        gallery = publisher_gallery(record.get("media"), page) if str(record.get("id")) == post_id else []
    except (HTTPError, OSError, ValueError):
        gallery = []
    with _gallery_lock:
        if len(_gallery_cache) >= 256:
            _gallery_cache.pop(next(iter(_gallery_cache)))
        _gallery_cache[cache_key] = (monotonic() + (21600 if gallery else 900), gallery)
    return gallery


def remember_media(material, source, rows):
    catalog = source.setdefault("visual_media", [])
    seen = {item["url"] for item in catalog}
    candidates = material["asset_candidates"]
    existing = {(item.get("origin_page_url"),item.get("origin_asset_url")) for item in candidates}
    for row in rows[:16]:
        url = candidate_url(row.get("url"), source["url"])
        if not url or row.get("kind") not in {"image","video","embed"}:
            continue
        record = {"kind":row["kind"], "url":url, "page_url":source["url"], "label":str(row.get("label") or "")[:240],
                  "discovered_via":row.get("discovered_via") or "official_page"}
        if url not in seen:
            catalog.append(record)
            seen.add(url)
        if row["kind"] != "image" or (source["url"],url) in existing:
            continue
        existing.add((source["url"],url))
        key = hashlib.sha256((source["url"]+"\n"+url).encode()).hexdigest()[:16]
        candidates.append({"id":"A"+key, "origin_page_url":source["url"], "origin_asset_url":url,
                           "alt":record["label"], "discovered_via":record["discovered_via"],
                           "source_refs":[{"material_snapshot_id":material["id"], "source_id":source["id"], "passage_id":None}]})


def visual_links(page):
    data = _fields(page)
    parent = urlsplit(data["url"])
    host = (parent.hostname or "").removeprefix("www.")
    if not host or _is_ph_url(data["url"]) or host == "github.com":
        return []
    rated = []
    for url in data.get("links", []):
        parts = urlsplit(url)
        linked = (parts.hostname or "").removeprefix("www.")
        if not belongs_to_site(url, data["url"]):
            continue
        path = (linked+" "+parts.path).lower()
        if re.search(r"login|log-in|sign.?up|checkout|auth|invite|/users?/",path):
            continue
        match = re.search(r"(?<![a-z])(demo|showcase|tour|gallery|features?|examples?|docs|guide)(?![a-z])",path)
        if match and url != data["url"]:
            rated.append((match[1] in {"docs","guide"},url))
    return list(dict.fromkeys(url for _,url in sorted(rated)))[:3]


def visual_page_kind(url):
    return "demo" if re.search(r"(?<![a-z])(demo|tour|showcase|gallery|examples?)(?![a-z])",url.lower()) else "docs"


def _demonstration_block(blocks, tasks):
    """Prefer the editor's commissioned demonstration of a user action."""
    commissions = {t.get("block_id") for t in tasks if t.get("kind") == "official_demo_capture"}
    contextual = re.compile(r"成本|定价|收费|价格|商业模式|商用|版权|技术(?:机制|原理|拆解|架构)|底层|运行时|"
                            r"pricing|business model|architecture|internals", re.I)
    action = re.compile(r"从.{1,48}到|流程|操作|步骤|交互|输入|产出|如何|演示|示例|实操|制作路径|使用路径|"
                        r"用户.{0,8}做什么|体验|工作流|workflow|walkthrough|from .+ to |how to", re.I)
    options = []
    for block in blocks[1:]:
        title = block.get("title","")
        if contextual.search(title):
            continue
        commissioned = block["id"] in commissions
        describes_action = bool(action.search(title+" "+block.get("reader_question","")))
        if commissioned or describes_action:
            options.append((commissioned, describes_action, block))
    return max(options,key=lambda o:o[:2])[2] if options else blocks[0]


def _omit_repeated_frame(task):
    task.update(kind="none",status="omitted",asset_ids=[],reason="同一演示视频的这个镜头已分配给其他配图任务。")


def deduplicate_captured_frames(tasks, assets):
    """An automatic retry can land on a time explicitly requested by another section."""
    by_id = {a["id"]: a for a in assets}
    selected = {}
    for task in tasks:
        kept = []
        repeated = False
        for aid in task.get("asset_ids",[]):
            asset = by_id.get(aid) or {}
            capture = asset.get("capture") or {}
            second = capture.get("timestamp_seconds")
            if (asset.get("verification_status") == "verified" and capture.get("video_url") and
                    isinstance(second,(int,float)) and second >= 0):
                key = (capture["video_url"],round(second,3))
                if key in selected:
                    if selected[key] != aid:
                        asset["adoption_status"] = "not_selected"
                    repeated = True
                    continue
                selected[key] = aid
            kept.append(aid)
        if repeated:
            task["asset_ids"] = kept
            if not kept:
                _omit_repeated_frame(task)


def prepare_visual_plan(material, plan, *, browser):
    """Bind complementary visuals to actual editorial questions and source IDs."""
    blocks = plan.get("block_plan") or []
    if not blocks:
        return
    tasks = plan["visual_tasks"]
    canonical = (material.get("canonical_homepage") or {}).get("canonical_url")
    sources = [source for source in material["sources"] if source.get("kind") in
               {"homepage","docs","demo","launch_record","repository"}]
    sources.sort(key=lambda s: (s["kind"] == "launch_record", s["url"] != canonical))
    refs = lambda source: [{"material_snapshot_id":material["id"],"source_id":source["id"],"passage_id":None}]
    inventory = [(source,row) for source in sources for row in source.get("visual_media", [])]
    videos = [(s,r) for s,r in inventory if r.get("kind") in {"video","embed"}]
    # A suggested video address only has standing when its source page lists it.
    for task in tasks:
        if task.get("kind") == "official_demo_capture":
            referenced_ids = {r["source_id"] for r in task.get("source_refs",[])}
            candidates = [r["url"] for s,r in videos if s["id"] in referenced_ids]
            if not task.get("target_kind"):
                observed = next((u for u in [task.get("media_url"),*task.get("candidate_urls",[])] if u in candidates),None)
                if observed:
                    task.update(target_kind="video_frame",media_url=observed)
            if task.get("target_kind") != "video_frame":
                continue
            if task.get("media_url") not in candidates:
                task.pop("media_url",None)
                if candidates:
                    task["media_url"] = candidates[0]
    images = []
    for source, row in inventory:
        if row.get("kind") != "image":
            continue
        description = (row.get("label","")+" "+urlsplit(row["url"]).path).lower()
        if re.search(r"\.svg$|logo|favicon|avatar|badge|portrait|headshot|decoration|wordmark|sprite|tab-idle",description):
            continue
        purpose_hint = bool(re.search(r"workspace|screenshot|screen.?shot|dashboard|interface|product.?tour|界面|工作区|操作台",description))
        # Publisher launch slides usually explain the product. Decorative gallery
        # images and video posters can be poor evidence for its main interface.
        rank = (0 if purpose_hint else 1 if row.get("discovered_via") == "publisher_gallery" else
                4 if row.get("discovered_via") == "video_poster" else 2)
        images.append((rank,source,row))
    images.sort(key=lambda entry:(entry[0],entry[1]["url"] != canonical))
    official = next((s for s in sources if s["kind"] == "homepage" and s["url"] == canonical), None)
    content_blocks = [b for b in blocks if not re.search(r"定价|收费|商用|版权|待核对|待确认|pricing", b.get("title",""), re.I)]
    if not content_blocks:
        return
    overview = content_blocks[0]
    workflow = _demonstration_block(content_blocks,tasks)

    def assign(block, source, *, kind, mode, purpose, urls, target="", extra=None):
        matching = next((t for t in tasks if t.get("block_id")==block["id"]
                         and (t.get("target_kind") == mode or (not t.get("target_kind") and t.get("kind") in
                              ({"official_image","official_page_capture"} if mode == "hero" else {"official_demo_capture"})))
                         and any(r.get("source_id")==source["id"] for r in t.get("source_refs",[]))), None)
        if matching:
            matching.update(kind=kind,target_kind=mode)
            matching["candidate_urls"] = list(dict.fromkeys([*urls, *matching.get("candidate_urls",[])]))
            if extra:
                matching.update(extra)
            return matching
        tid = "official-"+mode+"-"+block["id"]
        task = {"id":tid, "block_id":block["id"], "purpose":purpose,"kind":kind,"target_kind":mode,"target":target,
                "expected":"与本节问题直接相关的产品界面、可辨认的操作或结果；仅采用图中实际可见的信息。",
                "exclude":"图标、头像、导航菜单、无关宣传与空白画面", "claim_ids":[], "source_refs":refs(source),
                "candidate_urls":urls, "required_capability":"pixel_review", "fallback":"保留该节已有文字证据。",
                "status":"planned", "asset_ids":[], "reason":"", **(extra or {})}
        tasks.append(task)
        block["visual_task_ids"] = list(dict.fromkeys([*block.get("visual_task_ids",[]),tid]))
        block["omission_reason"] = None
        return task

    preferred = []
    if videos and browser:
        desired = [t.get("media_url") for t in tasks if t.get("block_id") == workflow["id"]]
        source, video = min(videos, key=lambda p:(p[0]["kind"]=="launch_record",p[1]["url"] not in desired,
                                                    p[1]["kind"]=="embed",p[0]["url"]!=canonical))
        source_name = "发布者演示" if source["kind"] == "launch_record" else "官网演示"
        preferred.append(assign(workflow,source,kind="official_demo_capture", mode="video_frame",urls=[source["url"]],
                                purpose=f"{source_name}中与「{workflow['title']}」相关的实际视频画面",
                                extra={"media_url":video["url"]}))
    if images or (official and browser):
        source = images[0][1] if images else official
        selected = images[:2]
        urls = [r["url"] for _,_,r in selected]
        source_name = "发布方展示图" if source["kind"] == "launch_record" else "官方页面"
        page_source = official or source
        hero = assign(overview,source,kind="official_page_capture",mode="hero",urls=[*urls,page_source["url"]],
                      purpose=f"{source_name}中的产品外观或主要界面，辅助说明「{overview['title']}」")
        for cited in [page_source, *(s for _,s,_ in selected)]:
            if all(r["source_id"] != cited["id"] for r in hero["source_refs"]):
                hero["source_refs"].extend(refs(cited))
        preferred.append(hero)
    if preferred:
        # Give each medium its first opportunity before other tasks exhaust the shared budget.
        plan["visual_tasks"] = preferred + [t for t in tasks if t not in preferred]
    assigned = set()
    for task in plan["visual_tasks"]:
        if task.get("target_kind") != "video_frame" or not task.get("media_url") or task.get("kind")=="none":
            continue
        try:
            position = float(task.get("frame_fraction",0.25))
        except (ValueError,TypeError):
            continue
        key = (task["media_url"],round(position,6))
        if key in assigned:
            _omit_repeated_frame(task)
        else:
            assigned.add(key)
