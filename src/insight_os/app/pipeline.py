"""Actual Product Hunt collection and resumable, evidence-backed writing.

This module only writes local research artifacts. It never logs in to a
product, performs a feature trial, pays, publishes, or contacts a third party.
"""

from __future__ import annotations

import copy
import hashlib
import html as html_lib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import bleach
import markdown

from insight_os.app.prompts import research_prompt
from insight_os.app.product_brief import build_product_brief
from insight_os.app.insight_handoff import frozen_reading_inputs, article_source_map
from insight_os.app.quotations import bind_source_quotes
from insight_os.app.source_reader import ReadPage, SourceReadError, fetch_page, relevant_links
from insight_os.product_insight.service import ProductInsightService
from insight_os.product_insight.store import ProductInsightStore
from insight_os.research.lib.intl.producthunt import ProductHuntSource
from insight_os.research.lib.llm import providers
from insight_os.research.lib.schema import ResearchQuery


class PipelineError(RuntimeError):
    """An actionable, safe-to-display research error."""


class PipelineCancelled(PipelineError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise PipelineCancelled("任务已取消；已完成的公开资料会保留，可重试继续。")


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    temporary.replace(path)


def _text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:24]


def _canonical(url: str) -> str:
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower().removeprefix("www.")
        if not host or parts.scheme not in {"http", "https"} or parts.username or parts.password:
            return ""
        query = [(key, value) for key, value in parse_qsl(parts.query) if not key.lower().startswith("utm_") and key.lower() not in {"ref", "source", "via"}]
        return urlunsplit(("https", host, parts.path.rstrip("/"), urlencode(query), ""))
    except ValueError:
        return ""


def _safe_error(exc: Exception, operation: str, config: dict) -> str:
    # Provider exception bodies can contain request contents or credentials.
    # Keep only an HTTP status and exception class, never its response body.
    status = re.search(r"\bHTTP\s+(\d{3})\b", str(exc))
    if status and status.group(1) == "402":
        return "模型余额不足（HTTP 402），请补充额度或在设置更换模型配置后重试；已完成的资料读取会保留。"
    if status and status.group(1) in {"401", "403"}:
        return f"{operation}认证或访问被拒绝（HTTP {status.group(1)}），请检查设置中的密钥与模型权限后重试。"
    suffix = f"（HTTP {status.group(1)}）" if status else f"（{type(exc).__name__}）"
    return f"{operation}失败{suffix}。请检查连接、模型配置或额度后重试；已完成阶段会保留。"


def _save_checkpoint(state: dict, checkpoint: Callable[[dict], None], path: Path | None = None) -> None:
    state["_checkpoint_seq"] = int(state.get("_checkpoint_seq", 0)) + 1
    if path:
        _write(path, state)
    checkpoint(copy.deepcopy(state))


_AI = re.compile(r"\b(?:AI|LLMs?|GPT|artificial intelligence|machine learning|generative|copilot|chatbot)\b|人工智能|大模型|智能体", re.I)
_TASK = re.compile(r"\b(?:build|create|automate|write|coding|code|design|research|search|video|meeting|workflow|document|sales|customer|data|developer)\w*\b", re.I)


def collect_products(*, data_dir: Path, config: dict, progress: Callable[[str, str], None],
                     checkpoint: Callable[[dict], None], saved_checkpoint: dict,
                     cancelled: Callable[[], bool]) -> dict:
    from insight_os.app.discovery import collect_products as discover_products

    return discover_products(data_dir=data_dir, config=config, progress=progress,
        checkpoint=checkpoint, saved_checkpoint=saved_checkpoint, cancelled=cancelled)


def _recover_case(service: ProductInsightService, candidate: dict, job_id: str, state: dict) -> str:
    if state.get("case_id"):
        service.store.load_case(state["case_id"])
        return str(state["case_id"])
    marker = f"[app-job:{job_id}]"
    # The objective contains the stable job marker in the initial transaction,
    # so a process crash between case creation and checkpoint cannot duplicate it.
    found = next((case for case in service.store.list_cases() if marker in case.objective), None)
    if found:
        return found.id
    started = service.start_case(name=candidate["name"], url=state.get("resolved_website") or candidate.get("website") or candidate["url"],
        tagline=candidate.get("tagline", ""), category="AI product", source=candidate.get("source") or "manual",
        source_ref=candidate.get("url", ""), objective=f"研究 {candidate['name']} 的用户任务、公开主张、产品机制与边界，形成可核对的公众号草稿。{marker}",
        create_plan=True)
    return started["case"]["id"]


def _source_from_page(page: dict, source_id: str) -> dict:
    return {"id": source_id, **{key: page[key] for key in ("url", "title", "excerpt", "kind", "fetched_at")},
            "truncated": bool(page.get("truncated")), "redirects": page.get("redirects") or [],
            **({"source_date": page["source_date"]} if page.get("source_date") else {}),
            **({"attribution": page["attribution"]} if page.get("attribution") else {})}


def _citations(text: str) -> set[str]:
    return set(re.findall(r"\[(S\d+)\]", text))


_FIRSTHAND = re.compile(
    r"亲测|实测|(?:试用|体验|上手|测试)(?:后|过|了|中发现|发现|证明(?!力)|显示)|"
    r"经(?:过)?测试|(?:亲自|亲身).{0,8}(?:体验|试用|使用|测试)|"
    r"(?:经过|历经|通过(?!的)).{0,12}(?:体验|试用|测试)|"
    r"(?:一|两|二|三|半|\d+)(?:天|周|个月|小时)的?(?:体验|试用|测试)|"
    r"(?:我|我们|本人|笔者|作者)(?:已经|曾经|实际|亲自|亲身|自己|最近|确实|进行|完成|反复|曾|已|也|还|刚|直接|在.{1,6}中){0,4}(?:试用|体验|使用|用了|上手|测试)|"
    r"\b(?:I|we)\s+(?:(?:have|personally|actually)\s+)*(?:tested|tried|used)\b",
    re.I,
)
_FIRSTHAND_NOT_ASSERTED = re.compile(
    r"未|没有|未经|不曾|从未|不能|无法|不代表|不等于|不应|不是|并非|不含|不做|不涉及|不声称|不要|不得|禁止|"
    r"仍需|还需|需要|需\s*$|有待|尚待|等待|建议|应当|应该|可以|值得|计划|准备|如果|假如|若|是否|怎样|如何"
    r"|缺少|缺乏|暂无|尚无|(?:^|且|均|并|，|,)无|(?:^|均|并)非独立|而非(?:独立)?\s*$"
    r"|(?:^|[：:])非(?:作者|独立)?\s*$"
)


def _unsupported_firsthand(text: str, sources: list[dict]) -> bool:
    """Reject author experience invented from public reading, including headlines.

    A source's test claim is only exempt when explicitly attributed, cited and
    quoted verbatim. That exception cannot turn an unsupported paraphrase into
    an author's own experiment. Negatives and proposed future trials are useful
    scope statements and must remain available to the writer.
    """
    source_map = {source["id"]: source for source in sources}
    author_subject = r"我|我们|本人|笔者|作者|\b(?:I|we)\b"
    clause_end = r"[。！？.!?]?(?:[ \t]*\[S\d+\])*[ \t]*"
    for sentence in re.findall(r"[^。！？!?\n]+[。！？!?]?(?:[ \t]*\[S\d+\])*", text):
        cited = [source_map[sid] for sid in _citations(sentence) if sid in source_map]
        attributed = bool(re.search(r"(?:官网|文档|发布页|产品方|厂商|团队|来源).{0,6}(?:称|表示|宣称|报告|写明|显示|介绍)", sentence))
        supported_quotes = [quote.span(1) for quote in re.finditer(r'[“「"]([^”」"\n]+)[”」"]', sentence)
                            if any(quote.group(1) in source["excerpt"] for source in cited)]
        for part in re.finditer(r"[^，,；;]+", sentence):
            clause = part.group()
            for match in _FIRSTHAND.finditer(clause):
                prefix = re.split(r"但是|然而|不过|却|但", clause[:match.start()])[-1]
                suffix = clause[match.end():]
                if (match.group() == "试用后" and not re.search(author_subject, sentence, re.I)
                        and re.fullmatch(
                            r"(?:的)?(?:功能限制|免费额度|限制|额度|价格|收费(?:标准|规则|方式)?|(?:商业|付费|试用)?条款)"
                            r"(?:仍|尚|还)?(?:未说明|未公开|未披露|不明|未知|待核对|待确认)" + clause_end, suffix)):
                    # Unknown post-trial commercial terms describe a policy
                    # gap, not a completed trial by this article's author.
                    continue
                if (match.group() == "实测" and re.fullmatch(r"(?:效果|性能|质量|结论|判断)?(?:仍|尚)?待", prefix.strip())
                        and re.fullmatch(clause_end, suffix)):
                    # Keep a narrow pending-verification grammar; the word
                    # 待 elsewhere must not excuse an affirmative experience.
                    continue
                if (re.search(r"(?:只有|仅在|须在|要在)\s*$", prefix) and re.match(r"(?:之?后)?才", suffix)
                        and not re.search(r"我|我们|本人|笔者|作者|亲自|亲身|\b(?:I|we)\b", match.group(), re.I)):
                    # A conditional future verification is not a claim that
                    # the author already performed a trial.
                    continue
                waiting_author_assertion = (re.search(r"等待(?:期间|时|的时候)", prefix)
                    and (re.search(author_subject, match.group(), re.I)
                         or re.search(r"(?:" + author_subject + r")(?:已经|实际|亲自|亲身|刚刚|刚|曾经|曾|已)*$", prefix, re.I)))
                if (not waiting_author_assertion and _FIRSTHAND_NOT_ASSERTED.search(prefix)) or re.match(r"(?:仍|尚|还)?(?:未|不|有待|尚待|仍需|需要)", suffix):
                    continue
                if attributed and any(start <= part.start() + match.start() and part.start() + match.end() <= end
                                      for start, end in supported_quotes):
                    continue
                return True
    return False


def _validate_output(value: Any, sources: list[dict]) -> list[str]:
    if not isinstance(value, dict):
        return ["必须返回 JSON 对象"]
    errors: list[str] = []
    source_map = {source["id"]: source for source in sources}
    for key in ("title", "summary", "angle", "body_md"):
        if not isinstance(value.get(key), str) or not value[key].strip():
            errors.append(f"缺少非空字符串 {key}")
    if not isinstance(value.get("limitations"), list) or any(not isinstance(item, str) or not item.strip() for item in value.get("limitations", [])):
        errors.append("limitations 必须是字符串数组")
    body = str(value.get("body_md", ""))
    count = len(re.findall(r"[\u4e00-\u9fff]", body))
    if not 1000 <= count <= 1800:
        errors.append(f"body_md 当前 {count} 个汉字，必须为 1000–1800 个")
    combined = "\n".join(str(value.get(key, "")) for key in ("title", "summary", "angle", "body_md"))
    if re.search(r"<\s*/?\w|https?://|!\[", body):
        errors.append("正文不可含 HTML、URL 或图片，请使用正文与 [S1] 引用")
    unknown = _citations(combined) - source_map.keys()
    if unknown:
        errors.append("存在未提供的来源 ID：" + ",".join(sorted(unknown)))
    if not _citations(body):
        errors.append("正文没有来源引用")
    for paragraph_index, paragraph in enumerate(re.split(r"\n\s*\n", body), 1):
        if len(re.findall(r"[\u4e00-\u9fff]", paragraph)) >= 80 and not _citations(paragraph):
            errors.append(f"正文第 {paragraph_index} 段缺少来源引用；请按原文归因并附 [S1] 形式编号，不要给无依据的概括硬贴引用。待修段落：{paragraph[:100]}")
    authored_texts = [str(value.get(key, "")) for key in ("title", "summary", "angle", "body_md")]
    if isinstance(value.get("limitations"), list):
        authored_texts.extend(str(item) for item in value["limitations"])
    if isinstance(value.get("claims"), list):
        for claim in value["claims"]:
            if isinstance(claim, dict):
                authored_texts.append(str(claim.get("text", "")))
                if isinstance(claim.get("caveats"), list):
                    authored_texts.extend(str(item) for item in claim["caveats"])
    if any(_unsupported_firsthand(text, sources) for text in authored_texts):
        errors.append("不得声称作者亲测、试用或实际使用；这里只做了公开网页阅读")
    if any(re.search(r"\[D\d+(?:-Q\d+)?\]", text) for text in authored_texts):
        errors.append("D编号只用于发现底稿，文章与主张必须重新核对并引用本次研究S编号")
    claims = value.get("claims")
    if not isinstance(claims, list) or not 3 <= len(claims) <= 6:
        errors.append("claims 必须有 3–6 条")
        claims = []
    kinds: set[str] = set()
    quoted_passages: dict[str, set[str]] = {}
    for index, claim in enumerate(claims):
        if not isinstance(claim, dict):
            errors.append(f"claim {index + 1} 无效")
            continue
        kind = str(claim.get("kind") or "")
        if kind not in {"fact", "inference", "verdict"}:
            errors.append(f"claim {index + 1} kind 无效")
        kinds.add(str(kind))
        text = str(claim.get("text", ""))
        ids = claim.get("source_ids")
        if not isinstance(ids, list) or not ids or any(not isinstance(sid, str) or sid not in source_map for sid in ids):
            errors.append(f"claim {index + 1} 必须引用已提供 source_ids")
            continue
        if _citations(text) != set(ids):
            errors.append(f"claim {index + 1} 文本引用与 source_ids 不一致")
        evidence_ids = claim.get("evidence_ids")
        if not isinstance(evidence_ids, list) or any(not isinstance(eid, str) for eid in evidence_ids) or set(evidence_ids) != {source_map[sid]["evidence_id"] for sid in ids}:
            errors.append(f"claim {index + 1} evidence_ids 与来源不一致")
        quotes = claim.get("source_quotes")
        if not isinstance(quotes, dict):
            errors.append(f"claim {index + 1} 缺少 source_quotes")
            continue
        for sid in ids:
            quote = quotes.get(sid)
            if not isinstance(quote, str) or len(quote.strip()) < 12 or quote not in source_map[sid]["excerpt"]:
                errors.append(f"claim {index + 1} 的 {sid} 引文必须逐字出自 excerpt，至少 12 字符")
            else:
                quoted_passages.setdefault(sid, set()).add(quote)
        if kind == "fact" and not re.search(r"称|显示|写明|介绍|标注|说明|列出|提到|宣称|描述|表示", text):
            errors.append(f"claim {index + 1} 的事实需明确归因于网页说明")
        if kind in {"inference", "verdict"} and not re.search(r"判断|推断|推测|可能|意味着|认为|假设", text):
            errors.append(f"claim {index + 1} 需显式标记推理")
        try:
            if "confidence" not in claim or isinstance(claim["confidence"], bool) or not 0 <= float(claim["confidence"]) <= 0.8:
                errors.append(f"claim {index + 1} confidence 不可超过 0.8，公开宣传不等于验证")
        except (ValueError, TypeError):
            errors.append(f"claim {index + 1} confidence 无效")
        if not isinstance(claim.get("caveats"), list) or not claim["caveats"] or any(not isinstance(caveat, str) or not caveat.strip() for caveat in claim["caveats"]):
            errors.append(f"claim {index + 1} 必须附 caveats")
    if "fact" not in kinds or "inference" not in kinds:
        errors.append("claims 需要区分至少一条来源事实与一条推断")
    if any(sum(len(quote) for quote in quotes) > 900 for quotes in quoted_passages.values()):
        errors.append("单个来源的直接引文过长，请使用更短的关键摘录")
    if not isinstance(value.get("limitations"), list) or not all(isinstance(item, str) for item in value["limitations"]):
        errors.append("limitations 必须为字符串列表")
    return errors


def _render(value: dict, sources: list[dict], case_id: str, base_limitations: list[str]) -> dict:
    limitations = list(dict.fromkeys([*base_limitations, *value["limitations"]]))
    report = [f"# {value['title']} · 研究底稿", "", "## 摘要", value["summary"], "", "## 写作角度", value["angle"], "", "## 来源主张与推断"]
    for index, claim in enumerate(value["claims"], 1):
        label = "来源陈述" if claim["kind"] == "fact" else "研究推断"
        report.extend([f"\n### C{index} · {label}", claim["text"], "边界：" + "；".join(claim["caveats"])])
    report.extend(["", "## 未验证与限制", *[f"- {limitation}" for limitation in limitations], "", "## 来源"])
    def escape_md(text: str) -> str:
        return re.sub(r"([\\`*_{}\[\]<>#!|])", r"\\\1", " ".join(text.split()))

    source_lines = [f"- [{source['id']}] [{escape_md(source['title'])}]({source['url'].replace('(', '%28').replace(')', '%29').replace(' ', '%20')})（读取：{source['fetched_at']}；类型：{source['kind']}）" for source in sources]
    report.extend(source_lines)
    scope = "资料范围：本文依据公开网页与发布记录撰写，没有完成登录、付费或产品功能测试，实际效果仍需验证。"
    article = value["body_md"].strip()
    body = article + "\n\n---\n\n" + scope + "\n\n### 资料来源\n\n" + "\n".join(source_lines)
    linked = re.sub(r"\[(S\d+)\]", lambda match: f"[{match.group(0)}](#source-{match.group(1)})", article)
    html = markdown.markdown(linked, extensions=["extra", "sane_lists"])
    html += "<hr><p>" + scope + "</p><h3>资料来源</h3><ul>"
    for source in sources:
        html += f'<li id="source-{source["id"]}"><a href="{html_lib.escape(source["url"], quote=True)}">[{source["id"]}] {html_lib.escape(source["title"])}</a>（读取：{html_lib.escape(source["fetched_at"])}；类型：{html_lib.escape(source["kind"])}）</li>'
    html += "</ul>"
    html = bleach.clean(html, tags={"p", "h2", "h3", "h4", "strong", "em", "blockquote", "ul", "ol", "li", "hr", "br", "a", "code"}, attributes={"a": ["href", "title"], "li": ["id"]}, protocols={"http", "https"}, strip=True)
    claims = [{**claim, "id": f"C{index}"} for index, claim in enumerate(value["claims"], 1)]
    return {"title": value["title"].strip(), "body_html": html, "body_md": body,
        "research": {"case_id": case_id, "summary": value["summary"], "angle": value["angle"],
            "report_md": "\n".join(report), "sources": sources, "claims": claims, "limitations": limitations}}


def research_product(*, candidate: dict, job_id: str, data_dir: Path, config: dict,
                     progress: Callable[[str, str], None], checkpoint: Callable[[dict], None],
                     saved_checkpoint: dict, cancelled: Callable[[], bool], platform: str | None = None) -> dict:
    # None preserves the original standalone research API; the app worker
    # explicitly passes the user's chosen channel and runs editorial planning.
    if platform not in (None, "wechat", "xiaohongshu"):
        raise PipelineError("不支持的内容平台。")
    state = copy.deepcopy(saved_checkpoint or {})
    run_dir = data_dir / "runs" / _digest(job_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_path = run_dir / "checkpoint.json"
    if checkpoint_path.exists():
        local_state = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        # Files are atomically saved before notifying the queue. Recover a
        # newer local stage after a crash between those two durable writes.
        if not state or int(local_state.get("_checkpoint_seq", 0)) > int(state.get("_checkpoint_seq", 0)):
            state = local_state

    def save() -> None:
        _save_checkpoint(state, checkpoint, checkpoint_path)

    _check(cancelled)
    frozen_inputs = frozen_reading_inputs(state, candidate)
    if frozen_inputs:
        candidate, frozen_pages = frozen_inputs
        if not state.get("sources"):
            state["pages"], state["pages_complete"] = frozen_pages, True
            state["resolved_website"] = candidate.get("website")
    if not state.get("product_brief_frozen"):
        # Legacy jobs with paid text keep their original inputs. New jobs
        # already freeze even a missing brief in the queue transaction.
        legacy_model_inputs = (state.get("model_result") or state.get("research_result")
            or state.get("model_attempt_count") or any(run_dir.glob("model-response-*.json")))
        state["product_brief_snapshot"] = None if legacy_model_inputs else build_product_brief(candidate)
        state["product_brief_frozen"] = True
        save()
    source_signature = _digest(json.dumps({key: candidate.get(key) for key in
        ("name", "tagline", "description", "website", "url", "source_urls", "source_date")}, sort_keys=True, ensure_ascii=False) + str(platform))
    if state.get("input_signature") and state["input_signature"] != source_signature:
        state.setdefault("previous_inputs", []).append({"input_signature": state["input_signature"],
            "source_urls": [source["url"] for source in state.get("sources", [])], "changed_at": _now()})
        for key in ("pages", "pages_complete", "sources", "attempted_links", "page_limitations", "resolved_website",
                    "model_result", "validation_errors", "research_result", "model", "content_plan", "publication_model"):
            state.pop(key, None)
        progress("reading", "资料链接已修改，将保留原 Case 证据并重新读取新资料。")
    reader = config.get("reader") or "AI 产品人、创业者和业务负责人"
    if state.get("reader") and state["reader"] != reader:
        for key in ("model_result", "validation_errors", "research_result", "model", "content_plan", "publication_model"):
            state.pop(key, None)
    state.update(input_signature=source_signature, reader=reader, platform=platform or "wechat")
    save()
    if state.get("research_result"):
        progress("completed", "恢复已完成的研究和稿件。")
        return state["research_result"]
    runtime, client = providers.resolve_runtime(config)
    if client is None and not state.get("model_result"):
        raise PipelineError("未配置可调用的研究模型。请在设置中填写模型提供方、模型名与对应 API 密钥后重试；不会生成模板文章。")
    if not state.get("pages_complete"):
        progress("reading", "读取真实官网并核对跳转；仅访问公开网页。")
        website = str(candidate.get("website") or candidate.get("url") or "")
        pages = state.setdefault("pages", [])
        if not pages:
            home = None
            primary_errors = []
            # Supplementary links are user-supplied public documents. They can
            # unblock a JS-only homepage without pretending it was readable.
            starts = list(dict.fromkeys([website, *[url for url in (candidate.get("source_urls") or [])[:5] if isinstance(url, str)]]))
            for index, primary_url in enumerate(starts):
                _check(cancelled)
                try:
                    primary_kind = "repository" if (urlsplit(primary_url).hostname or "").removeprefix("www.") == "github.com" else "homepage"
                    home = fetch_page(primary_url, kind=primary_kind if index == 0 else "supplement", cancelled=cancelled)
                    home_host = (urlsplit(home.url).hostname or "").lower()
                    if home_host.removeprefix("www.") == "github.com":
                        home.kind = "repository"
                    if home_host == "producthunt.com" or home_host.endswith(".producthunt.com"):
                        raise SourceReadError("Product Hunt 跳转未到达官网。")
                    break
                except SourceReadError as exc:
                    _check(cancelled)
                    primary_errors.append(str(exc))
            if home is None:
                raise PipelineError((primary_errors[0] if primary_errors else "没有可读取的官网地址。") + " 可在候选详情修改官网或补充公开文档链接后重试。")
            if primary_errors:
                state.setdefault("page_limitations", []).append("官网未读取成功，改为读取本人补充的公开资料；官网内容未得到核对。")
            pages.append(home.to_dict())
            state["resolved_website"] = home.url
            _write(data_dir / "pages" / (_digest(home.url + home.fetched_at) + ".json"), home.to_dict())
            save()
        home = ReadPage(**pages[0])
        attempted = state.setdefault("attempted_links", [])
        page_limitations = state.setdefault("page_limitations", [])
        extra_links = [(url, "supplement") for url in (candidate.get("source_urls") or [])[:5] if isinstance(url, str)]
        discovered = relevant_links(home) if home.kind == "homepage" else []
        for link, kind in list(dict.fromkeys([*discovered, *extra_links]))[:5]:
            _check(cancelled)
            if link in attempted or link in {page["url"] for page in pages}:
                continue
            progress("reading", f"补充读取公开 {kind} 页面。")
            try:
                page = fetch_page(link, kind=kind, cancelled=cancelled)
                if page.url not in {item["url"] for item in pages}:
                    pages.append(page.to_dict())
                    _write(data_dir / "pages" / (_digest(page.url + page.fetched_at) + ".json"), page.to_dict())
            except SourceReadError as exc:
                _check(cancelled)
                # Error messages are generic and contain no response bodies.
                page_limitations.append(f"{kind} 补充页面未读取成功：{exc}")
            attempted.append(link)
            save()
        state["pages_complete"] = True
        save()
    _check(cancelled)
    progress("evidence", "把公开原文保存为可追溯证据，并衔接 Product Case。")
    store = ProductInsightStore(data_dir / "cases")
    service = ProductInsightService(store)
    case_id = _recover_case(service, candidate, job_id, state)
    state["case_id"] = case_id
    save()
    sources = state.get("sources")
    if not sources:
        sources = [_source_from_page(page, f"S{index}") for index, page in enumerate(state["pages"], 1)]
        # Candidate text is a real API observation, explicitly separate from the
        # primary site, and never relabelled as firsthand product behaviour.
        launch_excerpt = "\n".join(str(candidate.get(key) or "") for key in ("name", "tagline", "description"))
        embedded = []
        if candidate.get("sources"):
            for source in (candidate.get("sources") or [])[:16]:
                if not isinstance(source, dict) or not isinstance(source.get("excerpt"), str) or not source["excerpt"].strip():
                    continue
                parsed = urlsplit(str(source.get("url") or ""))
                if parsed.scheme != "https" or parsed.hostname not in {"news.ycombinator.com", "github.com", "www.github.com"} or parsed.username or parsed.password:
                    continue
                if source.get("kind") not in {"launch_record", "repository", "release_note", "community_comment", "community_post", "maker_statement"}:
                    continue
                embedded.append({"id": f"S{len(sources) + len(embedded) + 1}", **{key: source.get(key) for key in ("url", "title", "kind", "fetched_at")},
                    "excerpt": source["excerpt"][:6000], "source_date": source.get("source_date") or (candidate.get("source_date") if source["url"] == candidate.get("url") and (source["kind"] in {"launch_record", "release_note"} or source["kind"] == "repository" and candidate.get("source_event_type") == "repository_created") else None)})
            sources.extend(embedded)
        if not frozen_inputs and (not embedded or candidate.get("source") in {"producthunt", "reddit"}) and candidate.get("url") and launch_excerpt.strip():
            labels = {"producthunt": "Product Hunt 发布记录", "reddit": "Reddit 产品线索", "hackernews": "Show HN 提交记录", "github": "GitHub 产品事件"}
            kind = "release_note" if candidate.get("source_event_type") == "release_published" else "repository" if candidate.get("source") == "github" else "launch_record"
            sources.append({"id": f"S{len(sources) + 1}", "url": candidate["url"], "title": candidate["name"] + " · " + labels.get(candidate.get("source"), "产品来源记录"),
                "excerpt": launch_excerpt[:6000], "kind": "launch_record", "fetched_at": candidate.get("collected_at") or _now(),
                "source_date": candidate.get("source_date")})
            sources[-1]["kind"] = kind
        # Carry actually collected discussion text into research; do not infer
        # opinions from counters or ask the model to invent replies.
        for feedback in (candidate.get("feedback") or [])[:8]:
            if not isinstance(feedback, dict) or not feedback.get("url") or not feedback.get("text"):
                continue
            parsed = urlsplit(feedback["url"])
            if parsed.scheme not in ("https", "http") or parsed.hostname not in ("www.reddit.com", "reddit.com", "www.producthunt.com", "producthunt.com", "news.ycombinator.com"):
                continue
            if any(source["url"] == feedback["url"] and source["excerpt"].startswith(str(feedback["text"])) for source in sources):
                continue
            sources.append({"id": f"S{len(sources) + 1}", "url": feedback["url"], "title": "已采集社区讨论样本",
                            "excerpt": str(feedback["text"])[:4000], "kind": "community_sample",
                            "fetched_at": candidate.get("collected_at") or _now()})
        for source in sources:
            evidence, _ = service.add_evidence(case_id, kind="observation", run_id=job_id,
                url=source["url"], title=source["title"], excerpt=source["excerpt"],
                observation="公开页面的文字陈述；未验证实际产品行为。", reliability=0.7,
                freshness=source.get("source_date") or source["fetched_at"],
                metadata={"source_id": source["id"], "kind": source["kind"], "fetched_at": source["fetched_at"], "trial_performed": False})
            # Preserve the actual fetch time, rather than the ingestion clock.
            evidence.source.captured_at = source["fetched_at"]
            store.update_evidence(evidence)
            source["evidence_id"] = evidence.id
        state["sources"] = sources
        save()
    limitations = ["仅核对可公开读取的网页与发布记录；没有登录、付费、联系团队或执行产品功能实验。",
        "官网与发布页属于产品方陈述，不能独立证明效果、质量、安全性或真实用户采用。",
        *state.get("page_limitations", [])]
    if not any(source["kind"] == "pricing" for source in sources):
        limitations.append("未取得可读取的定价页；价格、额度及商业条款需要另外核对。")
    if not any(source["kind"] == "docs" for source in sources):
        limitations.append("未取得可读取的产品文档；机制细节和功能边界仅有公开介绍支持。")
    if any(source.get("truncated") for source in sources):
        limitations.append("较长页面只保存了前 14000 字符的清理后正文，未覆盖页面全部内容。")
    if not state.get("model_result"):
        previous_output = None
        previous_path = run_dir / f"model-response-{state.get('model_attempt_count', 0)}.json"
        if state.get("validation_errors") and previous_path.is_file():
            previous_output = json.loads(previous_path.read_text(encoding="utf-8"))
            recovered = bind_source_quotes(copy.deepcopy(previous_output), sources)
            recovered_errors = _validate_output(recovered, sources)
            if not recovered_errors:
                state["model_result"] = recovered
                state["validation_errors"] = []
                state["model"] = {**state.get("model_attempt_runtime", {}).get(str(state.get("model_attempt_count")), {"provider": "recorded_response", "model": "unknown"}),
                                  "recovered_response": previous_path.name, "recovered_at": _now()}
                save()
        for attempt in range(0 if state.get("model_result") else 2):
            _check(cancelled)
            progress("writing", "根据已保存原文整理证据与研究初稿。" if not attempt else "修正引用、长度或事实边界，重新校验稿件。")
            call_id = int(state.get("model_attempt_count", 0)) + 1
            state["model_attempt_count"] = call_id
            state.setdefault("model_attempt_runtime", {})[str(call_id)] = {"provider": runtime.provider, "model": runtime.model, "requested_at": _now()}
            save()
            prompt = research_prompt(candidate, sources, limitations, reader=reader, repair=state.get("validation_errors"), previous_output=previous_output, product_brief=state.get("product_brief_snapshot"), product_insight=state.get("product_insight_snapshot"))
            _text(run_dir / f"prompt-{call_id}.txt", prompt)
            try:
                raw = client.generate_json(runtime.model, prompt)
            except Exception as exc:
                raise PipelineError(_safe_error(exc, "模型生成", config)) from None
            # Persist a completed paid call before cancellation or downstream
            # writes, and resume a valid response without paying for it again.
            _write(run_dir / f"model-response-{call_id}.json", raw)
            previous_output = copy.deepcopy(raw)
            raw = bind_source_quotes(raw, sources)
            errors = _validate_output(raw, sources)
            state["validation_errors"] = errors
            if not errors:
                state["model_result"] = raw
                state["model"] = {"provider": runtime.provider, "model": runtime.model, "generated_at": _now()}
            save()
            _check(cancelled)
            if not errors:
                break
        if not state.get("model_result"):
            raise PipelineError("模型输出未通过引用、篇幅或事实边界校验：" + "；".join(state["validation_errors"][:5]) + "。资料已保留，可重试生成。")
    _check(cancelled)
    raw = state["model_result"]
    errors = _validate_output(raw, sources)
    if errors:
        raise PipelineError("保存的模型输出未通过校验，请重新生成：" + "；".join(errors[:3]))
    claims = [{"id": f"C{index}", "text": claim["text"], "kind": claim["kind"],
        "evidence_ids": claim["evidence_ids"], "confidence": min(float(claim["confidence"]), 0.8),
        "caveats": claim["caveats"], "priority": "medium"} for index, claim in enumerate(raw["claims"], 1)]
    service.save_host_insights(case_id, claims)
    limitations.append("深度产品研究 Case 仍需另行核对功能实验与反证等缺口，公开阅读稿可先审阅。")
    service.checkpoint(case_id, case_status="active", unresolved_questions=list(dict.fromkeys([*limitations, *raw["limitations"]])))
    decision = service.completion_gate(case_id)
    output = _render(raw, sources, case_id, limitations)
    if state.get("product_brief_snapshot"):
        output["research"]["product_brief"] = copy.deepcopy(state["product_brief_snapshot"])
    if frozen_inputs:
        for key in ("product_insight_snapshot", "product_insight_material_snapshot", "product_insight_revision_id", "material_snapshot_id", "adopted_asset_ids"):
            if key in state:
                output["research"][key] = copy.deepcopy(state[key])
        output["research"]["insight_source_map"] = article_source_map(state["product_insight_material_snapshot"], sources)
    if platform is not None:
        from .publication import finish_publication
        output = finish_publication(output=output, candidate=candidate, job_id=job_id, platform=platform,
            state=state, data_dir=data_dir, run_dir=run_dir, runtime=runtime, client=client,
            progress=progress, save=save, cancelled=cancelled)
    store.record_run(job_id, {"job_id": job_id, "model": state.get("model"), "trial_performed": False, "sources": [source["id"] for source in sources]}, case_id=case_id)
    if decision.done:
        case = service.complete_case(case_id)
    else:
        # A finished public-reading draft does not mean the deeper Product
        # Case (experiments, contradiction research, etc.) passed its gate.
        case = store.load_case(case_id)
    output["research"]["case_status"] = case.status
    output["research"]["case_completion"] = decision.to_dict()
    store.append_trajectory(case_id, "app.draft.completed", {"job_id": job_id, "trial_performed": False, "case_status": case.status})
    _write(run_dir / "research.json", output["research"])
    _text(run_dir / "report.md", output["research"]["report_md"])
    _text(run_dir / "draft.md", output["body_md"])
    _text(run_dir / "draft.html", output["body_html"])
    state["research_result"] = output
    save()
    _check(cancelled)
    progress("completed", "研究底稿和" + ("小红书分页草稿" if platform == "xiaohongshu" else "公众号草稿") + "已保存，仍需本人审阅。")
    return output
