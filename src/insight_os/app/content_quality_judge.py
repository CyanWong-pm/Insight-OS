"""Explicit optional semantic judging; never imported by the offline evaluator."""
from __future__ import annotations

import math
import os
import re
from typing import Callable

from .content_quality import (boundary_only, evaluate_draft_quality, frozen_research,
                              revision_text, summarize, text_units)


class JudgeUnavailable(RuntimeError):
    pass


def evaluate_with_judge(draft: dict, revision: dict, *, enabled: bool = False,
                        judge: Callable | None = None, max_claims: int = 8,
                        threshold: float = 0.8) -> dict:
    """Call an explicitly supplied judge for each cited sentence, never global context.

    Budgets and skipped sentences remain visible. The score means agreement
    with supplied text only, not product testing or independent truth checking.
    """
    report = evaluate_draft_quality(draft, revision)
    if not enabled:
        return report
    if not isinstance(max_claims, int) or isinstance(max_claims, bool) or not 1 <= max_claims <= 32:
        raise ValueError('max_claims must be between 1 and 32')
    if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or not 0 <= threshold <= 1:
        raise ValueError('threshold must be between 0 and 1')
    if judge is None:
        raise JudgeUnavailable('请显式提供评委；默认不读取密钥或创建云端模型。')
    raw_sources = frozen_research(draft, revision).get('sources')
    sources = {s.get('id'): s for s in raw_sources if isinstance(s, dict) and isinstance(s.get('id'), str)} if isinstance(raw_sources, list) else {}
    binding_valid = not any(check['status'] == 'fail' for check in report['checks']
                            if check['id'] in {'revision_binding', 'references'})
    results, skipped, attempted, errors = [], 0, 0, 0
    units = text_units(revision_text(revision))
    for index, unit in enumerate(units, 1):
        if boundary_only(unit) or unit.lstrip().startswith('#'):
            continue
        ids = list(dict.fromkeys(re.findall(r'\[(S\d+)\]', unit)))
        contexts = [sources[sid].get('excerpt', '') for sid in ids if sid in sources]
        usable = (ids and len(contexts) == len(ids) and all(isinstance(c, str) and c.strip() for c in contexts)
                  and len(unit) <= 4000 and sum(map(len, contexts)) <= 16000)
        if not usable or attempted >= max_claims or not binding_valid:
            skipped += 1
            continue
        attempted += 1
        try:
            output = judge(claim=unit, contexts=contexts)
            score = output.get('score') if isinstance(output, dict) else None
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score) or not 0 <= score <= 1:
                raise ValueError('invalid judge score')
            status = 'pass' if score >= threshold else 'fail'
            reason = str(output.get('reason') or '评委未提供解释。')[:500]
            results.append({'block_id': f'body-{index}', 'source_ids': ids, 'score': score,
                            'status': status, 'reason': reason})
            if status == 'fail':
                report['issues'].append({'code': 'judge_unsupported_claim', 'severity': 'error',
                                         'message': '可选评委认为该句未获所引材料充分支持；请对照原文人工复核。',
                                         'block_id': f'body-{index}'})
        except Exception:
            # Provider error strings may embed credentials, URLs or full requests.
            errors += 1
            report['issues'].append({'code': 'judge_error', 'severity': 'warning',
                                     'message': '评委未完成此句核查（调用、输出格式或预算错误）；未判定为通过。',
                                     'block_id': f'body-{index}'})
            # Stop after a provider/format failure; do not multiply failing calls.
            skipped += sum(1 for later in units[index:] if not boundary_only(later) and not later.lstrip().startswith('#'))
            break
    failed = any(result['status'] == 'fail' for result in results)
    status = ('fail' if failed else 'warning' if errors or (results and skipped)
              else 'pass' if results else 'not_run')
    detail = '只衡量当前正文与逐句引用材料的支持度；不是资料真实性或产品实测验证。'
    report['judge'] = {'status': status, 'evaluated': len(results), 'skipped': skipped,
                       'errors': errors, 'attempted': attempted, 'results': results, 'detail': detail}
    if skipped:
        report['issues'].append({'code': 'judge_incomplete', 'severity': 'warning',
                                 'message': f'{skipped} 句因无有效引用、输入过大或预算上限未评估；请补引用或缩小核查范围。'})
    semantic = next(check for check in report['checks'] if check['id'] == 'semantic_support')
    semantic.update(status=status, detail=detail + f' 已评估 {len(results)} 句，跳过 {skipped} 句，错误 {errors} 句。')
    report['summary'] = summarize(report['checks'])
    return report


def make_deepeval_judge(client, *, model: str, max_model_calls: int = 32,
                        threshold: float = 0.8) -> Callable:
    """Build real FaithfulnessMetric using an existing ReasoningClient adapter.

    Construction/import is explicit. One metric can require several model calls;
    this shared wrapper caps actual generate calls, including metric retries.
    No evaluate()/Confident upload API is used. No native default cloud model is
    constructed; caller owns credentials/provider and authorization.
    """
    if not isinstance(max_model_calls, int) or isinstance(max_model_calls, bool) or not 1 <= max_model_calls <= 128:
        raise ValueError('max_model_calls must be between 1 and 128')
    os.environ['DEEPEVAL_TELEMETRY_OPT_OUT'] = 'YES'
    os.environ['DEEPEVAL_UPDATE_WARNING_OPT_OUT'] = 'YES'
    try:
        from deepeval.metrics import FaithfulnessMetric
        from deepeval.models import DeepEvalBaseLLM
        from deepeval.test_case import LLMTestCase
    except ImportError as exc:
        raise JudgeUnavailable('可选评委需要 deepeval==4.3.4；请安装 quality extra，默认离线核查无需此依赖。') from exc

    class BoundedModel(DeepEvalBaseLLM):
        def __init__(self):
            self.calls = 0

        def load_model(self):
            return client

        def get_model_name(self):
            return 'Insight OS explicit provider adapter'

        def generate(self, prompt: str, schema=None):
            if self.calls >= max_model_calls:
                raise RuntimeError('judge model call budget exhausted')
            if len(prompt) > 60000:
                raise RuntimeError('judge prompt budget exhausted')
            self.calls += 1
            if schema is not None:
                value = client.generate_json(model, prompt)
                return schema.model_validate(value)
            return client.generate_text(model, prompt)

        async def a_generate(self, prompt: str, schema=None):
            return self.generate(prompt, schema=schema)

    wrapped = BoundedModel()

    def judge(*, claim: str, contexts: list[str]) -> dict:
        metric = FaithfulnessMetric(threshold=threshold, model=wrapped, eval_mode='llm', async_mode=False,
                                    penalize_ambiguous_claims=True, include_reason=True, verbose_mode=False)
        metric.measure(LLMTestCase(input='Check only support for this claim in its cited material.',
                                   actual_output=claim, retrieval_context=contexts))
        return {'score': metric.score, 'reason': metric.reason}

    return judge
