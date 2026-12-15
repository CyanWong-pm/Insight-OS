"""Channel-agnostic insight-report rendering.

This is the minimal generic form used by ``insight report --emit md``. The
per-channel renderers (WeChat, Xiaohongshu) will consume the same
:class:`InsightReport` and produce their own formatting — this stays the
fallback.
"""

from insight_os.product.schema import InsightReport


def render_report_markdown(report: InsightReport) -> str:
    name = report.meta.get("name") or "Untitled product"
    lines = [f"# 产品洞察：{name}", ""]

    if report.thesis:
        lines += [f"**一句话判断**：{report.thesis}", ""]

    what_it_is = report.what_it_is_zh or report.what_it_is
    if what_it_is:
        lines += ["## 是什么", "", what_it_is, ""]

    if report.target_user:
        lines += ["## 目标用户", "", report.target_user, ""]

    traction = report.traction or {}
    traction_parts = []
    for key, label in (
        ("votes", "票数"),
        ("comments", "评论"),
        ("reviews", "review 数"),
        ("rating", "评分"),
        ("daily_rank", "当日排名"),
    ):
        value = traction.get(key)
        if value is not None:
            traction_parts.append(f"{label} {value}")
    if traction_parts or report.traction_read:
        lines += ["## 增长信号", ""]
        if traction_parts:
            lines.append("、".join(traction_parts))
        if report.traction_read:
            lines += ["", f"解读：{report.traction_read}"]
        lines.append("")

    if report.takeaways:
        lines += ["## 值得学习的点", ""]
        for index, takeaway in enumerate(report.takeaways, start=1):
            cites = ",".join(ref.slot for ref in takeaway.evidence)
            suffix = f"（证据 {cites}）" if cites else ""
            lines.append(f"{index}. {takeaway.claim}{suffix}")
        lines.append("")

    if report.contrarian:
        cites = ",".join(ref.slot for ref in report.contrarian.evidence)
        suffix = f"（证据 {cites}）" if cites else ""
        lines += ["## 反常识 / 被低估的点", "", f"{report.contrarian.claim}{suffix}", ""]

    if report.risk:
        lines += ["## 风险与边界", "", report.risk, ""]

    if report.who_should_read:
        lines += ["## 适合谁读", "", report.who_should_read, ""]

    if report.action_items:
        lines += ["## 可行动建议", ""]
        for item in report.action_items:
            lines.append(f"- {item}")
        lines.append("")

    if report.evidence:
        lines += ["## 证据索引", ""]
        for ref in report.evidence:
            lines.append(f"- [{ref.slot}] {ref.label}")
        lines.append("")

    if not (report.thesis or report.takeaways):
        lines += [
            "> 分析字段为空：未配置 LLM key，当前为 facts-only 降级。",
            "> 配置 OPENAI_API_KEY / XAI_API_KEY / GOOGLE_API_KEY 等后可生成完整洞察。",
            "",
        ]

    return "\n".join(lines)


def render_wechat(report: InsightReport) -> str:
    """Render an InsightReport as a 公众号 (WeChat) long-form article.

    Consumes the same structured report as ``render_report_markdown`` but
    formats it for WeChat readers: thesis-as-hook-title, a data lead, and
    scan-friendly sections ending with a provenance footnote.
    """
    name = report.meta.get("name") or "这个产品"
    lines: list[str] = []

    # 标题 = 一句话判断（钩子）
    lines += [f"# {report.thesis or f'今天聊聊 {name}'}", ""]

    # 导语 = 数据解读（制造悬念）
    if report.traction_read:
        lines += [report.traction_read, ""]

    # 它是什么（优先本地化中文版，回退原文）
    what_it_is = report.what_it_is_zh or report.what_it_is
    if what_it_is:
        lines += ["## 它是什么", "", what_it_is, ""]

    # 增长信号
    traction = _format_traction(report.traction)
    if traction:
        lines += ["## 增长信号", "", traction, ""]

    # 护城河 / 反常识
    if report.contrarian:
        cites = "、".join(ref.slot for ref in report.contrarian.evidence)
        suffix = f"（证据 {cites}）" if cites else ""
        lines += ["## 它真正的护城河", "", f"{report.contrarian.claim}{suffix}", ""]

    # 值得抄的决策
    if report.takeaways:
        lines += [f"## 值得抄的 {len(report.takeaways)} 个决策", ""]
        for index, takeaway in enumerate(report.takeaways, start=1):
            cites = "、".join(ref.slot for ref in takeaway.evidence)
            suffix = f"（证据 {cites}）" if cites else ""
            lines.append(f"{index}. {takeaway.claim}{suffix}")
        lines.append("")

    # 风险
    if report.risk:
        lines += ["## 客观说两句风险", "", report.risk, ""]

    # 对号入座
    if report.who_should_read:
        lines += ["## 对号入座", "", report.who_should_read, ""]

    # 启发 / action items
    if report.action_items:
        lines += ["## 给你的启发", ""]
        for item in report.action_items:
            lines.append(f"- {item}")
        lines.append("")

    # 数据来源 + 证据索引
    lines += ["---", ""]
    retrieved = report.meta.get("retrieved_at") or ""
    lines.append(f"*数据来源：ProductHunt API（{retrieved}）。*")
    if report.evidence:
        lines += ["", "## 证据索引", ""]
        for ref in report.evidence:
            lines.append(f"- [{ref.slot}] {ref.label}")

    return "\n".join(lines)


def _format_traction(traction: dict) -> str:
    parts: list[str] = []
    if traction.get("votes") is not None:
        parts.append(f"{traction['votes']} 票")
    if traction.get("comments") is not None:
        parts.append(f"{traction['comments']} 条评论")
    if traction.get("reviews") is not None:
        parts.append(f"{traction['reviews']} 条 review")
    if traction.get("rating") is not None:
        parts.append(f"评分 {traction['rating']}")
    if traction.get("daily_rank") is not None:
        parts.append(f"当日 #{traction['daily_rank']}")
    return "，".join(parts)
