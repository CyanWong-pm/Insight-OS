from uuid import uuid4
import hashlib
import io
import json
from pathlib import Path
from PIL import Image
from insight_os.app.source_assets import register_source_png, inspect_from_manifest, source_fingerprint
from insight_os.app.publication_media import registered_asset

ROOT = Path('.insight/test-tmp-v3-pipeline')

def test_registered_png_and_bound_host_review():
    root = ROOT / ('assets-test-'+uuid4().hex)
    out = io.BytesIO(); Image.new('RGB', (40, 30), 'blue').save(out, format='PNG')
    source = {'id':'A1','origin_page_url':'https://example.com/','origin_asset_url':'https://example.com/a.png','source_refs':[]}
    asset = {**source, **register_source_png(out.getvalue(), root, source)}
    assert registered_asset(root, asset['filename']).is_file()
    inspector = inspect_from_manifest(root)
    assert inspector(registered_asset(root, asset['filename']), asset) is None
    manifest = root / 'cache/product-insight/image-reviews.json'; manifest.parent.mkdir(parents=True,exist_ok=True)
    record = {'id':'I1','asset_id':'A1','reviewer_type':'host_review','model_or_host':'test host','reviewed_at':'2026-11-16T00:00:00Z','result':'accepted','reasons':['Actual pixels inspected'],'file_sha256':asset['sha256'],'source_fingerprint':source_fingerprint(asset),'content_role':'product_ui'}
    manifest.write_text(json.dumps({'schema_version':1,'reviews':[record]}))
    assert inspector(registered_asset(root, asset['filename']), asset)['result'] == 'accepted'
    asset['origin_page_url'] = 'https://different.example/'
    assert inspector(registered_asset(root, asset['filename']), asset) is None

import pytest
from insight_os.app.source_assets import acquire_source_assets
from insight_os.app.product_insight_pipeline import DEFAULT_BUDGET
from insight_os.app import source_reader


def test_images_require_actual_review_and_resume_uses_cached_png(monkeypatch):
    root=ROOT/uuid4().hex
    image=io.BytesIO(); Image.new('RGB',(30,20),'green').save(image,format='PNG')
    calls=[]; states=[]
    monkeypatch.setattr(source_reader,'validate_public_url',lambda u:(u,'example.com',443,['93.184.216.34']))
    monkeypatch.setattr(source_reader,'_request',lambda *a:(calls.append(a) or (200,{'content-type':'image/png'},image.getvalue())))
    ref={'material_snapshot_id':'M1','source_id':'S1','passage_id':None}
    snapshot={'candidate_id':'C1','sources':[{'id':'S1','url':'https://example.com/'}],'asset_candidates':[{'id':'A1','origin_page_url':'https://example.com/','origin_asset_url':'https://example.com/ui.png','source_refs':[ref]}]}
    plan={'visual_tasks':[{'id':'V1','block_id':'B1','kind':'official_image','purpose':'审核界面','candidate_urls':['https://example.com/ui.png'],'source_refs':[ref],'asset_ids':[]}]}
    from insight_os.app.product_insight_pipeline import BudgetLedger
    ledger=BudgetLedger({},root/'cache',states.append)
    args=dict(snapshot=snapshot,plan=plan,data_dir=root,budget={**DEFAULT_BUDGET,'_ledger':ledger},budget_used=ledger.state['budget_used'],checkpoint=states.append,cancelled=lambda:False)
    assets,gaps,used=acquire_source_assets(**args)
    assert assets[0]['verification_status']=='fetched_unreviewed' and assets[0]['adoption_status']=='not_selected'
    assert used['media_download_requests']==1 and gaps
    def inspect(path,asset):
        return {'id':'I1','asset_id':asset['id'],'reviewer_type':'host_review','model_or_host':'controlled actual pixel inspector','reviewed_at':'2026-11-16T00:00:00Z','result':'accepted','reasons':['Matches intended UI'],'file_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'source_fingerprint':source_fingerprint(asset),'content_role':'product_ui'}
    assets,gaps,used=acquire_source_assets(**args,inspect_image=inspect)
    assert assets[0]['verification_status']=='verified' and assets[0]['adoption_status']=='selected'
    assert used['media_download_requests']==1 and len(calls)==1


def test_raster_registry_rejects_corruption_and_symlink():
    root=ROOT/uuid4().hex
    with pytest.raises(Exception): register_source_png(b'<svg/>',root,{})
    out=io.BytesIO(); Image.new('RGB',(10,10)).save(out,format='PNG')
    asset=register_source_png(out.getvalue(),root,{})
    path=root/'assets'/asset['filename']; original=path.read_bytes(); path.write_bytes(b'broken')
    with pytest.raises(KeyError): registered_asset(root,asset['filename'])
    path.unlink(); target=root/'target.png'; target.write_bytes(original); path.symlink_to(target.resolve())
    with pytest.raises(KeyError): registered_asset(root,asset['filename'])


def test_registry_rejects_symlinks_even_within_assets_directory():
    root=ROOT/uuid4().hex
    out=io.BytesIO(); Image.new('RGB',(10,10)).save(out,format='PNG')
    asset=register_source_png(out.getvalue(),root,{})
    path=root/'assets'/asset['filename']; data=path.read_bytes(); path.unlink()
    target=path.parent/'other.png'; target.write_bytes(data); path.symlink_to(target.resolve())
    with pytest.raises(KeyError): registered_asset(root,asset['filename'])


def test_native_inspection_uses_pixels_and_never_trusts_model_hashes(monkeypatch):
    from types import SimpleNamespace
    from insight_os.app.source_assets import make_image_inspector
    from insight_os.research.lib.llm import providers
    root=ROOT/uuid4().hex; out=io.BytesIO(); Image.new('RGB',(12,12),'blue').save(out,format='PNG')
    meta={'id':'A1','origin_page_url':'https://example.com/','origin_asset_url':'https://example.com/ui.png','source_refs':[],'purpose':'inspect UI','kind':'official_image'}
    meta.update(register_source_png(out.getvalue(),root,meta)); path=registered_asset(root,meta['filename']); calls=[]
    class Client:
        def generate_image_json(self,model,prompt,image_bytes):
            calls.append((model,image_bytes)); return {'result':'accepted','content_role':'product_ui','reasons':['Visible CSV review rows'],'file_sha256':'forged','asset_id':'forged'}
    monkeypatch.setattr(providers,'resolve_runtime',lambda _: (SimpleNamespace(provider='deepseek',model='deepseek-flash'),Client()))
    inspector=make_image_inspector({},root)
    assert inspector.needs_model(path,meta)
    inspection=inspector(path,meta)
    assert calls==[('deepseek-flash',path.read_bytes())]
    assert inspection['asset_id']=='A1' and inspection['file_sha256']==meta['sha256']
    assert inspection['source_fingerprint']==source_fingerprint(meta)
    monkeypatch.setattr(providers,'resolve_runtime',lambda _: (SimpleNamespace(provider='deepseek',model='deepseek-chat'),Client()))
    assert make_image_inspector({},root)(path,meta) is None


def test_capture_honors_explicit_official_page_over_launch_reference(monkeypatch):
    root=ROOT/uuid4().hex; seen=[]
    official='https://example.com/'; launch='https://launch.example/product'
    monkeypatch.setattr(source_reader,'validate_public_url',lambda u:(u,'example.com',443,['93.184.216.34']))
    refs=[{'material_snapshot_id':'M1','source_id':'S1','passage_id':None},{'material_snapshot_id':'M1','source_id':'S2','passage_id':None}]
    snapshot={'candidate_id':'C1','sources':[{'id':'S1','url':launch},{'id':'S2','url':official}],'asset_candidates':[]}
    plan={'visual_tasks':[{'id':'V1','block_id':'B1','kind':'official_page_capture','purpose':'官方首页展示','source_refs':refs,'candidate_urls':[official],'asset_ids':[]}]}
    def capture(url,target,cancelled):
        seen.append(url); Image.new('RGB',(100,100),'white').save(target,format='PNG')
        return {'path':str(target),'page_url':url,'viewport':{'width':100,'height':100},'captured_at':'2026-11-16T00:00:00Z','scope':'public_page'}
    assets,gaps,used=acquire_source_assets(snapshot=snapshot,plan=plan,data_dir=root,budget=DEFAULT_BUDGET,budget_used={},checkpoint=lambda _:None,cancelled=lambda:False,capture_page=capture)
    assert seen==[official] and assets[0]['origin_page_url']==official
    assert assets[0]['verification_status']=='fetched_unreviewed' and used['screenshots']==1


def test_capture_transport_is_concurrent_and_prefers_validated_ipv4(monkeypatch):
    import asyncio
    import threading
    import time
    from insight_os.app.source_assets import _fetch_capture_resource
    active=0; maximum=0; addresses=[]; lock=threading.Lock()
    monkeypatch.setattr(source_reader,'validate_public_url',lambda u:(u,'example.com',443,['2606:4700:4700::1111','93.184.216.34']))
    def request(url,host,port,address,timeout,max_bytes):
        nonlocal active,maximum
        assert timeout<=8 and max_bytes==4_000_000
        with lock: active+=1; maximum=max(maximum,active); addresses.append(address)
        time.sleep(0.02)
        with lock: active-=1
        return 200,{'content-type':'text/css'},b'body{}'
    monkeypatch.setattr(source_reader,'_request',request)
    async def fetch_all():
        return await asyncio.gather(*(asyncio.to_thread(_fetch_capture_resource,'https://example.com/'+str(i)) for i in range(4)))
    assert len(asyncio.run(fetch_all()))==4
    assert maximum>1 and addresses==['93.184.216.34']*4


def test_planned_asset_ids_cannot_adopt_unfetched_candidates():
    root=ROOT/uuid4().hex
    ref={'material_snapshot_id':'M1','source_id':'S1','passage_id':None}
    plan={'visual_tasks':[{'id':'V1','block_id':'B1','kind':'official_image','purpose':'界面','source_refs':[ref],'candidate_urls':[],'asset_ids':['invented-ready-asset'],'status':'ready'}]}
    snapshot={'candidate_id':'C1','sources':[{'id':'S1','url':'https://example.com/'}],'asset_candidates':[]}
    assets,gaps,used=acquire_source_assets(snapshot=snapshot,plan=plan,data_dir=root,budget=DEFAULT_BUDGET,budget_used={},checkpoint=lambda _:None,cancelled=lambda:False)
    assert assets==[] and plan['visual_tasks'][0]['asset_ids']==[]
    assert plan['visual_tasks'][0]['status']=='missing'


def test_capture_blocks_private_websocket_before_creating_page(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from playwright import async_api
    from insight_os.app.source_assets import capture_public_page
    root=ROOT/uuid4().hex; root.mkdir(parents=True); registered=[]
    websocket=SimpleNamespace(url='ws://127.0.0.1:9999/private',close=AsyncMock(),connect_to_server=AsyncMock(side_effect=AssertionError('Must never connect')))
    async def route_ws(pattern,handler):
        registered.append(pattern); await handler(websocket)
    page=SimpleNamespace(goto=AsyncMock(),wait_for_timeout=AsyncMock(),title=AsyncMock(return_value='Official product'),locator=lambda _:SimpleNamespace(inner_text=AsyncMock(return_value='Public product workflow. '*10)),url='https://example.com/',screenshot=AsyncMock())
    async def new_page():
        assert registered==['**/*']; return page
    context=SimpleNamespace(route_web_socket=route_ws,route=AsyncMock(),new_page=new_page)
    browser=SimpleNamespace(new_context=AsyncMock(return_value=context),close=AsyncMock())
    class Engine:
        async def __aenter__(self): return SimpleNamespace(chromium=SimpleNamespace(launch=AsyncMock(return_value=browser)))
        async def __aexit__(self,*_): return None
    monkeypatch.setattr(async_api,'async_playwright',Engine)
    monkeypatch.setattr(source_reader,'validate_public_url',lambda u:(u,'example.com',443,['93.184.216.34']))
    capture_public_page('https://example.com/',root/'capture.png',lambda:False)
    websocket.close.assert_awaited_once(); websocket.connect_to_server.assert_not_awaited()

@pytest.mark.parametrize('same_purpose',[True,False])
def test_shared_candidate_inventory_unique_and_review_scoped_to_purpose(monkeypatch,same_purpose):
    from insight_os.app.product_insight_pipeline import BudgetLedger
    root=ROOT/uuid4().hex; downloads=[]; inspections=[]
    png=io.BytesIO(); Image.new('RGB',(30,20),'blue').save(png,format='PNG')
    monkeypatch.setattr(source_reader,'validate_public_url',lambda u:(u,'example.com',443,['93.184.216.34']))
    monkeypatch.setattr(source_reader,'_request',lambda *a:(downloads.append(a) or (200,{'content-type':'image/png'},png.getvalue())))
    ref={'material_snapshot_id':'M1','source_id':'S1','passage_id':None}
    snapshot={'candidate_id':'C1','sources':[{'id':'S1','url':'https://example.com/'}],'asset_candidates':[{'id':'A1','origin_page_url':'https://example.com/','origin_asset_url':'https://example.com/ui.png','source_refs':[ref]}]}
    plan={'visual_tasks':[{'id':'V'+str(i),'block_id':'B'+str(i),'kind':'official_image','purpose':'same' if same_purpose else 'purpose'+str(i),'source_refs':[ref],'candidate_urls':['https://example.com/ui.png'],'asset_ids':[]} for i in (1,2)]}
    def inspect(path,asset):
        inspections.append(asset['purpose'])
        return {'id':'I'+str(len(inspections)),'asset_id':asset['id'],'reviewer_type':'vision_model','model_or_host':'controlled pixel reader','reviewed_at':'2026-11-16T00:00:00Z','result':'accepted','reasons':['Supports this purpose'],'content_role':'product_ui','file_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'source_fingerprint':source_fingerprint(asset)}
    inspect.uses_model=True
    ledger=BudgetLedger({},root/'cache',lambda _:None)
    assets,_,used=acquire_source_assets(snapshot=snapshot,plan=plan,data_dir=root,budget={**DEFAULT_BUDGET,'_ledger':ledger},budget_used=ledger.state['budget_used'],checkpoint=lambda _:None,cancelled=lambda:False,inspect_image=inspect)
    expected=1 if same_purpose else 2
    assert len(assets)==len({a['id'] for a in assets})==expected
    assert len(inspections)==used['model_calls']==expected
    assert used['media_download_requests']==len(downloads)==1
    for task in plan['visual_tasks']:
        assert len(task['asset_ids'])==1
        asset=next(a for a in assets if a['id']==task['asset_ids'][0])
        assert asset['inspection']['asset_id']==asset['id'] and asset['purpose']==task['purpose']
