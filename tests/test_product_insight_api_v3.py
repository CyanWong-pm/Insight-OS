from fastapi.testclient import TestClient
from insight_os.app.api import create_app


def test_candidate_points_to_latest_released_product_edition(tmp_path):
    from datetime import datetime
    from insight_os.app.daily_brief import BEIJING
    from insight_os.app.product_editorial import register_items

    app = create_app(tmp_path, start_worker=False)
    store = app.state.store
    store.upsert_candidates([{"id":"a","name":"A","website":"https://example.org"}])
    with store.connection(write=True) as db:
        for day in ("2026-11-24", "2026-11-25"):
            register_items(db, day, [{"id":"daily-a","candidate_id":"a","title":"A","content":"Source " + day}])
        db.execute("""UPDATE product_editorial_items SET state='reviewing',
                    commission='{"origin":"leader","question":"How?"}' WHERE edition_date='2026-11-25'""")
    with TestClient(app,base_url="http://127.0.0.1") as client:
        for minute, day, state in ((29,"2026-11-24","candidate"),(30,"2026-11-25","reviewing")):
            app.state.daily_brief.clock = lambda: datetime(2026,11,25,6,minute,tzinfo=BEIJING)
            edition = client.get("/api/bootstrap").json()["product_editions"]["a"]
            assert (edition["edition_date"],edition["item_id"],edition["state"]) == (day,"daily-a",state)
            assert edition["intro"] == "Source " + day and edition["leader_selected"] == (minute == 30)
            assert client.get("/api/candidates/a/insight").json()["daily_editorial"]["edition_date"] == day

def test_readonly_validation_and_idempotency(tmp_path):
    app=create_app(tmp_path,start_worker=False)
    store=app.state.store
    store.upsert_candidates([{'id':'a','name':'A','website':'https://a.example','note':'PRIVATE'}])
    with TestClient(app,base_url="http://127.0.0.1") as client:
        for _ in range(2):
            response=client.get('/api/candidates/a/insight')
            assert response.status_code==200
            assert response.json()['current'] is None
        assert store.list_jobs()==[]
        assert client.post('/api/candidates/a/insight',json={'angle':'a'*1001}).status_code==422
        assert client.post('/api/candidates/a/insight',json={'extra':True}).status_code==422
        assert client.post('/api/candidates/a/insight',json={'source_urls':['http://127.0.0.1']}).status_code==400
        assert client.post('/api/candidates/missing/insight',json={}).status_code==404
        first=client.post('/api/candidates/a/insight',json={'angle':'angle','request_key':'key'})
        assert first.status_code==200,first.text
        assert client.post('/api/candidates/a/insight',json={'angle':'angle','request_key':'key'}).json()['id']==first.json()['id']
        assert client.post('/api/candidates/a/insight',json={'angle':'other','request_key':'key'}).status_code==409
        snapshot_id=store.get_candidate('a')['latest_material_snapshot_id']
        response=client.get('/api/material-snapshots/'+snapshot_id)
        assert response.status_code==200
        assert 'PRIVATE' not in response.text
        assert client.put('/api/candidates/a/insight/pin',json={'revision_id':None}).status_code==200
        assert store.list_drafts()==[]

def test_history_materials_and_model_artifact_privacy(tmp_path):
    from test_product_insight_store_v3 import start,result
    app=create_app(tmp_path,start_worker=False)
    store=app.state.store
    job,claim,snapshot=start(store)
    data=result(snapshot,'pending')
    data['provenance']['model_calls']=[{'id':'call','stage':'composition','provider':'test','model':'text','input_sha256':'hash','output_path':'private-model-response.json','created_at':'2026-11-16T00:00:00+00:00','status':'completed','raw_response':'PRIVATE_RESPONSE'}]
    text=store.publish_product_insight(job['id'],data,milestone='text',expected_attempt_id=claim['attempt_id'])
    with TestClient(app,base_url='http://127.0.0.1') as client:
        view=client.get('/api/candidates/a/insight').json()
        assert view['current']['id']==text['id']
        assert view['active_job_id']==job['id']
        response=client.get('/api/candidates/a/insight/revisions/'+text['id'])
        assert 'PRIVATE_RESPONSE' not in response.text and 'private-model-response.json' not in response.text
        assert response.json()['provenance']['model_calls'][0]['output_path'] is None
        before=len(store.list_jobs())
        assert client.get('/api/candidates/a/insight/revisions').status_code==200
        assert len(store.list_jobs())==before
        assert client.post('/api/candidates/a/insight',json={'source_urls':['https://example.org']*6}).status_code==422
        assert client.post('/api/candidates/a/insight',json={'source_urls':['https://user:pass@example.org']}).status_code==400
        assert client.post('/api/candidates/a/insight',json={},headers={'origin':'https://evil.example'}).status_code==403
        supplementary=client.post('/api/candidates/a/insight',json={'source_urls':['https://example.org/extra']})
        assert supplementary.status_code==200,supplementary.text
        successor=store.get_material_snapshot(supplementary.json()['options']['material_snapshot_id'])
        assert successor['parent_snapshot_id']==snapshot['id']
        assert successor['candidate_public']['source_urls']==['https://example.org/extra']
        assert store.get_material_snapshot(snapshot['id'])==snapshot

def test_safe_retryability_and_budget_projection():
    from insight_os.app.api import public_job
    base={'kind':'product_insight','status':'failed','options':{'budget':{'max_model_calls':8,'max_page_requests':7,'max_media_download_requests':3,'max_screenshots':1}},'checkpoint':{'budget_used':{'model_calls':2,'page_requests':3},'request_ledger':[],'published_milestones':{'text':'readable','media':None}}}
    assert public_job(base)['retryable'] is True
    assert public_job(base)['budget_summary']['model_calls']=={'used':2,'limit':8}
    uncertain={**base,'checkpoint':{**base['checkpoint'],'request_ledger':[{'kind':'model','status':'reserved','artifact_path':'PRIVATE_PATH'}]}}
    assert public_job(uncertain)['retryable'] is False
    exhausted={**base,'checkpoint':{**base['checkpoint'],'budget_used':{'model_calls':8}}}
    assert public_job(exhausted)['retryable'] is False
    completed={**base,'checkpoint':{**base['checkpoint'],'published_milestones':{'media':'done'}}}
    assert public_job(completed)['retryable'] is False
    assert 'PRIVATE_PATH' not in str(public_job(uncertain))
