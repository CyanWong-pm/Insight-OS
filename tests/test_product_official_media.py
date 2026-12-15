from insight_os.app import product_media
from insight_os.app.product_media import (directory_homepage_links, homepage_targets, is_product_homepage,
                                         launch_media, prepare_visual_plan, publisher_gallery, remember_media, visual_links)


def test_publisher_originals_and_video_are_distinct(monkeypatch):
    page = "https://www.producthunt.com/posts/paperbox"
    records = [{"type":"video","url":"https://cdn.example/poster.jpg","videoUrl":"https://www.youtube.com/embed/123"},
               {"type":"image","url":"https://cdn.example/launch.png"},
               {"type":"video","url":"https://cdn.example/video-thumbnail.jpg","videoUrl":None},
               {"type":"image","url":"http://127.0.0.1/private"}]
    candidate = {"source":"producthunt","url":page,"source_external_id":"104"}
    calls = []
    def api(url, **kwargs):
        calls.append(kwargs["json_data"]["variables"])
        return {"data":{"post":{"id":"104","media":records}}}
    from insight_os.research.lib import http
    monkeypatch.setattr(http,"post",api)
    monkeypatch.setattr(product_media,"_gallery_cache",{})
    result = launch_media(candidate,{"PRODUCTHUNT_TOKEN":"test"})
    assert launch_media(candidate,{"PRODUCTHUNT_TOKEN":"test"}) == result
    assert result == publisher_gallery(records,page)
    assert [(item["kind"],item["url"]) for item in result] == [
        ("embed","https://www.youtube.com/embed/123"),("image","https://cdn.example/launch.png")]
    assert calls == [{"id":"104"}]


def test_verified_domains_and_directed_visual_links():
    launch = "https://www.producthunt.com/r/link"
    home = "https://paperbox.example/"
    candidate = {"name":"Paperbox","source":"producthunt","website":launch,"source_urls":[home]}
    assert homepage_targets(candidate)[0] == home
    assert is_product_homepage(candidate,{"url":home,"title":"Paperbox | Workspace"})
    assert not is_product_homepage(candidate,{"url":"https://observer.example/reviews/paperbox","title":"Paperbox review"})
    assert not is_product_homepage(candidate,{"url":launch,"title":"Paperbox review"})
    assert is_product_homepage({"name":"星芒","website":home},{"url":home,"title":"星芒工作台"})
    listing = {"url":"https://www.producthunt.com/products/paperbox","links":[home,"https://unrelated.example/"]}
    assert directory_homepage_links(candidate,listing) == [home]
    recorded = {"url":home,"links":[home+"docs",home+"login/demo",home+"features",
                "https://features.unrelated.example/","https://demo.paperbox.example/tour"]}
    assert set(visual_links(recorded)) == {home+"docs",home+"features","https://demo.paperbox.example/tour"}


def test_visual_plan_finds_homepage_image_and_real_video_for_separate_questions():
    home = {"id":"S2","url":"https://paperbox.example/","kind":"homepage"}
    launch = {"id":"S1","url":"https://www.producthunt.com/posts/paperbox","kind":"launch_record"}
    material = {"id":"M1","sources":[launch, home],"canonical_homepage":{"canonical_url":home["url"]},"asset_candidates":[]}
    published = {"kind":"image","url":"https://cdn.example/published.jpg","label":"发布展示图"}
    static = {"kind":"image","url":home["url"]+"hero.png","label":"Workspace and export controls"}
    clip = {"kind":"video","url":home["url"]+"export.mp4","label":"Export demo"}
    remember_media(material,launch,[published])
    remember_media(material,home,[{"kind":"image","url":home["url"]+"avatar.png"},static,clip])
    overview = {"id":"B1","title":"Paperbox 的工作台","visual_task_ids":[]}
    workflow = {"id":"B2","title":"如何完成导出","reader_question":"如何导出？","visual_task_ids":[]}
    pricing = {"id":"B3","title":"定价未知","visual_task_ids":[]}
    plan = {"block_plan":[overview,pricing,workflow],"visual_tasks":[]}
    prepare_visual_plan(material,plan,browser=True)
    video, hero = plan["visual_tasks"]
    assert video["block_id"] == "B2" and video["media_url"] == clip["url"]
    assert video["target_kind"] == "video_frame" and video["candidate_urls"] == [home["url"]]
    assert hero["block_id"] == "B1" and hero["target_kind"] == "hero"
    assert hero["candidate_urls"][0] == static["url"] and hero["source_refs"][0]["source_id"] == "S2"
    assert all(c["origin_asset_url"] != clip["url"] for c in material["asset_candidates"])
    assert pricing["visual_task_ids"] == []
    prepare_visual_plan(material,plan,browser=True)
    assert len(plan["visual_tasks"]) == 2


def test_launch_slide_precedes_generic_cover_and_decorative_homepage_icons():
    launch = {"id":"S1","kind":"launch_record","url":"https://www.producthunt.com/posts/paperbox"}
    home = {"id":"S2","kind":"homepage","url":"https://paperbox.example/"}
    material = {"id":"M1","sources":[home,launch],"canonical_homepage":{"canonical_url":home["url"]},"asset_candidates":[]}
    slide = {"kind":"image","url":"https://cdn.example/slide.jpeg","discovered_via":"publisher_gallery"}
    remember_media(material,launch,[slide])
    remember_media(material,home,[{"kind":"image","url":home["url"]+"cover.jpg","discovered_via":"video_poster"},
                                 {"kind":"image","url":home["url"]+"twitter.svg"},{"kind":"image","url":home["url"]+"game1.jpeg"}])
    plan = {"visual_tasks":[],"block_plan":[{"id":"B1","title":"产品与使用场景","visual_task_ids":[]}]}
    prepare_visual_plan(material,plan,browser=True)
    hero = plan["visual_tasks"][0]
    assert hero["candidate_urls"] == [slide["url"],home["url"]+"game1.jpeg",home["url"]]
    assert {r["source_id"] for r in hero["source_refs"]} == {"S1","S2"}


def test_demo_goes_to_commissioned_workflow_and_a_timestamp_is_only_assigned_once():
    home = {"id":"S1","kind":"homepage","url":"https://paperbox.example/"}
    material = {"id":"M1","sources":[home],"canonical_homepage":{"canonical_url":home["url"]},"asset_candidates":[]}
    clip = home["url"]+"demo.mp4"
    remember_media(material,home,[{"kind":"video","url":clip},{"kind":"image","url":home["url"]+"workspace.png"}])
    blocks = [{"id":key,"title":title,"reader_question":question,"visual_task_ids":[]} for key,title,question in [
        ("intro","产品是什么","它适合谁？"),("audience","如何选择试用人群","如何组织试用？"),
        ("architecture","视频即运行时：模型机制","底层怎样实现？"),
        ("pricing","成本与商业模式","如何计费？"),("produce","从剧本到可玩：一条分支视频的实际制作路径","用户实际要做什么？")]]
    tasks = [{"id":"show-"+b["id"],"block_id":b["id"],"kind":"official_demo_capture",
              "purpose":b["reader_question"],"source_refs":[{"source_id":"S1","material_snapshot_id":"M1","passage_id":None}],
              "candidate_urls":[clip],"media_url":clip} for b in blocks if b["id"]!="audience"]
    tasks.append({**tasks[0],"id":"later","frame_fraction":0.82})
    plan = {"block_plan":blocks,"visual_tasks":tasks}
    prepare_visual_plan(material,plan,browser=True)
    assert [(t["block_id"],t["target_kind"]) for t in plan["visual_tasks"][:2]] == [("produce","video_frame"),("intro","hero")]
    active = [t for t in plan["visual_tasks"] if t["kind"]!="none" and t.get("media_url")==clip]
    assert [(t["id"],t.get("frame_fraction")) for t in active] == [("show-produce",None),("later",0.82)]
    assert plan["visual_tasks"][0]["candidate_urls"][0] == home["url"]


def test_uncommissioned_input_to_output_title_is_preferred_over_overview():
    home={"id":"S1","kind":"homepage","url":"https://paperbox.example/"}
    material={"id":"M1","sources":[home],"asset_candidates":[]}
    remember_media(material,home,[{"kind":"video","url":home["url"]+"demo.mp4"}])
    plan={"block_plan":[{"id":"B1","title":"产品介绍"},{"id":"B2","title":"从调查问卷到图表"}],"visual_tasks":[]}
    prepare_visual_plan(material,plan,browser=True)
    assert plan["visual_tasks"][0]["block_id"]=="B2"


def test_retry_landing_on_another_requested_timestamp_is_embedded_only_once():
    tasks = [{"id":id,"kind":"official_demo_capture","asset_ids":[id],"status":"ready"} for id in ("A1","A2","A3")]
    assets = [{"id":id,"verification_status":"verified","adoption_status":"selected",
               "capture":{"video_url":"https://cdn.example/demo.mp4","timestamp_seconds":seconds}}
              for id,seconds in (("A1",65.0),("A2",65.0),("A3",82.0))]
    product_media.deduplicate_captured_frames(tasks,assets)
    assert [t["asset_ids"] for t in tasks] == [["A1"],[],["A3"]]
    assert tasks[1]["kind"]=="none" and tasks[1]["status"]=="omitted"
    assert assets[1]["adoption_status"]=="not_selected"
