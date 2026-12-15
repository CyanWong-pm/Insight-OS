"""Regression coverage for the multi-image research and writing handoff."""
import json
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from insight_os.app import daily_visuals
from insight_os.app.daily_insights import get_insight, prepare_insights
from insight_os.app.daily_publication import _prepare_visuals
from insight_os.app.source_assets import register_source_png, source_fingerprint
from insight_os.app.store import AppStore

ORIGIN = "https://example.org/notes"
GUIDE = "https://example.org/guide/diagram"


def checked_asset(root, brief, colour, caption, **fields):
    pixels = BytesIO()
    Image.new("RGB", (80,60), colour).save(pixels, format="PNG")
    asset = {**register_source_png(pixels.getvalue(),root,{"page":brief["page_url"],"target":brief["target"]}),
             "id":"A"+colour,"purpose":brief["purpose"],"caption_zh":caption,"origin_page_url":brief["page_url"],
             "capture_intent":{"target":brief["target"]},
             "source_refs":[{"source_id":brief["source_ids"][0]}], "origin_asset_url":brief.get("asset_url"),
             "verification_status":"verified","adoption_status":"selected", **fields}
    asset["inspection"] = {"result":"accepted","file_sha256":asset["sha256"],"source_fingerprint":source_fingerprint(asset)}
    return asset


def test_two_paths_feed_one_reviewed_gallery_then_refresh_only_requested_archive_entry(tmp_path):
    day = "2026-11-24"
    item = {"id":"article-a","title":"Local Reader", "url":ORIGIN, "summary":"Public source overview"}
    blog = {"status":"ready","version":"v1","scope":"full","url":ORIGIN,"translated":1,"total":1,
            "blocks":[{"kind":"paragraph","id":"P1","text":"The authors present their document reader and explain the diagram format.",
                       "zh":"作者介绍了阅读器及其图表格式。","links":[{"text":"guide","url":GUIDE}]}]}
    media = [{"kind":"embed","url":"https://www.youtube.com/embed/example","label":"Reader demo"},
             {"kind":"image","url":ORIGIN+"/diagram.png","label":"Reading surface"}]
    pages, attempts = [], []
    def discover(page, **kwargs):
        pages.append(page)
        return media if page == ORIGIN else []
    def edit(_):
        return {"sections":[{"role":"内容解读","heading":"阅读界面","body":"作者描述了阅读器界面。",
                             "citations":[{"source_id":"S1","quote":"their document reader"}]},
                            {"role":"内容解读","heading":"图表格式","body":"作者介绍图表格式。",
                             "citations":[{"source_id":"S1","quote":"the diagram format"}],
                             "visual":{"source_id":"S2","target":"Diagram options","purpose":"展示格式控制项"}}]}
    def capture(root,_,brief):
        attempts.append(brief["target"])
        if brief["target_kind"]=="video_frame":
            fields = {"capture":{"target_kind":"video_frame","video_url":brief["media_url"],
                                 "timestamp_seconds":4.25,"duration_seconds":18}}
            asset = checked_asset(root,brief,"blue","演示中出现双栏阅读区",**fields)
        elif brief["page_url"]==GUIDE:
            asset = checked_asset(root,brief,"green","说明页列出了两个格式选项")
        else:
            asset = checked_asset(root,brief,"red","官方原图显示阅读区的布局")
        return {"asset":asset}
    store = AppStore(tmp_path/"data")
    boards = {"blogs":{"items":[item,{**item,"id":"historical-b"}]}}
    def prepare():
        return prepare_insights(store,tmp_path,day,boards,board="blogs",item_id=item["id"],config={},model_call=edit,
                                blog_prepare=lambda *a,**kw:blog, discover=discover,capture=capture)
    assert prepare()["blogs"] == {"ready":1}
    report = get_insight(store,day,"blogs",item["id"])
    assert not report["visual_refresh_available"] and get_insight(store,day,"blogs","historical-b") is None
    assert set(pages) == {ORIGIN,GUIDE}
    assert len(report["assets"])==3 and len(attempts)==3
    frame = next(f for f in report["figures"] if f["media_kind"]=="video_frame")
    assert (frame["caption"],frame["timestamp_seconds"],frame["media_url"])==("演示中出现双栏阅读区",4.25,media[0]["url"])
    commissioned = next(f for f in report["figures"] if f["source_url"]==GUIDE)
    assert commissioned["section_id"]=="sec2" and commissioned["caption"]=="说明页列出了两个格式选项"
    assert all(f["section_id"] and f["source_ids"] for f in report["figures"])

    # An archive GET performs no acquisition. Refresh reruns only the old entry, retaining reviewed files.
    with store.connection(write=True) as db:
        report.pop("visual_version")
        db.execute("UPDATE daily_domain_insights SET payload=? WHERE item_id=?",(json.dumps(report),item["id"]))
    assert get_insight(store,day,"blogs",item["id"])["visual_refresh_available"]
    assert prepare()["blogs"]=={"ready":1} and len(attempts)==3
    assert prepare()["blogs"]=={"cached":1} and len(pages)==4
    report = get_insight(store,day,"blogs",item["id"])
    assert len(report["assets"])==3 and not report["visual_refresh_available"]

    # A single article can adopt all three, keeping distinct reviewed captions and video timing.
    ids = {s["id"]:s["id"] for s in report["sources"]}
    selected,logs = _prepare_visuals(store,{},report,ids,report["sources"],lambda:False)
    assert len(selected)==3 and len(logs)==3
    assert {a["caption_zh"] for a in selected}=={f["caption"] for f in report["figures"]}
    assert {daily_visuals.media_facts(a)["media_kind"] for a in selected}=={"official_image","video_frame","page_capture"}


def test_duplicate_pixels_and_changed_registry_file_are_not_adopted(tmp_path):
    base = {"page_url":ORIGIN,"source_ids":["S1"],"target":"first","purpose":"第一张","target_kind":"media","origin":"section"}
    second = {**base,"target":"second","purpose":"第二张"}
    third = {**base,"target":"third","purpose":"第三张"}
    gold = checked_asset(tmp_path,base,"gold","同一画面的两份文件")
    repeated = checked_asset(tmp_path,second,"gold","另一个来源指向相同像素")
    stale = checked_asset(tmp_path,third,"red","文件被改动")
    (tmp_path/"assets"/stale["filename"]).write_bytes(b"changed")
    report = {"visual_tasks":[base,second,third],"sources":[{"id":"S1","url":ORIGIN}],"figures":[],
              "sections":[{"heading":"介绍","source_ids":["S1"]}]}
    captures = iter([gold,repeated,stale])
    daily_visuals.attach(report,lambda _:{"asset":next(captures)},lambda:False,tmp_path)
    assert [t["status"] for t in report["visual_tasks"]]==["verified","duplicate","missing"]
    assert len(report["figures"])==len(report["assets"])==1


def test_overview_only_skips_discovery():
    work = SimpleNamespace(extra={"overview_only":True},media_pages=[{}])
    daily_visuals.gather(work,lambda *a,**k: (_ for _ in ()).throw(AssertionError()),lambda:False)


def test_two_reviewed_images_follow_writer_placement_into_editable_article_and_export(tmp_path, monkeypatch):
    from datetime import datetime
    from zipfile import ZipFile

    from bs4 import BeautifulSoup
    from fastapi.testclient import TestClient
    from insight_os.app import daily_publication
    from insight_os.app.api import create_app
    from insight_os.app.daily_brief import BEIJING

    app = create_app(tmp_path,start_worker=False)
    store = app.state.store
    day = "2026-11-23"
    app.state.daily_brief.clock = lambda:datetime(2026,11,23,9,tzinfo=BEIJING)
    item = {"id":"reader","title":"Local Reader","source":"Engineering","url":ORIGIN,
            "content":"The reader presents documents and shows diagrams in its reading view."}
    source = {"id":"D1","url":ORIGIN,"title":item["title"],"kind":"article","excerpt":item["content"]}
    brief = {"page_url":ORIGIN,"source_ids":["D1"],"purpose":"读图","target":"Reading view"}
    diagram = checked_asset(store.data_dir,brief,"red","作者的阅读界面并排展示两栏",origin_asset_url=ORIGIN+"/reading.png")
    frame = checked_asset(store.data_dir,brief,"blue","发布方视频中出现图表选项",
                          capture={"target_kind":"video_frame","timestamp_seconds":7.5,"duration_seconds":11,"video_url":ORIGIN+"/demo.mp4"})
    insight = {"sources":[source],"assets":[frame,diagram],"visual_tasks":[],"sections":[],"limitations":[]}
    monkeypatch.setattr(daily_publication,"_research",lambda *args:insight)
    class Writer:
        def generate_json(self,_,prompt):
            if "选题策划，把证据" in prompt:
                return {"angle":"阅读与图表","sections":[
                    {"title":"阅读界面","question":"界面有什么？","claim":"文档可供阅读。","passage_id":"S1-Q1","asset_ids":[diagram["id"]]},
                    {"title":"图表选项","question":"还能看到什么？","claim":"阅读视图会展示图表。","passage_id":"S1-Q1","asset_ids":[frame["id"]]}]}
            return {"title":"从文档读到图表","sections":[
                {"id":"sec1","title":"阅读界面","body_md":"项目文档描述了阅读界面。作者在此展示了文档的阅读方式。[S1]"},
                {"id":"sec2","title":"图表选项","body_md":"说明中还介绍了图表。作者以阅读视图为例，展示图表如何出现。[S1]"}],"diagrams":[]}
    monkeypatch.setattr(daily_publication.providers,"resolve_runtime",lambda cfg:(SimpleNamespace(model="writer"),Writer()))
    with store.connection(write=True) as db:
        db.execute("INSERT INTO daily_editions VALUES (?,?)",(day,json.dumps({"boards":{"blogs":{"status":"ok","items":[item]}}})))
    with TestClient(app,base_url="http://127.0.0.1") as client:
        job = client.post("/api/daily/wechat",json={"board":"blogs","edition_date":day,"item_id":item["id"]}).json()
        assert app.state.worker.run_once()
        completed = client.get("/api/jobs/"+job["id"]).json()
        assert completed["status"]=="completed",completed.get("error")
        draft_id = completed["result"]["draft_id"]
        draft = client.get("/api/drafts/"+draft_id).json()
        html = BeautifulSoup(draft["body_html"],"html.parser")
        assert [img["src"] for img in html.select("img")]==[diagram["url"],frame["url"]]
        assert all(a["caption_zh"] in html.get_text() for a in (diagram,frame))
        assert {v["placement"] for v in draft["content_plan"]["visuals"]}=={"sec1","sec2"}
        exported = client.post("/api/drafts/"+draft_id+"/export",json={"revision":1})
        assert exported.status_code==200,exported.text
        with ZipFile(next((store.data_dir/"exports").rglob("*.zip"))) as archive:
            assert sum(name.endswith(".png") for name in archive.namelist())==2
            text = archive.read("article.md").decode()
            assert text.index(diagram["caption_zh"])<text.index(frame["caption_zh"])


def test_frozen_product_and_blog_keep_each_illustration_with_its_actual_section(tmp_path):
    from insight_os.app.daily_analyzers import Analysis, _product, _blog

    # Both shots use the same homepage and quote the same source. The frozen block assignment wins.
    item = {"id":"a","title":"Reader","url":ORIGIN,"summary":"Public source", "candidate_id":"c"}
    snapshots = [{"id":"S9","url":ORIGIN,"kind":"homepage","title":"Reader","excerpt":"The Reader supports both views."}]
    brief = {"page_url":ORIGIN,"source_ids":["S9"],"target":"intro","purpose":"介绍"}
    a = checked_asset(tmp_path,brief,"red","主界面")
    b = checked_asset(tmp_path,brief,"blue","导出界面")
    for adopted in (a,b):
        adopted["adoption_status"] = "embedded"
    blocks = [{"title":title,"body_md":title,"source_refs":[{"source_id":"S9"}],"asset_refs":[asset["id"]]}
              for title,asset in (("开始阅读",a),("导出文档",b))]
    current = {"id":"v8","material_snapshot_id":"M1","adopted_asset_ids":[a["id"],b["id"]],"blocks":blocks,"assets":[b,a]}
    fake = SimpleNamespace(get_product_insight=lambda _:{"current":current},get_material_snapshot=lambda _:{"sources":snapshots})
    work = Analysis("products",item)
    _product(work,fake,None)
    report = work.report()
    daily_visuals.attach(report,None,lambda:False,tmp_path)
    assert [(fig["caption"],fig["section_id"]) for fig in report["figures"]]==[("导出界面","sec2"),("主界面","sec1")]
    assert all(fig["source_ids"]==["S2"] for fig in report["figures"])

    # Same source URL and role; use the surrounding paragraph in the author’s own chapter.
    article = {"blocks":[],"status":"ready","scope":"full","url":ORIGIN}
    for n,h in enumerate(("Interface","Export"),1):
        article["blocks"].extend([{"id":f"H{n}","kind":"heading","text":h},
                                  {"id":f"P{n}","kind":"paragraph","text":f"The {h} workflow is illustrated in the following diagram."},
                                  {"id":f"I{n}","kind":"image","text":f"{h} layout","url":f"{ORIGIN}/{n}.png"}])
    work = Analysis("blogs",item)
    _blog(work,None,None,lambda *a,**k:article)
    r = work.report()
    daily_visuals.attach(r,lambda b:{"asset":checked_asset(tmp_path,b,"green" if b["target"]=="Interface layout" else "grey",b["target"])},
                         lambda:False,tmp_path)
    sections = {s["id"]:s["heading"] for s in r["sections"]}
    assert [(f["caption"],sections[f["section_id"]]) for f in r["figures"] if f["status"]=="verified"]==[
        ("Interface layout","Interface"),("Export layout","Export")]


def test_specific_writer_request_still_runs_when_insight_already_has_three_images(tmp_path,monkeypatch):
    from insight_os.app import source_assets
    b = {"target":"published","purpose":"图示","page_url":ORIGIN,"source_ids":["S1"]}
    known = [checked_asset(tmp_path,b,c,"原图") for c in ("red","blue","grey")]
    selected_target = {"target":"Chart legend","purpose":"看清图例","source_id":"S1"}
    commission = {"sections":[{"visual_request":selected_target}, {"asset_ids":["Agrey"]}]}
    insight = {"assets":known,"media_pages":[{"source_id":"S1","url":ORIGIN}]}
    def capture(data_dir,config,brief,*,cancelled):
        assert brief["page_url"]==ORIGIN and brief["target"]=="Chart legend"
        return {"asset":checked_asset(tmp_path,brief,"green","图例区分了两个输入")}
    monkeypatch.setattr(source_assets,"acquire_visual_brief",capture)
    assets,logs = _prepare_visuals(SimpleNamespace(data_dir=tmp_path),{},insight,{"S1":"S1"},
                                  [{"id":"S1","url":ORIGIN}],lambda:False,commission)
    assert ["Agreen","Agrey","Ared"]==[a["id"] for a in assets]
    assert assets[0]["requested_placement"]=="sec1" and logs[0]["status"]=="ready"


def test_figure_number_and_specific_evidence_control_section_matching():
    report = {"board":"paper","sections":[
        {"id":"sec1","role":"方法分析","heading":"方法","body":"作者的流程见图 2。","source_ids":["S1"]},
        {"id":"sec2","role":"结果核对","heading":"实验","body":"作者按照图 3 比较。","source_ids":["S2"]}]}
    figure={"role":"结果核对","target":"Figure 2 : Architecture","origin":"section"}
    assert daily_visuals.section_for(report,["S3"],figure)=="sec1"
    assert daily_visuals.section_for(report,["S4"],{**figure,"target":"Table 1 : Conditions"}) is None
    assert daily_visuals.section_for(report,["S2"],{**figure,"origin":"source","target":"Uncaptioned image"}) is None
    report["board"]="github"
    assert daily_visuals.section_for(report,["S5"],{**figure,"target":"The Basic Workflow"}) is None


def test_transient_read_failure_keeps_older_primary_evidence_and_verified_pixels(tmp_path):
    day="2026-11-24"
    store=AppStore(tmp_path/"data")
    item={"id":"b","title":"Demo reader","url":ORIGIN,"summary":"Original listing only"}
    article={"status":"ready","scope":"full","version":"v1","total":1,"translated":1,"blocks":[
        {"id":"P1","kind":"paragraph","text":"The primary source explains the drawing interaction."},
        {"id":"I1","kind":"image","text":"Drawing interaction","url":ORIGIN+"/draw.png"}]}
    boards={"blogs":{"items":[item]}}
    def capture(root,config,brief):
        return {"asset":checked_asset(root,brief,"red","绘图区域")}
    prepare_insights(store,tmp_path,day,boards,config={},blog_prepare=lambda *a,**kw:article,capture=capture)
    previous=get_insight(store,day,"blogs","b")
    previous["visual_version"]="previous"
    with store.connection(write=True) as db:
        db.execute("UPDATE daily_domain_insights SET payload=?",(json.dumps(previous),))
    def fail(*a,**kw):
        raise TimeoutError()
    prepare_insights(store,tmp_path,day,boards,config={},blog_prepare=fail,capture=capture)
    r=get_insight(store,day,"blogs","b")
    assert r["status"]=="partial" and r["blog_version"]=="v1" and r["sources"]==previous["sources"]
    assert [a["sha256"] for a in r["assets"]]==[a["sha256"] for a in previous["assets"]]
    assert r["next_retry_at"]>0 and all(t["status"]!="running" for t in r["analyzers"])
