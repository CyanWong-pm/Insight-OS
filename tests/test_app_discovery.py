from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from insight_os.app import discovery, reddit_discovery
from insight_os.app.pipeline import PipelineCancelled, PipelineError
from insight_os.app.source_reader import ReadPage, SourceReadError
from insight_os.research.lib.llm.providers import ProviderRuntime
from insight_os.research.lib.schema import Engagement, EvidenceItem, Provenance, SourceResult

NOW = datetime(2026, 11, 14, tzinfo=timezone.utc)
EXCERPT = "Alpha AI creates research briefs from documents. Users upload source documents, choose a task and receive a sourced brief. The public page describes a web application."


def ph_item(name="Alpha", *, hours=2, votes=42, website="https://alpha.example/", comments=None):
    return EvidenceItem(title=name, summary=EXCERPT, source="producthunt", score=0,
        engagement=Engagement(score=votes, num_comments=5), tags=["artificial-intelligence"],
        provenance=Provenance("producthunt", "https://www.producthunt.com/posts/" + name.lower(), NOW,
            published_at=NOW - timedelta(hours=hours), external_id=name,
            raw={"website": website, "tagline": "AI research briefs", "description": EXCERPT,
                 "daily_rank": 3, "comments": comments or [], "makers": [{"username": "real-maker"}]}))


def reddit_post(name="Beta", *, hours=4, score=12, website="https://beta.example/"):
    return {"id": name, "title": name + ": AI research tool", "selftext": EXCERPT,
        "url": website, "permalink": "https://www.reddit.com/r/SideProject/comments/" + name.lower() + "/tool/",
        "created_at": (NOW - timedelta(hours=hours)).isoformat(), "subreddit": "SideProject", "score": score, "comments": 2}


def baseline(product):
    sid = product["sources"][0]["id"]
    passage = product["sources"][0]["passages"][0]["id"]
    feedback = [source["id"] for source in product["sources"] if source["kind"] in {"maker_statement", "community_post", "community_comment"}]
    return {"id": product["id"], "summary": "来源介绍，这个产品把输入的文档转为有出处的研究简报，实际效果仍需核对。", "audience": "需要处理研究材料的产品团队。",
        "pain_points": ["判断：处理源文档时，需要把分散材料与简报要点逐一对应，公开资料未量化这项整理工作的时间成本。"],
        "core_mechanism": "公开说明中的输入是源文档，用户上传材料并选择研究任务，产品生成带来源的简报。页面未解释具体分析方法，内部实现未公开，不能据此推定其模型架构。",
        "conclusion": "判断：可以先把它作为材料整理环节的研究候选；建议核对输出引用是否支持要点，再决定是否用于重要决策。",
        "usage": {"input": "公开说明中的源文档。", "actions": ["选择研究任务并提交材料。"], "output": "带来源的研究简报，准确性尚未验证。"},
        "form": ["网页应用，来自公开说明。"], "recent_change": "最近的来源记录介绍该产品，无法确认首次上线。",
        "recommendation_reason": "判断：研究材料到简报的任务边界较清楚，值得进一步核对。",
        "feedback_summary": "来源中仅有身份未核验的帖子或评论，不能据此代表普遍使用体验。" if feedback else "缺少独立使用者反馈样本。", "feedback_source_ids": feedback,
        "commercialization": {"customer": "可能需要研究简报的产品团队。", "model": "未查到明确收费方式。", "pricing": "未查到公开价格。", "free_limits": "免费额度未说明。",
            "analysis": "判断：节省整理材料的时间可能形成付费动机，但收入与成本未知。", "source_ids": [sid]},
        "limitations": ["来源文字不等于功能效果验证。"], "source_ids": [sid],
        "grounding": {"summary": [passage], "usage": [passage], "commercialization": [],
            "pain_points": [passage], "core_mechanism": [passage], "audience": [passage], "conclusion": [passage]}}


class Model:
    def __init__(self):
        self.calls = 0
        self.prompts = []

    def generate_json(self, model, prompt):
        if "BEGIN_QUOTED_COMMENTS\n" in prompt:
            self.translation_calls = getattr(self, "translation_calls", 0) + 1
            comments = json.loads(prompt.split("BEGIN_QUOTED_COMMENTS\n")[1].split("\nEND_QUOTED_COMMENTS")[0])
            return {"translations": [{"id": item["id"], "text_zh": "这是公开评论的中文翻译，用于合成数据验收。"} for item in comments]}
        self.calls += 1
        self.prompts.append(prompt)
        data = json.loads(prompt.split("BEGIN_DISCOVERY_DATA\n", 1)[1].split("\nEND_DISCOVERY_DATA", 1)[0])
        return {"products": [baseline(product) for product in data["products"]]}


def setup(monkeypatch, *, ph=None, posts=None, ph_error=None, reddit_error=None, model=True):
    captured = {"ph_calls": 0, "reddit_calls": 0, "pages": []}
    monkeypatch.setattr(discovery, "_now", lambda: NOW)
    class PH:
        def __init__(self, config):
            captured["ph_config"] = config
        def search(self, query):
            captured["ph_calls"] += 1
            captured["query"] = query
            return SourceResult("producthunt", items=ph if ph is not None else [ph_item()], error=ph_error)
    class Reddit:
        def __init__(self, config):
            captured["reddit_config"] = config
        def search(self, **kwargs):
            captured["reddit_calls"] += 1
            if reddit_error:
                raise reddit_error
            values = posts if posts is not None else [reddit_post()]
            return {"posts": values, "received_count": len(values), "transport": "public_json", "limitations": ["仅为样本。"]}
    class ExtraSource:
        def __init__(self, config):
            pass
        def search(self, **kwargs):
            raise RuntimeError("This fixture has no additional source response")
    def fetch(url, *, kind, timeout, max_bytes, cancelled):
        captured["pages"].append(url)
        return ReadPage(url, "Public product", EXCERPT, NOW.isoformat(), kind, links=[url.rstrip("/") + "/pricing"] if kind == "homepage" else [])
    client = Model() if model else None
    monkeypatch.setattr(discovery, "ProductHuntSource", PH)
    monkeypatch.setattr(discovery, "RedditDiscoverySource", Reddit)
    monkeypatch.setattr(discovery, "HackerNewsDiscoverySource", ExtraSource)
    monkeypatch.setattr(discovery, "GitHubDiscoverySource", ExtraSource)
    monkeypatch.setattr(discovery, "fetch_page", fetch)
    monkeypatch.setattr(discovery.providers, "resolve_runtime", lambda config: (ProviderRuntime("deepseek", "deepseek-test", "deepseek"), client))
    return captured, client


def run(tmp_path, *, state=None, cancelled=lambda: False, checkpoint=None):
    saved = []
    result = discovery._collect_products_legacy(data_dir=tmp_path, config={"days": 7, "DEEPSEEK_API_KEY": "private-model-secret", "PRODUCTHUNT_ACCESS_TOKEN": "private-source-secret"},
        progress=lambda *_: None, checkpoint=checkpoint or (lambda value: saved.append(value)), saved_checkpoint=state or {}, cancelled=cancelled)
    return result, saved


def test_new_collection_only_discovers_and_resumes_without_paid_stages(tmp_path, monkeypatch):
    captured, model = setup(monkeypatch)
    saved = []
    def collect(state):
        return discovery.collect_products(data_dir=tmp_path, config={}, progress=lambda *_:None,
            checkpoint=lambda value:saved.append(value), saved_checkpoint=state, cancelled=lambda:False)
    result = collect({})
    assert saved[-1]['discovery_schema_version'] == 3
    assert model.calls == 0
    assert captured['pages'] == []
    assert len(result['candidates']) == 2
    assert all(c['breakdown']['status'] == 'pending' for c in result['candidates'])
    assert 'breakdown' not in result['source_status']
    calls = (captured['ph_calls'],captured['reddit_calls'])
    assert collect(saved[-1]) == result
    assert calls == (captured['ph_calls'],captured['reddit_calls'])


def test_schema2_collection_checkpoint_resumes_legacy_model_path(tmp_path, monkeypatch):
    captured, model = setup(monkeypatch)
    _, saved = run(tmp_path)
    assert saved[-1]['discovery_schema_version'] == 2
    calls = model.calls
    result = discovery.collect_products(data_dir=tmp_path,config={},progress=lambda *_:None,
        checkpoint=lambda _:None,saved_checkpoint=saved[-1],cancelled=lambda:False)
    assert model.calls == calls
    assert all(c['breakdown']['status']=='ready' for c in result['candidates'])


def test_canonical_homepage_keeps_original_candidate_id(tmp_path, monkeypatch):
    original = 'https://www.producthunt.com/r/public-redirect'
    comment = {'body':'Rakazo AI at https://rakazo.com/', 'user':{}}
    setup(monkeypatch, ph=[ph_item('Rakazo',website=original,comments=[comment])],posts=[])
    result, _ = run(tmp_path)
    item = result['candidates'][0]
    assert item['website'] == 'https://rakazo.com/'
    assert item['id'] == 'candidate-' + discovery._digest(discovery._identity(original))
    assert item['feedback'][0]['author_role'] == 'unknown'


def test_real_lead_contract_exact_48h_chinese_baseline_and_raw_metrics(tmp_path, monkeypatch):
    comment = {"body": "I made this product and welcome feedback.", "url": "https://www.producthunt.com/posts/alpha#comment-a", "user": {"username": "real-maker"}}
    captured, model = setup(monkeypatch, ph=[ph_item(comments=[comment]), ph_item("Old", hours=49, website="https://old.example/")])
    result, saved = run(tmp_path)
    assert datetime.fromisoformat(result["window_end"]) - datetime.fromisoformat(result["window_start"]) == timedelta(hours=48)
    assert captured["ph_config"]["PRODUCTHUNT_POSTED_AFTER"] == (NOW - timedelta(hours=48)).isoformat()
    assert captured["query"].days == 2
    assert {item["name"] for item in result["candidates"]} == {"Alpha", "Beta"}
    alpha, beta = result["candidates"]
    assert alpha["score"] == 42 and beta["score"] == 12
    assert alpha["signals"][0]["votes"] == 42
    assert beta["signals"][0]["score"] == 12
    assert alpha["signals"][0]["created_at"] != alpha["signals"][0]["collected_at"]
    assert alpha["feedback"][0]["author_role"] == "maker"
    assert beta["feedback"][0]["author_role"] == "unknown"
    for item in result["candidates"]:
        value = item["breakdown"]
        assert value["status"] == "ready"
        assert value["summary"] and value["audience"] and value["usage"]["actions"]
        assert value["schema_version"] == 3
        assert value["source_fingerprint"] == discovery.compute_brief_source_hash(item["sources"])
        assert value["pain_points"] and value["core_mechanism"] and value["conclusion"]
        assert value["commercialization"]["pricing"] == "未查到公开价格。"
        assert value["feedback_summary"]
        assert value["model"]["provider"] == "deepseek"
        assert item["raw_english"]["description"] == EXCERPT
        assert {source["kind"] for source in item["sources"]} >= {"homepage", "pricing"}
    assert model.calls == 1
    assert model.translation_calls == 1
    assert all(entry["translation"]["status"] == "ready" for item in result["candidates"] for entry in item["feedback"])
    assert saved[-1]["collection_result"] == result
    for file in tmp_path.rglob("*.json"):
        assert "private-model-secret" not in file.read_text()
        assert "private-source-secret" not in file.read_text()


def test_reddit_discovers_product_when_producthunt_fails(tmp_path, monkeypatch):
    setup(monkeypatch, ph_error="HTTP 401 secret-value")
    result, _ = run(tmp_path)
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["source"] == "reddit"
    assert result["source_status"]["producthunt"]["status"] == "failed"
    assert result["source_status"]["reddit"]["status"] == "ok"
    assert "secret-value" not in json.dumps(result)


def test_failed_reddit_is_visible_and_does_not_prevent_fresh_ph(tmp_path, monkeypatch):
    setup(monkeypatch, reddit_error=RuntimeError("HTTP 403 bearer do-not-print"))
    result, _ = run(tmp_path)
    assert [item["source"] for item in result["candidates"]] == ["producthunt"]
    assert result["source_status"]["reddit"]["status"] == "failed"
    assert "do-not-print" not in json.dumps(result)


def test_all_sources_fail_checkpoints_individual_failures(tmp_path, monkeypatch):
    setup(monkeypatch, ph_error="PRODUCTHUNT_ACCESS_TOKEN is required", reddit_error=RuntimeError("HTTP 403"))
    saved = []
    with pytest.raises(PipelineError, match="均未成功"):
        run(tmp_path, checkpoint=lambda value: saved.append(value))
    assert saved[-1]["source_status"]["producthunt"]["status"] == "unconfigured"
    assert saved[-1]["source_status"]["reddit"]["status"] == "failed"
    assert "collection_result" not in saved[-1]


def test_empty_success_is_not_failure_and_stale_rows_are_excluded(tmp_path, monkeypatch):
    setup(monkeypatch, ph=[ph_item(hours=49)], posts=[])
    result, _ = run(tmp_path)
    assert result["candidates"] == []
    assert result["source_status"]["producthunt"]["status"] == "empty"
    assert result["source_status"]["reddit"]["status"] == "empty"


def test_at_most_six_products_not_cross_platform_quality_score(tmp_path, monkeypatch):
    ph = [ph_item(str(index), website=f"https://tool{index}.example/", votes=90-index) for index in range(8)]
    captured, model = setup(monkeypatch, ph=ph)
    result, _ = run(tmp_path)
    assert len(result["candidates"]) == 6
    assert len(captured["pages"]) == 12
    assert model.calls == 3
    assert result["candidates"][1]["source"] == "reddit"
    assert [item["recommendation_rank"] for item in result["candidates"]] == [1, 2, 3, 4, 5, 6]
    assert sum(item["recommended"] for item in result["candidates"]) == 1


def test_shared_product_merges_real_source_samples(tmp_path, monkeypatch):
    setup(monkeypatch, posts=[reddit_post(website="https://alpha.example/?utm_source=reddit")])
    result, _ = run(tmp_path)
    assert len(result["candidates"]) == 1
    item = result["candidates"][0]
    assert {signal["source"] for signal in item["signals"]} == {"producthunt", "reddit"}
    assert item["source_coverage"]["producthunt"] and item["source_coverage"]["reddit"]


def test_distinct_comments_without_comment_urls_do_not_collapse():
    comments = [{"body": "First public comment asks about document limits.", "user": {"username": "someone"}},
                {"body": "Second public comment asks about output quality.", "user": {"username": "another"}}]
    item = discovery._ph_candidates([ph_item(comments=comments).to_dict()], NOW-timedelta(hours=48), NOW, NOW.isoformat())[0]
    community = [source for source in item["sources"] if source["kind"] == "community_comment"]
    assert len(community) == 2
    assert community[0]["excerpt"] != community[1]["excerpt"]


def test_ph_redirect_uses_explicit_trainn_maker_link_before_fetching(tmp_path, monkeypatch):
    original = "https://www.producthunt.com/r/opaque-public-redirect"
    comment = {"body": "I made Trainn MCP. Learn more at https://trainn.co/mcp/.",
        "url": "https://www.producthunt.com/posts/trainn-mcp#comment-maker", "user": {"username": "real-maker"}}
    captured, _ = setup(monkeypatch, ph=[ph_item("Trainn MCP", website=original, comments=[comment])], posts=[])
    result, _ = run(tmp_path)
    item = result["candidates"][0]
    assert captured["pages"][0] == "https://trainn.co/mcp/"
    assert original not in captured["pages"]
    assert item["website"] == "https://trainn.co/mcp/"
    assert item["source_urls"] == ["https://trainn.co/mcp/"]
    assert item["website_resolution"]["original_url"] == original
    assert item["website_resolution"]["source_kind"] == "maker_statement"
    assert item["sources"][0]["original_website"] == original
    assert any("https://trainn.co/mcp/" in source["excerpt"] for source in item["sources"])


def test_description_links_require_product_domain_match_and_no_domain_is_guessed():
    raw = {"description": 'AI research docs at https://unrelated.example/ and <a href="https://trainn.co/mcp/?utm_source=ph">product</a>.', "makers": [], "comments": []}
    links = discovery._ph_product_links("Trainn MCP", raw, "https://www.producthunt.com/posts/trainn-mcp")
    assert [link["url"] for link in links] == ["https://trainn.co/mcp/"]
    assert discovery._ph_product_links("Trainn MCP", {"description": "AI research tool without a product link."}, "https://www.producthunt.com/posts/trainn") == []


def test_unknown_comment_links_preserved_as_candidates_without_maker_attribution():
    raw = {"description": "AI tool", "makers": [{"username": "real-maker"}], "comments": [
        {"body": "Links https://x.com/trainn and http://127.0.0.1/admin and https://www.producthunt.com/r/another", "user": {"username": "real-maker"}},
        {"body": "Use https://trainn.co/mcp/", "user": {"username": "unknown"}},
    ]}
    links = discovery._ph_product_links("Trainn MCP", raw, "https://www.producthunt.com/posts/trainn")
    assert [link['url'] for link in links] == ['https://trainn.co/mcp/']
    assert links[0]['source_kind'] == 'community_comment'


def test_launch_only_breakdown_cannot_upgrade_publisher_to_verified_official():
    item = discovery._ph_candidates([ph_item().to_dict()], NOW-timedelta(hours=48), NOW, NOW.isoformat())[0]
    product = {"id": item["id"], "sources": [{**source, "passages": discovery.source_passages(source["id"], source["excerpt"])} for source in item["sources"]]}
    output = baseline(product)
    output["summary"] = "官网称产品能够自动生成研究简报。"
    assert any("不能升级为官网" in error for error in discovery.validate_breakdown(output, item))


def test_model_unavailable_preserves_same_baseline_shape_and_sources(tmp_path, monkeypatch):
    setup(monkeypatch, model=False)
    result, _ = run(tmp_path)
    for item in result["candidates"]:
        assert item["sources"]
        assert item["breakdown"]["status"] == "failed"
        assert item["breakdown"]["summary"] == ""
        assert "配置" in item["breakdown"]["error"]
        assert set(item["breakdown"]["commercialization"]) == {"customer", "model", "pricing", "free_limits", "analysis", "source_ids"}


def test_unreadable_homepage_does_not_fabricate_pricing(tmp_path, monkeypatch):
    setup(monkeypatch)
    monkeypatch.setattr(discovery, "fetch_page", lambda *args, **kwargs: (_ for _ in ()).throw(SourceReadError("公开页面 HTTP 403")))
    result, _ = run(tmp_path)
    for item in result["candidates"]:
        assert item["source_coverage"]["official"] is False
        assert item["breakdown"]["status"] == "ready"
        assert any("403" in text for text in item["breakdown"]["limitations"])
        assert "未查到" in item["breakdown"]["commercialization"]["pricing"]


def test_invalid_citations_and_fabricated_price_fail_validation():
    item = discovery._ph_candidates([ph_item().to_dict()], NOW-timedelta(hours=48), NOW, NOW.isoformat())[0]
    product = {"id": item["id"], "sources": [{**source, "passages": discovery.source_passages(source["id"], source["excerpt"])} for source in item["sources"]]}
    good = baseline(product)
    assert discovery.validate_breakdown(good, item) == []
    bad = copy.deepcopy(good)
    bad["source_ids"] = ["invented"]
    bad["commercialization"]["pricing"] = "每月九十九美元。"
    bad["feedback_summary"] = "用户普遍一致好评。"
    assert len(discovery.validate_breakdown(bad, item)) >= 3


def breakdown_fixture():
    item = discovery._ph_candidates([ph_item().to_dict()], NOW-timedelta(hours=48), NOW, NOW.isoformat())[0]
    product = {"id": item["id"], "sources": [{**source, "passages": discovery.source_passages(source["id"], source["excerpt"])} for source in item["sources"]]}
    return item, baseline(product)


def test_expanded_fields_and_their_grounding_are_required():
    item, good = breakdown_fixture()
    assert discovery.validate_breakdown(good, item) == []
    for field in ("pain_points", "core_mechanism", "conclusion", "audience"):
        missing = copy.deepcopy(good)
        missing.pop(field)
        assert any(field in error for error in discovery.validate_breakdown(missing, item))
        ungrounded = copy.deepcopy(good)
        ungrounded["grounding"][field] = []
        assert any("grounding." + field in error for error in discovery.validate_breakdown(ungrounded, item))
        invented = copy.deepcopy(good)
        invented["grounding"][field] = ["S99-Q1"]
        assert any("grounding." + field in error for error in discovery.validate_breakdown(invented, item))


@pytest.mark.parametrize("field", ["summary", "audience", "pain_points", "core_mechanism", "conclusion", "usage",
                                   "form", "recent_change", "recommendation_reason", "feedback_summary", "commercialization", "limitations"])
@pytest.mark.parametrize("reference", ["[S99]", "[S1-Q999]", "[S1, S99]", "S1-Q999", "【S99】"])
def test_brief_text_rejects_unknown_source_and_passage_references(field, reference):
    item, value = breakdown_fixture()
    if isinstance(value[field], list):
        value[field][0] += reference
    elif field == "usage":
        value[field]["output"] += reference
    elif field == "commercialization":
        value[field]["analysis"] += reference
    else:
        value[field] += reference
    assert any(field + " 包含不存在的正文引用" in error for error in discovery.validate_breakdown(value, item))


def test_valid_inline_references_pass_and_source_text_or_urls_are_not_brief_citations():
    item, value = breakdown_fixture()
    value["summary"] += " [S1] [S1-Q1]"
    value["conclusion"] += " [S1, S1-Q1]"
    value["core_mechanism"] += "公开记录没有说明是否支持S3存储。"
    item["sources"][0]["excerpt"] += " Raw source text may include [S99] and [S1-Q999]."
    item["sources"][0]["url"] = "https://alpha.example/raw/[S99]"
    value["raw_source_text"] = "[S99]"
    value["source_url"] = "https://alpha.example/[S99]"
    assert discovery.validate_breakdown(value, item) == []


def test_explicit_unknowns_do_not_force_technical_or_audience_filling():
    item, value = breakdown_fixture()
    value.update(pain_points=["具体工作流痛点未说明，待补充资料。"], core_mechanism="核心机制未说明，公开输入、处理与输出均待核对。",
        audience="适用人群未说明，目标用户待核对。", conclusion="现有材料不足以形成结论，建议补充可核对的输出样本。")
    for field in ("pain_points", "core_mechanism", "audience", "conclusion"):
        value["grounding"][field] = []
    assert discovery.validate_breakdown(value, item) == []


@pytest.mark.parametrize("mechanism", [
    "系统通过RAG处理上传的文档并生成简报。",
    "系统通过RAG检索增强生成来处理文档并输出简报。",
    "系统通过微调训练适配研究任务，输出简报。",
    "系统使用GPT-4处理上传文档并输出简报。",
    "系统通过大语言模型生成摘要，再写入向量数据库。",
])
def test_core_mechanism_rejects_unprovided_internal_technology(mechanism):
    item, value = breakdown_fixture()
    value["core_mechanism"] = mechanism
    assert any("不得补写来源未提供" in error for error in discovery.validate_breakdown(value, item))


def test_core_mechanism_can_explain_technology_actually_in_public_sources():
    item, value = breakdown_fixture()
    item["sources"][0]["excerpt"] += " The product uses RAG and GPT-4 to create research briefs; it does not disclose training details."
    value["core_mechanism"] = "来源称，用户上传材料后，产品通过RAG与GPT-4生成研究简报；训练细节未披露，不能据此判断准确性。"
    assert discovery.validate_breakdown(value, item) == []


def test_pain_points_reject_invented_time_and_cost_metrics():
    item, value = breakdown_fixture()
    value["pain_points"] = ["研究人员每天需要花90分钟整理资料，造成99美元损失。"]
    assert any("不得编造" in error for error in discovery.validate_breakdown(value, item))
    item["sources"][0]["excerpt"] = "A public page says manual document consolidation takes 90 minutes before a research brief can be written. " + EXCERPT
    value["pain_points"] = ["来源称，手工整理材料需要90分钟，具体使用条件尚未核对。"]
    assert discovery.validate_breakdown(value, item) == []


@pytest.mark.parametrize("duplicate", ["summary", "recommendation_reason"])
def test_conclusion_is_distinct_from_overview_and_listing_reason(duplicate):
    item, value = breakdown_fixture()
    value["conclusion"] = "判断：" + value[duplicate]
    assert any("不能重述" in error for error in discovery.validate_breakdown(value, item))


def test_legacy_ready_brief_is_regenerated_without_refetching_sources(tmp_path, monkeypatch):
    captured, model = setup(monkeypatch)
    _, saved = run(tmp_path)
    old = copy.deepcopy(saved[-1])
    legacy = old["candidates"][0]["breakdown"]
    legacy["schema_version"] = 2
    for field in ("pain_points", "core_mechanism", "conclusion", "source_fingerprint"):
        legacy.pop(field)
    result, _ = run(tmp_path, state=old)
    assert all(candidate["breakdown"]["schema_version"] == 3 for candidate in result["candidates"])
    assert result["candidates"][0]["breakdown"]["pain_points"]
    assert model.calls == 2
    assert captured["ph_calls"] == 1 and captured["reddit_calls"] == 1
    assert len(captured["pages"]) == 4


def test_brief_fingerprint_invalidates_changed_source_without_relabeling_old_result(tmp_path, monkeypatch):
    captured, model = setup(monkeypatch)
    first, saved = run(tmp_path)
    before = first["candidates"][0]["breakdown"]["source_fingerprint"]
    changed = copy.deepcopy(saved[-1])
    changed["candidates"][0]["sources"][0]["excerpt"] += " The page includes an additional dated product statement."
    second, _ = run(tmp_path, state=changed)
    current = second["candidates"][0]
    assert current["breakdown"]["source_fingerprint"] != before
    assert current["breakdown"]["source_fingerprint"] == discovery.compute_brief_source_hash(current["sources"])
    assert second["candidates"][1]["recommendation_reason"].count("按近期平台关注取样；") == 1
    assert model.calls == 2
    assert captured["ph_calls"] == 1 and len(captured["pages"]) == 4


def test_cancel_after_paid_result_resumes_sources_pages_and_model(tmp_path, monkeypatch):
    captured, model = setup(monkeypatch)
    saved = []
    with pytest.raises(PipelineCancelled):
        run(tmp_path, cancelled=lambda: model.calls > 0, checkpoint=lambda value: saved.append(value))
    assert all(item["breakdown"]["status"] == "ready" for item in saved[-1]["candidates"])
    result, _ = run(tmp_path, state=saved[-1])
    assert len(result["candidates"]) == 2
    assert captured["ph_calls"] == 1 and captured["reddit_calls"] == 1
    assert model.calls == 1
    assert len(captured["pages"]) == 4


def test_model_result_recovers_from_newer_local_checkpoint(tmp_path, monkeypatch):
    captured, model = setup(monkeypatch)
    saved = []
    def save(value):
        if any(candidate["breakdown"]["status"] == "ready" for candidate in value.get("candidates", [])):
            raise RuntimeError("simulated queue checkpoint failure")
        saved.append(value)
    with pytest.raises(RuntimeError, match="simulated"):
        run(tmp_path, checkpoint=save)
    assert model.calls == 1
    result, _ = run(tmp_path, state=saved[-1])
    assert all(candidate["breakdown"]["status"] == "ready" for candidate in result["candidates"])
    assert model.calls == 1
    assert captured["ph_calls"] == 1


def test_legacy_collection_checkpoint_is_not_passed_off_as_new_discovery(tmp_path, monkeypatch):
    captured, _ = setup(monkeypatch)
    result, _ = run(tmp_path, state={"collection_result": {"candidates": [{"name": "old fake"}]}})
    assert captured["ph_calls"] == 1 and captured["reddit_calls"] == 1
    assert all(item["name"] != "old fake" for item in result["candidates"])


def test_public_reddit_adapter_preserves_exact_timestamp_and_product_link(monkeypatch):
    captured = {}
    posts = [
        {"id": "one", "title": "Beta: AI tool", "selftext": EXCERPT, "created_utc": (NOW-timedelta(hours=2)).timestamp(), "url": "https://beta.example", "permalink": "/r/SideProject/comments/one/tool/", "score": 7, "num_comments": 2, "subreddit": "SideProject"},
        {"id": "old", "title": "Old AI", "created_utc": (NOW-timedelta(hours=49)).timestamp()},
        {"id": "day-only", "title": "Unknown AI", "created_at": "2026-11-13"},
    ]
    def get(url, **kwargs):
        captured.update(url=url, **kwargs)
        return {"data": {"children": [{"data": post} for post in posts]}}
    monkeypatch.setattr(reddit_discovery.http, "get", get)
    result = reddit_discovery.RedditDiscoverySource({}).search(window_start=NOW-timedelta(hours=48), window_end=NOW, cancelled=lambda: False)
    assert [post["id"] for post in result["posts"]] == ["one"]
    assert result["posts"][0]["url"] == "https://beta.example"
    assert result["posts"][0]["created_at"] == (NOW-timedelta(hours=2)).isoformat()
    assert captured["params"]["sort"] == "new" and captured["params"]["limit"] == 100
    assert result["excluded_time_count"] == 2


def test_configured_reddit_reuses_endpoint_without_global_credentials(monkeypatch):
    captured = {}
    def get(url, **kwargs):
        captured.update(url=url, **kwargs)
        return {"posts": []}
    monkeypatch.setattr(reddit_discovery.http, "get", get)
    result = reddit_discovery.RedditDiscoverySource({"SCRAPECREATORS_API_KEY": "private-key"}).search(window_start=NOW-timedelta(hours=48), window_end=NOW, cancelled=lambda: False)
    assert captured["url"] == reddit_discovery.reddit.SCRAPECREATORS_BASE + "/search"
    assert captured["headers"]["x-api-key"] == "private-key"
    assert result["transport"] == "scrapecreators"


def test_blocked_public_reddit_does_not_rotate_hosts_or_hide_failure(monkeypatch):
    calls = []
    def get(url, **kwargs):
        calls.append(url)
        raise reddit_discovery.http.HTTPError("HTTP 403 sensitive-body", 403, "private")
    monkeypatch.setattr(reddit_discovery.http, "get", get)
    with pytest.raises(reddit_discovery.RedditDiscoveryError, match="403") as error:
        reddit_discovery.RedditDiscoverySource({}).search(window_start=NOW-timedelta(hours=48), window_end=NOW, cancelled=lambda: False)
    assert len(calls) == 1
    assert "sensitive-body" not in str(error.value)


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://localhost/", "file:///secret", "https://a:b@example.com", "https://example.com/?api_key=secret", "https://reddit.com/r/test", "http://[::1]/"])
def test_product_links_reject_private_credential_and_forum_urls(url):
    assert discovery.product_url(url) == ""
