from insight_os.product.render import render_wechat
from insight_os.product.schema import Claim, EvidenceRef, InsightReport


def _filled_report() -> InsightReport:
    return InsightReport(
        meta={"name": "Kane CLI", "retrieved_at": "2026-08-13T00:00:00+00:00"},
        thesis="AI 把写代码提速了 10 倍，但验证还停在十年前",
        what_it_is="An agentic quality verifier for developers and AI coding agents.",
        what_it_is_zh="一个 agent 化质检器：用一句话描述测试，它在真实浏览器里跑并返回证据包。",
        traction={"votes": 205, "comments": 23, "reviews": 12, "rating": 4.75, "daily_rank": 1},
        traction_read="票数不算爆炸，但讨论度最高。",
        takeaways=[
            Claim(
                claim="把信任做成可交付物，而不是口号",
                evidence=[EvidenceRef(slot="E1", kind="metric", label="votes = 205")],
            )
        ],
        contrarian=Claim(
            claim="护城河不是测试，而是证据链",
            evidence=[EvidenceRef(slot="E2", kind="metric", label="rating = 4.75")],
        ),
        risk="赛道红海，护城河可复制。",
        who_should_read="做 AI coding 工具的人。",
        action_items=["问自己抓的是能力还是信任"],
        evidence=[EvidenceRef(slot="E1", kind="metric", label="votes = 205")],
    )


def test_render_wechat_sections():
    out = render_wechat(_filled_report())

    assert out.startswith("# AI 把写代码提速了 10 倍")
    assert "## 它是什么" in out
    assert "一个 agent 化质检器" in out
    assert "An agentic quality verifier" not in out  # 优先中文转写
    assert "205 票" in out
    assert "当日 #1" in out
    assert "## 它真正的护城河" in out
    assert "## 值得抄的 1 个决策" in out
    assert "（证据 E1）" in out
    assert "## 客观说两句风险" in out
    assert "## 对号入座" in out
    assert "## 给你的启发" in out
    assert "## 证据索引" in out
    assert "数据来源：ProductHunt API" in out


def test_render_wechat_falls_back_to_name_title_when_no_thesis():
    report = InsightReport(meta={"name": "Kane CLI"}, what_it_is="x")

    out = render_wechat(report)

    assert out.startswith("# 今天聊聊 Kane CLI")
