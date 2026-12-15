from copy import deepcopy
import pytest
from insight_os.app.store import AppStore, StateError

@pytest.fixture
def store(tmp_path):
    return AppStore(tmp_path)

def start(store, origin='user_requested'):
    store.upsert_candidates([{'id':'a','name':'A','website':'https://a.example'}])
    job=store.create_product_insight_job('a',origin=origin,angle=None,source_urls=[],requested_visuals=False,request_key=None)
    claim=store.claim_job()
    snapshot=store.get_material_snapshot(job['options']['material_snapshot_id'])
    return job, claim, snapshot

def result(snapshot, media='not_needed'):
    return {'title':'A','material_snapshot':snapshot,'plan':{'schema_version':1,'id':'plan','candidate_id':'a','material_snapshot_id':snapshot['id'],'angle':'','reader':'reader','goal':'product_reading','reader_promise':'A','questions':[],'preliminary_claims':[],'block_plan':[],'followup_tasks':[],'visual_tasks':[],'omissions':[],'gaps':[],'input_fingerprint':snapshot['fingerprint'],'provenance':{'method_version':'1','prompt_version':'1','provider':'test','model':'test'}},'blocks':[],'assets':[],'gaps':[],'provenance':{'job_id':'','input_snapshot_id':snapshot['id'],'input_fingerprint':snapshot['fingerprint'],'method_version':'1','prompt_version':'1','reader_fingerprint':'reader','model_calls':[],'budget':{},'budget_used':{},'reference_repairs':[],'source_ref_map':[],'scope_note':''},'reading_status':'partial','media_status':media}

def test_text_media_immutable_and_pin_race(store):
    job, claim, snapshot=start(store)
    data=result(snapshot,'pending')
    text=store.publish_product_insight(job['id'],data,milestone='text',expected_attempt_id=claim['attempt_id'])
    assert store.get_job(job['id'])['status']=='running'
    store.pin_product_insight('a',None)
    data['media_status']='not_needed'
    done=store.complete_product_insight(job['id'],data,expected_attempt_id=claim['attempt_id'])
    assert done['status']=='completed'
    assert store.get_product_insight('a')['pinned_revision_id'] is None
    assert store.get_product_insight_revision('a',text['id'])['media_status']=='pending'
    assert len(store.list_product_insight_revisions('a'))==2

def test_snapshot_collision_and_stale_attempt(store):
    job, claim, snapshot=start(store)
    changed=deepcopy(snapshot); changed['candidate_public']['name']='B'
    with pytest.raises(ValueError):
        store.save_material_snapshot(changed,job_id=job['id'],expected_attempt_id=claim['attempt_id'])
    store.recover_jobs(); new=store.claim_job()
    with pytest.raises(StateError):
        store.publish_product_insight(job['id'],result(snapshot),milestone='media',expected_attempt_id=claim['attempt_id'])
    assert store.get_job(job['id'])['attempt_id']==new['attempt_id']

def test_research_freezes_material(store):
    job,claim,snapshot=start(store)
    store.complete_product_insight(job['id'],result(snapshot),expected_attempt_id=claim['attempt_id'])
    research=store.create_job('research',candidate_id='a')
    assert research['checkpoint']['product_insight_material_snapshot']==snapshot
    assert research['checkpoint']['product_insight_snapshot']['candidate_id']=='a'

def test_automatic_revision_does_not_replace_pin(store):
    job, claim, snapshot=start(store)
    first=store.complete_product_insight(job['id'],result(snapshot),expected_attempt_id=claim['attempt_id'])
    revision_id=first['result']['insight_revision_id']
    store.pin_product_insight('a',revision_id)
    automatic=store.create_product_insight_job('a',origin='automatic',angle=None,source_urls=[],requested_visuals=False,request_key=None)
    claim=store.claim_job()
    store.complete_product_insight(automatic['id'],result(snapshot),expected_attempt_id=claim['attempt_id'])
    assert store.get_product_insight('a')['current']['id']==revision_id
    assert len(store.list_product_insight_revisions('a'))==2
    store.upsert_candidates([{'id':'a','name':'Renamed','website':'https://a.example'}])
    assert store.get_candidate('a')['pinned_insight_revision_id']==revision_id
    store.upsert_candidates([{'id':'b','name':'B','website':'https://b.example'}])
    with pytest.raises(KeyError): store.pin_product_insight('b',revision_id)

def test_material_successor_and_no_final_pending(store):
    job, claim, snapshot=start(store)
    changed=deepcopy(snapshot)
    changed.update(id='successor',parent_snapshot_id=snapshot['id'])
    changed['candidate_public']['description']='New original text'
    from insight_os.app.source_contracts import snapshot_fingerprint
    changed['fingerprint']=snapshot_fingerprint(changed)
    store.save_material_snapshot(changed,job_id=job['id'],expected_attempt_id=claim['attempt_id'])
    assert store.get_material_snapshot(snapshot['id'])==snapshot
    with pytest.raises(ValueError): store.complete_product_insight(job['id'],result(changed,'pending'),expected_attempt_id=claim['attempt_id'])

def test_initialization_preserves_existing_draft_bytes(tmp_path):
    import sqlite3
    import hashlib
    database=tmp_path/'app.sqlite3'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE drafts (id TEXT PRIMARY KEY,candidate_id TEXT NOT NULL,payload TEXT NOT NULL)')
        db.execute('CREATE TABLE revisions (draft_id TEXT NOT NULL,revision INTEGER NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(draft_id,revision))')
        payload='{"id":"draft","body_html":"<p>Edited by user</p>","revision":4}'
        db.execute('INSERT INTO drafts VALUES(?,?,?)',('draft','a',payload))
        db.execute('INSERT INTO revisions VALUES(?,?,?)',('draft',4,payload))
    before=hashlib.sha256(payload.encode()).hexdigest()
    AppStore(tmp_path)
    with sqlite3.connect(database) as db:
        assert all(hashlib.sha256(db.execute(f'SELECT payload FROM {table}').fetchone()[0].encode()).hexdigest()==before for table in ('drafts','revisions'))

def test_late_old_publication_does_not_drop_supplemental_snapshot(store):
    job,claim,snapshot=start(store)
    successor_job=store.create_product_insight_job('a',origin='user_requested',angle='second',source_urls=['https://example.org/new'],requested_visuals=False,request_key=None)
    successor_id=successor_job['options']['material_snapshot_id']
    store.publish_product_insight(job['id'],result(snapshot,'pending'),milestone='text',expected_attempt_id=claim['attempt_id'])
    assert store.get_candidate('a')['latest_material_snapshot_id']==successor_id
    next_job=store.create_product_insight_job('a',origin='user_requested',angle='third',source_urls=[],requested_visuals=False,request_key=None)
    assert store.get_material_snapshot(next_job['options']['material_snapshot_id'])['candidate_public']['source_urls']==['https://example.org/new']

def test_deduplicated_alias_keeps_its_own_exact_request(store):
    store.upsert_candidates([{'id':'a','name':'A','source_urls':['https://example.org/new']}])
    args=dict(origin='user_requested',angle=None,requested_visuals=False)
    first=store.create_product_insight_job('a',source_urls=[],request_key='one',**args)
    alias=store.create_product_insight_job('a',source_urls=['https://example.org/new'],request_key='two',**args)
    assert first['id']==alias['id']
    again=AppStore(store.data_dir).create_product_insight_job('a',source_urls=['https://example.org/new'],request_key='two',**args)
    assert again['id']==first['id']
    with pytest.raises(StateError): store.create_product_insight_job('a',source_urls=[],request_key='two',**args)

def test_bootstrap_summary_follows_pin_not_newest_automatic(store):
    job,claim,snapshot=start(store)
    first=result(snapshot)
    first['title']='Pinned title'
    first['plan']['questions']=['Which reader task?']
    first['plan']['reader_promise']='A compact promise'
    first['summary_zh']='Alpha 为独立开发者整理产品资料。'
    finished=store.complete_product_insight(job['id'],first,expected_attempt_id=claim['attempt_id'])
    store.pin_product_insight('a',finished['result']['insight_revision_id'])
    auto=store.create_product_insight_job('a',origin='automatic',angle=None,source_urls=[],requested_visuals=False,request_key=None)
    attempt=store.claim_job(); latest=result(snapshot); latest['title']='Automatic title'
    store.complete_product_insight(auto['id'],latest,expected_attempt_id=attempt['attempt_id'])
    candidate=store.list_candidates()[0]
    assert candidate['insight_summary']=={'title':'Pinned title','summary':'Alpha 为独立开发者整理产品资料。','reader_question':'Which reader task?','reading_status':'partial','media_status':'not_needed','created_at':store.get_product_insight('a')['current']['created_at']}

def test_optional_product_overview_persists_and_is_public(store):
    job,claim,snapshot=start(store)
    data=result(snapshot)
    data['summary_zh']='Alpha 是面向独立开发者的资料整理工具，把分散链接整理成可核对的产品介绍。'
    data['plan']['reader_promise']='读完能判断是否适合你'
    done=store.complete_product_insight(job['id'],data,expected_attempt_id=claim['attempt_id'])
    revision=store.get_product_insight_revision('a',done['result']['insight_revision_id'])
    assert revision['summary_zh']==data['summary_zh']
    assert store.list_candidates()[0]['insight_summary']['summary']==data['summary_zh']
    assert store.get_product_insight('a')['current']['summary_zh']==data['summary_zh']


def test_legacy_overview_projection_uses_plain_intro_without_mutating_revision(store):
    job,claim,snapshot=start(store)
    data=result(snapshot)
    data['plan']['reader_promise']='读完能判断产品是否适合你'
    data['blocks']=[{'id':'intro','kind':'text','title':'产品介绍','reader_question':'是什么？','purpose':'介绍产品','body_md':'**Alpha** 是面向独立开发者的资料整理工具，帮助把链接整理成介绍。[S1-Q1] `S2`','source_refs':[],'claim_refs':[],'asset_refs':[],'limitations':[],'visual_state':'omitted','omission_reason':'纯文字介绍'}]
    done=store.complete_product_insight(job['id'],data,expected_attempt_id=claim['attempt_id'])
    revision_id=done['result']['insight_revision_id']
    with store.connection() as db:
        before=db.execute('SELECT payload FROM product_insight_revisions WHERE id=?',(revision_id,)).fetchone()[0]
    assert store.get_candidate('a')['insight_summary']['summary']=='Alpha 是面向独立开发者的资料整理工具，帮助把链接整理成介绍。'
    assert 'summary_zh' not in store.get_product_insight_revision('a',revision_id)
    with store.connection() as db:
        assert db.execute('SELECT payload FROM product_insight_revisions WHERE id=?',(revision_id,)).fetchone()[0]==before


def test_legacy_meta_copy_is_not_a_product_overview(store):
    job,claim,snapshot=start(store)
    data=result(snapshot)
    data['plan']['reader_promise']='读完能判断产品是否适合你'
    data['blocks']=[{'id':'meta','kind':'text','title':'阅读目标','reader_question':'了解什么？','purpose':'阅读目标','body_md':'读完本文，你将了解这个产品的定位和适用人群。','source_refs':[],'claim_refs':[],'asset_refs':[],'limitations':[],'visual_state':'omitted','omission_reason':'文字'}]
    store.complete_product_insight(job['id'],data,expected_attempt_id=claim['attempt_id'])
    assert store.get_candidate('a')['insight_summary']['summary']=='公开资料已整理，打开查看产品拆解'


@pytest.mark.parametrize('bad_summary',[None,{},[],42,True])
def test_new_optional_overview_rejects_non_string(store,bad_summary):
    job,claim,snapshot=start(store)
    data=result(snapshot); data['summary_zh']=bad_summary
    with pytest.raises(ValueError):
        store.publish_product_insight(job['id'],data,milestone='text',expected_attempt_id=claim['attempt_id'])
    assert store.list_product_insight_revisions('a')==[]
