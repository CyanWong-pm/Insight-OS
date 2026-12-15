import pytest
from insight_os.app.store import AppStore

def test_atomic_collect_saves_candidates_for_leader_selection(tmp_path, monkeypatch):
    store=AppStore(tmp_path)
    job=store.create_job('collect'); claim=store.claim_job()
    items=[{'id':str(i),'name':str(i),'website':f'https://example.org/{i}'} for i in range(6)]
    original=store._insert_snapshot
    count=0
    def fail(db,snapshot):
        nonlocal count
        count+=1
        if count==3: raise RuntimeError('insert failure')
        return original(db,snapshot)
    monkeypatch.setattr(store,'_insert_snapshot',fail)
    with pytest.raises(RuntimeError): store.complete_collect(job['id'],{'candidates':items},expected_attempt_id=claim['attempt_id'])
    assert store.list_candidates()==[]
    assert len(store.list_jobs())==1
    monkeypatch.setattr(store,'_insert_snapshot',original)
    store.complete_collect(job['id'],{'candidates':items},expected_attempt_id=claim['attempt_id'])
    store.complete_collect(job['id'],{'candidates':items},expected_attempt_id=claim['attempt_id'])
    assert len(store.list_candidates())==6
    assert not [j for j in store.list_jobs() if j['kind']=='product_insight']
    assert store.selected_candidate() is None
    assert store.list_drafts()==[]
    assert all(c['latest_material_snapshot_id'] for c in store.list_candidates())

def test_worker_dispatch_publishes_real_revision_and_next_candidate_runs(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from insight_os.app.worker import AppWorker
    from test_product_insight_store_v3 import result
    store=AppStore(tmp_path)
    for name in ('a','b'):
        store.upsert_candidates([{'id':name,'name':name,'website':f'https://{name}.example'}])
        store.create_product_insight_job(name,origin='automatic',angle=None,source_urls=[],requested_visuals=False,request_key=None)
    def run(**kwargs):
        assert kwargs['capture_page'] is None
        assert callable(kwargs['inspect_image'])
        if kwargs['candidate']['id']=='a': raise RuntimeError('First candidate failed')
        data=result(kwargs['snapshot'],'pending')
        data['plan']['candidate_id']='b'
        kwargs['publish'](data,'text')
        assert store.get_product_insight('b')['current']['media_status']=='pending'
        data['media_status']='not_needed'
        return data
    monkeypatch.setitem(sys.modules,'insight_os.app.product_insight_pipeline',SimpleNamespace(run_product_insight=run))
    worker=AppWorker(store,lambda:{})
    assert worker.run_once() and worker.run_once()
    assert worker.run_once() is False
    assert sorted(job['status'] for job in store.list_jobs())==['completed','failed']
    assert len(store.list_product_insight_revisions('b'))==2
    assert store.list_drafts()==[]

def test_retry_rejects_uncertain_model_reservation_without_requeue(tmp_path):
    from insight_os.app.store import StateError
    store=AppStore(tmp_path)
    store.upsert_candidates([{'id':'a','name':'A'}])
    job=store.create_product_insight_job('a',origin='user_requested',angle=None,source_urls=[],requested_visuals=False,request_key=None)
    attempt=store.claim_job()
    checkpoint={'budget_used':{'model_calls':1},'request_ledger':[{'id':'paid','kind':'model','status':'reserved','artifact_path':None}]}
    store.update_job(job['id'],checkpoint=checkpoint,expected_attempt_id=attempt['attempt_id'])
    store.cancel_job(job['id'])
    with pytest.raises(StateError): store.retry_job(job['id'])
    assert store.get_job(job['id'])['status']=='cancelled'
    assert store.get_job(job['id'])['checkpoint']==checkpoint
    assert len(store.list_jobs())==1
