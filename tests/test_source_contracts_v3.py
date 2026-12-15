import copy
import json
from pathlib import Path

import pytest

from insight_os.app.source_contracts import normalize_source_references, resolve_homepage, validate_snapshot, validate_insight, snapshot_fingerprint


@pytest.fixture
def rakazo():
    return json.loads((Path(__file__).parent / 'fixtures/product-insight-v3/rakazo-discovery.json').read_text())


def test_unknown_comment_link_is_retained_without_maker_identity(rakazo):
    original = copy.deepcopy(rakazo)
    clean, repairs = normalize_source_references(rakazo)
    assert clean['id'] == rakazo['id']
    assert 'https://rakazo.com/' in clean['source_urls']
    assert clean['website_resolution']['status'] == 'candidate'
    assert clean['feedback'][0]['author_role'] == 'unknown'
    assert clean['existing_article'] == original['existing_article']
    assert rakazo == original
    assert repairs == []


def test_only_existing_passage_repairs_parent_and_grounding_stays_exact(rakazo):
    # Raw discovery records have no passages array: derive only from saved text.
    rakazo['breakdown'] = {'status':'ready', 'source_ids':['S1-Q3'], 'grounding':{'summary':['S1-Q3']}}
    clean, repairs = normalize_source_references(rakazo)
    assert clean['breakdown']['source_ids'] == ['S1']
    assert clean['breakdown']['grounding']['summary'] == ['S1-Q3']
    assert repairs[0]['raw'] == 'S1-Q3' and repairs[0]['normalized'] == 'S1'
    rakazo['breakdown']['source_ids'] = ['S1-Q999', 'S999']
    clean, repairs = normalize_source_references(rakazo)
    assert clean['breakdown']['status'] != 'ready'
    assert repairs[0]['normalized'] is None
    assert clean['breakdown']['source_ids'] == ['S1-Q999', 'S999']


def test_forged_passage_cannot_authorize_repair(rakazo):
    rakazo['sources'][0]['passages'] = [{'id':'S1-Q999','text':'not in original'}]
    rakazo['breakdown'] = {'status':'ready','source_ids':['S1-Q999']}
    clean, repairs = normalize_source_references(rakazo)
    assert repairs[0]['normalized'] is None
    assert clean['breakdown']['status'] != 'ready'


def test_null_source_urls_accepted(rakazo):
    rakazo['source_urls'] = None
    clean, _ = normalize_source_references(rakazo)
    assert clean['website_resolution']['status'] == 'candidate'


def test_resolution_requires_read_page_identity_evidence(rakazo):
    assert resolve_homepage(rakazo, rakazo['sources'], material_snapshot_id='snap')['status'] == 'candidate'
    page = {'id':'S3','url':'https://rakazo.com/','kind':'homepage','title':'Rakazo', 'excerpt':'Rakazo AI teammates', 'passages':[]}
    resolved = resolve_homepage(rakazo, [page], material_snapshot_id='snap')
    assert resolved['status'] == 'resolved'
    assert resolved['evidence_refs'] == [{'material_snapshot_id':'snap','source_id':'S3','passage_id':None}]
    page['title'] = 'Unrelated'; page['excerpt'] = 'Other product'
    assert resolve_homepage(rakazo, [page], material_snapshot_id='snap')['status'] != 'resolved'


@pytest.mark.parametrize('url', ['http://127.0.0.1/rakazo','https://user:pass@rakazo.com','https://www.producthunt.com/r/rakazo'])
def test_unsafe_or_platform_links_never_resolve(rakazo, url):
    page = {'id':'S3','url':url,'kind':'homepage','title':'Rakazo','excerpt':'Rakazo AI'}
    assert resolve_homepage(rakazo,[page],material_snapshot_id='snap')['status'] != 'resolved'


def test_deduplicate_links_and_reject_legacy_fingerprint(rakazo):
    rakazo['source_urls'] = ['https://RAKAZO.com/?utm_source=test', 'https://rakazo.com/']
    rakazo['breakdown'] = {'status':'ready','schema_version':3,'source_fingerprint':'wrong','source_ids':['S1']}
    clean, _ = normalize_source_references(rakazo)
    assert clean['source_urls'].count('https://rakazo.com/') == 1
    assert clean['breakdown']['status'] != 'ready'


def test_snapshot_and_insight_reject_cross_snapshot_reference():
    snapshot = {'id':'a','candidate_id':'one','sources':[{'id':'S1','excerpt':'one','passages':[{'id':'S1-Q1','text':'one'}]}]}
    assert validate_snapshot(snapshot)  # incomplete records cannot be promoted
    result = {'material_snapshot':snapshot,'plan':{},'blocks':[{'id':'B1','source_refs':[{'material_snapshot_id':'b','source_id':'S1','passage_id':'S1-Q1'}]}], 'assets':[], 'provenance':{},'gaps':[]}
    assert any('material_snapshot_id' in e for e in validate_insight(result))


def test_snapshot_allows_community_source_urls_and_hash_is_time_independent():
    import hashlib
    source = {'id':'S1','title':'Discussion','url':'https://www.reddit.com/r/SideProject/comments/example/',
              'requested_url':'https://www.reddit.com/r/SideProject/comments/example/',
              'kind':'community_post','excerpt':'Original discussion', 'passages':[{'id':'S1-Q1','text':'Original discussion'}],
              'fetched_at':'2026-11-16T00:00:00+00:00','source_date':None,'truncated':False,'redirects':[],
              'content_sha256':hashlib.sha256(b'Original discussion').hexdigest(), 'attribution':'community_sample'}
    snapshot = {'id':'a','candidate_id':'one','collection_job_id':None,'parent_snapshot_id':None,'created_at':'2026-11-16T00:00:00+00:00',
                'discovery_window':{'start':None,'end':None},'product_type':'unknown','candidate_public':{},
                'canonical_homepage':{'status':'unresolved','original_url':'','canonical_url':None,'evidence_refs':[],'reason':'Unknown'},
                'sources':[source],'source_reads':[],'asset_candidates':[],'limitations':[],'reference_repairs':[]}
    snapshot['fingerprint'] = snapshot_fingerprint(snapshot)
    assert validate_snapshot(snapshot) == []
    reread = copy.deepcopy(snapshot)
    reread['created_at'] = '2026-11-17T00:00:00+00:00'
    reread['sources'][0]['fetched_at'] = reread['created_at']
    assert snapshot_fingerprint(reread) == snapshot['fingerprint']
    reread['sources'][0]['excerpt'] = 'Changed at the same URL'
    assert snapshot_fingerprint(reread) != snapshot['fingerprint']
    assert validate_snapshot(reread)


def test_review_f1_missing_source_id_cannot_publish_claim(tmp_path):
    from insight_os.app.store import AppStore
    from test_product_insight_store_v3 import start, result
    store = AppStore(tmp_path)
    job, claim, snapshot = start(store)
    data = result(snapshot)
    data['plan']['preliminary_claims'] = [{'id':'C1','text':'Unsupported claim', 'kind':'fact',
        'source_refs':[{'material_snapshot_id':'wrong-snapshot','passage_id':'S99-Q99'}], 'conditions':[]}]
    errors = validate_insight(data)
    assert any('source_refs[0].source_id' in error for error in errors)
    with pytest.raises(ValueError, match='source_id'):
        store.publish_product_insight(job['id'], data, milestone='text', expected_attempt_id=claim['attempt_id'])
    assert store.list_product_insight_revisions('a') == []


@pytest.mark.parametrize('field', ['source_refs','evidence_refs','result_source_refs'])
@pytest.mark.parametrize('malformed', [None, {}, 'S1', [None], ['S1'], [[]], [{}],
    [{'material_snapshot_id':'M1','source_id':[]}],
    [{'material_snapshot_id':{},'source_id':'S1','passage_id':[]}],
    [{'source_id':'S1','passage_id':None}]])
def test_reference_container_shapes_return_errors(field, malformed):
    from test_product_insight_pipeline_v3 import material
    snapshot = material()
    data = {'material_snapshot':snapshot,'plan':{'candidate_id':'C1','material_snapshot_id':'M1',
        'block_plan':[{'evidence_needs':[{'question':'q',field:malformed}]}]},
        'blocks':[], 'assets':[], 'gaps':[], 'provenance':{}}
    errors = validate_insight(data)
    assert any(field in error for error in errors)


@pytest.mark.parametrize('key, malformed', [('plan', []), ('blocks', {}), ('blocks', [None]),
    ('assets', [None]), ('gaps', 'invalid'), ('provenance', []), ('material_snapshot', []),
    ('material_snapshot', {'sources':[None]}), ('material_snapshot', {'sources':None})])
def test_malformed_model_objects_fail_without_validator_exceptions(key, malformed):
    data = {'material_snapshot':{},'plan':{},'blocks':[],'assets':[],'gaps':[],'provenance':{}}
    data[key] = malformed
    assert validate_insight(data)


def test_source_ref_map_preserves_original_scope_and_validates_final_scope():
    from test_product_insight_pipeline_v3 import material
    snapshot = material()
    data = {'material_snapshot':snapshot,'plan':{'candidate_id':'C1','material_snapshot_id':'M1'},
            'blocks':[], 'assets':[], 'gaps':[], 'provenance':{'source_ref_map':[
                {'from':{'material_snapshot_id':'old','source_id':'S7','passage_id':'S7-Q1'},
                 'to':{'material_snapshot_id':'M1','source_id':'S1','passage_id':'S1-Q1'}}]}}
    assert validate_insight(data) == []
    data['provenance']['source_ref_map'][0]['to'].pop('source_id')
    assert any('source_ref_map[0].to.source_id' in error for error in validate_insight(data))


@pytest.mark.parametrize('mapping', [None, {}, [None], [{}], [{'from':{}, 'to':{}}]])
def test_source_ref_map_rejects_malformed_mappings_safely(mapping):
    from test_product_insight_pipeline_v3 import material
    data = {'material_snapshot':material(),'plan':{'candidate_id':'C1','material_snapshot_id':'M1'},
            'blocks':[], 'assets':[], 'gaps':[], 'provenance':{'source_ref_map':mapping}}
    assert any('source_ref_map' in error for error in validate_insight(data))


def test_snapshot_homepage_evidence_refs_requires_parent_id():
    from test_product_insight_pipeline_v3 import material
    snapshot = material()
    snapshot['canonical_homepage']['evidence_refs'] = [{'material_snapshot_id':'M1','passage_id':'S1-Q1'}]
    snapshot['fingerprint'] = snapshot_fingerprint(snapshot)
    assert any('canonical_homepage.evidence_refs[0].source_id' in error for error in validate_snapshot(snapshot))
