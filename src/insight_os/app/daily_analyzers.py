"""Source-bound assignments used by the four daily editorial leaders."""
from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timezone
from pathlib import PurePosixPath
from urllib.parse import quote, urljoin, urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup
import httpx
import markdown

from .github_discovery import REPO_NAME
from .source_reader import fetch_page
from .source_extraction import candidate_url


ROLES = {
    "products": ("产品主编", (("使用场景", "谁在什么场景用，操作和产出是什么？"),
                         ("成本与条件", "定价、限制和依赖有哪些公开证据？"),
                         ("使用反馈", "哪些反馈来自作者、用户或讨论帖？"))),
    "blogs": ("技术博客主编", (("正文采集", "原文的结构、版本和完整范围是什么？"),
                          ("内容解读", "作者提出什么观点，用什么例子支持？"),
                          ("翻译核对", "哪些段落、图注和术语已经完成中英对照？"))),
    "github": ("开源工程主编", (("工程入口", "这个固定版本解决什么问题，从哪个示例或文档入手？"),
                           ("实现结构", "维护者公开了哪些主要模块、依赖和实现边界？"),
                           ("维护与版本", "有哪些正式发布、许可或维护者可核对的说明？"))),
    "paper": ("研究主编", (("研究问题", "作者研究什么问题，结论成立的条件是什么？"),
                       ("方法分析", "正文披露了哪些方法、步骤或假设？"),
                       ("结果核对", "原论文中哪项实验、理论结果、图或表支持结论？"))),
}


def clean(text):
    return " ".join(str(text or "").split())


def public_url(url):
    return bool(candidate_url(url, ""))


def official_bytes(url):
    """These entrypoints only construct URLs on fixed official publishing hosts."""
    for _ in range(3):
        if not public_url(url) or urlsplit(url).hostname not in {"github.com", "api.github.com", "raw.githubusercontent.com", "arxiv.org"}:
            raise ValueError("来源域名不在本次任务范围")
        with httpx.stream("GET", url, timeout=8.0, headers={"User-Agent": "InsightOS/1.0", "Accept-Encoding": "identity"}) as resp:
            if resp.is_redirect:
                url = urljoin(url, resp.headers.get("location", ""))
                continue
            resp.raise_for_status()
            raw = bytearray()
            for chunk in resp.iter_bytes(chunk_size=65536):
                if len(raw) + len(chunk) > 3_500_000:
                    raise ValueError("公开来源超出本轮读取限额")
                raw.extend(chunk)
            return bytes(raw)
    raise ValueError("公开来源多次跳转")


class Analysis:
    def __init__(self, board, item):
        self.board, self.item = board, item
        self.leader, roles = ROLES[board]
        self.tasks = [{"role": name, "question": q, "status": "pending", "source_ids": []} for name, q in roles]
        self.sources = []
        self.sections = []
        self.visuals = []
        self.media_pages = []
        self.figures = []
        self.gaps = []
        self.extra = {}
        self.retry = False

    def add(self, role, title, url, text, *, version="", kind="primary"):
        text = clean(text)[:2700]
        if not text or not public_url(url):
            return None
        source = next((s for s in self.sources if s["url"] == url and s["excerpt"] == text), None)
        if not source:
            source = {"id": "S" + str(len(self.sources) + 1), "title": clean(title)[:230], "url": url,
                      "excerpt": text, "kind": kind, "version": str(version or "")[:170]}
            self.sources.append(source)
        ids = self.tasks[role]["source_ids"]
        if source["id"] not in ids:
            ids.append(source["id"])
        return source["id"]

    def section(self, role, heading, body, ids):
        ids = [i for i in dict.fromkeys(ids) if i]
        if body and ids:
            self.sections.append({"role": self.tasks[role]["role"], "heading": heading, "body": str(body)[:2200], "source_ids": ids})

    def gap(self, message, *, retry=False):
        if message not in self.gaps:
            self.gaps.append(message)
        self.retry |= retry

    def visual(self, page, target, purpose, expected, source_id, image="", exclude="导航菜单、广告、徽章、登录页或空画面", *, target_kind="media", caption="", media_url="", role=None, origin="section", publisher_page_url="", media_provenance=""):
        if not public_url(page) or not source_id:
            return
        refs = source_id if isinstance(source_id,list) else [source_id]
        brief = {"purpose": purpose, "page_url": page, "target": clean(target)[:350],
                 "expected": expected, "exclude": exclude, "target_kind": target_kind, "caption": caption,
                 "asset_url": image if public_url(image) else "", "source_ids": list(dict.fromkeys(refs)), "origin": origin}
        if media_url and public_url(media_url):
            brief["media_url"] = media_url
        if publisher_page_url and public_url(publisher_page_url):
            brief["publisher_page_url"] = publisher_page_url
        if media_provenance == "publisher_launch_media":
            brief["media_provenance"] = media_provenance
        if role is not None:
            brief["role"] = self.tasks[role]["role"]
        signature = (page, target_kind, image or media_url or target)
        if not any((b["page_url"], b["target_kind"], b["asset_url"] or b.get("media_url") or b["target"]) == signature for b in self.visuals):
            self.visuals.append(brief)

    def media_page(self, url, source_id, role, media=(), *, publisher=False):
        if not source_id or not public_url(url):
            return
        existing = next((p for p in self.media_pages if p["url"] == url),None)
        if existing is None:
            self.media_pages.append({"url":url, "source_id":source_id, "role":role, "media":list(media), "publisher":publisher})
        else:
            existing["media"].extend(m for m in media if m not in existing["media"])
            existing["publisher"] |= publisher

    def linked_media_page(self, parent_url, links, role):
        from .product_media import visual_links
        for link in visual_links({"url":parent_url, "links":[u for u in links if isinstance(u,str)]})[:1]:
            source = self.add(role, "原作者链接的演示或说明页",link,f"原作者在 {parent_url} 链接了演示或说明资料 {link}。",kind="linked_documentation")
            self.media_page(link,source,role)

    def listing(self):
        item = self.item
        return self.add(0, item["title"], item.get("source_url") or item.get("url"), item.get("content") or item.get("summary"),
                        version=item.get("published_at"), kind="listing")

    def report(self):
        for task in self.tasks:
            task["status"] = "completed" if task["source_ids"] else "missing"
        return {"title": self.item["title"], "board":self.board, "leader": self.leader, "analyzers": self.tasks, "sources": self.sources,
                "media_pages": [{"url":p["url"], "source_id":p["source_id"]} for p in self.media_pages],
                "sections": self.sections, "visual_tasks": self.visuals, "figures": self.figures, "limitations": self.gaps, **self.extra}


def _product_site(out, candidate, read, *, frozen):
    from .product_media import directory_homepage_links, homepage_targets, is_product_homepage

    if not read:
        return
    urls = list(homepage_targets(candidate))
    visited = set()
    while urls and len(visited) < 3:
        url = urls.pop(0)
        if url in visited:
            continue
        visited.add(url)
        try:
            page = read(url, kind="homepage", timeout=7)
            if not is_product_homepage(candidate, page):
                urls[:0] = [u for u in directory_homepage_links(candidate, page) if u not in visited]
                continue
        except (OSError, RuntimeError, ValueError, httpx.HTTPError):
            continue
        sid = out.add(0, page.title, page.url, page.excerpt or page.title, kind="homepage")
        out.media_page(page.url, sid, 0, page.metadata.get("visual_media", []))
        out.linked_media_page(page.url,page.links,0)
        if not frozen:
            out.section(0, "产品方公开说明", page.excerpt[:420], [sid])
            if out.item.get("editorial_version") and out.item.get("source") == "Product Hunt":
                docs = next((link for link in page.links
                             if urlsplit(link).hostname == urlsplit(page.url).hostname and link != page.url
                             and re.search(r"/(?:docs|quickstart|getting-started|how-it-works)(?:/|$)",
                                           urlsplit(link).path, re.I)), None)
                if docs:
                    try:
                        guide = read(docs, kind="docs", timeout=7)
                        if urlsplit(guide.url).hostname == urlsplit(page.url).hostname and guide.excerpt:
                            ref = out.add(0, guide.title, guide.url, guide.excerpt, kind="docs")
                            out.section(0, "文档里的使用步骤", guide.excerpt[:400], [ref])
                    except (OSError, RuntimeError, ValueError, httpx.HTTPError):
                        out.gap("本次未能读完官方使用文档。")
            pricing = next((link for link in page.links if urlsplit(link).hostname == urlsplit(page.url).hostname
                            and re.search(r"/pric(?:e|ing)(?:/|$)", urlsplit(link).path, re.I)), None)
            if pricing:
                try:
                    pp = read(pricing, kind="pricing", timeout=7)
                    if urlsplit(pp.url).hostname != urlsplit(page.url).hostname:
                        out.gap("定价链接转到其他站点，尚未核实。")
                        return
                    ref = out.add(1, pp.title, pp.url, pp.excerpt, kind="pricing")
                    out.section(1, "公开定价条件", pp.excerpt[:400], [ref])
                except (OSError, RuntimeError, ValueError, httpx.HTTPError):
                    out.gap("定价页面未完整取得。", retry=True)
        return
    if not out.media_pages:
        out.gap("本次未能将发布记录对应到可核实的产品官网。")


def _product(out, store, read, *, config=None):
    item = out.item
    first = out.listing()
    current = None
    candidate = {"name":item["title"], "website":item.get("url"), "url":item.get("source_url")}
    if item.get("source") == "Product Hunt" and item.get("editorial_version"):
        from .discovery import _ph_product_links
        declared = _ph_product_links(item["title"], {"description": item.get("content")}, candidate["url"])
        candidate["source_urls"] = [link["url"] for link in declared]
    if item.get("candidate_id"):
        try:
            if hasattr(store, "get_candidate"):
                candidate = store.get_candidate(item["candidate_id"])
            current = store.get_product_insight(item["candidate_id"])["current"]
        except KeyError:
            pass
    if current:
        snapshot = store.get_material_snapshot(current["material_snapshot_id"])
        sources = {s["id"]: s for s in snapshot["sources"]}
        version = current["id"]
        out.extra["product_revision_id"] = version
        placements = {}

        def remap_ref(role,ref):
            src = sources.get(ref.get("source_id"))
            if not src:
                return None
            passage = next((p["text"] for p in src.get("passages", []) if p["id"] == ref.get("passage_id")),None)
            return out.add(role,src.get("title"),src.get("url"),passage or src.get("excerpt") or src.get("title"),
                           version=version,kind=src.get("kind","primary"))

        for block in current["blocks"][:9]:
            headline = block.get("title") or ""
            role = 1 if re.search("成本|价格|代价|定价|限制|商业", headline) else 2 if re.search("反响|口碑|评价|反馈|讨论", headline) else 0
            ids = [sid for ref in block.get("source_refs",[]) if (sid := remap_ref(role,ref))]
            out.section(role, headline, block.get("body_md"), ids)
            for asset_id in block.get("asset_refs",[]):
                placements.setdefault(asset_id,(headline,role,ids))
        for src in snapshot["sources"]:
            if src.get("kind") in {"homepage", "docs", "demo", "repository"}:
                site_ref = out.add(0,src.get("title"),src.get("url"),src.get("excerpt") or src.get("title"),version=version,kind=src["kind"])
                out.media_page(src["url"],site_ref,0,src.get("visual_media",[]))
                out.linked_media_page(src["url"],src.get("links",[]),0)
            if src.get("kind") in ("community_post", "community_comment", "maker_statement", "pricing"):
                role = 1 if src["kind"] == "pricing" else 2
                out.add(role, src.get("title"), src.get("url"), src.get("excerpt"), version=version, kind=src["kind"])
        out.extra["adopted_asset_ids"] = current.get("adopted_asset_ids", [])
        for asset in current.get("assets", []):
            if asset.get("id") in out.extra["adopted_asset_ids"] and asset.get("verification_status")=="verified":
                heading,role,ids = placements.get(asset["id"],(None,0,[]))
                own_refs = [sid for ref in asset.get("source_refs",[]) if isinstance(ref,dict) and (sid := remap_ref(role,ref))]
                out.extra.setdefault("assets", []).append({**asset,"section_heading":heading,
                                                          "source_ids":list(dict.fromkeys(own_refs + ids))})
        for task in (current.get("plan") or {}).get("visual_tasks", []):
            if task.get("kind") not in {"official_image","official_page_capture","official_demo_capture"}:
                continue
            for ref in task.get("source_refs",[]):
                src=sources.get(ref.get("source_id"))
                if not src or src.get("kind") not in {"homepage","docs","repository","demo","pricing","primary"} or not src.get("url"):
                    continue
                purpose=task.get("purpose") or "识别产品工作界面"
                source_id=out.add(0,src.get("title"),src["url"],src.get("excerpt"),version=version,kind=src.get("kind","primary"))
                image=next((a.get("origin_asset_url") for a in snapshot.get("asset_candidates",[])
                            if a.get("origin_page_url")==src["url"] and a.get("origin_asset_url") in task.get("candidate_urls",[])),None)
                out.visual(src["url"],purpose,purpose,purpose,source_id,image,role=0, target_kind=task.get("target_kind") or "media", media_url=task.get("media_url") or "")
                break
        prior_visuals = {t.get("purpose") for t in (current.get("plan") or {}).get("visual_tasks",[])}
        for gap in current.get("gaps", []):
            if gap.get("kind")=="media" or (gap.get("kind")=="capability" and gap.get("question") in prior_visuals):
                continue
            if gap.get("reason") and len(out.gaps)<3:
                out.gap(clean(gap["reason"])[:230])
        canonical = snapshot.get("canonical_homepage") or {}
        if canonical.get("canonical_url") and canonical.get("status") == "resolved":
            candidate = {**candidate, "website":canonical["canonical_url"], "website_resolution":canonical}
    if not any(source["kind"] == "homepage" for source in out.sources):
        _product_site(out,candidate,read,frozen=bool(current))
    if not current and item.get("source") == "Product Hunt" and item.get("editorial_version"):
        from .community_sources import launch_feedback
        if first and not out.sections:
            out.section(0, "发布记录", item.get("summary_zh") or item.get("summary"), [first])
        for row in launch_feedback(item, current_only=True):
            maker = row["kind"] == "maker"
            heading = "发布者说明" if maker else "发布页评论（发言者身份未核实）"
            sid = out.add(2, heading, row["url"], row["excerpt"], version=row.get("published_at"),
                          kind="maker_statement" if maker else "community_comment")
            if sid and not any(s["role"] == out.tasks[2]["role"] for s in out.sections):
                out.section(2, heading, row["excerpt"][:400], [sid])
    if first and (config or {}).get("capture_public_pages") and candidate.get("source") == "producthunt":
        from .product_media import launch_media
        media = launch_media(candidate,config)
        if media:
            page = media[0]["page_url"]
            reference = out.add(0, item["title"]+" · 发布方演示",page,
                                item.get("summary") or item["title"],kind="launch_media")
            out.media_page(page,reference,0,media,publisher=True)
    if first and not out.sections:
        out.section(0, "发布记录", item.get("summary_zh") or item.get("summary"), [first])
    if not out.visuals and not out.extra.get("assets") and not out.media_pages:
        source = next((s for s in out.sources if s["kind"] in {"homepage","docs","repository","primary"}),None)
        if source:
            out.visual(source["url"], "官方文档中的产品截图或公开演示", "识别使用者的操作界面",
                       "画面中可辨认产品操作控件及对应结果区域", source["id"])
    if not out.tasks[2]["source_ids"]:
        out.gap("本次未取得可归因的独立使用反馈。")


def _blog(out, store, root, prepare, *, version=None):
    item = out.item
    options = {"max_batches": 3}
    if version:
        options["version"] = version
    article = prepare(store, root, item, **options)
    if not article:
        out.listing()
        out.gap("文章原页尚未取得。", retry=True)
        return
    version = article.get("version")
    supplement = article.get("web_search") or {}
    url = (supplement.get("url") if supplement.get("status") == "verified" else None) or article.get("url") or item["url"]
    chapter = ""
    previous_paragraph = None
    figure_context = {}
    headings = {}
    for b in article.get("blocks", []):
        body = str(b.get("text") or "")
        if b.get("kind")=="heading":
            chapter = b.get("zh") or body
            previous_paragraph = None
        if b.get("kind") in {"paragraph","list_item","quote"} and len(body) >= 35:
            previous_paragraph = b["id"]
            headings[b["id"]] = chapter
        if b.get("kind") in {"figure", "image"}:
            sid = out.add(0, "原文章图注", url, body, version=version, kind="caption")
            if sid:
                asset_url = b.get("url") or b.get("src")
                before = len(out.visuals)
                out.visual(url, body, "解释作者在文章中展示的结果", body, sid, asset_url, role=1)
                if len(out.visuals)>before and previous_paragraph and len(figure_context) < 3:
                    figure_context.setdefault(previous_paragraph,[]).append(out.visuals[-1])
                if public_url(asset_url) and len(out.figures) < 3:
                    out.figures.append({"url": asset_url, "caption": body, "source_url": url, "status": "source_figure"})
    blocks = [b for b in article.get("blocks", []) if b.get("kind") in ("paragraph","list_item","quote") and len(b.get("text") or "") >= 35]
    if not blocks:
        blocks = [b for b in article.get("blocks", []) if b.get("text") and b.get("kind") not in ("heading", "code","image","figure")]
    if blocks:
        # Opening, middle and closing evidence represent separate parts of a long article.
        selected = {blocks[n]["id"] for n in (0,len(blocks)//2,len(blocks)-1)} | set(figure_context)
        for b in (b for b in blocks if b["id"] in selected):
            original = b["text"]
            sid = out.add(0, f"官方文章 · {b['id']}", url, original, version=version, kind="article")
            out.add(1, f"官方文章 · {b['id']}", url, original, version=version, kind="article")
            if b.get("zh"):
                reference = out.add(2, f"官方文章 · {b['id']}", url, original, version=version, kind="article")
                if reference:
                    out.tasks[2].setdefault("translated_samples", []).append(
                        {"block_id": b["id"], "source_id": reference, "translation": b["zh"]})
            out.media_page(url, sid, 1)
            heading = headings.get(b["id"]) or ("译文要点" if b.get("zh") else "原文重点")
            body = b.get("zh") or original[:500]
            previous = out.sections[-1] if out.sections else None
            if headings.get(b["id"]) and previous and previous["heading"]==heading:
                previous["body"] = (previous["body"]+"\n\n"+body)[:2200]
                if sid not in previous["source_ids"]:
                    previous["source_ids"].append(sid)
            else:
                out.section(1, heading, body, [sid])
            for brief in figure_context.get(b["id"],[]):
                brief["source_ids"].append(sid)
                brief["paragraph_source_id"] = sid
                out.sections[-1].setdefault("illustrated_passages",[]).append(sid)
    if not out.sources:
        out.listing()
    article_links = [link.get("url") for block in article.get("blocks",[]) for link in block.get("links",[]) if isinstance(link,dict)]
    out.linked_media_page(url,article_links,1)
    scope, status = article.get("scope"), article.get("status")
    from .daily_blog import article_structure
    if structure := article_structure(article):
        out.extra["article_structure"] = structure
    translated, total = article.get("translated",0), article.get("total",0)
    out.extra.update(blog_version=version, blog_article_id=article.get("article_id",item["id"]),
                     translation={"scope":scope, "status":status, "translated":translated, "total":total,
                                  "pending":scope=="full" and translated < total,
                                  "retry_after":article.get("retry_after",0)})
    if scope != "full":
        out.gap("本站只取得原文节选或摘要。", retry=True)
    if status != "ready":
        out.gap(article.get("message") or "中文译文尚待补齐。", retry=True)


def _markdown_summary(text):
    soup = BeautifulSoup(markdown.markdown(text[:45000], extensions=["fenced_code","tables"]), "html.parser")
    for tag in soup.select("pre, script, style, svg, iframe"):
        tag.decompose()
    return soup, clean(soup.get_text(" ",strip=True))


def _default_commit(api, site, fetch):
    try:
        commits = json.loads(fetch(api + "/commits?per_page=1"))
        sha = commits[0]["sha"]
        if isinstance(sha,str) and re.fullmatch("[0-9a-f]{40}",sha):
            return sha
    except (httpx.HTTPError, OSError, KeyError, IndexError, TypeError, ValueError):
        pass
    # The public repository page also carries the commit whose tree it actually renders.
    soup = BeautifulSoup(fetch(site),"html.parser")
    for tag in soup.select('script[type="application/json"]'):
        if not tag.string or '"currentOid"' not in tag.string:
            continue
        try:
            payload=json.loads(tag.string).get("payload",{})
        except (ValueError,AttributeError):
            continue
        for block in (payload, payload.get("codeViewRepoRoute") or {}):
            sha = (block.get("refInfo") or {}).get("currentOid")
            if isinstance(sha,str) and re.fullmatch("[0-9a-f]{40}",sha):
                return sha
    return None


def _readme(api, sha, raw_root, fetch):
    try:
        doc = json.loads(fetch(api + "/readme?ref=" + sha))
        path = str(doc.get("path") or "")
        if path and not path.startswith("/") and ".." not in path.split("/"):
            contents = base64.b64decode(doc["content"]).decode("utf-8",errors="replace")
            if contents.strip():
                return path, contents
    except (httpx.HTTPError, KeyError, TypeError, ValueError, OSError):
        pass
    # The SHA keeps the fallback bound to the same revision.
    for name in ("README.md", "readme.md"):
        try:
            return name, fetch(raw_root+name).decode("utf-8","replace")
        except (httpx.HTTPError, OSError):
            continue
    raise ValueError("固定提交的 README 未取得")


def overview_only(item):
    return bool(item.get("overview_only") or re.search(
        r"exploit development|autonomous (?:offensive|red[- ]team)|offensive red[- ]team|exploit (?:kit|framework)|bughunter",
        str(item.get("url", "")) + " " + str(item.get("summary", "")), re.I))


def _github(out, fetch):
    item = out.item
    listing = out.listing()
    parsed = urlsplit(item["url"])
    repo = parsed.path.strip("/")
    if parsed.hostname != "github.com" or not REPO_NAME.fullmatch(repo):
        out.gap("榜单条目缺少可核对的 GitHub 仓库。")
        return
    site = "https://github.com/" + repo
    api = "https://api.github.com/repos/" + repo
    if overview_only(item):
        out.section(0,"项目公开定位",item.get("summary_zh") or item.get("summary"),[listing])
        out.extra["overview_only"]=True
        out.gap("该条目仅收录公开项目定位与榜单出处。")
        return
    sha = _default_commit(api, site, fetch)
    if not sha:
        out.gap("未解析到仓库的固定提交。",retry=True)
        return
    out.extra["commit"] = sha
    raw_root = f"https://raw.githubusercontent.com/{repo}/{sha}/"
    tree_url = f"{site}/tree/{sha}"
    blob = f"{site}/blob/{sha}/"
    try:
        path, contents = _readme(api, sha, raw_root, fetch)
        soup, body = _markdown_summary(contents)
        sid = out.add(0, path, blob+quote(path), body, version=sha,kind="repository_file")
        out.section(0,"仓库的用途与入口",body[:420],[sid])
        out.media_page(blob+quote(path),sid,0)
        section_target = None
        for header in soup.select("h2,h3,h4"):
            label = clean(header.get_text(" "))
            if re.search("architecture|design|components|overview|workflow|架构|原理|工作流|features",label,re.I):
                paragraphs = []
                for el in header.next_siblings:
                    if getattr(el,"name",None) in ("h1","h2","h3","h4"):
                        break
                    if getattr(el,"get_text",None):
                        paragraphs.append(el.get_text(" ",strip=True))
                excerpt = clean(" ".join(paragraphs))
                if excerpt:
                    ref=out.add(1, f"{path} · {label}", blob+quote(path), excerpt, version=sha, kind="repository_file")
                    out.section(1,label,excerpt[:450],[ref])
                    section_target = (label, excerpt, ref)
                    break
        base = raw_root + quote(path)
        for img in soup.select("img[src]"):
            label = clean(img.get("alt"))
            src = urljoin(base,img["src"])
            if label and re.search("screenshot|demo|architecture|workflow|overview|界面|演示|架构",label,re.I):
                out.visual(blob+quote(path),label,"说明工程文档中的界面或架构",label,sid,src)
        if section_target:
            label, excerpt, ref = section_target
            out.visual(blob+quote(path), label, "展示维护者对工程结构或工作流程的原文说明",
                       f"标题 {label} 及其下的说明或列表可读。正文开头为 {excerpt[:110]}",
                       ref, target_kind="section", role=1, caption=f"维护者在「{label}」中列出的工程说明")
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "").split("#")[0]
            if not re.match(r"^(?:\./)?(?:docs?|examples?)/[-\w./]+\.md$",href,re.I) or ".." in href.split("/"):
                continue
            example = str(PurePosixPath(path).parent / href)
            _, snippet = _markdown_summary(fetch(raw_root + quote(example)).decode("utf-8","replace"))
            ref=out.add(1,example,blob+quote(example),snippet,version=sha,kind="repository_file")
            out.section(1,"项目作者提供的示例",snippet[:360],[ref])
            out.media_page(blob+quote(example),ref,1)
            break
        if not out.tasks[1]["source_ids"]:
            # Observe the actual pinned root instead of guessing filenames from the language.
            entries=json.loads(fetch(api+"/contents?ref="+sha))
            if isinstance(entries,list):
                names=[clean(el.get("path")) for el in entries if isinstance(el,dict) and el.get("type") in ("file","dir")]
                if names:
                    text="该提交的仓库根目录包含："+"、".join(names[:30])+"。"
                    ref=out.add(1,"固定提交的文件目录",tree_url,text,version=sha,kind="repository_tree")
                    out.section(1,"工程目录",text,[ref])
    except (httpx.HTTPError, KeyError, TypeError, ValueError, OSError):
        out.gap("当前提交的 README 或其文档链接未完整读取。",retry=True)
    try:
        info = json.loads(fetch(api))
        license_info = info.get("license") or {}
        license_name = license_info.get("spdx_id") or license_info.get("name") or "仓库未标注"
        meta = f"GitHub 仓库元数据：主语言 {info.get('language') or '未标注'}；许可证 {license_name}；归档状态 {'已归档' if info.get('archived') else '未归档'}。"
        mid = out.add(2,"GitHub 仓库元数据",site,meta,kind="repository_metadata")
        out.section(2,"维护与许可证",meta,[mid])
        home = info.get("homepage")
        if public_url(home):
            sid = out.add(0,"维护者登记的项目主页",home,f"维护者在 {site} 的项目主页字段登记了 {home}。",kind="repository_homepage")
            out.media_page(home,sid,0)
            out.media_pages.sort(key=lambda p: p["url"] != home)
    except (httpx.HTTPError, KeyError, ValueError, OSError):
        out.gap("仓库元数据未取得。",retry=True)
    try:
        raw = fetch(site + "/releases.atom")
        if b"<!ENTITY" in raw.upper() or b"<!DOCTYPE" in raw.upper():
            raise ValueError("无效发布记录")
        entries = ElementTree.fromstring(raw).findall("{*}entry")
        if entries:
            entry=entries[0]
            link=next((el.get("href") for el in entry.findall("{*}link") if el.get("href","").startswith(site+"/releases/")),None)
            title=clean(entry.findtext("{*}title")); _, notes = _markdown_summary(entry.findtext("{*}content") or "")
            rid=out.add(2,"官方发布 · "+title,link, title+" "+notes,version=entry.findtext("{*}updated"),kind="release")
            out.section(2,"最近一次公开发布",title+" "+notes[:300],[rid])
        else:
            out.gap("项目尚无可读取的正式发布记录。")
    except (httpx.HTTPError, ValueError, OSError, ElementTree.ParseError):
        out.gap("本轮未取得官方发布说明。",retry=True)
    try:
        issues=json.loads(fetch(api+"/issues?state=open&per_page=3"))
        for issue in issues if isinstance(issues,list) else ():
            if not isinstance(issue,dict) or issue.get("pull_request") or not str(issue.get("html_url","")).startswith(site+"/issues/"):
                continue
            text=clean(issue.get("title"))
            if text:
                rid=out.add(2, "公开 Issue · "+str(issue.get("number")), issue["html_url"], text,
                            version=issue.get("updated_at"),kind="community_issue")
                out.section(2,"一条待处理的社区问题",text,[rid])
                break
    except (httpx.HTTPError,ValueError,OSError):
        out.gap("未取得可核对的社区 Issue 样本。")
    if listing and not out.sections:
        out.section(0,"仓库公开描述",item.get("summary"),[listing])


def _paper(out, fetch):
    item = out.item
    abstract = out.add(0, item["title"], item["url"], item.get("content") or item.get("summary"),
                       version=item.get("published_at"), kind="abstract")
    out.section(0,"作者摘要所述的研究问题",item.get("summary_zh") or item.get("content") or item.get("summary"), [abstract])
    arxiv = re.fullmatch(r"/abs/(\d{4}\.\d{4,5}(?:v\d+)?)",urlsplit(item["url"]).path)
    if not arxiv or urlsplit(item["url"]).hostname != "arxiv.org":
        out.gap("当前来源没有可核对的 arXiv 论文编号。")
        return
    url="https://arxiv.org/html/"+arxiv[1]
    try:
        soup=BeautifulSoup(fetch(url),"html.parser")
        main=soup.select_one("article.ltx_document, article, main")
        if not main:
            raise ValueError("正文不可读")
        # LaTeXML includes both presentation MathML and a text alternative. Keep the formula once.
        for math in main.select("math[alttext]"):
            math.replace_with(" " + math["alttext"] + " ")
        chapters = []
        for node in main.select("section"):
            heading = node.find(re.compile("^h[1-6]$"), recursive=False)
            if heading:
                chapters.append((node, clean(heading.get_text(" "))))
        assignments = (
            (1, "method|approach|algorithm|formulation|framework|theor|model|preliminar"),
            (2, "experiment|evaluation|empirical|ablation|simulation"),
        )
        for role, pattern in assignments:
            matches = [(sec, title) for sec, title in chapters if re.search(pattern,title,re.I)]
            if role == 2 and not matches:
                matches = [(sec,title) for sec,title in chapters
                           if re.search("results?|performance|analysis|theorem|bound|proof",title,re.I)]
            for sec,title in matches:
                paragraphs = [clean(p.get_text(" ",strip=True)) for p in sec.select("p")]
                substantial = [p for p in paragraphs if len(p) >= 25]
                if not substantial:
                    continue
                # Sample the setup and conclusion, preserving both when experiments live in an appendix.
                chosen = list(dict.fromkeys(substantial[:2] + substantial[-2:])) if role == 2 else substantial[:4]
                excerpt = clean(" ".join(s[:700] for s in chosen))
                if len(excerpt) < 65:
                    continue
                link = url + ("#" + quote(sec["id"]) if sec.get("id") else "")
                sid = out.add(role,title,link,excerpt,kind="paper_section")
                out.section(role,title,excerpt[:480],[sid])
                out.media_page(url,sid,role)
                break
        theorem = main.select_one(".ltx_theorem_theorem[id], .ltx_theorem_proposition[id]")
        if theorem:
            formal = main.select_one(".ltx_theorem_theorem[id]") or theorem
            label = formal.select_one(".ltx_title") or formal.find(re.compile("^h[1-6]$"))
            theorem_title = clean(label.get_text(" ")) if label else "正文定理"
            text = clean(formal.get_text(" ",strip=True))
            sid = out.add(2,theorem_title,url+"#"+quote(formal["id"]),text,kind="paper_theorem")
            out.section(2,theorem_title,text[:550],[sid])
        base = soup.select_one("base[href]")
        media_base = urljoin(url,base["href"]) if base else url
        examined = {"table":0,"image":0}
        for fig in main.select("figure[id]"):
            cap = fig.select_one("figcaption")
            image = fig.select_one("img[src]")
            table = fig.select_one("table")
            kind = "table" if table and not image else "image" if image else None
            if not cap or not kind or examined[kind] >= (1 if kind=="table" else 3):
                continue
            caption = clean(cap.get_text(" "))
            if len(caption) < 10:
                continue
            examined[kind] += 1
            link = url+"#"+quote(fig["id"])
            sid = out.add(2,"原论文图表",link,caption,kind="figure_caption")
            if kind == "table":
                rows = []
                for tr in table.select("tr"):
                    cells = tr.find_all(["th","td"],recursive=False)
                    if cells:
                        rows.append(" | ".join(clean(c.get_text(" ",strip=True)) for c in cells))
                if rows:
                    notes = [clean(n.get_text(" ",strip=True)) for n in fig.select(".ltx_note_content, ul li, ol li")
                             if n.find_parent("table") is None]
                    detail = "\n".join(dict.fromkeys(rows[:3]+rows[-4:]+notes[:5]))
                    out.add(2,"原论文表格行与列",link,detail,kind="paper_table")
            picture = urljoin(media_base,image["src"]) if image else ""
            out.visual(link,caption[:150],"展示作者在原论文中引用的图表",caption[:240],sid,picture,
                       role=2,target_kind="table" if kind=="table" else "media", caption="论文原图表 · "+caption)
            if public_url(picture):
                out.figures.append({"url":picture,"caption":caption,"source_url":link,"status":"source_figure"})
            if sum(examined.values())==4:
                break
        if not out.tasks[1]["source_ids"] or not out.tasks[2]["source_ids"]:
            out.gap("未定位到可核实的方法或结果段落，缺失部分保留为待查。")
    except (httpx.HTTPError, OSError, ValueError):
        out.gap("本轮只取得作者摘要，全文方法、数值和图表待核。",retry=True)
