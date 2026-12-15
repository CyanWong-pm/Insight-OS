from insight_os.app import daily_insights, product_web_research as research
from insight_os.app.source_reader import ReadPage
from insight_os.app.store import AppStore


STAMP = "2026-11-25T00:00:00Z"
FIRST = {"id": "c1", "title": "Letter Visitors", "source_url": "https://www.producthunt.com/products/visitors",
         "url": "https://www.producthunt.com/r/sample", "content": "A launch listing for Letter Visitors."}
SECOND = {**FIRST, "id": "c2", "title": "Sample Two", "url": "https://sampletwo.com"}
URL = "https://letter.example/visitors"
EXCERPT = "Letter Visitors shows the visitor profile and company on your website and lets the team replay a session. Get started for free."


def test_featured_daily_product_without_candidate_keeps_only_read_original_and_reuses_search(tmp_path):
    store = AppStore(tmp_path / "data")
    boards = {"products": {"items": [FIRST, SECOND]}}
    calls = []
    def search(query, **kw):
        calls.append(query)
        return {"status": "ok", "search_count": 1, "searched_at": STAMP, "results": [
            {"url": "https://unrelated.example/news", "snippet": "invented details"},
            {"url": URL, "snippet": "model guessed the monthly price"},
        ]}
    def read(url, **kw):
        if url == URL:
            return ReadPage(url, "Letter Visitors", EXCERPT, STAMP)
        if "unrelated" in url:
            return ReadPage(url, "Other software", EXCERPT, STAMP)
        raise ValueError("no direct listing page")
    def run():
        return daily_insights.prepare_insights(store, tmp_path, "2026-11-25", boards,
                                              config={}, read=read, product_search=search)
    run()
    r = daily_insights.get_insight(store, "2026-11-25", "products", FIRST["id"])
    assert len(calls) == 1 and r["web_research"]["search_count"] == 1
    assert [a["status"] for a in r["web_research"]["attempts"]] == ["unverified", "verified"]
    assert r["web_research"]["results"][0]["excerpt"] == EXCERPT
    assert any(s["url"] == URL and s["excerpt"] == EXCERPT for s in r["sources"])
    assert len(r["analyzers"]) == 3 and "monthly price" not in str(r)
    assert "web_research" not in daily_insights.get_insight(store, "2026-11-25", "products", SECOND["id"])
    run()
    assert len(calls) == 1


def test_search_failure_or_unreadable_source_cannot_be_published_as_evidence():
    product = {"name": "Letter Visitors", "website": FIRST["url"]}
    def fail(*args, **kwargs):
        raise TimeoutError()
    failed = research.collect(product, [], search=fail, read=fail)
    assert failed["status"] == "failed" and failed["results"] == []
    searched = research.collect(product, [], search=lambda *a, **k: {
        "status": "ok", "results": [{"url": URL, "snippet": EXCERPT}]}, read=fail)
    assert searched["status"] == "failed" and not searched["results"]
    assert searched["attempts"][0]["status"] == "failed"


def test_unknown_domain_naming_product_is_not_a_publisher_record():
    product = {"name": "Letter Visitors", "website": FIRST["url"]}
    for title, text in [
        ("Interview with Letter Visitors", "Letter Visitors is an independent launch discussed here. Get started with our magazine."),
        ("Letter Visitors", "Our editors followed Letter Visitors at the event and the founders told this reporter about their startup."),
    ]:
        entry = ReadPage("https://visitors.example/news/interview",title,text,STAMP)
        result = research.collect(product,[],search=lambda *a,**k: {"status":"ok","results":[{"url":entry.url}]},
                                  read=lambda *a,**k:entry)
        assert not result["results"] and result["attempts"][0]["status"] == "unverified"


def test_failed_scheduled_lookup_can_be_retried_by_immediate_explicit_reader_request(tmp_path):
    store = AppStore(tmp_path / "state")
    calls = []
    def search(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            return {"status":"failed","error":"服务超时"}
        return {"status":"ok","results":[{"url":URL}]}
    def read(url, **kwargs):
        if url == URL:
            return ReadPage(URL, "Letter Visitors", EXCERPT, STAMP)
        raise TimeoutError()
    params = dict(config={}, read=read, product_search=search)
    def run(**kw):
        daily_insights.prepare_insights(store,tmp_path,"2026-11-25",{"products":{"items":[FIRST]}},**params,**kw)
    run()
    run()
    assert len(calls) == 1
    run(board="products",item_id="c1",continue_translation=True)
    report = daily_insights.get_insight(store,"2026-11-25","products","c1")
    assert len(calls) == 2 and report["web_research"]["status"] == "ok"


def test_structured_product_graph_anchors_publisher_only_for_linked_price_page():
    home = "https://nimbus.example/pulse"
    pricing = "https://nimbus.example/pricing"
    pages = {
        home: ReadPage(home, "Nimbus Pulse · Nimbus", "Nimbus Pulse monitors incoming build requests and displays their current queue in the dashboard.", STAMP,
                       links=[pricing], metadata={"jsonld":[{"@graph":[{"@type":"WebPage","name":"Nimbus Pulse"},
                            {"@type":"SoftwareApplication","name":"Nimbus Pulse","url":home}]}]}),
        pricing: ReadPage(pricing, "Plans · Nimbus", "The plan charges a flat monthly subscription per workspace and includes access to the production service.", STAMP),
    }
    product = {"name":"Nimbus Pulse", "website":FIRST["url"]}
    def run():
        return research.collect(product,[],search=lambda *a,**k: {"status":"ok","results":[{"url":pricing},{"url":home}]},
                                read=lambda url,**k:pages[url])
    assert [s["kind"] for s in run()["results"]] == ["homepage","pricing"]
    pages[home].links = []
    assert [s["kind"] for s in run()["results"]] == ["homepage"]
    pages[home].metadata["jsonld"][0]["@graph"][1]["url"] = "https://other.example/nimbus"
    assert not run()["results"]


def test_preexisting_product_revision_rewrites_daily_body_from_saved_search_without_search(tmp_path):
    import json
    from insight_os.app import daily_publication

    store = AppStore(tmp_path / "state")
    boards = {"products":{"items":[FIRST]}}
    pricing = "https://letter.example/pricing"
    price_original = "Our Basic plan is $100 per month. It includes the workspace and an allowance for usage."
    def read(url, **kwargs):
        if url == URL:
            return ReadPage(url, "Letter Visitors", EXCERPT, STAMP, links=[pricing],
                            metadata={"jsonld":[{"@type":"SoftwareApplication","name":"Letter Visitors","url":URL}]})
        if url == pricing:
            return ReadPage(url, "Pricing", price_original, STAMP)
        raise TimeoutError()
    def search(*args, **kwargs):
        return {"status":"ok","results":[{"url":URL},{"url":pricing}]}
    daily_insights.prepare_insights(store,tmp_path,"2026-11-25",boards,config={},read=read,product_search=search)
    report = daily_insights.get_insight(store,"2026-11-25","products","c1")
    # This fixture represents a stored edition whose pinned text predates search.
    report.pop("web_editor_version",None)
    report["product_revision_id"] = "old-pinned-candidate-version"
    report["sections"] = [{"heading":"旧版判断","body":"产品尚未公开定价","source_ids":["S1"],"role":"成本与条件"}]
    ids = {s["url"]:s["id"] for s in report["sources"]}
    with store.connection(write=True) as db:
        db.execute("UPDATE daily_domain_insights SET payload=? WHERE item_id='c1'",(json.dumps(report),))
    def must_not_fetch(*args,**kwargs):
        raise AssertionError("Already verified source must be reused")
    def edit(prompt):
        assert "新增原文" in prompt and "Our Basic plan is $100" in prompt
        return {"sections":[
            {"role":"使用场景","heading":"查看访问路径","body":"官网展示了怎样查看访客的会话回放。",
             "citations":[{"source_id":ids[URL],"quote":"replay a session"}]},
            {"role":"成本与条件","heading":"基础方案","body":"官网列出的基础方案为每月 100 美元。",
             "citations":[{"source_id":ids[pricing],"quote":"$100 per month"}]},
        ]}
    daily_insights.prepare_insights(store,tmp_path,"2026-11-25",boards,config={},read=must_not_fetch,
                                    product_search=must_not_fetch,model_call=edit)
    updated = daily_insights.get_insight(store,"2026-11-25","products","c1")
    assert updated["editor_method"] == "model"
    assert updated["product_revision_id"] == "old-pinned-candidate-version"
    assert all("未公开" not in s["body"] for s in updated["sections"])
    assert updated["sections"][1]["source_ids"] == [ids[pricing]]
    assert "100 美元" in updated["sections"][1]["body"]
    material, _ = daily_publication._source_material(updated,FIRST)
    assert any(s["url"]==pricing and "$100" in s["excerpt"] for s in material)


def test_source_edit_prefers_verified_chinese_findings_and_decodes_price_row():
    evidence = "Plans\n$100\n/ month\n10,000\ntokens a month\nWork\nUnit\nTokens\nAt list price\nIdentified visitor\na person\n50\n$0.50"
    results = [{"url":URL,"title":"Letter Visitors","kind":"homepage","excerpt":EXCERPT},
               {"url":URL+"/pricing","title":"Pricing","kind":"pricing","excerpt":evidence}]
    report = {"title":"Letter Visitors","board":"products","web_research":{"results":results},
              "sections":[{"role":"使用反馈","source_ids":["S3"],"body":"社区讨论","heading":"讨论"},
                          {"role":"成本与条件","source_ids":["S2"],"body":"Pricing 的原文节选：\nPlans","heading":"定价"},
                          {"role":"使用场景","source_ids":["S1"],"body":"Letter Visitors 的原文节选：\nText","heading":"操作"}],
              "sources":[{"id":"S1","url":URL,"excerpt":EXCERPT},{"id":"S2","url":URL+"/pricing","excerpt":" ".join(evidence.split())}],
              "analyzers":[{"role":"使用场景","finding":"官网展示了访客回放。","citation":{"source_id":"S1","quote":"replay a session"}},
                           {"role":"成本与条件"},{"role":"使用反馈"}]}
    research.finish_editor(report)
    assert [s["role"] for s in report["sections"]] == ["使用场景","成本与条件","使用反馈"]
    assert report["sections"][0]["body"] == "官网展示了访客回放。"
    pricing = report["sections"][1]
    assert all(text in pricing["body"] for text in ("100 美元","10,000 tokens","50 tokens","0.50 美元"))
    assert all(c["quote"] in report["sources"][1]["excerpt"] for c in pricing["citations"])
