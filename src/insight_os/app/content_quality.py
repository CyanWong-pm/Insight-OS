"""Offline, revision-bound content checks (not semantic truth verification)."""
from __future__ import annotations

import re
from collections import Counter

from bs4 import BeautifulSoup

from .pipeline import _unsupported_firsthand
from .quotations import source_passages

_CITATION = re.compile(r'\[(S\d+)\]')
_BOUNDARY = re.compile(
    r'未亲测|没有.{0,12}(?:测试|试用)|未验证|未完成|待实测|待核对|待确认|尚不明确|'
    r'资料不足|价格未知|额度未知|尚未披露|仍需验证|需要进一步|仅依据|公开资料|'
    r'以官网为准|no hands.on|not (?:tested|verified)|have not (?:tested|used)|unknown|unverified', re.I)
_ATTRIBUTION = re.compile(r'官网|文档|发布页|产品方|厂商|来源|团队.{0,8}(?:称|表示)|'
                          r'according to|documentation|vendor|website|source', re.I)
_INFERENCE = re.compile(r'推断|推测|可能|假设|判断|意味着|认为|suggests?|may |might |infer', re.I)
# Only mechanically comparable tokens, deliberately not general numerical facts.
_FACTUAL_TOKEN = re.compile(r'(?<![\d.])(?:[$€£¥￥]\s*\d+(?:[.,]\d+)*|'
                            r'\d+(?:[.,]\d+)*\s*(?:美元|元/月|元/年|%|％)|'
                            r'20\d{2}[-/]\d{1,2}[-/]\d{1,2}|20\d{2}年\d{1,2}月\d{1,2}日)')
_LABELS = {
    'revision_binding': '指定修订与冻结材料', 'evidence': '来源材料可用性',
    'references': '来源引用完整性', 'claim_quotes': '研究主张逐字引文',
    'article_quotes': '正文逐字引文', 'factual_tokens': '价格和日期字面核对',
    'firsthand': '亲测措辞边界', 'attribution': '来源归因与推断标记',
    'boundaries': '公开资料与未验证边界', 'semantic_support': '语义支持度（需可选评委）',
}


def _text(value: object) -> str:
    return value if isinstance(value, str) else ''


def _records(value: object) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _normal(value: str) -> str:
    return ' '.join(value.split())


def _literal_token(value: str) -> str:
    value = re.sub(r'\s+', '', value)
    if value.startswith('$'):
        return 'USD' + value[1:]
    if value.endswith('美元'):
        return 'USD' + value[:-2]
    return value


def revision_text(revision: dict) -> str:
    """Use saved editor HTML when available; only a marked appendix is excluded.

    User-authored headings (including '来源') are ordinary article content. Older
    unmarked appendices stay in the audit rather than hiding arbitrary prose.
    """
    html = _text(revision.get('body_html'))
    body = _text(revision.get('body_md'))
    if html.strip():
        soup = BeautifulSoup(html, 'html.parser')
        marker = soup.find('hr', id='publication-scope')
        if marker:
            # Discard all nodes after the exact generated marker, even nested
            # siblings. It is a persisted publication boundary, not a heading.
            for node in list(marker.next_elements):
                if getattr(node, 'parent', None):
                    node.extract()
            marker.extract()
        for node in soup.select('script, style'):
            node.decompose()
        for node in soup.find_all(['p', 'li', 'h1', 'h2', 'h3', 'h4', 'blockquote', 'tr']):
            node.insert_after('\n')
        body = soup.get_text(' ', strip=False)
    body = re.sub(r'\[\[(S\d+)\]\]\(#[^)]+\)', r'[\1]', body)
    body = re.sub(r'\[([^\]\n]+)\]\([^\n)]*\)', r'\1', body)
    return body.strip()


def text_units(text: str) -> list[str]:
    """Keep complete quotes/decimal amounts and attach citations before splitting.

    A terminal period may touch its citation directly. Terminal punctuation
    inside a quote becomes a boundary at the closing quote when followed by a
    citation or end of line; punctuation within an unfinished/inline quote is
    retained. This prevents a neighboring sentence lending its cited context.
    """
    units = []
    for line in text.splitlines():
        start, quote, quote_start = 0, '', 0
        index = 0
        while index < len(line):
            char = line[index]
            closed_quote = False
            if char in '“「"' and not quote:
                quote = {'“': '”', '「': '」', '"': '"'}[char]
                quote_start = index + 1
            elif quote and char == quote:
                quote = ''
                closed_quote = True
            if quote or (not closed_quote and char not in '。！？!?.'):
                index += 1
                continue
            tail = re.match(r'(?:\s*\[S\d+\])*', line[index + 1:])
            period_end = char == '.' and (index + 1 == len(line)
                or line[index + 1].isspace() or _CITATION.match(line, index + 1))
            quoted_end = (closed_quote
                and re.search(r'[。！？!?.](?:\s*\[S\d+\])*$', line[quote_start:index])
                and (tail.end() > 0 or not line[index + 1:].strip()))
            boundary = not quote and (char in '。！？!?' or period_end or quoted_end)
            if boundary:
                end = index + 1 + tail.end()
                units.append(line[start:end].strip())
                start, index = end, end - 1
            index += 1
        if line[start:].strip():
            units.append(line[start:].strip())
    return [unit for unit in units if unit.strip('# -*\t')]


def boundary_only(text: str) -> bool:
    pending = re.search(r'未亲测|没有.{0,12}(?:测试|试用|完成)|未验证|未完成|待实测|待核对|待确认|'
                        r'尚不明确|资料不足|价格未知|额度未知|尚未披露|仍需验证|需要进一步|以官网为准|'
                        r'no hands.on|not (?:tested|verified)|have not (?:tested|used)|unknown|unverified', text, re.I)
    return bool(pending) and not _CITATION.search(text) and not _FACTUAL_TOKEN.search(text) and not re.search(
        r'支持|保证|能够|实现|治愈|(?:我|我们).{0,8}(?:已|亲测|实测)|'
        r'\b(?:supports?|guarantees?|cures?|we tested|I tested)\b', text, re.I)


def frozen_research(draft: dict, revision: dict) -> dict:
    # AppStore revision bodies are immutable and research is frozen on the draft.
    # A portable input may additionally carry its own revision research snapshot.
    value = revision.get('research') if 'research' in revision else draft.get('research')
    return value if isinstance(value, dict) else {}


def summarize(checks: list[dict]) -> dict:
    counts = Counter(check['status'] for check in checks)
    return {'passed': counts['pass'], 'failed': counts['fail'],
            'warnings': counts['warning'], 'not_run': counts['not_run']}


def evaluate_draft_quality(draft: dict, revision: dict) -> dict:
    """Audit frozen material and one saved body without models, I/O or mutation.

    A passing rule is a structural/literal check only. It cannot establish that
    a paraphrase follows from its citation, or that the source itself is true.
    """
    research = frozen_research(draft, revision)
    issues: list[dict] = []
    by_check: dict[str, list[str]] = {key: [] for key in _LABELS}

    def issue(check: str, code: str, severity: str, message: str, *, source_id: str = '', block_id: str = '') -> None:
        # IDs/messages are safe display data, never provider configuration/errors.
        record = {'code': code, 'severity': severity, 'message': message[:500]}
        if source_id:
            record['source_id'] = source_id[:80]
        if block_id:
            record['block_id'] = block_id[:80]
        issues.append(record)
        by_check[check].append(severity)

    number = revision.get('revision')
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        issue('revision_binding', 'invalid_revision', 'error', '请提供明确的已保存修订号；不会回退到当前正文。')
        number = None
    if revision.get('draft_id') and revision['draft_id'] != draft.get('id'):
        issue('revision_binding', 'revision_draft_mismatch', 'error', '修订不属于此稿件；请重新读取指定修订。')
    body = revision_text(revision)
    title = _text(revision.get('title'))
    units = text_units(body)
    if not body:
        issue('evidence', 'empty_body', 'error', '此修订没有可核查正文。')
    source_map: dict[str, dict] = {}
    for source in _records(research.get('sources')):
        sid = _text(source.get('id'))
        if not re.fullmatch(r'S\d+', sid):
            issue('references', 'invalid_source_id', 'error', '冻结来源 ID 无效，应保留 S1 等稳定标识。')
            continue
        if sid in source_map:
            issue('references', 'duplicate_source', 'error', '来源 ID 重复，无法唯一核对；请检查冻结研究材料。', source_id=sid)
            continue
        source_map[sid] = source
    honest_partial = bool(units) and all(boundary_only(unit) for unit in units)
    if not any(_text(s.get('excerpt')).strip() for s in source_map.values()):
        issue('evidence', 'honest_partial' if honest_partial else 'no_evidence', 'warning' if honest_partial else 'error',
              '材料不足；保留未知与待验证说明，补充来源后再判断。' if honest_partial else '没有可核对的冻结摘录；请补充材料或明确只保留未知说明。')

    for index, claim in enumerate(_records(research.get('claims')), 1):
        bid = _text(claim.get('id')) or f'C{index}'
        ids = claim.get('source_ids')
        if not isinstance(ids, list) or not ids or any(not isinstance(sid, str) for sid in ids):
            issue('claim_quotes', 'missing_claim_sources', 'error', '研究主张缺少有效 source_ids；请明确引用来源。', block_id=bid)
            continue
        quotes = claim.get('source_quotes')
        quotes = quotes if isinstance(quotes, dict) else {}
        if set(quotes) - set(ids):
            issue('claim_quotes', 'quote_source_mismatch', 'error', '引文包含该主张未引用的来源；请逐项匹配 source_ids。', block_id=bid)
        passage_ids = claim.get('source_quote_ids')
        for sid in ids:
            source = source_map.get(sid)
            if source is None:
                issue('references', 'unknown_source', 'error', '主张引用的来源不在冻结材料中。', source_id=sid, block_id=bid)
                continue
            quote = _text(quotes.get(sid))
            excerpt = _text(source.get('excerpt'))
            if not quote.strip():
                issue('claim_quotes', 'missing_claim_quote', 'error', '请为此主张的每个引用来源提供逐字摘录。', source_id=sid, block_id=bid)
            elif _normal(quote) not in _normal(excerpt):
                issue('claim_quotes', 'claim_quote_not_in_source', 'error', '引文不在该来源摘录中；请从此来源重新选取原文。', source_id=sid, block_id=bid)
            if passage_ids is not None:
                passages = {p['id']: p['text'] for p in source_passages(sid, excerpt)}
                pid = passage_ids.get(sid) if isinstance(passage_ids, dict) else None
                if not isinstance(pid, str) or pid not in passages or (quote and _normal(passages[pid]) != _normal(quote)):
                    issue('claim_quotes', 'invalid_quote_reference', 'error', 'quote ID 必须属于此来源并与保存的引文一致。', source_id=sid, block_id=bid)
        claim_text = _text(claim.get('text'))
        if claim.get('kind') == 'fact' and not _ATTRIBUTION.search(claim_text):
            issue('attribution', 'unattributed_source_claim', 'warning', '公开页面事实应写明“官网称/文档写明”等归因。', block_id=bid)
        if claim.get('kind') in {'inference', 'verdict'} and not _INFERENCE.search(claim_text):
            issue('attribution', 'unmarked_inference', 'warning', '请把推断或判断与来源原话区分，标明“可能/推断/判断”。', block_id=bid)

    for index, unit in enumerate([title, *units]):
        if not unit:
            continue
        bid = 'title' if index == 0 else f'body-{index}'
        ids = list(dict.fromkeys(_CITATION.findall(unit)))
        cited = [source_map[sid] for sid in ids if sid in source_map]
        for sid in ids:
            if sid not in source_map:
                issue('references', 'unknown_source', 'error', '正文引用不在冻结来源中；请修正引用或补充来源。', source_id=sid, block_id=bid)
            elif not _text(source_map[sid].get('excerpt')).strip():
                issue('evidence', 'empty_source_excerpt', 'error', '被引用来源没有正文摘录，不能作为支持材料。', source_id=sid, block_id=bid)
        for quote in re.findall(r'[“「"]([^”」"\n]+)[”」"]', unit):
            if len(quote.strip()) >= 8 and not any(_normal(quote) in _normal(_text(s.get('excerpt'))) for s in cited):
                issue('article_quotes', 'quote_not_in_cited_source', 'error', '正文引号内文字未见于该句所引来源；请核对原文或移除逐字引用形式。', block_id=bid)
        for token in _FACTUAL_TOKEN.findall(unit):
            if not ids:
                issue('factual_tokens', 'uncited_factual_token', 'error', f'价格/日期 {token[:60]} 缺少就近引用；请给出来源与适用范围。', block_id=bid)
            elif not any(_literal_token(token) in {_literal_token(t) for t in _FACTUAL_TOKEN.findall(_text(s.get('excerpt')))} for s in cited):
                issue('factual_tokens', 'unmatched_factual_token', 'error', f'价格/日期 {token[:60]} 不在该句来源摘录中；核对数值、日期与计费周期。字面不匹配不等于事实必错。', block_id=bid)
        if _unsupported_firsthand(unit, [{'id': sid, 'excerpt': _text(s.get('excerpt'))} for sid, s in source_map.items()]):
            issue('firsthand', 'unsupported_firsthand', 'error', '公开资料不能证明作者亲测；请移除体验结论，或明确归因并逐字引用来源。', block_id=bid)
        if index and not ids and not boundary_only(unit) and not unit.lstrip().startswith('#'):
            issue('references', 'uncited_statement', 'warning', '此句未标注来源；事实请补引用，观点请标记为判断。', block_id=bid)
    if research.get('limitations') and not _BOUNDARY.search(body):
        issue('boundaries', 'missing_boundary_disclosure', 'warning', '冻结研究含未验证限制；请在正文说明公开资料范围和仍待核对的内容。')

    checks = []
    for key, label in _LABELS.items():
        severity = by_check[key]
        status = 'fail' if 'error' in severity else 'warning' if severity else 'pass'
        detail = f'发现 {len(severity)} 项需核对。' if severity else '此项结构或字面规则未发现问题；不代表语义真实。'
        if key == 'semantic_support':
            status, detail = 'not_run', '未调用模型。引用存在、引文匹配均不能证明该来源支持整句主张，也不能证明来源真实。'
        checks.append({'id': key, 'label': label, 'status': status, 'detail': detail})
    return {'schema_version': 1, 'revision': number, 'checks': checks, 'issues': issues,
            'summary': summarize(checks), 'judge': {'status': 'not_run', 'detail': '默认离线；语义评委未启用。'}}
