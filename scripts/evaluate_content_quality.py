#!/usr/bin/env python3
"""Reproduce offline checks on JSON bundles or manually authored controls."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from insight_os.app.content_quality import evaluate_draft_quality

PROVENANCE = 'manually authored synthetic controls; not human-gold or live validation'


def _read(path: Path) -> dict:
    if path.stat().st_size > 5_000_000:
        raise ValueError('JSON input exceeds 5 MB')
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('JSON input must be an object')
    return value


def _bundle(value: dict) -> tuple[dict, dict]:
    if not isinstance(value.get('draft'), dict) or not isinstance(value.get('revision'), dict):
        raise ValueError('input must contain draft and revision objects')
    return value['draft'], value['revision']


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--input', type=Path, help='JSON containing frozen draft and explicit revision objects')
    inputs.add_argument('--benchmark', type=Path, help='manually authored synthetic cases.json')
    parser.add_argument('--output', type=Path, help='write report JSON (otherwise stdout)')
    parser.add_argument('--judge', choices=['none', 'deepeval'], default='none')
    parser.add_argument('--allow-model-calls', action='store_true', help='explicitly permit sending cited material to configured provider')
    parser.add_argument('--provider', help='explicit existing provider adapter name; keys read from its environment variable only')
    parser.add_argument('--model', help='explicit evaluation model name')
    parser.add_argument('--max-claims', type=int, default=8)
    parser.add_argument('--max-model-calls', type=int, default=32)
    args = parser.parse_args(argv)
    if args.judge != 'none' and not args.allow_model_calls:
        parser.error('--judge deepeval requires --allow-model-calls; default is offline')
    if args.judge != 'none' and args.benchmark:
        parser.error('controlled benchmark is offline; optional judging accepts one --input bundle')
    if args.judge != 'none' and (not args.provider or not args.model):
        parser.error('optional judge requires explicit --provider and --model')
    try:
        if args.benchmark:
            value = _read(args.benchmark)
            if not isinstance(value.get('cases'), list) or not value['cases']:
                raise ValueError('benchmark requires a nonempty cases array')
            records = []
            for case in value['cases']:
                report = evaluate_draft_quality(*_bundle(case))
                expected = case.get('expected') or {}
                codes = {issue['code'] for issue in report['issues']}
                matched = (bool(report['summary']['failed']) == expected.get('failed')
                           and set(expected.get('codes', [])) <= codes
                           and not set(expected.get('absent_codes', [])) & codes
                           and report['judge']['status'] == 'not_run')
                records.append({'id': case['id'], 'label': case['label'], 'matched': matched, 'report': report})
            matched_count = sum(case['matched'] for case in records)
            report = {'schema_version': 1, 'label_provenance': PROVENANCE, 'case_count': len(records),
                      'matched': matched_count, 'cases': records}
            exit_code = 0 if matched_count == len(records) else 1
        else:
            draft, revision = _bundle(_read(args.input))
            if args.judge == 'none':
                report = evaluate_draft_quality(draft, revision)
            else:
                from insight_os.app.content_quality_judge import evaluate_with_judge, make_deepeval_judge
                from insight_os.research.lib.llm.providers import PROVIDER_REGISTRY, resolve_runtime
                if args.provider not in PROVIDER_REGISTRY:
                    raise ValueError('unknown provider; choose an existing provider adapter')
                key_name = PROVIDER_REGISTRY[args.provider]['api_key_env']
                runtime, client = resolve_runtime({'provider': args.provider, 'model': args.model,
                                                   key_name: os.environ.get(key_name, '')})
                if client is None:
                    raise ValueError('selected provider has no configured API key')
                judge = make_deepeval_judge(client, model=runtime.model, max_model_calls=args.max_model_calls)
                report = evaluate_with_judge(draft, revision, enabled=True, judge=judge, max_claims=args.max_claims)
            exit_code = 1 if report['summary']['failed'] else 0
            if args.judge != 'none' and report['judge']['status'] in {'not_run', 'warning'}:
                exit_code = 2
        payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(payload, encoding='utf-8')
        else:
            sys.stdout.write(payload)
        return exit_code
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Input errors are actionable, but never print provider response bodies.
        message = str(exc) if isinstance(exc, ValueError) else '输入或输出文件无效，请检查 JSON 对象与文件路径。'
        sys.stderr.write(f'content quality: {message[:300]}\n')
        return 2
    except Exception:
        sys.stderr.write('content quality: 可选评委未能创建；请确认 quality extra（deepeval==4.3.4）与显式模型配置。\n')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
