from __future__ import annotations

import pytest

from insight_os.app.pipeline import _unsupported_firsthand


@pytest.mark.parametrize("text", [
    "发布页称 7 天免费试用，无需注册；试用后限制未说明",
    "试用后额度未知。",
    "试用后的收费规则未公开。[S1]",
    "试用后免费额度待核对。",
    "试用后价格尚未披露。",
    "试用后商业条款不明。",
    "范式值得借鉴，效果待实测。",
    "性能尚待实测。",
    "质量仍待实测。[S1]",
    "结论待实测。",
    "判断待实测。",
])
def test_unknown_trial_terms_and_pending_verification_are_not_author_experience(text):
    assert not _unsupported_firsthand(text, [])


@pytest.mark.parametrize("text", [
    "我试用后发现功能很好。",
    "我试用后，限制未说明。",
    "作者试用后，限制未说明。",
    "我们试用后，收费条款仍未说明。",
    "我试用过，试用后限制未说明。",
    "试用后显示付费提示。",
    "试用后限制很宽松。",
    "试用后限制未说明但运行很稳定。",
    "试用后限制未说明，我们已经确认它稳定。",
    "我实测后发现效果很好，效果待实测。",
    "我们亲测过性能，质量仍待实测。",
    "效果待实测后已确认很好。",
    "等待期间我实测发现效果很好。",
])
def test_author_trials_and_affirmative_experience_remain_rejected(text):
    assert _unsupported_firsthand(text, [])
