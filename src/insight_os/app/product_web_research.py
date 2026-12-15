"""One bounded live search for a featured product. Only opened originals become evidence."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from .product_media import belongs_to_site, is_repository_url
from .quotations import source_passages
from .source_extraction import candidate_url
from .source_reader import SourceReadError


def _host(url):
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _words(text):
    return set(re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text.casefold()))


def _role(kind):
    return 1 if kind == "pricing" else 2 if kind == "community_post" else 0


def _product_schema(page, name):
    records = list((page.metadata or {}).get("jsonld", []))
    while records:
        record = records.pop()
        if not isinstance(record, dict):
            continue
        if isinstance(record.get("@graph"), list):
            records.extend(record["@graph"])
        product_url = candidate_url(record.get("url"), page.url) if record.get("url") else ""
        if (record.get("@type") in ("Product","SoftwareApplication","WebApplication") and
                _words(name) == _words(str(record.get("name") or "")) and
                product_url.rstrip("/") == page.url.rstrip("/")):
            return True
    return False


def _publisher_identity(name, page):
    """For a launch shortlink, corroborate a product identity on the publisher page."""
    host = _host(page.url)
    words = _words(name)
    label = host.split(".")[-2] if "." in host else ""
    brand = _words(label)
    for prefix in ("get", "use", "try"):
        if label.startswith(prefix) and len(label) > len(prefix) + 2:
            brand.add(label[len(prefix):])
    compact = re.sub(r"[^a-z0-9]", "", name.lower())
    if not ((words - {"ai", "app", "the", "tool"}) & brand or len(compact) >= 4 and compact in brand):
        return False
    title = page.title or ""
    if re.search(r"\b(review|reviewed|alternatives?|roundup|versus|comparisons?|compared|directory|interview|news)\b",
                 title + " " + urlsplit(page.url).path, re.I):
        return False
    meta = page.metadata or {}
    og = meta.get("opengraph") or {}
    if str(og.get("og:type", "")).lower() == "article" or re.search(
            r"/(?:posts?|reviews?|news|articles?|blog)(?:/|$)", urlsplit(page.url).path, re.I):
        return False
    tags = _words(title + " " + str(og.get("og:title") or ""))
    site_name = _words(str(og.get("og:site_name") or ""))
    identity_in_title = words and words <= tags
    identity_in_copy = words and words <= _words(page.excerpt[:350])
    if _product_schema(page, name):
        return True
    # Service actions or explicit publisher metadata distinguish a product page
    # from a mention of the same name in a similarly named publication.
    service_action = re.search(r"\b(get started|sign up|start free|free trial|book a demo|create an account|"
                               r"log in|install now|try for free|request a demo)\b|注册|开始使用|立即体验",
                               page.excerpt[:6000], re.I)
    signup_link = any(belongs_to_site(link, page.url) and re.search(
        r"/(?:sign-?up|register|onboarding|dashboard|start)(?:/|$)", urlsplit(link).path, re.I)
                      for link in page.links)
    publisher_label = bool(site_name and (site_name <= words or site_name <= brand))
    return bool((identity_in_title or publisher_label and identity_in_copy) and (service_action or signup_link))


def _classify(name, page, source_sites):
    url = candidate_url(page.url, "")
    host = _host(url)
    text = " ".join(page.excerpt.split())
    if not host or len(text) < 60:
        return None
    path = urlsplit(url).path.lower()
    words = _words(name)
    branded = bool(words and words <= _words(page.title + " " + text[:1200]))
    if host in {"news.ycombinator.com", "reddit.com", "old.reddit.com"}:
        if branded and (host == "news.ycombinator.com" and path == "/item" or "/comments/" in path):
            return "community_post"
        return None
    if host == "producthunt.com":
        return None
    sites = [u for u in source_sites if candidate_url(u, "") and _host(u) not in
             {"producthunt.com", "news.ycombinator.com", "reddit.com"}]
    known = any(belongs_to_site(url, u) for u in sites)
    # Sites shared by unrelated projects need an explicit product path scope.
    if host == "github.com":
        if not known or not is_repository_url(url):
            return None
        return "community_post" if re.search(r"/(?:issues|discussions)/\d+", path) else "repository"
    if not known:
        if not _publisher_identity(name, page):
            return None
    if re.search(r"(?:^|/)pric(?:e|ing)(?:[/.-]|$)", path):
        return "pricing"
    return "homepage" if path in {"", "/"} or _product_schema(page, name) else "docs"


def _name(candidate):
    value = str(candidate.get("name") or "").strip()
    return re.split(r",\s|\s[–—|]\s", value, maxsplit=1)[0][:160] or value[:160]


def _excerpt(text):
    text = text.strip()
    if len(text) <= 2600:
        return text
    # Product pages often open with the workflow and put pricing and conditions
    # below long sample tables. Keep both ends as individually verifiable text.
    head, tail = text[:1200], text[-1370:]
    if "\n" in head:
        head = head.rsplit("\n", 1)[0]
    if "\n" in tail:
        tail = tail.split("\n", 1)[1]
    return head.rstrip() + "\n[…]\n" + tail.lstrip()


def collect(candidate, sources, *, search, read, cancelled=lambda: False):
    name = _name(candidate)
    canonical = candidate.get("website_resolution") or {}
    sites = [candidate.get("website") or "", canonical.get("canonical_url") if canonical.get("status") == "resolved" else "",
             *(s["url"] for s in sources if s.get("url") and s.get("kind") in
              {"homepage", "repository", "docs", "pricing"})]
    tagline = " ".join(str(candidate.get("tagline") or "").split())[:150]
    known = next((u for u in sites if candidate_url(u, "") and _host(u) not in
                  {"producthunt.com", "news.ycombinator.com", "reddit.com"}), "")
    query = f'"{name}" {tagline} official product website, workflow, documentation, pricing or firsthand user discussion'
    if known:
        query += " " + _host(known)
    try:
        data = search(query, purpose="产品深读。优先产品方官网功能、文档和定价原文，其次是提到该产品的原始用户讨论。", limit=3)
    except (OSError, RuntimeError, ValueError) as exc:
        data = {"status": "failed", "error": f"实时搜索未完成（{type(exc).__name__}）"}
    out = {"provider": "codex_live", "status": data["status"], "query": query,
           "searched_at": data.get("searched_at") or datetime.now(timezone.utc).isoformat(),
           "error": data.get("error") or "", "search_count": data.get("search_count", 0), "results": [], "attempts": []}
    if data["status"] != "ok":
        return out
    known_urls = {s.get("url", "").rstrip("/") for s in sources if len(s.get("excerpt") or "") >= 60}
    product_links = set()
    hits = data.get("results", [])[:3]
    # Read the product page before pricing even if the latter ranked first, so
    # a publisher's own outgoing link can establish scope on a multi-product site.
    def read_order(hit):
        url = candidate_url(hit.get("url"), "")
        if _host(url) == "producthunt.com":
            return 2
        return int(bool(re.search(r"/pric(?:e|ing)(?:[/?#.-]|$)", url, re.I)))
    hits = sorted(hits, key=read_order)
    for hit in hits:
        if cancelled() or len(out["results"]) >= 2:
            break
        url = candidate_url(hit.get("url"), "")
        if not url or any(a["url"] == url for a in out["attempts"]):
            continue
        if url.rstrip("/") in known_urls:
            out["attempts"].append({"url": url, "status": "existing", "detail": "原文已在本次材料中"})
            continue
        try:
            page = read(url, kind="supplement", timeout=8)
            declared = candidate_url(candidate.get("website"), "")
            followed_launch = bool(declared and _host(declared) == "producthunt.com"
                                   and urlsplit(declared).path.startswith("/r/")
                                   and declared in page.redirects and _host(page.url) != "producthunt.com"
                                   and _words(name) <= _words(page.title + " " + page.excerpt[:600]))
            if followed_launch:
                sites.append(page.url)
            linked_by_product = url.rstrip("/") in product_links and belongs_to_site(page.url,url)
            kind = _classify(name, page, [*sites, page.url] if linked_by_product else sites)
        except (OSError, ValueError, RuntimeError, httpx.HTTPError) as exc:
            detail = str(exc)[:180] if isinstance(exc, SourceReadError) else f"原页读取失败（{type(exc).__name__}）"
            out["attempts"].append({"url": url, "status": "failed", "detail": detail})
            continue
        if not kind:
            out["attempts"].append({"url": url, "status": "unverified", "detail": "原文不足以确认产品身份、来源或有效正文"})
            continue
        if page.url.rstrip("/") in known_urls:
            out["attempts"].append({"url": url, "status": "existing", "detail": "跳转后为已有来源"})
            continue
        excerpt = _excerpt(page.excerpt)
        origin = ("发布记录的产品外链跳转" if followed_launch else "已核实产品页直接链接" if linked_by_product
                  else "原始讨论页" if kind == "community_post" else "已知产品网站" if
                  any(u and _host(u) not in {"producthunt.com","news.ycombinator.com","reddit.com"}
                      and belongs_to_site(page.url, u) for u in sites) else "官网结构化产品名称与原文网址匹配"
                  if _product_schema(page, name) else "页面产品身份与发布方自述")
        out["results"].append({"title": page.title or name, "url": page.url, "requested_url": url,
                               "excerpt": excerpt, "kind": kind, "fetched_at": page.fetched_at, "identity": origin})
        out["attempts"].append({"url": url, "status": "verified", "detail": "已打开并核对原文"})
        known_urls.add(page.url.rstrip("/"))
        if kind == "homepage":
            product_links.update(link.rstrip("/") for link in page.links
                                 if candidate_url(link, "") and belongs_to_site(link, page.url))
    if not out["results"]:
        out["status"] = "failed" if any(a["status"] == "failed" for a in out["attempts"]) else "empty"
        out["error"] = "原页读取失败，未补入新证据。" if out["status"] == "failed" else "未找到可核验且尚未收录的原文。"
    return out


def add_to_daily(work, research):
    work.extra["web_research"] = research
    if any(s["kind"] == "homepage" for s in research["results"]):
        work.gaps[:] = [gap for gap in work.gaps if gap != "本次未能将发布记录对应到可核实的产品官网。"]
    for entry in research["results"]:
        source_id = work.add(_role(entry["kind"]), entry["title"], entry["url"], entry["excerpt"],
                             kind=entry["kind"], version=entry["fetched_at"])
        if entry["kind"] in {"homepage", "docs"}:
            work.media_page(entry["url"], source_id, 0)
        # The editorial prompt can cite these sources; pinned product sections retain their revision.
        if source_id and not work.extra.get("product_revision_id"):
            work.section(_role(entry["kind"]), entry["title"], entry["excerpt"][:360], [source_id])
    return work


EDITOR_VERSION = "product-source-update-2"


def needs_editor(report):
    return (report.get("board") == "products" and bool((report.get("web_research") or {}).get("results"))
            and report.get("web_editor_version") != EDITOR_VERSION)


def prepare_editor(report):
    """Rebuild the daily edition against new originals while leaving the pinned revision intact."""
    results = (report.get("web_research") or {}).get("results") or []
    required = {}
    current = []
    for item in results:
        excerpt = " ".join(item["excerpt"].split())
        source = next((s for s in report["sources"] if s["url"] == item["url"] and s["excerpt"] == excerpt), None)
        if source is None:
            continue
        role = report["analyzers"][_role(item["kind"])]
        sid = source["id"]
        role["source_ids"] = list(dict.fromkeys([sid,*role["source_ids"]]))
        required[sid] = role["role"]
        heading = {"pricing":"当前收费与计费条件", "community_post":"用户讨论原文",
                   "repository":"项目维护者的说明"}.get(item["kind"],"官网披露的操作与功能")
        current.append({"heading":heading, "role":role["role"], "source_ids":[sid],
                        "body":f"{item['title']} 的原文节选：\n\n{excerpt[:650]}",
                        "citations":[{"source_id":sid,"quote":excerpt[:130]}]})
    if not required:
        return {}
    # Historical sections and their gaps described an earlier evidence set.
    # Reusing any as current prose would preserve obsolete claims even if editing fails.
    report["sections"] = current
    has_site = any(i["kind"] in {"docs","homepage"} for i in results)
    has_pricing = any(i["kind"] == "pricing" for i in results)
    report["limitations"][:] = [s for s in report["limitations"]
                                if not (has_site and any(k in s for k in ("官网不可达","官网返回 HTTP",
                                    "未能将发布记录对应到可核实的产品官网","官网无法读取","未取得官网")))
                                and not (has_pricing and re.search(r"(?:定价|价格|收费).{0,5}(?:未知|未披露|未取得|未公开)", s))]
    for role in report["analyzers"]:
        for key in ("finding", "citation", "analysis_state"):
            role.pop(key, None)
    return required


def _price_sentences(report, source, raw):
    lines = raw.splitlines()
    currency = {"$":"美元","€":"欧元","£":"英镑","¥":"元"}
    month = re.search(r"([$€£¥])([\d,]+(?:\.\d+)?)\s*(?:/|per)\s*month\b"
                      r"(?:\s+([\d,]+)\s+tokens\s+(?:a|per) month)?", raw, re.I)
    if not month:
        return "", []
    allowance = f"，含每月 {month[3]} tokens" if month[3] else ""
    sentence = f"官网列有每月 {month[2]} {currency[month[1]]}的方案{allowance}。"
    cites = [{"source_id":source["id"],"quote":" ".join(month[0].split())}]
    words = {word.rstrip("s") for word in _words(report["title"]) if len(word)>2}
    units = {"a person":"人","a request":"次请求","an image":"张图片","a query":"次查询","an email":"封邮件"}
    # A four-line price-table row (label, unit, tokens, list price). Only adopt
    # a row whose label also identifies this product, and whose table names tokens.
    if "tokens" in raw.lower():
        for label, unit, tokens, price in zip(lines,lines[1:],lines[2:],lines[3:]):
            if (not words.intersection(w.rstrip("s") for w in _words(label)) or unit not in units or
                    not re.fullmatch(r"[\d,]+",tokens) or not re.fullmatch(r"[$€£¥][\d,.]+",price)):
                continue
            quote = " ".join((label,unit,tokens,price))
            sentence += f" 价格表中的「{label}」按{units[unit]}计费，每{units[unit]} {tokens} tokens，标价 {price[1:]} {currency[price[0]]}。"
            cites.append({"source_id":source["id"],"quote":quote})
            break
    return sentence,cites


def finish_editor(report):
    """Use already quoted Chinese research if the editor omitted a new source."""
    results = (report.get("web_research") or {}).get("results") or []
    if not results:
        return
    for result in results:
        source = next((s for s in report["sources"] if s["url"] == result["url"] and
                       s["excerpt"] == " ".join(result["excerpt"].split())), None)
        if not source:
            continue
        sid = source["id"]
        section = next((s for s in report["sections"] if sid in s.get("source_ids",[])), None)
        if section is None:
            continue
        role = report["analyzers"][_role(result["kind"])]
        cite = role.get("citation") or {}
        is_excerpt = section["body"].startswith(result["title"] + " 的原文节选")
        if (is_excerpt and cite.get("source_id")==sid and cite.get("quote") and cite["quote"] in source["excerpt"]
                and re.search(r"[\u3400-\u9fff]",role.get("finding",""))):
            section.update(body=role["finding"],citations=[cite],source_ids=[sid])
        if result["kind"] == "pricing" and (is_excerpt or not re.search(r"\d[^。]{0,8}(?:美元|元|欧元|英镑)|[$¥€£]\d",section["body"])):
            sentence, prices = _price_sentences(report,source,result["excerpt"])
            if sentence:
                body = sentence if is_excerpt else section["body"] + "\n\n" + sentence
                section.update(body=body,citations=prices if is_excerpt else [*section.get("citations",[]),*prices])
    role_order = {task["role"]:i for i,task in enumerate(report["analyzers"])}
    report["sections"].sort(key=lambda section:role_order.get(section["role"],3))


def add_to_snapshot(material, research):
    material["web_research"] = research
    serial = max((int(s["id"][1:]) for s in material["sources"]), default=0)
    for entry in research["results"]:
        serial += 1
        sid = f"S{serial}"
        text = entry["excerpt"]
        kind = entry["kind"]
        material["sources"].append({"id": sid, "title": entry["title"], "kind": kind, "url": entry["url"],
                                    "requested_url": entry["requested_url"], "excerpt": text,
                                    "passages": source_passages(sid, text), "fetched_at": entry["fetched_at"],
                                    "source_date": None, "truncated": True, "redirects": [],
                                    "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
                                    "attribution": {"repository": "repository_record", "community_post": "unknown"}.get(kind, "official_statement")})
