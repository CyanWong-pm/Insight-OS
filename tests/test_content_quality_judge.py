from __future__ import annotations

import builtins
import math

import pytest

from insight_os.app.content_quality_judge import evaluate_with_judge, make_deepeval_judge, JudgeUnavailable
from test_content_quality import sample


def test_injected_judge_is_not_called_without_explicit_opt_in():
    def forbidden(**kwargs):
        pytest.fail('model invoked without permission')
    result = evaluate_with_judge(*sample(), judge=forbidden)
    assert result['judge']['status'] == 'not_run'


def test_judge_receives_each_claim_with_only_its_cited_material():
    calls = []
    def judge(*, claim, contexts):
        calls.append((claim, contexts))
        return {'score': 1.0, 'reason': 'supported in fixture'}
    draft, revision = sample('官网称价格为 $10。[S1] 官网称支持 SVG。[S2]')
    result = evaluate_with_judge(draft, revision, enabled=True, judge=judge)
    assert len(calls) == 2
    assert calls[0][1] == ['Basic costs $10 per month. Launched 2026-11-01.']
    assert calls[1][1] == ['Acme exports SVG files.']
    assert result['judge']['status'] == 'pass'
    assert result['judge']['evaluated'] == 2


def test_semantic_failure_is_visible_even_with_existing_reference():
    result = evaluate_with_judge(*sample('该产品治愈所有疾病。[S1]'), enabled=True,
                                 judge=lambda **k: {'score': 0.0, 'reason': 'not supported'})
    assert result['judge']['status'] == 'fail'
    assert 'judge_unsupported_claim' in {i['code'] for i in result['issues']}
    assert next(c for c in result['checks'] if c['id'] == 'semantic_support')['status'] == 'fail'


def test_uncited_sentences_and_budget_exhaustion_never_report_complete_pass():
    draft, revision = sample('官网称支持 SVG。[S2] 官网称价格为 $10。[S1] 无依据的断言。')
    result = evaluate_with_judge(draft, revision, enabled=True, max_claims=1,
                                 judge=lambda **k: {'score': 1.0, 'reason': 'supported'})
    assert result['judge']['status'] == 'warning'
    assert result['judge']['evaluated'] == 1
    assert result['judge']['skipped'] == 2


@pytest.mark.parametrize('score', [math.nan, math.inf, -0.1, 1.1, '1', True])
def test_malformed_judge_scores_fail_closed(score):
    result = evaluate_with_judge(*sample(), enabled=True, judge=lambda **k: {'score': score})
    assert result['judge']['status'] != 'pass'
    assert 'judge_error' in {i['code'] for i in result['issues']}


def test_provider_errors_are_redacted():
    def broken(**kwargs):
        raise RuntimeError('sk-private provider URL and payload')
    result = evaluate_with_judge(*sample(), enabled=True, judge=broken)
    assert 'sk-private' not in str(result)
    assert result['judge']['status'] == 'warning'


def test_unknown_citations_are_not_sent_to_judge_as_empty_or_global_context():
    def forbidden(**kwargs):
        pytest.fail('invalid citation should not be sent')
    result = evaluate_with_judge(*sample('官网称支持 SVG。[S99]'), enabled=True, judge=forbidden)
    assert result['judge']['status'] == 'not_run'


def test_missing_optional_dependency_has_actionable_error(monkeypatch):
    original = builtins.__import__
    def importer(name, *args, **kwargs):
        if name == 'deepeval' or name.startswith('deepeval.'):
            raise ModuleNotFoundError('fixture missing dependency')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', importer)
    with pytest.raises(JudgeUnavailable, match='deepeval==4.3.4'):
        make_deepeval_judge(object(), model='fixture')


def test_oversized_context_is_skipped_instead_of_silently_truncated():
    draft, revision = sample()
    draft['research']['sources'][0]['excerpt'] = 'x' * 20000
    result = evaluate_with_judge(draft, revision, enabled=True,
                                 judge=lambda **k: pytest.fail('oversized context sent'))
    assert result['judge']['status'] == 'not_run'
    assert result['judge']['skipped'] == 1


def test_scope_phrase_cannot_exempt_a_cited_claim_from_judging():
    result = evaluate_with_judge(*sample('公开资料声称价格 $10。[S1]'), enabled=True,
                                 judge=lambda **k: {'score': 0, 'reason': 'not supported'})
    assert result['judge']['status'] == 'fail'


def test_duplicate_source_ids_are_never_sent_to_semantic_judge():
    draft, revision = sample()
    draft['research']['sources'].append({'id': 'S1', 'excerpt': 'ambiguous source override'})
    result = evaluate_with_judge(draft, revision, enabled=True,
                                 judge=lambda **k: pytest.fail('ambiguous source sent'))
    assert result['judge']['status'] == 'not_run'


def test_malformed_sources_input_is_reported_without_crashing_or_calling_judge():
    draft, revision = sample()
    draft['research']['sources'] = None
    result = evaluate_with_judge(draft, revision, enabled=True,
                                 judge=lambda **k: pytest.fail('no sources'))
    assert result['judge']['status'] == 'not_run'


@pytest.mark.parametrize('format', ['body_md', 'body_html'])
@pytest.mark.parametrize('sentences', [
    ('Basic costs $99.[S1]', 'Acme exports SVG files.[S2]'),
    ('官网称“该产品支持导出SVG文件。”[S1]', '官网称价格为 $99。[S2]'),
])
def test_adjacent_english_and_quoted_chinese_claims_get_only_their_own_context(format, sentences):
    sources = ['Basic costs $10 per month.', '该产品支持导出SVG文件。 Basic costs $99 per month.']
    draft = {'research': {'sources': [{'id': 'S1', 'excerpt': sources[0]}, {'id': 'S2', 'excerpt': sources[1]}]}}
    body = ' '.join(sentences)
    revision = {'revision': 1, 'title': '公开资料', format: '<p>' + body + '</p>' if format == 'body_html' else body}
    calls = []
    def recorder(*, claim, contexts):
        calls.append((claim, contexts))
        return {'score': 1, 'reason': 'Synthetic recorder; not actual model support judgment.'}
    result = evaluate_with_judge(draft, revision, enabled=True, judge=recorder)
    assert calls == [(sentences[0], [sources[0]]), (sentences[1], [sources[1]])]
    assert result['judge']['evaluated'] == 2
