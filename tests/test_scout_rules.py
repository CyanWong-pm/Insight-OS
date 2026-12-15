"""Tests for the deterministic scout pick gate (R1-R4)."""

from insight_os.product_insight.scout_rules import evaluate_pick


_CANDIDATE = {"name": "Widget", "url": "https://widget.example", "votes": 120, "comments": 30}


def test_r1_rejects_missing_or_guessed_url():
    verdict = evaluate_pick({"name": "X", "url": "", "why": ["是否真的更快，需要实测"]})
    assert not verdict.ok
    assert any(r.startswith("R1") for r in verdict.reasons)

    guessed = evaluate_pick(
        {"name": "X", "url": "https://producthunt.com (假设链接)", "why": ["验证其差异是否真实"]}
    )
    assert not guessed.ok


def test_r1_rejects_aggregator_url():
    verdict = evaluate_pick(
        {"name": "X", "url": "https://producthunt.com/posts/x", "why": ["是否属实需验证"]},
        candidate={**_CANDIDATE, "url": "https://producthunt.com/posts/x"},
    )
    assert any("aggregator" in r for r in verdict.reasons)


def test_r1_rejects_host_mismatch_with_candidate():
    verdict = evaluate_pick(
        {"name": "Widget", "url": "https://evil.example", "why": ["验证差异是否真实"]},
        candidate=_CANDIDATE,
    )
    assert any("!=" in r for r in verdict.reasons)


def test_r2_rejects_generic_enthusiasm():
    verdict = evaluate_pick(
        {"name": "X", "url": "https://x.example", "why": ["又一个 AI 驱动的一站式生产力工具"]}
    )
    assert not verdict.ok
    assert any(r.startswith("R2") for r in verdict.reasons)


def test_r2_accepts_falsifiable_hypothesis():
    verdict = evaluate_pick(
        {"name": "X", "url": "https://x.example", "why": ["origin-bound secrets 若属实会改变密钥管理范式，需要实测验证"]}
    )
    assert verdict.ok
    assert verdict.score >= 1


def test_r3_rejects_weak_signal_when_candidate_known():
    verdict = evaluate_pick(
        {"name": "Widget", "url": "https://widget.example", "why": ["验证差异是否真实"]},
        candidate={**_CANDIDATE, "votes": 3, "comments": 0},
    )
    assert any(r.startswith("R3") for r in verdict.reasons)


def test_r4_rejects_non_product_category():
    verdict = evaluate_pick(
        {"name": "X", "url": "https://x.example", "why": ["是否属实需要验证"]},
        candidate={**_CANDIDATE, "category": "newsletter"},
    )
    assert any(r.startswith("R4") for r in verdict.reasons)


def test_solid_pick_passes_all_rules():
    verdict = evaluate_pick(
        {
            "name": "Widget",
            "url": "https://widget.example",
            "why": ["反常识：声称密钥不进运行时也能用，需要实测验证这个边界"],
        },
        candidate=_CANDIDATE,
    )
    assert verdict.ok
    assert verdict.reasons == []
    assert verdict.score >= 2
