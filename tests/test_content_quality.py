from __future__ import annotations

import copy
import socket

import pytest

from insight_os.app.content_quality import evaluate_draft_quality, text_units


def sample(body='官网称每月 $10。[S1] 本文未亲测，价格以官网为准。'):
    draft = {'id': 'draft-fixture', 'current_revision': 3, 'body_md': '我亲测了产品。',
             'research': {'sources': [
                 {'id': 'S1', 'excerpt': 'Basic costs $10 per month. Launched 2026-11-01.', 'kind': 'official'},
                 {'id': 'S2', 'excerpt': 'Acme exports SVG files.', 'kind': 'official'}],
                 'claims': [{'id': 'C1', 'text': 'Basic costs $10 per month.', 'source_ids': ['S1'],
                             'source_quotes': {'S1': 'Basic costs $10 per month.'}}],
                 'limitations': ['未亲测。']}}
    revision = {'revision': 1, 'title': '公开资料阅读', 'body_md': body}
    return draft, revision


def codes(result):
    return {issue['code'] for issue in result['issues']}


def test_default_is_offline_immutable_and_bound_to_requested_revision(monkeypatch):
    draft, revision = sample()
    before = copy.deepcopy((draft, revision))
    monkeypatch.setattr(socket, 'create_connection', lambda *a, **k: pytest.fail('network called'))
    result = evaluate_draft_quality(draft, revision)
    assert result['revision'] == 1
    assert result['schema_version'] == 1
    assert result['summary']['failed'] == 0
    assert result['judge']['status'] == 'not_run'
    assert next(c for c in result['checks'] if c['id'] == 'semantic_support')['status'] == 'not_run'
    assert (draft, revision) == before


@pytest.mark.parametrize('body,code', [
    ('官网称价格为 $10。[S9]', 'unknown_source'),
    ('官网称价格为 $99。[S1]', 'unmatched_factual_token'),
    ('官网称于 2027-01-01 上线。[S1]', 'unmatched_factual_token'),
    ('官网称“Acme exports SVG files.”[S1]', 'quote_not_in_cited_source'),
    ('我亲测了产品。[S1]', 'unsupported_firsthand'),
    ('We tested it for a week. [S1]', 'unsupported_firsthand'),
])
def test_detects_reviewable_article_failures(body, code):
    result = evaluate_draft_quality(*sample(body))
    assert code in codes(result)
    assert result['summary']['failed'] > 0


def test_cross_source_claim_quote_and_bad_passage_are_not_validated_by_global_presence():
    draft, revision = sample()
    claim = draft['research']['claims'][0]
    claim['source_quotes'] = {'S1': 'Acme exports SVG files.'}
    claim['source_quote_ids'] = {'S1': 'S2-Q1'}
    result = evaluate_draft_quality(draft, revision)
    assert {'claim_quote_not_in_source', 'invalid_quote_reference'} <= codes(result)


def test_claim_requires_exact_quotes_for_each_cited_source():
    draft, revision = sample()
    draft['research']['claims'][0]['source_quotes'] = {}
    assert 'missing_claim_quote' in codes(evaluate_draft_quality(draft, revision))


def test_honest_partial_and_future_testing_are_warnings_not_fabricated_testing():
    draft, revision = sample('公开资料不足，价格未知。本文未亲测；效果待实测，需要进一步核对。')
    draft['research'] = {'sources': [], 'claims': [], 'limitations': ['资料不足']}
    result = evaluate_draft_quality(draft, revision)
    assert result['summary']['failed'] == 0
    assert 'honest_partial' in codes(result)
    assert 'unsupported_firsthand' not in codes(result)
    assert result['judge']['status'] == 'not_run'


def test_empty_material_does_not_become_a_passing_factual_article():
    draft, revision = sample('该产品支持所有导出格式。')
    draft['research'] = {}
    result = evaluate_draft_quality(draft, revision)
    assert 'no_evidence' in codes(result)
    assert result['summary']['failed'] > 0


def test_revision_snapshot_precedes_draft_and_unknown_revision_never_defaults_to_latest():
    draft, revision = sample()
    revision['research'] = {'sources': [], 'claims': []}
    assert 'unknown_source' in codes(evaluate_draft_quality(draft, revision))
    revision.pop('revision')
    assert 'invalid_revision' in codes(evaluate_draft_quality(draft, revision))


def test_html_editor_content_is_checked_when_markdown_is_empty():
    draft, revision = sample('')
    revision['body_html'] = '<p>我亲测了产品。<a href="#source-S1">[S1]</a></p>'
    assert 'unsupported_firsthand' in codes(evaluate_draft_quality(draft, revision))


def test_claim_quote_for_uncited_source_and_duplicate_ids_fail_closed():
    draft, revision = sample()
    draft['research']['claims'][0]['source_quotes']['S2'] = 'Acme exports SVG files.'
    draft['research']['sources'].append({'id': 'S1', 'excerpt': 'Another source.'})
    result = evaluate_draft_quality(draft, revision)
    assert {'quote_source_mismatch', 'duplicate_source'} <= codes(result)


def test_citation_with_no_semantic_support_is_not_a_semantic_pass():
    draft, revision = sample('该产品治愈所有疾病。[S1]')
    result = evaluate_draft_quality(draft, revision)
    assert next(c for c in result['checks'] if c['id'] == 'semantic_support')['status'] == 'not_run'
    assert result['judge']['status'] == 'not_run'


def test_price_without_citation_and_missing_limitations_are_actionable():
    result = evaluate_draft_quality(*sample('Basic costs $10 per month.'))
    assert {'uncited_factual_token', 'missing_boundary_disclosure'} <= codes(result)


def test_html_is_authoritative_and_user_authored_sources_heading_is_not_an_exemption():
    draft, revision = sample('官网称价格为 $10。[S1]')
    revision['body_html'] = '<h3>来源</h3><p>我亲测了产品。[S1]</p>'
    assert 'unsupported_firsthand' in codes(evaluate_draft_quality(draft, revision))
    revision.pop('body_html')
    revision['body_md'] = '### 资料来源\n\n我亲测了产品。[S1]'
    assert 'unsupported_firsthand' in codes(evaluate_draft_quality(draft, revision))


def test_only_exact_marked_generated_appendix_is_ignored():
    draft, revision = sample('')
    revision['body_html'] = '<p>官网称每月 $10。[S1]</p><hr id="publication-scope"><h3>资料来源</h3><p>我亲测了产品。</p>'
    assert 'unsupported_firsthand' not in codes(evaluate_draft_quality(draft, revision))
    revision['body_html'] = '<p>官网称每月 $10。[S1]</p><hr><h3>资料来源</h3><p>我亲测了产品。</p>'
    assert 'unsupported_firsthand' in codes(evaluate_draft_quality(draft, revision))


def test_equivalent_currency_translation_does_not_fail_literal_check():
    result = evaluate_draft_quality(*sample('官网称每月10美元。[S1]'))
    assert 'unmatched_factual_token' not in codes(result)
    changed = evaluate_draft_quality(*sample('官网称每月11美元。[S1]'))
    assert 'unmatched_factual_token' in codes(changed)


def test_price_prefix_does_not_match_a_different_amount():
    draft, revision = sample('官网称每月$1。[S1]')
    assert 'unmatched_factual_token' in codes(evaluate_draft_quality(draft, revision))


def test_public_reading_phrase_alone_does_not_excuse_an_assertion_without_material():
    draft, revision = sample('公开资料显示这是最好的产品。')
    draft['research'] = {}
    assert 'no_evidence' in codes(evaluate_draft_quality(draft, revision))


@pytest.mark.parametrize('format', ['body_md', 'body_html'])
@pytest.mark.parametrize('body,expected_code', [
    ('Basic costs $99.[S1] Acme exports SVG files.[S2]', 'unmatched_factual_token'),
    ('官网称“该产品支持导出SVG文件。”[S1] 官网称价格为 $99。[S2]', 'quote_not_in_cited_source'),
])
def test_adjacent_citation_sentences_cannot_borrow_neighboring_source(format, body, expected_code):
    draft = {'research': {'sources': [
        {'id': 'S1', 'excerpt': 'Basic costs $10 per month.'},
        {'id': 'S2', 'excerpt': '该产品支持导出SVG文件。 Basic costs $99 per month.'},
    ]}}
    revision = {'revision': 1, 'title': '公开资料', format: '<p>' + body + '</p>' if format == 'body_html' else body}
    result = evaluate_draft_quality(draft, revision)
    assert expected_code in codes(result)
    assert any(issue['code'] == expected_code and issue['block_id'] == 'body-1' for issue in result['issues'])


@pytest.mark.parametrize('body,expected', [
    ('Basic costs $9.99.[S1][S2] Next costs $10.[S3]',
     ['Basic costs $9.99.[S1][S2]', 'Next costs $10.[S3]']),
    ('官网称“价格是 $9.99。它支持 SVG。”[S1] 官网称支持 PDF。[S2]',
     ['官网称“价格是 $9.99。它支持 SVG。”[S1]', '官网称支持 PDF。[S2]']),
    ('官网称“价格是 $9.99。它支持 SVG。”，但这尚未验证。[S1]',
     ['官网称“价格是 $9.99。它支持 SVG。”，但这尚未验证。[S1]']),
    ('The website says "It costs $9.99. It exports SVG."[S1] Next claim.[S2]',
     ['The website says "It costs $9.99. It exports SVG."[S1]', 'Next claim.[S2]']),
])
def test_sentence_units_preserve_decimals_complete_quotes_and_trailing_citations(body, expected):
    assert text_units(body) == expected
