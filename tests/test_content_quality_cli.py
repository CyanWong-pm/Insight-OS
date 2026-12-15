from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from test_content_quality import sample

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/evaluate_content_quality.py'


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], cwd=ROOT, text=True, capture_output=True)


def test_cli_reports_specific_revision_and_nonzero_for_rule_failure(tmp_path):
    draft, revision = sample('我亲测了产品。[S1]')
    bundle = tmp_path / 'input.json'
    bundle.write_text(json.dumps({'draft': draft, 'revision': revision}), encoding='utf-8')
    output = tmp_path / 'quality.json'
    result = run('--input', bundle, '--output', output)
    assert result.returncode == 1
    report = json.loads(output.read_text())
    assert report['revision'] == 1
    assert 'unsupported_firsthand' in {i['code'] for i in report['issues']}


def test_cli_refuses_model_calls_without_explicit_allow_flag(tmp_path):
    draft, revision = sample()
    bundle = tmp_path / 'input.json'
    bundle.write_text(json.dumps({'draft': draft, 'revision': revision}), encoding='utf-8')
    result = run('--input', bundle, '--judge', 'deepeval')
    assert result.returncode == 2
    assert '--allow-model-calls' in result.stderr


def test_controlled_benchmark_has_at_least_sixteen_labeled_cases_and_matches_expectations(tmp_path):
    result = run('--benchmark', ROOT / 'benchmarks/content-quality/cases.json', '--output', tmp_path / 'report.json')
    assert result.returncode == 0, result.stderr + result.stdout
    report = json.loads((tmp_path / 'report.json').read_text())
    assert report['case_count'] >= 16
    assert report['matched'] == report['case_count']
    assert report['label_provenance'] == 'manually authored synthetic controls; not human-gold or live validation'
    assert all(case['report']['judge']['status'] == 'not_run' for case in report['cases'])


def test_changed_benchmark_expectation_is_a_failure(tmp_path):
    draft, revision = sample('我亲测了产品。[S1]')
    path = tmp_path / 'cases.json'
    path.write_text(json.dumps({'cases': [{'id': 'bad-expectation', 'label': 'positive', 'draft': draft,
                                          'revision': revision, 'expected': {'failed': False, 'codes': []}}]}), encoding='utf-8')
    result = run('--benchmark', path)
    assert result.returncode == 1
    assert json.loads(result.stdout)['matched'] == 0
