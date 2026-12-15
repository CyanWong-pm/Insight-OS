"""Single-product insight analysis engine.

Turns an :class:`EvidenceItem` into a full :class:`InsightReport`:

1. ``from_evidence_item`` fills the deterministic fact layer and enumerates
   the ``E1..En`` evidence slots.
2. When an LLM provider is configured, ``build_prompt`` feeds those slots to
   the model, which fills the analysis/opinion fields *citing* slots.
3. ``sanitize`` strips any evidence citation that does not point at a real
   slot, so a hallucinated citation can never survive into the report.

There is always a safe fallback: with no provider/key, or on any LLM error,
the facts-only report is returned (opinion fields empty) — the engine never
raises.
"""

from __future__ import annotations

from typing import Any

from insight_os.product.schema import (
    Claim,
    EvidenceRef,
    InsightReport,
    from_evidence_item,
    render_evidence_context,
)
from insight_os.research.lib.config import get_research_config
from insight_os.research.lib.llm.providers import ReasoningClient, resolve_runtime
from insight_os.research.lib.schema import EvidenceItem


def analyze_item(
    item: EvidenceItem,
    *,
    config: dict[str, str] | None = None,
    client: ReasoningClient | None = None,
    model: str = "",
) -> InsightReport:
    """Build a full insight report for one evidence item.

    Fact layer is always filled. Analysis/opinion fields are filled by the LLM
    when a provider is available; otherwise the facts-only report is returned.
    """
    report = from_evidence_item(item)

    if client is None:
        config = config if config is not None else get_research_config()
        runtime, client = resolve_runtime(config)
        model = model or runtime.model
    if client is None or not model:
        return report  # no provider / key → facts-only

    try:
        data = client.generate_json(model, build_prompt(report))
    except Exception:
        return report  # LLM failure → facts-only, never raise

    _apply_llm(report, data)
    sanitize(report)
    return report


def build_prompt(report: InsightReport) -> str:
    context = render_evidence_context(report)
    return f"""你是资深产品分析师。基于下面【证据】对一个产品做深度洞察，输出 JSON。

规则：
1. thesis：30 字内的一句话核心判断，必须含判断词（如「不是…而是…」「关键在…」），不要罗列事实。
2. what_it_is_zh：把【证据】里的英文 description 概括转写成中文（≤80 字，覆盖「做什么 + 怎么用」），不要直接粘贴英文。
3. target_user：具体到场景的目标用户 + 它解决的痛点，不要写「开发者」这种泛词。
4. traction_read：解读 traction 数据，明确区分事实与推断。
5. takeaways：写 2-4 条「值得学习的点」，每条 = claim（观点句）+ evidence（引用下方槽位编号，如 ["E2","E3"]）。
6. contrarian：1 个反常识 / 被低估的点，同样要 evidence；没有就填 null。
7. risk：客观讲短板 / 风险 / 适用边界，不许只吹。
8. who_should_read：一句话说明「如果你是 X，这篇对你有用」。
9. action_items：2-4 条可复用的清单 / 模板。
10. 所有数字必须来自【证据】槽位，禁止捏造；没有证据的结论不要写。evidence 只能引用 E 编号。
11. 若出现以「browser:」开头的槽位，说明是真实逛过产品官网抓到的内容，优先用于 target_user / risk / takeaways / contrarian 的判断（定位话术、价格信号、上手摩擦等）。

输出严格 JSON，字段名：thesis, what_it_is_zh, target_user, traction_read, takeaways, contrarian, risk, who_should_read, action_items。

【证据】
{context}
"""


def sanitize(report: InsightReport) -> InsightReport:
    """Strip evidence citations that don't point at a real slot.

    Keeps claims themselves (a claim that loses all citations is still valid
    content, just weaker provenance); it only removes dangling slot references
    so a hallucinated citation can't survive.
    """
    valid_slots = {ref.slot for ref in report.evidence}

    def clean(claim: Claim | None) -> Claim | None:
        if claim is None:
            return None
        claim.evidence = [ref for ref in claim.evidence if ref.slot in valid_slots]
        return claim

    report.takeaways = [c for c in (clean(t) for t in report.takeaways) if c is not None]
    report.contrarian = clean(report.contrarian)
    return report


def _apply_llm(report: InsightReport, data: dict[str, Any]) -> None:
    if not isinstance(data, dict):
        return
    report.thesis = str(data.get("thesis") or "").strip()
    report.what_it_is_zh = str(data.get("what_it_is_zh") or "").strip()
    report.target_user = str(data.get("target_user") or "").strip()
    report.traction_read = str(data.get("traction_read") or "").strip()
    report.risk = str(data.get("risk") or "").strip()
    report.who_should_read = str(data.get("who_should_read") or "").strip()
    report.action_items = [str(x).strip() for x in (data.get("action_items") or []) if str(x).strip()]
    report.takeaways = _parse_claims(data.get("takeaways"))
    report.contrarian = _parse_claim(data.get("contrarian"))


def _parse_claims(value: Any) -> list[Claim]:
    if not isinstance(value, list):
        return []
    claims = [_parse_claim(entry) for entry in value]
    return [claim for claim in claims if claim is not None]


def _parse_claim(value: Any) -> Claim | None:
    if not isinstance(value, dict):
        return None
    claim = str(value.get("claim") or "").strip()
    if not claim:
        return None
    return Claim(claim=claim, evidence=_parse_evidence_refs(value.get("evidence")))


def _parse_evidence_refs(value: Any) -> list[EvidenceRef]:
    refs: list[EvidenceRef] = []
    for entry in value or []:
        if isinstance(entry, str):
            refs.append(EvidenceRef(slot=entry, kind="", label=""))
        elif isinstance(entry, dict) and entry.get("slot"):
            refs.append(
                EvidenceRef(
                    slot=str(entry["slot"]),
                    kind=str(entry.get("kind") or ""),
                    label=str(entry.get("label") or ""),
                    url=entry.get("url"),
                )
            )
    return refs
