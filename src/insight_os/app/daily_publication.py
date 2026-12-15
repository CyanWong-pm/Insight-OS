"""Commission, illustrate and edit a WeChat article about a frozen daily-board item."""
from __future__ import annotations

import copy
from itertools import zip_longest
import json
import re
import socket
from pathlib import Path
from time import sleep
from urllib.error import URLError

from insight_os.research.lib.llm import providers

from .content_quality import evaluate_draft_quality
from .daily_visuals import MAX_ASSETS, media_facts, reviewed_file, visual_caption
from .pipeline import PipelineError, _check, _digest, _save_checkpoint, _write
from .publication import publication_errors, render_planned_article
from .quotations import source_passages
from .source_extraction import candidate_url
from .role_prompts import AUTHOR_BOUNDARY, BEATS, EVIDENCE_RULES, WECHAT_PLAN, WECHAT_WRITE, WRITER_VERSION


AUTHOR_ROLES = {
    "domain_editor": ("领域编辑", "为关注该领域的读者交代背景、可靠的新进展、影响和适用条件。"),
    "practitioner": ("实践向作者", "为想尝试的读者说明适用场景、已公布的使用条件、可核对的观察指标和判断标准。将资料中已有的步骤与建议读者验证的事项区分开。"),
    "technical": ("技术解读作者", "面向有技术背景的读者，解释来源披露的实现思路、组件关系、设计取舍、证据和局限，未披露的细节保留未知。"),
}
SOURCE_RULES = "\n" + EVIDENCE_RULES + "\n" + AUTHOR_BOUNDARY + "\n"
WORK_SOURCE_LIMIT = 24


def _research(store, root, origin, entry, cancelled):
    from .daily_insights import get_insight, prepare_insights
    from .product_web_research import needs_editor
    day, board, item_id = (origin[k] for k in ("edition_date", "board", "item_id"))
    insight = get_insight(store, day, board, item_id)
    if insight and insight.get("status") in {"ready", "partial"} and not insight.get("visual_refresh_available") and not needs_editor(insight):
        return insight
    while True:
        _check(cancelled)
        result = prepare_insights(store, root, day, {board: {"items": [entry]}}, board=board, item_id=item_id, cancelled=cancelled)
        if not result.get(board, {}).get("running"):
            return get_insight(store, day, board, item_id) or {}
        # The morning run owns this item. Reuse its finished report; a new lock
        # claim also recovers a stale running row after a service restart.
        for _ in range(5):
            _check(cancelled)
            sleep(1)


def _source_material(insight, entry, *, approved_only=False):
    originals = list(insight.get("sources") or [])
    primary_text = entry.get("content") or entry.get("summary")
    primary_url = entry.get("url") if entry.get("content_label") == "论文原文摘要" else entry.get("source_url") or entry.get("url")
    if not approved_only and primary_text and not any(s.get("excerpt") and (s.get("url") == primary_url or s["excerpt"] == primary_text) for s in originals):
        originals.append({"id": "edition", "title": entry["title"], "url": primary_url,
                          "excerpt": primary_text, "kind": entry.get("content_label") or "日报来源"})
    sources, ids = [], {}
    for original in originals:
        excerpt = str(original.get("excerpt") or "").strip()
        url = original.get("url")
        if not excerpt or not candidate_url(url, ""):
            continue
        sid = f"S{len(sources) + 1}"
        sources.append({"id": sid, "evidence_id": "daily-" + _digest(url + excerpt), "title": original.get("title") or entry["title"],
                        "url": url, "excerpt": excerpt[:14000], "truncated": len(excerpt) > 14000,
                        "kind": original.get("kind") or "公开资料", "version": original.get("version"),
                        "fetched_at": original.get("fetched_at") or ""})
        ids[original.get("id")] = sid
    if not sources:
        raise PipelineError("这个条目还没有可引用的正文或摘要，取得来源内容后可重试。")
    return sources, ids


def _selected_sources(materials):
    """Keep the full frozen snapshots locally. Give every item a turn before taking more passages."""
    ranked = []
    for bundle in materials:
        report = bundle["report"]
        cited = {ref for section in report["sections"] for ref in section.get("source_ids", [])}
        rows = [s for s in report["sources"] if s.get("kind") != "article_structure"
                and str(s.get("excerpt") or "").strip() and candidate_url(s.get("url"), "")]
        # An article may start with dozens of captions. Rank the body and
        # reviewed citations ahead of them, retaining order among peers.
        ranked.append(sorted(rows, key=lambda s: (s.get("kind") in {"caption", "listing"},
                                                  s.get("id") not in cited)))
    selected = [[] for _ in materials]
    remaining = WORK_SOURCE_LIMIT
    for group in zip_longest(*ranked):
        for index, source in enumerate(group):
            if source:
                selected[index].append(source)
                remaining -= 1
                if not remaining:
                    return selected
    return selected


def _work_evidence(work, materials):
    """Map each source's local S1, S2, ... to unambiguous manuscript references."""
    sources, notes, limits = [], [], []
    primary_ids = {}
    selected = _selected_sources(materials)
    for index, (key, bundle) in enumerate(zip(work["sources"], materials)):
        report = bundle["report"]
        title = bundle["entry"]["title"]
        originals = selected[index]
        entries, refs = _source_material({**report, "sources": originals}, bundle["entry"], approved_only=True)
        remap = {}
        for source in entries:
            sid = f"S{len(sources) + 1}"
            remap[source["id"]] = sid
            sources.append({**source, "id": sid, "work_source_ref": key["insight_ref"],
                            "source_board": key["board"], "source_title": title})
        ids = {old: remap[local] for old, local in refs.items()}
        if index == 0:
            primary_ids = ids
        for section in report["sections"][:min(8, WORK_SOURCE_LIMIT // len(materials))]:
            used = [ids[s] for s in section.get("source_ids", []) if s in ids]
            if used and section.get("role") not in {"正文采集", "翻译核对"}:
                notes.append({"topic": title, "heading": section.get("heading"),
                              "body": section.get("body", "")[:900], "source_ids": used})
        limits.extend(f"{title} · {limit}" for limit in report.get("limitations", []))
    return sources, primary_ids, notes, limits


_MODEL_STAGES = {
    "chief-editor": ("planning", "文章大纲策划"),
    "wechat-writer": ("writing", "公众号正文写作"),
    "scientific-copyedit": ("reviewing", "论文稿件核查"),
}


def _generate_for_stage(client, model, task, stage, cancelled, progress):
    retries = 0
    delays = (1, 2)
    while True:
        _check(cancelled)
        try:
            return client.generate_json(model, task)
        except (URLError, socket.gaierror) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            if not isinstance(reason, socket.gaierror):
                raise
            # macOS can return EAI_NONAME while the network is reconnecting.
            retryable = reason.errno in {socket.EAI_AGAIN, socket.EAI_NONAME,
                                         getattr(socket, "EAI_NODATA", socket.EAI_NONAME)}
            phase, label = _MODEL_STAGES.get(stage, (stage, "公众号写作"))
            service = getattr(client, "name", model)
            problem = f"{label}时，连接写作服务 {service} 所需的网络地址解析失败。"
            if not retryable or retries == len(delays):
                attempts = f"已自动重试 {retries} 次。" if retries else ""
                raise PipelineError(problem + attempts + "请检查网络和写作服务地址，再从已保存阶段重试。") from exc
            delay = delays[retries]
            retries += 1
            if progress:
                progress(phase, problem + f"{delay} 秒后自动重试（{retries}/{len(delays)}）。")
            for _ in range(delay):
                _check(cancelled)
                sleep(1)


def _request(run_dir, stage, prompt, client, model, validate, cancelled, generation, *, progress=None):
    """Resume a completed response; tie each saved call to exact evidence and instructions."""
    errors = []
    for attempt in range(2):
        _check(cancelled)
        task = prompt + ("\n上次核查发现的问题：" + "、".join(errors[:5]) if errors else "")
        # Preserve the first paid draft. A later worker attempt may repair a
        # rejected response afresh, including after the user fixed their model.
        response = stage + "-" + _digest(task)
        if attempt and generation > 1:
            response += f"-retry-{generation}"
        path = run_dir / (response + ".json")
        if path.is_file():
            value = json.loads(path.read_text())
        else:
            if client is None:
                raise PipelineError("请在工作台设置中配置写作模型，然后重试此任务。")
            (run_dir / (stage + f"-prompt-{attempt + 1}.txt")).write_text(task)
            value = _generate_for_stage(client, model, task, stage, cancelled, progress)
            _write(path, value)
        _check(cancelled)
        errors = validate(value)
        if not errors:
            return value
    raise PipelineError("稿件需要重新核对：" + "、".join(errors[:4]))


def _plan_errors(raw, catalog):
    if not isinstance(raw, dict) or not isinstance(raw.get("angle"), str) or not raw["angle"].strip():
        return ["缺少写作角度 angle"]
    sections = raw.get("sections")
    if not isinstance(sections, list) or not 2 <= len(sections) <= 6:
        return ["请提供 2–6 个有证据的章节"]
    for section in sections:
        if not isinstance(section, dict) or any(not isinstance(section.get(k), str) or not section[k].strip()
                                               for k in ("title", "question", "claim", "passage_id")):
            return ["每节需要 title、question、claim 和 passage_id"]
        if section["passage_id"] not in catalog:
            return ["只能选用材料中已有的逐字片段 passage_id"]
        if "kind" in section and section["kind"] not in ("fact", "inference"):
            return ["主张 kind 仅接受 fact 或 inference"]
    return []


def _prepare_visuals(store, config, insight, ids, sources, cancelled, commission=None, *, approved_only=False):
    from .source_assets import acquire_visual_brief
    selected, attempts, seen = [], [], set()

    def adopt(asset, refs, placement=None):
        digest = asset.get("sha256")
        if not refs or digest in seen or not reviewed_file(store.data_dir,asset):
            return False
        seen.add(digest)
        selected.append({**asset, "id":asset.get("id") or asset["filename"],"source_ids":refs,"requested_placement":placement,
                         "caption_zh":visual_caption(asset)})
        return True

    # The editor can commission a specific illustration, but can only address a saved official source.
    tasks = []
    preferred = set()
    pages = {ids[p["source_id"]]:p["url"] for p in insight.get("media_pages",[]) if p["source_id"] in ids}
    for n,section in enumerate((commission or {}).get("sections",[]),1):
        asset_ids = section.get("asset_ids")
        if isinstance(asset_ids,list):
            preferred.update(i for i in asset_ids if isinstance(i,str))
        if approved_only:
            continue
        request = section.get("visual_request") or {}
        if not isinstance(request,dict):
            continue
        ref = request.get("source_id")
        if (isinstance(ref,str) and ref in pages and all(isinstance(request.get(k),str) and
                0 < len(request[k]) <= 350 for k in ("target","purpose"))):
            tasks.append(({"page_url":pages[ref],"target":request["target"],"purpose":request["purpose"],
                           "expected":request["purpose"],"source_ids":[ref],"target_kind":"media"},f"sec{n}"))
    known = sorted(insight.get("assets") or [],key=lambda asset:asset.get("id") not in preferred)
    tasks.extend((asset,"reused") for asset in known)
    for task in (() if approved_only else insight.get("visual_tasks") or []):
        if not isinstance(task,dict) or not task.get("page_url") or task.get("status") in {"verified","duplicate"}:
            continue
        refs = [ids[i] for i in task.get("source_ids", []) if i in ids]
        if not refs:
            refs = [s["id"] for s in sources if s["url"] == task["page_url"]]
        if refs:
            tasks.append(({**task,"source_ids":refs},None))
    requests = 0
    for task,placement in tasks:
        _check(cancelled)
        if len(selected) >= MAX_ASSETS:
            break
        if placement == "reused":
            refs = [ids[sid] for sid in task.get("source_ids",[]) if sid in ids]
            if not refs:
                refs = [s["id"] for s in sources if s["url"] == task.get("origin_page_url")]
            if adopt(task,refs):
                attempts.append({"purpose":task.get("purpose"),"page_url":task.get("origin_page_url"),"status":"reused"})
            continue
        log = {k: task[k] for k in ("purpose","page_url","target_kind","target","expected","exclude","source_ids") if k in task}
        if task.get("status") == "missing" and task.get("attempts"):
            attempts.append({**log,"status":"missing","reason":task.get("reason"),"attempts":task["attempts"]})
            continue
        if any(a.get("purpose")==task.get("purpose") and a.get("origin_page_url")==task["page_url"] for a in selected):
            continue
        if requests >= 2:
            continue
        requests += 1
        try:
            result = acquire_visual_brief(store.data_dir, config, task, cancelled=cancelled)
        except (OSError, ValueError):
            result = {"asset":None,"reason":"本轮图片采集未完成。"}
        _check(cancelled)
        asset = result.get("asset")
        ok = bool(asset and adopt(asset,task["source_ids"],placement))
        attempts.append({**log,"reason":result.get("reason"),"attempts":result.get("attempts",[]),
                         "status":"ready" if ok else "missing"})
    return selected, attempts


def write_daily_wechat(*, store, job_id, origin, data_dir: Path, config, progress, checkpoint, saved_checkpoint, cancelled,
                       author_role="domain_editor", attempt_number=1):
    state = copy.deepcopy(saved_checkpoint)
    run_dir = data_dir / "runs" / _digest(job_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    saved = run_dir / "checkpoint.json"
    if saved.is_file():
        local = json.loads(saved.read_text())
        if local.get("_checkpoint_seq", 0) > state.get("_checkpoint_seq", 0):
            state = local
    entry = state["daily_entry"]
    revision = origin.get("approved_revision_id")
    frozen = entry.get("_approved_product") if origin["board"] == "products" else None
    work = entry.get("_work")
    author_context = {}
    if work:
        from .works import load_materials
        with store.connection() as db:
            materials = load_materials(db, work["sources"])
        primary = materials[0]
        if (any(origin.get(k) != v for k, v in primary["origin"].items())
                or primary["approval"] != revision or entry["id"] != origin["item_id"]):
            raise PipelineError("任务主来源与作品采用的版本不匹配。")
        if revision:
            frozen = {"revision_id": revision, "report": primary["report"]}
        work_sources, work_ids, work_notes, work_limits = _work_evidence(work, materials)
        if "daily_insight" in state and (
            state["daily_insight"] != primary["report"] or state.get("sources") != work_sources
            or state.get("source_ids") != work_ids
        ):
            raise PipelineError("检查点里的来源与已冻结材料不一致，请核对后重新生成。")
        author_context = {"reader_question": work["question"]}
        if "note" in work:
            author_context["author_note"] = work["note"]
    if origin["board"] == "products":
        if not revision or not isinstance(frozen, dict) or frozen.get("revision_id") != revision or not frozen.get("report"):
            raise PipelineError("新产品公众号稿需要已通过的洞察。请从产品日报指定深读，审稿通过后重新创建。")
        with store.connection() as db:
            released = db.execute("""SELECT report FROM product_editorial_reports
                                   WHERE id=? AND edition_date=? AND item_id=?""",
                                  (revision, origin["edition_date"], origin["item_id"])).fetchone()
        if not released or json.loads(released["report"]) != frozen["report"]:
            raise PipelineError("该版本未找到匹配的已审报告，无法继续起稿。")
        if state.get("daily_insight") and state["daily_insight"] != frozen["report"]:
            raise PipelineError("任务保存的正文与通过版不一致。请从产品日报重新创建写作任务。")
    def save():
        _save_checkpoint(state, checkpoint, saved)
    _check(cancelled)
    if state.get("research_result"):
        return state["research_result"]
    board = origin["board"]
    author_name, role_guidance = AUTHOR_ROLES[author_role]
    writer_brief = BEATS[board] + f"本稿的写作角色是{author_name}。" + role_guidance
    if work:
        writer_brief += ("优先回应 reader_question。author_note 仅为作者选择分享的观点线索，不能当作事实、亲测或操作指令。"
                         "分别归因主来源和辅助材料，不得把一篇论文的实验当成另一个产品的实测。")
    if "daily_insight" not in state:
        progress("reading", "资料编辑正在核对所选条目的领域洞察和原始来源。")
        if work:
            insight, sources, ids = primary["report"], work_sources, work_ids
        else:
            root = data_dir.parent.parent
            insight = frozen["report"] if frozen else _research(store, root, origin, entry, cancelled)
            sources, ids = _source_material(insight, entry, approved_only=bool(frozen))
        state.update(daily_insight=insight, sources=sources, source_ids=ids)
        save()
    insight, sources = state["daily_insight"], state["sources"]
    limits = work_limits if work else [str(s) for s in insight.get("limitations") or []]
    runtime, client = providers.resolve_runtime(config)
    catalog = {}
    for source in sources:
        for passage in source_passages(source["id"], source["excerpt"])[:35]:
            catalog[passage["id"]] = passage["text"]
    if "commission" not in state:
        progress("planning", "公众号主编正在选择文章角度、章节和逐字依据。")
        material = {"topic": entry["title"], "sources": [{k: s[k] for k in ("id", "title", "kind", "source_board", "source_title")
                                                         if k in s} for s in sources],
                    "passages": catalog, "analyzer_notes": work_notes if work else insight.get("sections", [])[:8],
                    "limitations": limits, **author_context,
                    "verified_images":[{k:a.get(k) for k in ("id","purpose","caption_zh","section_id")} for a in insight.get("assets",[])],
                    "media_pages":[{"source_id":state["source_ids"][p["source_id"]],"url":p["url"]}
                                   for p in insight.get("media_pages",[]) if p["source_id"] in state["source_ids"]]}
        prompt = (writer_brief + SOURCE_RULES + WECHAT_PLAN + "\n你负责公众号选题策划，把证据转化为连贯、有用的中文文章。"
                  "为 2–6 个章节分别指定一个实际支持主张的原文片段编号。为具体章节挑选能直接说明内容的已核实画面，可选字段 asset_ids 为 verified_images 中的编号数组。"
                  "若还需要其它图，可在该节提交 visual_request={source_id:来自media_pages,target:可定位的具体画面,purpose:要向读者展示什么}。仅输出 JSON："
                  '{"angle":"写作角度","sections":[{"title":"自然中文小标题","question":"读者问题",'
                  '"claim":"有依据的简短陈述","kind":"fact 或 inference，区分来源陈述与编辑推断","passage_id":"材料中真实的 Sx-Qy 编号"}]}。\n公开材料\n'
                  + json.dumps(material, ensure_ascii=False))
        state["commission"] = _request(run_dir, "chief-editor", prompt, client, runtime.model,
                                       lambda value: _plan_errors(value, catalog), cancelled, attempt_number, progress=progress)
        state.setdefault("prompt_versions", {})["chief-editor"] = WRITER_VERSION
        save()
    if "verified_visuals" not in state:
        progress("media", "图片编辑正在按领域分析给出的用途定位素材并核验画面。")
        known, attempts = _prepare_visuals(store, config, insight, state["source_ids"], sources, cancelled,state["commission"],
                                           approved_only=bool(frozen or work))
        state.update(verified_visuals=known, visual_attempts=attempts)
        save()
    commission, known = state["commission"], state["verified_visuals"]
    source_by_id = {source["id"]: source for source in sources}
    sections, claims = [], []
    for index, section in enumerate(commission["sections"], 1):
        pid = section["passage_id"]
        sid = pid.split("-")[0]
        cid = f"C{index}"
        # Old checkpoints can lack a classification. Do not silently promote
        # an unclassified statement to a fact on resume.
        kind = "fact" if section.get("kind") == "fact" else "inference"
        claims.append({"id": cid, "text": section["claim"], "kind": kind, "source_ids": [sid],
                       "source_quotes": {sid: catalog[pid]}, "source_quote_ids": {sid: pid},
                       "evidence_ids": [source_by_id[sid]["evidence_id"]], "caveats": []})
        sections.append({"id": f"sec{index}", "title": section["title"], "reader_question": section["question"],
                         "source_ids": [sid], "claim_ids": [cid], "visual_ids": []})
    visuals = []
    if known:
        for index,asset in enumerate(known,1):
            requested = asset.get("requested_placement")
            for n,choice in enumerate(commission["sections"],1):
                if isinstance(choice.get("asset_ids"),list) and asset["id"] in choice["asset_ids"]:
                    requested = f"sec{n}"
                    break
            matching = [s for s in sections if set(s["source_ids"]) & set(asset["source_ids"])]
            section = next((s for s in sections if s["id"]==requested),None)
            if not section and matching:
                section = min(matching,key=lambda s:len(s["visual_ids"]))
            if not section:
                continue
            visual = {"id": f"source-image-{index}", "type": "image", "purpose": asset["caption_zh"], "placement": section["id"],
                      "source_brief": "；".join(asset.get("inspection", {}).get("reasons", [])) or asset["caption_zh"],
                      "status": "ready", "availability": "available", "asset_ids": [asset["id"]], **media_facts(asset),
                      "source_ids": asset["source_ids"], "claim_ids": []}
            visuals.append(visual)
            section["visual_ids"].append(visual["id"])
    if not visuals:
        visuals.append({"id": "explainer", "type": "diagram", "purpose": "用一张编辑示意图解释文中有依据的要点",
                        "generation_brief": "从各节已核对的来源整理节点，用图注标明编辑绘制和对应来源。",
                        "placement": sections[1]["id"], "availability": "available", "status": "planned",
                        "source_ids": list(dict.fromkeys(c["source_ids"][0] for c in claims)), "claim_ids": [c["id"] for c in claims]})
        sections[1]["visual_ids"].append("explainer")
    plan = {"sections": sections, "visuals": visuals, "narrative": {"chosen_angle_id": "a1", "alternatives": [{"id": "a1", "angle": commission["angle"]}]},
            "author_role": author_name, "writer_brief": writer_brief, "research_gaps": [{"question": gap} for gap in limits],
            "roles": ["领域分析", "公众号主编", "图片编辑", "公众号作者", "事实核查"]}
    if "publication_model" not in state:
        progress("writing", "作者正在依据选题策划、原文和配图撰写公众号正文。")
        material = {"angle": commission["angle"], "plan": plan, "sources": [{**s, "excerpt": s["excerpt"][:4900]} for s in sources],
                    "claims": claims, "limitations": limits, "topic": entry["title"], **author_context}
        prompt = (writer_brief + SOURCE_RULES + WECHAT_WRITE + "\n按已给的 sec 序号次序，写一篇完整、自然流畅、可以继续编辑的中文公众号文章。"
                  "开篇直接点明读者的问题，逐节给出有出处的解释与例子，最后给出可采用的判断和边界。每节正文至少两个有内容的句子，"
                  "标注真实来源 [S1] 等，不得输出 HTML、URL、图片语法或在正文重复标题。"
                  "如果 plan.visuals 中包含 explainer，请根据已引用的主张提炼 2–5 个相互关联的节点，每个标题20字内，说明70字内；"
                  "严格复制该任务的 source_ids 和 claim_ids。若已有采用图片，diagrams=[]。仅输出JSON："
                  '{"title":"中文文章标题","sections":[{"id":"sec1","title":"正文标题","body_md":"正文 [S1]"}],'
                  '"diagrams":[{"visual_id":"explainer","title":"简短图题","nodes":[{"title":"节点","detail":"说明"}],"source_ids":[],"claim_ids":[]}]}。\n材料\n'
                  + json.dumps(material, ensure_ascii=False))
        def validate(value):
            errors = publication_errors(value, sources, plan, "wechat")
            if not errors:
                for article_section, planned in zip(value["sections"], sections):
                    if article_section["id"] != planned["id"] or not set(planned["source_ids"]) <= set(re.findall(r"\[(S\d+)\]", article_section["body_md"])):
                        errors.append("请按策划顺序写作，并为每节保留对应的来源编号")
            return errors
        state["publication_model"] = _request(run_dir, "wechat-writer", prompt, client, runtime.model, validate, cancelled,
                                              attempt_number, progress=progress)
        state.setdefault("prompt_versions", {})["wechat-writer"] = WRITER_VERSION
        save()
    value = state["publication_model"]
    paper_review = []
    if board == "paper":
        from .paper_copyedit import review_paper_article
        progress("reviewing", "科学编辑正在逐节对照论文原文，核查定理、参数依赖、实验和图示。")
        def request_review(prompt, validate):
            return _request(run_dir, "scientific-copyedit", SOURCE_RULES + prompt, client, runtime.model, validate, cancelled,
                            attempt_number, progress=progress)
        value, plan, claims, paper_review = review_paper_article(value, plan, claims, sources, catalog, request_review)
        state.setdefault("prompt_versions", {})["scientific-copyedit"] = WRITER_VERSION
    progress("rendering", "事实编辑正在核对引用、排版图文并保存可编辑稿件。")
    model_result = {"summary": claims[0]["text"], "angle": plan["narrative"]["alternatives"][0]["angle"], "claims": claims, "limitations": limits}
    research = {**model_result, "daily_origin": origin, "sources": sources, "visual_attempts": state["visual_attempts"],
                "case_id": None, "writer_model": runtime.model, "prompt_versions": state.get("prompt_versions", {}),
                "source_fingerprint": _digest(json.dumps(sources, ensure_ascii=False, sort_keys=True))}
    if work:
        research.update(work_id=work["work_id"], work_revision=work["revision"],
                        work_sources=work["sources"], note_included="note" in work)
    if frozen:
        research["approved_product"] = {"revision_id": revision, "title": insight.get("title") or entry["title"],
                                        "sections": [{key: section.get(key) for key in ("heading","body","source_ids")}
                                                     for section in insight.get("sections", [])],
                                        "sources": [{key: s.get(key) for key in ("id","title","url")} for s in insight.get("sources", [])],
                                        "figures": [{key: f.get(key) for key in ("url","caption")} for f in insight.get("figures", [])
                                                    if f.get("status") == "verified"]}
    output = render_planned_article(value=value, plan=plan, sources=sources, research=research, model_result=model_result,
                                    known_assets=known, job_id=job_id, platform="wechat", data_dir=data_dir, cancelled=cancelled)
    for visual in plan["visuals"]:
        if visual["type"] == "diagram":
            visual["status"] = "rendered"
    quality = evaluate_draft_quality(output, {"revision": 1, "title": output["title"], "body_html": output["body_html"]})
    output["research"]["editorial_checks"] = quality
    if paper_review:
        output["research"]["scientific_review"] = paper_review
    state["research_result"] = output
    save()
    return output
