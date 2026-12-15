"""Actual optional-library contract smoke, using synthetic answers and no sockets."""
from __future__ import annotations

import importlib.util
import socket

import pytest

from insight_os.app.content_quality_judge import evaluate_with_judge, make_deepeval_judge
from test_content_quality import sample

pytestmark = pytest.mark.skipif(importlib.util.find_spec('deepeval') is None, reason='optional quality extra not installed')


class ControlledClient:
    def __init__(self, verdict='yes'):
        self.calls = 0
        self.verdict = verdict

    def generate_json(self, model, prompt):
        self.calls += 1
        return {'truths': ['Basic costs $10 per month.'], 'claims': ['Basic costs $10 per month.'],
                'verdicts': [{'verdict': self.verdict, 'reason': 'Controlled synthetic verdict.'}],
                'reason': 'Controlled synthetic explanation; not human or live validation.'}


@pytest.mark.parametrize('verdict,expected', [('yes', 'pass'), ('no', 'fail'), ('borderline', 'fail')])
def test_actual_faithfulness_custom_model_no_network(monkeypatch, verdict, expected):
    monkeypatch.setattr(socket.socket, 'connect', lambda *a, **k: pytest.fail('network forbidden in actual-library smoke'))
    client = ControlledClient(verdict)
    judge = make_deepeval_judge(client, model='controlled-fixture')
    report = evaluate_with_judge(*sample('官网称每月 $10。[S1]'), enabled=True, judge=judge)
    assert report['judge']['status'] == expected
    assert client.calls == 4


def test_actual_library_cannot_exceed_shared_adapter_call_budget(monkeypatch):
    monkeypatch.setattr(socket.socket, 'connect', lambda *a, **k: pytest.fail('network forbidden'))
    client = ControlledClient()
    judge = make_deepeval_judge(client, model='controlled-fixture', max_model_calls=1)
    report = evaluate_with_judge(*sample('官网称每月 $10。[S1]'), enabled=True, judge=judge)
    assert client.calls == 1
    assert report['judge']['status'] == 'warning'
    assert report['judge']['errors'] == 1
