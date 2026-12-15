from insight_os.app.product_insight_pipeline import BudgetLedger, BudgetExhausted
from pathlib import Path
import pytest

ROOT = Path('.insight/test-tmp-v3-pipeline')

def test_reservations_persist_before_calls_and_cap():
    persisted = []
    ledger = BudgetLedger({}, ROOT / 'ledger', lambda state: persisted.append(state))
    for i in range(8):
        row = ledger.reserve('model', str(i))
        assert persisted[-1]['request_ledger'][-1]['status'] == 'reserved'
        ledger.complete(row, {'result':i})
    with pytest.raises(BudgetExhausted): ledger.reserve('model', 'ninth')
    assert ledger.state['budget_used']['model_calls'] == 8

def test_reserved_requests_never_silently_replay():
    ledger = BudgetLedger({}, ROOT / 'resume', lambda _:None)
    ledger.reserve('model','same',input_sha256='hash')
    with pytest.raises(BudgetExhausted, match='unresolved'):
        ledger.cached('model','hash')

import copy
import json
import hashlib
from uuid import uuid4
from insight_os.app.product_insight_pipeline import run_product_insight, validate_insight
from insight_os.app.source_contracts import snapshot_fingerprint


def material():
    text='Product imports a CSV and lets operators review rows before exporting an approved file. Processing requires a local Python installation. Pricing is not disclosed.'
    value={'product_type':'product','id':'M1','candidate_id':'C1','created_at':'2026-11-16T00:00:00Z','discovery_window':{'start':None,'end':None},'candidate_public':{'name':'Rows','website':'https://example.com/'},'canonical_homepage':{'status':'resolved','canonical_url':'https://example.com/','original_url':'https://example.com/','evidence_refs':[],'reason':'official'},'sources':[{'id':'S1','title':'Rows workflow','url':'https://example.com/','requested_url':'https://example.com/','kind':'homepage','excerpt':text,'passages':[{'id':'S1-Q1','text':text}],'fetched_at':'2026-11-16T00:00:00Z','source_date':None,'truncated':False,'redirects':[],'content_sha256':hashlib.sha256(text.encode()).hexdigest(),'attribution':'official_statement'}],'source_reads':[],'asset_candidates':[],'limitations':[],'reference_repairs':[]}
    value['fingerprint']=snapshot_fingerprint(value); return value


def controlled_model(stage,prompt):
    material_id=json.JSONDecoder().raw_decode(prompt.split('MATERIALS\n',1)[1])[0]['id'] if 'MATERIALS\n' in prompt else 'M1'
    ref={'material_snapshot_id':material_id,'source_id':'S1','passage_id':'S1-Q1'}
    if stage=='planning':
        return {'reader':'表格审核负责人','reader_promise':'理解CSV审核到导出的流程与本地部署条件','angle':'人工审核边界','questions':['如何审核CSV行并导出？'],'preliminary_claims':[{'id':'C1','text':'官网称可审核CSV再导出','kind':'fact','source_refs':[ref],'conditions':['需本地Python']}],'block_plan':[{'id':'B1','title':'CSV审核的操作边界','reader_question':'如何审核CSV行？','purpose':'理解导出前人工决策','core_content':'导入CSV、审核行、导出','evidence_needs':[{'question':'输入输出是什么','required_kinds':['homepage'],'source_refs':[ref],'status':'supported','reason':'官网工作流'}],'visual_task_ids':[],'omission_reason':'原文足以表达三个步骤'}],'followup_tasks':[],'visual_tasks':[],'omissions':[{'topic':'定价','reason':'未披露','source_refs':[ref]}],'gaps':[]}
    return {'summary_zh':'Rows是一款面向表格审核负责人的CSV处理工具。用户先导入文件，再人工检查每一行，最后导出获批的数据。它把审核放在导出之前，适合需要保留人工决策的工作流程；运行依赖本地Python环境，价格尚未披露，实际处理效果仍需用自己的数据验证。','title':'Rows：CSV审核后导出，需本地Python','reading_status':'ready','blocks':[{'id':'B1','kind':'steps','title':'从CSV到审核结果','reader_question':'如何审核CSV行？','purpose':'理解输入、动作与结果','body_md':'据Rows官网介绍：导入CSV，人工审核行，再导出批准文件。条件是本地Python；价格未披露。建议用一份非敏感CSV测试，效果待实测。','source_refs':[ref],'claim_refs':['C1'],'asset_refs':[],'limitations':['未实测'],'visual_state':'omitted','omission_reason':'文字可表达工作流'}]}


def test_run_freezes_publish_and_resume_without_paid_calls():
    states=[]; published=[]; calls=[]
    def model(stage,prompt): calls.append(stage); return controlled_model(stage,prompt)
    def publish(result,milestone): published.append((copy.deepcopy(result),milestone)); return {'id':'R'+milestone}
    args=dict(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id='J1',snapshot=material(),options={},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=states.append,cancelled=lambda:False,publish=publish)
    result=run_product_insight(**args,saved_checkpoint={})
    assert result['reading_status']=='ready'
    assert result['media_status']=='not_needed'
    assert calls==['planning','composition']
    run_product_insight(**args,saved_checkpoint=states[-1])
    assert calls==['planning','composition']
    assert len(published)==1


def test_text_before_media_and_no_capability_is_honest():
    def model(stage,prompt):
        value=controlled_model(stage,prompt)
        if stage=='planning':
            value['visual_tasks']=[{'id':'V1','block_id':'B1','purpose':'查看审核界面','kind':'official_page_capture','claim_ids':['C1'],'source_refs':[value['preliminary_claims'][0]['source_refs'][0]],'candidate_urls':[],'required_capability':'screenshot_capture','fallback':'按公开文字说明审核步骤','status':'planned','asset_ids':[],'reason':''}]
            value['block_plan'][0]['visual_task_ids']=['V1']
        return value
    published=[]
    result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id=uuid4().hex,snapshot=material(),options={'requested_visuals':True},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint={},cancelled=lambda:False,publish=lambda r,m:(published.append((copy.deepcopy(r),m)) or {'id':m}))
    assert [p[1] for p in published]==['text','media']
    assert published[0][0]['media_status']=='pending'
    assert result['reading_status']=='ready' and result['media_status']=='unavailable'
    assert result['assets']==[] and result['gaps'][0]['kind']=='capability'


def test_reference_and_attribution_guards_allow_proposed_trials():
    result={'title':'Rows','reading_status':'ready','media_status':'not_needed','material_snapshot':material(),'plan':{**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'},'assets':[],'gaps':[],'provenance':{},'blocks':controlled_model('composition','')['blocks']}
    assert validate_insight(result)==[]
    result['blocks'][0]['body_md']='我们亲自试用后发现用户普遍好评。'
    assert any('first-hand' in e for e in validate_insight(result))
    assert any('independent' in e for e in validate_insight(result))
    result['blocks'][0]['source_refs'][0]['material_snapshot_id']='foreign'
    assert validate_insight(result)


def test_raw_response_written_before_checkpoint_completion_recovers():
    ledger=BudgetLedger({},ROOT/uuid4().hex,lambda _:None)
    row=ledger.reserve('model','planning',input_sha256='hash')
    path=Path(row['artifact_path']); path.parent.mkdir(parents=True,exist_ok=True); path.write_text('{"ok":true}')
    assert ledger.cached('model','hash')=={'ok':True}
    assert ledger.state['budget_used']['model_calls']==1


def test_real_reader_redirect_and_failed_attempts_reserve_per_request(monkeypatch):
    from insight_os.app import source_reader
    root=ROOT/uuid4().hex; events=[]
    ledger=BudgetLedger({},root,lambda state:events.append(state))
    monkeypatch.setattr(source_reader,'validate_public_url',lambda u,**kw:(u,'example.com',443,['93.184.216.34']))
    requests=[]
    def request(url,*_):
        assert events[-1]['request_ledger'][-1]['status']=='reserved'
        requests.append(url)
        if len(requests)<3: return 302,{'location':'/hop'+str(len(requests))},b''
        return 200,{'content-type':'text/html'},b'<html><title>Rows</title><main>'+b'CSV review workflow and export conditions. '*10+b'</main></html>'
    monkeypatch.setattr(source_reader,'_request',request)
    source_reader.fetch_page('https://example.com/',before_request=lambda url:ledger.reserve('page',url))
    assert len(requests)==3 and ledger.state['budget_used']['base_page_requests']==3
    with pytest.raises(BudgetExhausted): ledger.reserve('page','https://example.com/fourth')
    for round_number in (1,2):
        for _ in range(2): ledger.reserve('page','https://example.com/',round_number=round_number)
    assert ledger.state['budget_used']['page_requests']==7
    with pytest.raises(BudgetExhausted): ledger.reserve('page','https://example.com/',round_number=2)


def test_invalid_models_preserve_readable_evidence_with_bounded_calls():
    calls=[]
    result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id=uuid4().hex,snapshot=material(),options={},data_dir=ROOT/uuid4().hex,config={'model_call':lambda stage,prompt:(calls.append(stage) or {})},progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint={},cancelled=lambda:False,publish=lambda r,m:{'id':m})
    assert len(calls)<=8
    assert result['reading_status']=='partial'
    assert result['blocks'] and result['gaps']


def test_followup_replanning_keeps_server_owned_identity(monkeypatch):
    from insight_os.app import product_insight_pipeline as module
    from insight_os.app.source_reader import ReadPage
    def model(stage, prompt):
        value = controlled_model('planning' if stage == 'replanning' else stage, prompt)
        if stage == 'planning':
            value['followup_tasks'] = [{'id':'F1', 'question':'审核与导出边界是什么？', 'round':1, 'target_urls':['https://example.com/docs'],
                'preferred_source_kinds':['docs'], 'source_refs':[], 'status':'planned'}]
        elif stage == 'replanning':
            value['reader_promise'] = '补读文档后，看清审核与导出的边界'
        return value
    monkeypatch.setattr(module, 'fetch_page', lambda url, **kwargs: ReadPage(
        url=url, title='Rows docs', excerpt='Review rows before export.', kind='docs',
        fetched_at='2026-11-16T00:01:00Z', links=[], truncated=False, redirects=[]))
    result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},
        job_id=uuid4().hex,snapshot=material(),options={},data_dir=ROOT/uuid4().hex,
        config={'model_call':model},progress=lambda *_:None,checkpoint=lambda _:None,
        saved_checkpoint={'input_snapshot_id':'M1','options':{},'materials_complete':True,
            'seen_links':['https://example.com/docs']},cancelled=lambda:False,publish=lambda r,m:{'id':m})
    assert result['plan']['reader_promise'] == '补读文档后，看清审核与导出的边界'
    assert result['plan']['candidate_id'] == 'C1'
    assert result['plan']['material_snapshot_id'] == result['material_snapshot']['id'] != 'M1'
    assert result['plan']['followup_tasks'][0]['status'] == 'completed'

@pytest.mark.parametrize('bad',[None,17,'S1',[],{'blocks':None},{'blocks':['not a block']},{'blocks':[{'source_refs':['S1']}]},{'material_snapshot':{'sources':[None,17,'S1']},'blocks':[None]}])
def test_local_insight_validator_bad_json_shapes_return_errors(bad):
    assert validate_insight(bad)

@pytest.mark.parametrize('key,value',[('block_plan',None),('block_plan','B1'),('block_plan',[None,17,'B1']),('preliminary_claims',[None]),('visual_tasks',{'id':'V1'}),('questions','How?')])
def test_plan_validator_bad_json_shapes_return_errors(key,value):
    from insight_os.app.product_insight_pipeline import _plan_errors
    plan=controlled_model('planning',''); plan.update(candidate_id='C1',material_snapshot_id='M1'); plan[key]=value
    assert _plan_errors(plan,material())


def test_malformed_source_refs_and_plan_blocks_are_repaired_in_budget():
    calls=[]; prompts=[]
    def model(stage,prompt):
        calls.append(stage); prompts.append(prompt); value=controlled_model(stage,prompt)
        if calls==['planning']: value['block_plan']=['bad block']
        elif calls==['planning','planning','composition']: value['blocks'][0]['source_refs']=['S1']
        return value
    result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id=uuid4().hex,snapshot=material(),options={},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint={},cancelled=lambda:False,publish=lambda r,m:{'id':m})
    assert calls==['planning','planning','composition','composition']
    assert result['reading_status']=='ready'
    assert 'block_plan[0]' in prompts[1]
    assert 'SourceRef' in prompts[-1]
    assert result['provenance']['budget_used']['model_calls']==4


def test_multiple_visual_tasks_preserve_verified_figure_when_later_task_missing(monkeypatch):
    import io
    from PIL import Image
    from insight_os.app import source_reader
    from insight_os.app.source_assets import source_fingerprint
    snapshot=material(); ref={'material_snapshot_id':'M1','source_id':'S1','passage_id':None}
    snapshot['asset_candidates']=[{'id':'A1','origin_page_url':'https://example.com/','origin_asset_url':'https://example.com/ui.png','source_refs':[ref]}]
    snapshot['fingerprint']=snapshot_fingerprint(snapshot)
    png=io.BytesIO(); Image.new('RGB',(20,20),'blue').save(png,format='PNG')
    monkeypatch.setattr(source_reader,'validate_public_url',lambda u:(u,'example.com',443,['93.184.216.34']))
    monkeypatch.setattr(source_reader,'_request',lambda *_:(200,{'content-type':'image/png'},png.getvalue()))
    def model(stage,prompt):
        value=controlled_model(stage,prompt)
        if stage=='planning':
            value['visual_tasks']=[{'id':'V1','block_id':'B1','kind':'official_image','purpose':'导入界面','source_refs':value['preliminary_claims'][0]['source_refs'],'candidate_urls':['https://example.com/ui.png'],'asset_ids':['A1','unavailable'],'status':'ready'}, {'id':'V2','block_id':'B1','kind':'official_image','purpose':'审核界面','source_refs':value['preliminary_claims'][0]['source_refs'],'candidate_urls':['https://example.com/missing.png'],'asset_ids':['unavailable'],'status':'ready'}]
            value['block_plan'][0]['visual_task_ids']=['V1','V2']
        return value
    def inspect(path,asset):
        return {'id':'I1','asset_id':asset['id'],'reviewer_type':'host_review','model_or_host':'test pixel review','reviewed_at':'2026-11-16T00:00:00Z','result':'accepted','reasons':['Visible UI'],'content_role':'product_ui','file_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'source_fingerprint':source_fingerprint(asset)}
    result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id=uuid4().hex,snapshot=snapshot,options={},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint={},cancelled=lambda:False,publish=lambda r,m:{'id':m},inspect_image=inspect)
    assert result['blocks'][0]['asset_refs']==['A1']
    assert result['blocks'][0]['visual_state']=='ready'
    assert result['media_status']=='partial'
    assert result['plan']['visual_tasks'][1]['asset_ids']==[]
    assert result['assets'][0]['adoption_status']=='embedded'


def test_directed_official_media_read_fills_two_different_sections(monkeypatch,tmp_path):
    from insight_os.app import product_insight_pipeline as pipeline, source_reader
    from insight_os.app.source_assets import source_fingerprint
    from PIL import Image
    from io import BytesIO
    snap = material()
    home = snap['sources'][0]
    feature, photo, video = [home['url'] + path for path in ('features/export','workspace.png','demo.mp4')]
    home.update(visual_links=[feature],rendered_media_checked=True,
                visual_media=[{'kind':'image','url':photo,'label':'工作区','page_url':home['url']}])
    snap['fingerprint'] = snapshot_fingerprint(snap)
    pages = []
    def page(url,**kwargs):
        pages.append(url)
        return source_reader.ReadPage(url,'Rows features','Review export workflow.','2026-11-16',
                            metadata={'visual_media':[{'kind':'video','url':video,'label':'Exporting rows'}]})
    monkeypatch.setattr(pipeline,'fetch_page',page)
    png = BytesIO()
    Image.new('RGB',(240,160),'blue').save(png,format='PNG')
    monkeypatch.setattr(source_reader,'validate_public_url',lambda u:(u,'example.com',443,['93.184.216.34']))
    monkeypatch.setattr(source_reader,'_request',lambda *_:(200,{'content-type':'image/png'},png.getvalue()))
    def model(stage,prompt):
        value = controlled_model(stage,prompt)
        if stage=='planning':
            overview = value['block_plan'][0]
            value['block_plan'].append({**overview,'id':'B2','title':'如何导出','visual_task_ids':['V2']})
            value['visual_tasks'] = [{'id':'V2','block_id':'B2','kind':'official_demo_capture','target_kind':'video_frame',
               'purpose':'导出动作','source_refs':value['preliminary_claims'][0]['source_refs'],'candidate_urls':[feature],
               'media_url':'https://unrelated.example/demo.mp4','asset_ids':[],'status':'planned'}]
        else:
            value['blocks'].append({**value['blocks'][0],'id':'B2','title':'如何导出'})
        return value
    def capture(url,path,cancelled):
        assert url == feature
        path.write_bytes(png.getvalue())
        return {'page_url':url,'path':str(path),'scope':'public_page_demo','target_kind':'video_frame','video_url':video,
                'timestamp_seconds':4.0,'duration_seconds':16.0}
    def inspect(path,asset):
        return {'id':'I'+asset['id'],'asset_id':asset['id'],'reviewer_type':'host_review','model_or_host':'test',
            'reviewed_at':'2026-11-16','result':'accepted','reasons':['Visible input and export panel'],
            'content_role':'official_demo' if asset.get('capture') else 'product_ui','file_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'source_fingerprint':source_fingerprint(asset)}
    result = run_product_insight(candidate={'id':'C1','name':'Rows','website':home['url']},job_id='directed',
        snapshot=snap,options={},data_dir=tmp_path,config={'model_call':model,'capture_public_pages':True},
        progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint={},cancelled=lambda:False,
        publish=lambda r,m:{'id':m},capture_page=capture,inspect_image=inspect)
    assert pages == [feature]
    assert result['reading_status'] == result['media_status'] == 'ready'
    assert all(len(block['asset_refs'])==1 and block['omission_reason'] is None for block in result['blocks'])
    by_id = {asset['id']:asset for asset in result['assets']}
    assert by_id[result['blocks'][0]['asset_refs'][0]]['origin_asset_url'] == photo
    assert by_id[result['blocks'][1]['asset_refs'][0]]['capture']['video_url'] == video
    assert result['plan']['visual_tasks'][0]['media_url'] == video

@pytest.mark.parametrize('body',['发布者自述，均不构成独立反馈。','这是官网营销材料，不是独立反馈。','尚不能视作独立反馈。','材料并非独立用户评价，效果待实测。'])
def test_explicit_negative_independent_attribution_is_allowed(body):
    result={'title':'Rows','reading_status':'ready','media_status':'not_needed','material_snapshot':material(),'plan':{**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'},'assets':[],'gaps':[],'provenance':{},'blocks':controlled_model('composition','')['blocks']}
    result['blocks'][0]['body_md']=body
    assert validate_insight(result)==[]

@pytest.mark.parametrize('body',['独立用户广受好评。','官网不是独立反馈，但这里声称用户普遍赞赏。','不构成独立反馈，然而独立用户给出了好评。'])
def test_positive_independent_attribution_still_requires_community_evidence(body):
    result={'title':'Rows','reading_status':'ready','media_status':'not_needed','material_snapshot':material(),'plan':{**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'},'assets':[],'gaps':[],'provenance':{},'blocks':controlled_model('composition','')['blocks']}
    result['blocks'][0]['body_md']=body
    assert any('independent feedback' in e for e in validate_insight(result))

@pytest.mark.parametrize('key,bad',[('kind',[]),('kind',{}),('source_refs',[{'source_id':[]}]),('claim_refs',[{}]),('asset_refs',[[]]),('body_md',{})])
def test_block_field_containers_are_rejected_without_exceptions(key,bad):
    result={'title':'Rows','reading_status':'ready','media_status':'not_needed','material_snapshot':material(),'plan':{**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'},'assets':[],'gaps':[],'provenance':{},'blocks':controlled_model('composition','')['blocks']}
    result['blocks'][0][key]=bad
    assert validate_insight(result)


def test_final_validator_rejects_duplicate_asset_ids():
    result={'title':'Rows','reading_status':'ready','media_status':'not_needed','material_snapshot':material(),'plan':{**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'},'assets':[{'id':'A1'},{'id':'A1'}],'gaps':[],'provenance':{},'blocks':controlled_model('composition','')['blocks']}
    assert any('duplicate asset id' in e for e in validate_insight(result))

@pytest.mark.parametrize('key,value',[('limitations','未实测'),('limitations',[{}]),('source_refs','S1'),('claim_refs','C1'),('asset_refs','A1'),('visual_state','maybe'),('omission_reason',{}),('reader_question',{}),('title',17)])
def test_reading_block_ui_shapes_return_repair_errors(key,value):
    plan={**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'}
    result={'title':'Rows','reading_status':'ready','media_status':'not_needed','material_snapshot':material(),'plan':plan,'assets':[],'gaps':[],'provenance':{},'blocks':controlled_model('composition','')['blocks']}
    result['blocks'][0][key]=value
    assert validate_insight(result)

@pytest.mark.parametrize('field,value',[('reading_status','done'),('reading_status',{}),('media_status','done'),('media_status',[])])
def test_result_ui_statuses_are_strict_enums(field,value):
    result={'title':'Rows','reading_status':'ready','media_status':'not_needed','material_snapshot':material(),'plan':{**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'},'assets':[],'gaps':[],'provenance':{},'blocks':controlled_model('composition','')['blocks']}; result[field]=value
    assert validate_insight(result)


def test_limitations_string_is_repaired_before_publication():
    calls=[]
    def model(stage,prompt):
        calls.append(stage); raw=controlled_model(stage,prompt)
        if calls==['planning','composition']: raw['blocks'][0]['limitations']='未实测'
        return raw
    result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id=uuid4().hex,snapshot=material(),options={},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint={},cancelled=lambda:False,publish=lambda r,m:{'id':m})
    assert calls==['planning','composition','composition']
    assert result['blocks'][0]['limitations']==['未实测']

@pytest.mark.parametrize('collection,field,value',[('preliminary_claims','text',{}),('preliminary_claims','conditions','条件'),('block_plan','core_content',[]),('block_plan','visual_task_ids','V1'),('omissions','reason',{}),('questions',None,[{}])])
def test_plan_frontend_fields_are_typed_before_composition(collection,field,value):
    from insight_os.app.product_insight_pipeline import _plan_errors
    plan={**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'}
    if field is None: plan[collection]=value
    else: plan[collection][0][field]=value
    assert _plan_errors(plan,material())


def test_model_repair_errors_are_bounded():
    from insight_os.app.product_insight_pipeline import _plan_errors
    plan={**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'}
    plan['block_plan']=[{'id':{},'title':{},'core_content':{}} for _ in range(100)]
    assert 0<len(_plan_errors(plan,material()))<=64


def test_planning_retains_text_lists_and_infers_section_visual_assignments():
    from insight_os.app.product_insight_pipeline import _prepare_plan_blocks, _plan_errors
    plan = {**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'}
    block = plan['block_plan'][0]
    block.update(core_content=['先审核行。','确认后导出。'],omission_reason=None)
    plan['block_plan'].append({**block,'id':'B2','title':'定价','core_content':'价格未披露。'})
    plan['visual_tasks'] = [{'id':'V1','purpose':'展示审核面板','block_id':'B1','kind':'official_image','status':'planned'}]
    _prepare_plan_blocks(plan)
    assert block['core_content'] == '先审核行。\n确认后导出。' and block['visual_task_ids'] == ['V1']
    assert plan['block_plan'][1]['visual_task_ids'] == [] and plan['block_plan'][1]['omission_reason']
    assert _plan_errors(plan,material()) == []


def test_saved_plan_text_list_upgrade_is_lossless_and_does_not_replan():
    from insight_os.app.product_insight_pipeline import _hash
    parent=material(); plan={**controlled_model('planning',''),'id':'P-old','candidate_id':'C1','material_snapshot_id':'M1','input_fingerprint':parent['fingerprint']}
    plan['questions']='如何审核CSV行并导出？'
    plan['preliminary_claims'][0]['conditions']='需本地Python'
    checkpoint={'input_snapshot_id':'M1','options':{},'materials_complete':True,'material_snapshot':parent,'plan':plan}
    original=copy.deepcopy(checkpoint); calls=[]
    def model(stage,prompt): calls.append(stage); return controlled_model(stage,prompt)
    result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id='upgrade-plan',snapshot=parent,options={},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint=checkpoint,cancelled=lambda:False,publish=lambda r,m:{'id':m})
    assert calls==['composition']
    assert result['plan']['questions']==['如何审核CSV行并导出？']
    assert result['plan']['preliminary_claims'][0]['conditions']==['需本地Python']
    assert result['material_snapshot']['id']=='M'+_hash(['M1','upgrade-plan'])[:24]
    assert checkpoint==original


def test_checkpoint_upgrade_leaves_reference_shapes_and_fresh_conditions_invalid():
    from insight_os.app.product_insight_pipeline import _upgrade_saved_text_lists,_plan_errors
    plan={**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'}
    plan['preliminary_claims'][0]['conditions']='需Python'
    assert _plan_errors(plan,material())
    plan['preliminary_claims'][0]['source_refs']=['S1']; plan['unknown_list']='keep untouched'
    _upgrade_saved_text_lists(plan)
    assert plan['preliminary_claims'][0]['conditions']==['需Python']
    assert plan['preliminary_claims'][0]['source_refs']==['S1'] and plan['unknown_list']=='keep untouched'
    assert _plan_errors(plan,material())


def test_jobs_fork_same_cached_parent_before_distinct_followups(monkeypatch):
    from insight_os.app import product_insight_pipeline as module
    from insight_os.app.source_reader import ReadPage
    parent=material(); original=copy.deepcopy(parent); results=[]
    monkeypatch.setattr(module,'fetch_page',lambda url,**kw:ReadPage(url=url,title='Docs',excerpt='Actual saved followup '+url,kind='docs',fetched_at='2026-11-16T00:01:00Z'))
    for job in ('one','two'):
        target='https://example.com/docs/'+job
        def model(stage,prompt):
            value=controlled_model('planning' if stage=='replanning' else stage,prompt)
            if stage=='planning': value['followup_tasks']=[{'id':'F1','question':'具体限制是什么？','round':1,'target_urls':[target],'preferred_source_kinds':['docs'],'source_refs':[],'status':'planned'}]
            return value
        result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id=job,snapshot=parent,options={},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint={'input_snapshot_id':'M1','options':{},'materials_complete':True,'seen_links':[target]},cancelled=lambda:False,publish=lambda r,m:{'id':m})
        assert len(result['material_snapshot']['sources'])==2
        assert result['plan']['material_snapshot_id']==result['material_snapshot']['id']
        assert result['blocks'][0]['source_refs'][0]['material_snapshot_id']==result['material_snapshot']['id']
        assert result['material_snapshot']['parent_snapshot_id']=='M1'
        results.append(result)
    assert parent==original
    assert len({r['material_snapshot']['id'] for r in results})==2


def test_unpublished_old_mutated_parent_result_resumes_without_paid_calls():
    parent=material(); working=copy.deepcopy(parent)
    source=copy.deepcopy(working['sources'][0]); source.update(id='S2',title='Followup',passages=[])
    working['sources'].append(source); working['fingerprint']=snapshot_fingerprint(working)
    plan={**controlled_model('planning',''),'id':'P-old','candidate_id':'C1','material_snapshot_id':'M1','input_fingerprint':working['fingerprint']}
    plan['preliminary_claims'][0]['conditions']='需本地Python'
    result={**controlled_model('composition',''),'material_snapshot':working,'plan':copy.deepcopy(plan),'assets':[],'gaps':[],'media_status':'not_needed','provenance':{'job_id':'old-paused','input_snapshot_id':'M1','input_fingerprint':parent['fingerprint']}}
    saved={'input_snapshot_id':'M1','options':{},'materials_complete':True,'material_snapshot':working,'plan':plan,'result':result}
    old=copy.deepcopy(saved); published=[]
    def no_call(*_): raise AssertionError('No paid call needed for lossless checkpoint upgrade')
    output=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id='old-paused',snapshot=parent,options={},data_dir=ROOT/uuid4().hex,config={'model_call':no_call},progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint=saved,cancelled=lambda:False,publish=lambda r,m:(published.append(copy.deepcopy(r)) or {'id':m}))
    assert len(published)==1 and output['material_snapshot']['id']!='M1'
    assert len(output['material_snapshot']['sources'])==2
    assert output['plan']['preliminary_claims'][0]['conditions']==['需本地Python']
    assert output['blocks'][0]['source_refs'][0]['material_snapshot_id']==output['material_snapshot']['id']
    assert saved==old and parent['id']=='M1'

@pytest.mark.parametrize('body',['官网称可以导出结果（S8-Q24）。','流程依据[S1]。','结论对应（C2）。','这里使用AWS S3保存审核结果。'])
def test_new_reading_hides_internal_citation_codes_but_allows_aws_s3(body):
    result={'title':'Rows','reading_status':'ready','media_status':'not_needed','summary_zh':'Rows是一款面向表格审核负责人的CSV处理工具。用户先导入文件，再人工检查每一行，最后导出获批的数据。它把审核放在导出之前，适合需要保留人工决策的工作流程；运行依赖本地Python环境，价格尚未披露，实际处理效果仍需用自己的数据验证。','material_snapshot':material(),'plan':{**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'},'assets':[],'gaps':[],'provenance':{'readability_version':1},'blocks':controlled_model('composition','')['blocks']}
    result['blocks'][0]['body_md']=body
    errors=validate_insight(result)
    assert bool(errors) is ('AWS S3' not in body)


def test_readable_summary_and_internal_code_repair_are_published():
    calls=[]
    def model(stage,prompt):
        calls.append(stage); value=controlled_model(stage,prompt)
        if stage=='composition' and calls.count('composition')==1: value['blocks'][0]['body_md']='从官网（S8-Q24）可以看到审批结果。'
        return value
    result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id=uuid4().hex,snapshot=material(),options={},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint={},cancelled=lambda:False,publish=lambda r,m:{'id':m})
    assert calls==['planning','composition','composition']
    assert result['summary_zh'].startswith('Rows是一款')
    assert 80<=len(result['summary_zh'])<=160
    assert '读完能' not in result['summary_zh']
    assert 'S8-Q24' not in result['blocks'][0]['body_md']
    assert result['blocks'][0]['source_refs'][0]['source_id']=='S1'

@pytest.mark.parametrize('summary',[None,{},'', '长'*601,'读完能判断产品是否值得使用。'])
def test_new_summary_rejects_wrong_shapes_and_reader_promises(summary):
    result={'title':'Rows','summary_zh':summary,'reading_status':'ready','media_status':'not_needed','material_snapshot':material(),'plan':{**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'},'assets':[],'gaps':[],'provenance':{'readability_version':1},'blocks':controlled_model('composition','')['blocks']}
    assert validate_insight(result)


def test_new_summary_has_no_fixed_length_quota_and_old_result_can_omit_it():
    result={'title':'Rows','summary_zh':'Rows帮助审核人员检查CSV行，再导出批准的数据。','reading_status':'ready','media_status':'not_needed','material_snapshot':material(),'plan':{**controlled_model('planning',''),'candidate_id':'C1','material_snapshot_id':'M1'},'assets':[],'gaps':[],'provenance':{'readability_version':1},'blocks':controlled_model('composition','')['blocks']}
    assert validate_insight(result)==[]
    result.pop('summary_zh'); result['provenance']={}
    result['blocks'][0]['body_md']='历史阅读正文（S1）。'
    assert validate_insight(result)==[]

@pytest.mark.parametrize('broken_stage',['planning','composition'])
def test_known_provider_json_parse_failure_repairs_within_paid_budget(broken_stage):
    calls=[]; states=[]
    def model(stage,prompt):
        calls.append(stage)
        if stage==broken_stage and calls.count(stage)==1:
            raise ValueError('could not extract JSON from LLM response: {"truncated":')
        if stage==broken_stage: assert '完整' in prompt
        return controlled_model(stage,prompt)
    result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id=uuid4().hex,snapshot=material(),options={},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=states.append,saved_checkpoint={},cancelled=lambda:False,publish=lambda r,m:{'id':m})
    assert calls.count(broken_stage)==2 and len(calls)==3
    assert result['reading_status']=='ready' and result['provenance']['budget_used']['model_calls']==3
    failed=[r for r in states[-1]['request_ledger'] if r['kind']=='model' and r['status']=='failed']
    assert len(failed)==1 and not Path(failed[0]['artifact_path']).exists()

@pytest.mark.parametrize('failure',[ValueError('unrelated programming error'),RuntimeError('HTTP 402: payment required'),OSError('connection failed')])
def test_non_format_provider_failures_are_not_repaired(failure):
    calls=[]
    def model(stage,prompt): calls.append(stage); raise failure
    with pytest.raises(type(failure),match=str(failure)):
        run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id=uuid4().hex,snapshot=material(),options={},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint={},cancelled=lambda:False,publish=lambda r,m:{'id':m})
    assert calls==['planning']


def test_replanning_parse_failure_has_bounded_format_repair(monkeypatch):
    from insight_os.app import product_insight_pipeline as module
    from insight_os.app.source_reader import ReadPage
    calls=[]
    def model(stage,prompt):
        calls.append(stage)
        if stage=='replanning' and calls.count(stage)==1: raise ValueError('could not extract JSON from LLM response: {')
        value=controlled_model('planning' if stage=='replanning' else stage,prompt)
        if stage=='planning': value['followup_tasks']=[{'id':'F1','question':'审核如何导出？','round':1,'target_urls':['https://example.com/docs'],'preferred_source_kinds':['docs'],'source_refs':[],'status':'planned'}]
        return value
    monkeypatch.setattr(module,'fetch_page',lambda url,**kw:ReadPage(url=url,title='Docs',excerpt='Review and export.',kind='docs',fetched_at='2026-11-16T00:01:00Z'))
    result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id=uuid4().hex,snapshot=material(),options={},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=lambda _:None,saved_checkpoint={'input_snapshot_id':'M1','options':{},'materials_complete':True,'seen_links':['https://example.com/docs']},cancelled=lambda:False,publish=lambda r,m:{'id':m})
    assert calls==['planning','replanning','replanning','composition']
    assert result['reading_status']=='ready' and result['provenance']['budget_used']['model_calls']==4


def test_parse_failure_stage_caps_survive_existing_failed_paid_attempts():
    calls=[]; states=[]
    def model(stage,prompt): calls.append(stage); raise ValueError('could not extract JSON from LLM response: {')
    saved={'input_snapshot_id':'M1','options':{},'materials_complete':True,'budget_used':{'model_calls':2},'model_calls':[{'id':'failed1','stage':'planning','status':'failed'},{'id':'failed2','stage':'planning','status':'failed'}]}
    result=run_product_insight(candidate={'id':'C1','name':'Rows','website':'https://example.com/'},job_id=uuid4().hex,snapshot=material(),options={},data_dir=ROOT/uuid4().hex,config={'model_call':model},progress=lambda *_:None,checkpoint=states.append,saved_checkpoint=saved,cancelled=lambda:False,publish=lambda r,m:{'id':m})
    assert calls.count('planning')==1 and calls.count('composition')==4
    assert result['provenance']['budget_used']['model_calls']==7<=8
    assert result['reading_status']=='partial'


def test_requested_product_search_opens_original_and_shares_research_budget(tmp_path, monkeypatch):
    from insight_os.app import product_insight_pipeline as module
    from insight_os.app.source_reader import ReadPage
    url = "https://example.com/manual"
    original = "Rows lets the reviewer select a CSV row and approve it before downloading a new file."
    def read(target, *, before_request, after_response, **kwargs):
        before_request(target)
        after_response(target, 200, {}, original.encode())
        return ReadPage(target, "Rows operator manual", original, "2026-11-25T00:00:00Z")
    monkeypatch.setattr(module, "fetch_page", read)
    prompts = []
    def write(stage, prompt):
        prompts.append(prompt)
        return controlled_model(stage, prompt)
    result = run_product_insight(candidate={"id":"C1","name":"Rows","website":"https://example.com/"},
        job_id="j1", snapshot=material(), options={"origin":"user_requested"}, data_dir=tmp_path,
        config={"model_call":write}, progress=lambda *_:None, checkpoint=lambda _:None,
        saved_checkpoint={}, cancelled=lambda:False, publish=lambda r,m:{"id":m},
        product_search=lambda *a, **k:{"status":"ok","results":[{"url":url,"snippet":"made up sentence"}]})
    source = result["material_snapshot"]["sources"][-1]
    assert source["excerpt"] == original and source["attribution"] == "official_statement"
    assert result["material_snapshot"]["web_research"]["results"][0]["url"] == url
    assert original in prompts[0] and original in prompts[-1] and "made up sentence" not in prompts[-1]
    assert result["provenance"]["budget_used"]["page_requests"] == 1
    assert sum(r["stage"] == "product_web_search" for r in result["provenance"]["model_calls"]) == 1
    assert not validate_insight(result)
