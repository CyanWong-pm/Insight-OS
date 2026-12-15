"""Pure source identity and reference checks shared by discovery and insights.

These functions never fetch a URL or change a caller's persisted records.
"""
from __future__ import annotations

import copy
import hashlib
import html
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .product_brief import compute_brief_source_hash
from .quotations import source_passages


def _url(value: str, *, allow_platforms: bool = False) -> str:
    from .discovery import product_url
    return product_url(value, allow_platforms=allow_platforms)


def _product_url(value: str) -> str:
    clean = _url(value)
    host = (urlsplit(clean).hostname or '').removeprefix('www.')
    return '' if host == 'producthunt.com' or host.endswith('.producthunt.com') else clean


def _matches(candidate: dict, text: str) -> bool:
    ignored = {'the', 'for', 'and', 'app', 'tool', 'tools', 'mcp', 'agent', 'agents', 'platform'}
    name = str(candidate.get('name', '')).lower().strip()
    if len(name) >= 2 and re.search(r'[\u3400-\u9fff]',name) and name in text.lower():
        return True
    tokens = set(re.findall(r'[a-z0-9]{3,}', name)) - ignored
    return bool(tokens & set(re.findall(r'[a-z0-9]+', text.lower())))


def _links(candidate: dict, sources: list[dict]) -> list[str]:
    links = []
    for source in sources:
        for literal in re.findall(r'https?://[^\s<>\]\)\"\']+', html.unescape(str(source.get('excerpt', '')))):
            url = _product_url(literal)
            if not url:
                continue
            parts = urlsplit(url)
            identity = (parts.hostname or '') + (parts.path if parts.hostname == 'github.com' else '')
            if _matches(candidate, identity) and url not in links:
                links.append(url)
    return links


def resolve_homepage(candidate: dict, sources: list[dict], *, material_snapshot_id: str) -> dict:
    original = str((candidate.get('website_resolution') or {}).get('original_url') or candidate.get('website') or '')
    urls = list(dict.fromkeys(filter(None, (_product_url(u) for u in [candidate.get('website', ''), *(candidate.get('source_urls') or []), *_links(candidate, [*(candidate.get('sources') or []), *sources])]))))
    for source in sources:
        url = _product_url(source.get('url', ''))
        if (url and source.get('kind') in {'homepage', 'repository'}
                and _matches(candidate, str(source.get('title', '')) + ' ' + str(source.get('excerpt', '')))
                and (url in urls or _url(source.get('requested_url', '')) == _url(original))):
            return {'status':'resolved', 'original_url':original, 'canonical_url':url,
                    'evidence_refs':[{'material_snapshot_id':material_snapshot_id, 'source_id':source['id'], 'passage_id':None}],
                    'reason':'Read public page identifies the product; this is not effectiveness or legal identity verification.'}
    return {'status':'candidate' if urls else 'unresolved', 'original_url':original,
            'canonical_url':urls[0] if urls else None, 'evidence_refs':[],
            'reason':'Explicit public URL awaits a matching product page.' if urls else 'No safe explicit product URL has been established.'}


def normalize_source_references(candidate: dict) -> tuple[dict, list[dict]]:
    clean = copy.deepcopy(candidate)
    sources = clean.get('sources') or []
    source_ids = {s.get('id') for s in sources}
    passages = {p.get('id'):s.get('id') for s in sources
                for p in (s.get('passages') if 'passages' in s else source_passages(str(s.get('id')), str(s.get('excerpt') or '')))
                if re.fullmatch(re.escape(str(s.get('id'))) + r'-Q\d+', str(p.get('id', '')))
                and p.get('text') and p['text'] in str(s.get('excerpt') or '')}
    repairs = []
    brief = clean.get('breakdown') or {}
    def visit(value, path):
        if not isinstance(value, dict):
            return
        for key, item in value.items():
            if key == 'grounding':
                continue
            if key in {'source_ids', 'feedback_source_ids'} and isinstance(item, list):
                for index, raw in enumerate(item):
                    if raw in source_ids:
                        continue
                    normalized = passages.get(raw)
                    repairs.append({'path':f'{path}.{key}[{index}]', 'raw':raw, 'normalized':normalized,
                                    'reason':'existing_passage_parent' if normalized else 'unknown_reference',
                                    'recorded_at':datetime.now(timezone.utc).isoformat()})
                    if normalized:
                        item[index] = normalized
                    else:
                        brief['status'] = 'invalid'
            elif isinstance(item, dict):
                visit(item, f'{path}.{key}')
    visit(brief, 'breakdown')
    if brief.get('status') == 'ready' and (brief.get('schema_version') != 3 or brief.get('source_fingerprint') != compute_brief_source_hash(sources)):
        brief['status'] = 'legacy' if brief.get('schema_version') != 3 else 'invalid'
    urls = list(dict.fromkeys(filter(None, (_product_url(url) for url in [*(clean.get('source_urls') or []), *_links(clean, sources)]))))
    if urls:
        clean['source_urls'] = urls
    resolution = resolve_homepage(clean, sources, material_snapshot_id=str(clean.get('latest_material_snapshot_id') or ''))
    clean['website_resolution'] = resolution
    if resolution['status'] == 'resolved':
        clean['website'] = resolution['canonical_url']
    return clean, repairs


def snapshot_fingerprint(snapshot: dict) -> str:
    """Hash content and provenance, excluding read timestamps and opaque IDs."""
    value = copy.deepcopy(snapshot)
    for key in ('id', 'fingerprint', 'created_at', 'collection_job_id', 'parent_snapshot_id'):
        value.pop(key, None)
    for collection, fields in (('sources', ('fetched_at',)), ('source_reads', ('attempted_at','id')), ('reference_repairs', ('recorded_at',))):
        records = value.get(collection)
        if isinstance(records, list):
            for record in records:
                if isinstance(record, dict):
                    for field in fields:
                        record.pop(field, None)
    def without_snapshot_ids(item):
        if isinstance(item, dict):
            return {k:without_snapshot_ids(v) for k,v in item.items() if k != 'material_snapshot_id'}
        if isinstance(item, list):
            return [without_snapshot_ids(v) for v in item]
        return item
    return hashlib.sha256(json.dumps(without_snapshot_ids(value), sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _object_list(value, path: str, errors: list[str]) -> list[dict]:
    if not isinstance(value, list):
        errors.append(path + ' must be a list of objects')
        return []
    objects = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            errors.append(f'{path}[{index}] must be an object')
        else:
            objects.append(item)
    return objects


def _source_ref_errors(ref, snapshot: dict, path: str, *, original_scope: bool = False) -> list[str]:
    if not isinstance(ref, dict):
        return [path + ' must be a SourceRef object']
    errors = []
    snapshot_id = ref.get('material_snapshot_id')
    if not isinstance(snapshot_id, str) or not snapshot_id:
        errors.append(path + '.material_snapshot_id must be a nonempty string')
    elif not original_scope and snapshot_id != snapshot.get('id'):
        errors.append(path + '.material_snapshot_id does not match the frozen snapshot')
    sid = ref.get('source_id')
    if not isinstance(sid, str) or not re.fullmatch(r'S\d+', sid):
        errors.append(path + '.source_id must be an existing parent source ID')
        sid = None
    pid = ref.get('passage_id')
    if pid is not None and (not isinstance(pid, str) or not sid or not re.fullmatch(re.escape(sid) + r'-Q\d+', pid)):
        errors.append(path + '.passage_id must be a passage ID of this parent or null')
        pid = None
    # A mapping's original endpoint belongs to its historical snapshot. Only the
    # final endpoint can be checked against the current snapshot's saved text.
    if original_scope:
        return errors
    sources = snapshot.get('sources')
    source = next((s for s in sources if isinstance(s, dict) and sid and s.get('id') == sid), None) if isinstance(sources, list) else None
    if sid and source is None:
        errors.append(path + '.source_id is not an existing parent source')
    if source is not None and pid is not None:
        passages = source.get('passages')
        if not isinstance(passages, list) or not any(isinstance(p, dict) and p.get('id') == pid for p in passages):
            errors.append(path + '.passage_id is not an existing passage of this parent')
    return errors


def _reference_errors(value, snapshot: dict, path: str) -> list[str]:
    errors = []
    if isinstance(value, dict):
        if 'source_id' in value:
            errors.extend(_source_ref_errors(value, snapshot, path))
        for key, item in value.items():
            child_path = path + '.' + key
            if key in {'source_refs', 'evidence_refs', 'result_source_refs'}:
                if not isinstance(item, list):
                    errors.append(child_path + ' must be a list of SourceRef objects')
                    continue
                for index, ref in enumerate(item):
                    errors.extend(_source_ref_errors(ref, snapshot, f'{child_path}[{index}]'))
            elif key == 'source_ref_map':
                if not isinstance(item, list):
                    errors.append(child_path + ' must be a list of reference mappings')
                    continue
                for index, mapping in enumerate(item):
                    mapping_path = f'{child_path}[{index}]'
                    if not isinstance(mapping, dict):
                        errors.append(mapping_path + ' must be an object')
                        continue
                    errors.extend(_source_ref_errors(mapping.get('from'), snapshot, mapping_path + '.from', original_scope=True))
                    errors.extend(_source_ref_errors(mapping.get('to'), snapshot, mapping_path + '.to'))
            elif key in {'preliminary_claims', 'block_plan', 'evidence_needs', 'followup_tasks', 'visual_tasks', 'omissions', 'gaps'}:
                records = _object_list(item, child_path, errors)
                for index, record in enumerate(records):
                    errors.extend(_reference_errors(record, snapshot, f'{child_path}[{index}]'))
            else:
                errors.extend(_reference_errors(item, snapshot, child_path))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            errors.extend(_reference_errors(item, snapshot, f'{path}[{index}]'))
    return errors


def validate_snapshot(snapshot: dict) -> list[str]:
    if not isinstance(snapshot, dict):
        return ['snapshot must be an object']
    errors = []
    required = ('id','candidate_id','created_at','discovery_window','product_type','candidate_public','canonical_homepage','sources','source_reads','asset_candidates','limitations','reference_repairs','fingerprint')
    for key in required:
        if key not in snapshot:
            errors.append('snapshot.' + key + ' is required')
    seen = set()
    sources = _object_list(snapshot.get('sources', []), 'sources', errors)
    for index, source in enumerate(sources):
        prefix = f'sources[{index}]'
        sid = source.get('id')
        if not isinstance(sid, str) or not re.fullmatch(r'S\d+', sid) or sid in seen:
            errors.append(prefix + '.id must be a unique parent source')
        if isinstance(sid, str):
            seen.add(sid)
        for key in ('title','url','requested_url','kind','excerpt','passages','fetched_at','source_date','truncated','redirects','content_sha256','attribution'):
            if key not in source:
                errors.append(prefix + '.' + key + ' is required')
        if not _url(source.get('url', ''), allow_platforms=True):
            errors.append(prefix + '.url is not a safe public URL')
        if source.get('content_sha256') != hashlib.sha256(str(source.get('excerpt', '')).encode()).hexdigest():
            errors.append(prefix + '.content_sha256 does not match saved text')
        seen_passages = set()
        for passage in _object_list(source.get('passages', []), prefix + '.passages', errors):
            pid = passage.get('id')
            if not isinstance(pid, str) or not re.fullmatch(re.escape(str(sid)) + r'-Q\d+', pid) or pid in seen_passages:
                errors.append(prefix + '.passages contains an invalid or duplicate passage')
            if isinstance(pid, str):
                seen_passages.add(pid)
            if not isinstance(passage.get('text'), str) or not passage['text'] or not isinstance(source.get('excerpt'), str) or passage['text'] not in source['excerpt']:
                errors.append(prefix + '.passage text is not from saved source text')
    errors.extend(_reference_errors(snapshot, snapshot, 'snapshot'))
    if snapshot.get('fingerprint') != snapshot_fingerprint(snapshot):
        errors.append('snapshot.fingerprint does not match content')
    return errors


def validate_insight(result: dict) -> list[str]:
    if not isinstance(result, dict):
        return ['insight must be an object']
    snapshot = result.get('material_snapshot')
    errors = validate_snapshot(snapshot)
    if not isinstance(snapshot, dict):
        snapshot = {}
    records = {}
    for key in ('plan','provenance'):
        value = result.get(key)
        if not isinstance(value, dict):
            errors.append(key + ' must be an object')
            records[key] = {}
        else:
            records[key] = value
    for key in ('blocks','assets','gaps'):
        records[key] = _object_list(result.get(key), key, errors)
    for key, value in records.items():
        errors.extend(_reference_errors(value, snapshot, key))
    plan = records['plan']
    if plan.get('candidate_id') != snapshot.get('candidate_id'):
        errors.append('plan.candidate_id does not match snapshot')
    if plan.get('material_snapshot_id') != snapshot.get('id'):
        errors.append('plan.material_snapshot_id does not match snapshot')
    claims = {c['id'] for c in _object_list(plan.get('preliminary_claims', []), 'plan.preliminary_claims', errors) if isinstance(c.get('id'), str)}
    assets = {a['id']:a for a in records['assets'] if isinstance(a.get('id'), str)}
    for index, block in enumerate(records['blocks']):
        path = f'blocks[{index}]'
        claim_refs = block.get('claim_refs', [])
        if not isinstance(claim_refs, list) or any(not isinstance(ref, str) or ref not in claims for ref in claim_refs):
            errors.append(path + '.claim_refs contains an unknown claim or malformed list')
        asset_refs = block.get('asset_refs', [])
        if not isinstance(asset_refs, list):
            errors.append(path + '.asset_refs must be a list')
            asset_refs = []
        for aid in asset_refs:
            asset = assets.get(aid) if isinstance(aid, str) else None
            inspection = asset.get('inspection') if asset else None
            if not asset or asset.get('verification_status') != 'verified' or not asset.get('filename') or not isinstance(inspection, dict) or inspection.get('result') != 'accepted':
                errors.append(path + '.asset_refs requires a real verified and inspected asset')
        if block.get('visual_state') == 'ready' and not asset_refs:
            errors.append(path + '.visual_state ready requires an adopted asset')
    return errors
