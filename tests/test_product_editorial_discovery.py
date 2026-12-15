from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from insight_os.app import discovery, product_editorial_selection as selection
from insight_os.app.product_editorial_discovery import discover_events
from insight_os.app.source_extraction import extract_page
from insight_os.app.source_reader import ReadPage


END = datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc)
START = END - timedelta(days=2)


def announcement(name, stamp, *, published=True, homepage=None):
    website = f"https://{name.lower()}.example.org/"
    url = website + "news/launch"
    text = f"Today we launched {name}, an AI assistant for creating customer research digests with inline citations."
    html = f"""<html><head><title>Introducing {name}</title>
    <meta property="article:{'published_time' if published else 'modified_time'}" content="{stamp}"/></head>
    <body><article><h1>Introducing {name}</h1><p>{text}</p><a href="{website}">Product homepage</a></article></body></html>"""
    extracted = extract_page(html, url, kind="discovery_event", content_type="text/html")
    return ({"title": name, "product_name": name, "url": url, "product_url": homepage or website,
             "snippet": text}, ReadPage(url, "Introducing " + name, text, END.isoformat(), links=extracted.links, metadata=extracted.metadata))


def test_recheck_original_publication_identity_and_cache(tmp_path):
    records = [announcement("ExampleAI", "2026-11-24T13:00:00Z"),
               announcement("OldAI", "2026-11-18T13:00:00Z"),
               announcement("ChangedAI", "2026-11-24T13:00:00Z", published=False),
               announcement("OtherAI", "2026-11-24T13:00:00Z", homepage="https://unrelated.example.org/")]
    pages = {p.url: p for _, p in records}
    calls = []
    def search(query, **kwargs):
        calls.append(query)
        assert kwargs["product_events"] and kwargs["limit"] == 4
        return {"status": "ok", "results": [hit for hit,_ in records], "search_count": 1}
    def read(url, **kwargs):
        calls.append(url)
        return pages[url]
    run = lambda start,end: discover_events(tmp_path,start,end,search=search,read=read,cancelled=lambda:False)
    first = run(START,END)
    assert len(calls) == 5
    assert [item["name"] for item in first["candidates"]] == ["ExampleAI"]
    assert first["candidates"][0]["sources"][0]["excerpt"] == records[0][1].excerpt
    assert first["candidates"][0]["source_date"] == "2026-11-24T13:00:00+00:00"
    assert [attempt["status"] for attempt in first["attempts"]] == ["verified", "rejected", "rejected", "rejected"]
    assert run(START,END)["candidates"] == first["candidates"]
    assert len(calls) == 5


def test_codex_leads_join_before_cutoff_and_preserve_provenance(tmp_path, monkeypatch):
    item, page = announcement("ExampleAI","2026-11-24T13:00:00Z")
    checked = discover_events(tmp_path,START,END,search=lambda *a,**k: {"status":"ok", "results":[item]},
                              read=lambda *a,**k:page,cancelled=lambda:False)["candidates"]
    native = []
    for n in range(8):
        url = f"https://native{n}.example.org/"
        native.append(discovery._base_candidate(name=f"Native {n}", tagline="AI", description="AI", website=url, url=url,
                                               source="github", source_date=END.isoformat(), collected_at=END.isoformat(), external_id=url))
    same = {**checked[0], "source": "github", "signals": [], "sources": [], "source_coverage": {"github": True}}
    result = discovery._select(native+[same], checked)
    assert len(result)==6 and result[1]["name"]=="ExampleAI"
    assert result[1]["source_coverage"]["github"] and result[1]["source_coverage"]["codex_live"]


def test_codex_source_failure_cached_and_existing_sources_survive(tmp_path, monkeypatch):
    def offline(*args,**kwargs):
        return {"status":"failed","error":"搜索服务不可用","search_count":0}
    saved = discover_events(tmp_path,START,END,cancelled=lambda:False,search=offline)
    assert saved["error"]=="搜索服务不可用"
    assert discover_events(tmp_path,START,END,cancelled=lambda:False,search=lambda *a,**k:pytest.fail())==saved


def test_products_rank_all_native_leads_and_keep_matching_repository_evidence(tmp_path):
    from insight_os.app.product_board import github_repository_name, is_product_entry

    def lead(name, source, home, origin):
        candidate = discovery._base_candidate(name=name, tagline="AI tool", description="AI tool", website=home,
                    url=origin, source=source, source_date=END.isoformat(), collected_at=END.isoformat(), external_id=origin)
        kind = "release_note" if source == "github" else "launch_record"
        discovery._add_source(candidate, title=name, url=origin, kind=kind, excerpt="Release notes", fetched_at=END.isoformat())
        candidate["signals"].append({"source": source})
        return candidate

    native = [lead(f"Product{i}", "producthunt", f"https://product{i}.example/", f"https://producthunt.com/posts/p{i}")
              for i in range(7)]
    repo = "https://www.github.com/owner/assistant"
    native[0]["source_urls"] = [repo]
    hn = lead("Show HN", "hackernews", repo + "/tree/main", "https://news.ycombinator.com/item?id=2")
    project = lead("Standalone", "github", "https://standalone.example/", repo + "-other/releases/tag/v1")
    matching = lead("Assistant", "github", repo, repo + "/releases/tag/v2")
    web_repo = lead("Codex project", "codex_live", "https://github.com/new/tool", "https://announcement.example/news")
    launch = lead("Web product", "codex_live", "https://web-product.example/", "https://web-product.example/changelog")
    streams = {"producthunt": native, "hackernews": [hn], "github": [project, matching], "codex_live": [web_repo, launch]}
    state = {"discovery_schema_version": 3, "discovery_run_id": "discovery-" + "a"*16,
             "window_start": START.isoformat(), "window_end": END.isoformat(), "discovery_sources": list(streams),
             "source_items": streams, "source_status": {s: {"status": "ok"} for s in streams},
             "collection_result": {"candidates": [native[0], hn, project], "source_status": {}, "window_end": END.isoformat()}}
    def collect(checkpoint):
        return discovery.collect_products(data_dir=tmp_path, config={}, progress=lambda *_:None,
                   checkpoint=lambda _:None, saved_checkpoint=checkpoint, cancelled=lambda:False)
    result = collect(state)
    assert [c["name"] for c in result["candidates"]] == ["Product0", "Product1", "Web product", "Product2", "Product3", "Product4"]
    product = result["candidates"][0]
    assert product["website"] == native[0]["website"] and product["source"] == "producthunt"
    assert {s["source"] for s in product["signals"]} == {"producthunt", "hackernews", "github"}
    assert any(s["url"] == matching["url"] and s["kind"] == "release_note" for s in product["sources"])
    assert not any(s["url"] == project["url"] for s in product["sources"])
    assert [c["name"] for c in result["discovered_repositories"]] == ["Show HN", "Standalone", "Codex project"]
    assert collect(state) == result
    assert not is_product_entry({"source":"Product Hunt", "url":repo, "source_url":native[0]["url"]})
    assert not is_product_entry({"source":"GitHub", "url":project["website"]})
    assert is_product_entry({"title":"历史产品"})
    assert github_repository_name("https://api.github.com/repos/Owner/Tool/releases") == "Owner/Tool"
    assert github_repository_name("https://raw.githubusercontent.com/Owner/Tool/main/README.md") == "Owner/Tool"
    assert not github_repository_name("https://github.com/features/copilot")

    # A pre-separation manual refresh can be reused by the daily scheduler
    # without issuing another discovery call or dropping the later native ranks.
    from insight_os.app.daily_brief import DailyBrief
    from insight_os.app.store import AppStore
    store = AppStore(tmp_path / "board")
    brief = DailyBrief(store, dict)
    job = store.create_job("collect")
    store.claim_job()
    store.update_job(job["id"], checkpoint=state)
    store.complete_collect(job["id"], {"candidates": [], "source_status": {}})
    board = brief._products(END, {}, True)
    assert [row["title"] for row in board["items"]] == [row["name"] for row in result["candidates"]]
    assert [row["title"] for row in board["discovered_repositories"]] == ["Show HN", "Standalone", "Codex project"]
    assert any(s["url"] == matching["url"] and s["kind"] == "release_note" for s in board["items"][0]["discovery_sources"])


def test_leader_compares_all_candidates_and_supports_select_none(monkeypatch):
    packet = [{"id": key,"title": key,"source":"GitHub","summary":"AI 搜索工具"} for key in ["p1","p2","p3"]]
    response = {"selected":[{"item_id":"p3","audience":"本地部署开发者","reason":"公开了检索延迟实测","question":"延迟降低的代价是什么？","unknowns":["评测的数据集"]}],
                "deferred":[{"item_id":"p1","reason":"前一期已评"},{"item_id":"p2","reason":"缺少差异化线索"}]}
    prompts = []
    class Client:
        def generate_json(self, model, prompt):
            prompts.append(prompt)
            return response
    monkeypatch.setattr(selection.providers,"resolve_runtime",lambda cfg:(SimpleNamespace(model="flash"),Client()))
    result=selection.select_products(packet,[{"title":"上期工程工具"}],config={})
    assert result==response and "上期工程工具" in prompts[0]
    response["selected"]=[]
    with pytest.raises(ValueError,match="缺少"):
        selection.select_products(packet,[],config={})
    response["deferred"].append({"item_id":"p3","reason":"没有值得深读的问题"})
    assert not selection.select_products(packet,[],config={})["selected"]
    response["deferred"][0]["item_id"]="p2"
    with pytest.raises(ValueError,match="重复"):
        selection.select_products(packet,[],config={})


def test_frozen_day_preserves_rank_public_links_and_current_source_status():
    from insight_os.app.daily_brief import DailyBrief
    day = "2026-11-25"
    old = {"data_date": day, "editorial_version": 1, "collected_at": "2026-11-25T05:35:00+08:00",
           "items": [{"id": f"p{n}", "content": f"intro {n}", "summary": "private V3 draft", "summary_zh": "旧稿"} for n in range(6)]}
    fresh = {"items": [{"id": "p7"}, {"id": "p2", "content": "new intro", "summary": "new intro"}],
             "status": "partial", "sources": [{"name": "Reddit", "status": "failed"}]}
    updated = DailyBrief._merge_board("products", fresh, old, day, "2026-11-25T07:05:00+08:00")
    assert [item["id"] for item in updated["items"]] == [f"p{n}" for n in range(6)]
    assert updated["items"][0]["summary"] == "intro 0" and "summary_zh" not in updated["items"][0]
    assert updated["items"][2]["summary"] == "new intro"
    assert updated["sources"] == fresh["sources"]
    assert [p["id"] for p in DailyBrief._merge_board("products", fresh, old, "2026-11-26", "")["items"]] == ["p7", "p2"]


def test_discovery_primary_entrypoint_includes_fifth_stream_and_recovers_after_transient(tmp_path, monkeypatch):
    from insight_os.app import product_editorial_discovery as web
    monkeypatch.setattr(discovery, "_now", lambda: END)
    hit, page = announcement("VerifiedAI", "2026-11-24T12:00:00Z")
    class Unavailable:
        def __init__(self, *args, **kwargs):
            pass
        def search(self, *args, **kwargs):
            raise OSError("network unavailable")
    for name in ("ProductHuntSource", "RedditDiscoverySource", "HackerNewsDiscoverySource", "GitHubDiscoverySource"):
        monkeypatch.setattr(discovery, name, Unavailable)
    replies = iter([{"status":"failed", "error":"timeout"}, {"status":"ok","results":[hit],"search_count":1}])
    monkeypatch.setattr(web, "search_web", lambda *args, **kwargs: next(replies))
    monkeypatch.setattr(web, "fetch_original", lambda *args, **kwargs: page)
    first = discover_events(tmp_path, START, END, cancelled=lambda:False)
    assert first["status"]=="failed" and first["calls"]==1
    second = discover_events(tmp_path, START, END, cancelled=lambda:False,retry_failed=True)
    assert second["calls"]==2 and second["previous_failures"][0]["error"]=="timeout"
    checkpoints=[]
    result=discovery.collect_products(data_dir=tmp_path,config={"codex_web_search":True},progress=lambda *_:None,
                                      checkpoint=checkpoints.append,saved_checkpoint={},cancelled=lambda:False)
    assert [c["name"] for c in result["candidates"]]==["VerifiedAI"]
    assert result["source_status"]["codex_live"]["candidate_count"]==1
    assert all(result["source_status"][s]["status"]=="failed" for s in discovery.DISCOVERY_SOURCES)
    assert checkpoints[-1]["collection_result"] == result
