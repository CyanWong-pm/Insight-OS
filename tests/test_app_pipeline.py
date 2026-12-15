from __future__ import annotations

import copy
import json
import socket
from datetime import datetime, timezone

import pytest

from insight_os.app import pipeline, source_reader
from insight_os.app.pipeline import PipelineCancelled, PipelineError, collect_products, research_product
from insight_os.app.source_reader import ReadPage, SourceReadError
from insight_os.product_insight.store import ProductInsightStore
from insight_os.research.lib.llm.providers import ProviderRuntime
from insight_os.research.lib.schema import Engagement, EvidenceItem, Provenance, SourceResult


def callbacks():
    saved = []
    return dict(progress=lambda *_: None, checkpoint=lambda value: saved.append(value), saved_checkpoint={}, cancelled=lambda: False), saved


def candidate():
    return {"id": "one", "name": "Example Agent", "tagline": "AI agent for research", "description": "Build research workflows with AI.",
        "website": "https://example.com/", "url": "https://www.producthunt.com/posts/example-agent", "source": "producthunt",
        "source_date": "2026-11-12T01:02:03+00:00", "collected_at": "2026-11-13T01:00:00+00:00"}


EXCERPT = "Example Agent automates research workflows using AI agents. Pricing starts with a free plan. This is a public source claim and not a tested performance result."


def home():
    return ReadPage("https://example.com/", "Example Agent", EXCERPT, "2026-11-13T02:00:00+00:00", "homepage",
        links=["https://example.com/pricing", "https://docs.example.com/guide", "https://example.com/about", "https://bad.example.org/pricing"])


def valid_output(sources):
    first = sources[0]
    quote = first["excerpt"][:65]
    paragraph = "官网称，这个产品将研究任务组织成可以重复使用的工作流程。[S1] 我的判断是，这种设计值得关注的地方在于把零散输入变成明确的任务边界，但网页说明无法证明实际质量。对产品团队而言，应先找一个具体问题，再观察输入、过程与输出是否容易核对。即使介绍展示了自动化方向，也仍需检查失败时怎样回到人工处理。"
    body = "\n\n".join([paragraph] * 9)
    claims = []
    for index, kind in enumerate(["fact", "inference", "inference"]):
        claims.append({"text": ("官网称产品支持研究工作流。" if kind == "fact" else "我的判断是工作流边界可能值得研究。") + " [S1]", "kind": kind,
            "source_ids": [first["id"]], "evidence_ids": [first["evidence_id"]], "source_quotes": {first["id"]: quote},
            "confidence": 0.65, "caveats": ["未执行产品功能实验。"]})
    return {"title": "从任务边界看研究智能体", "summary": "官网称可以用智能体组织研究任务，但实际输出质量尚未验证。[S1]", "angle": "研究工作流是否让任务边界更清楚", "body_md": body,
            "claims": claims, "limitations": ["未验证实际性能。"]}


class Model:
    def __init__(self):
        self.calls = 0
        self.prompts = []

    def generate_json(self, model, prompt):
        self.calls += 1
        self.prompts.append(prompt)
        data = json.loads(prompt.split("BEGIN_SOURCE_DATA_JSON\n", 1)[1].split("\nEND_SOURCE_DATA_JSON", 1)[0])
        sources = [{**source, "excerpt": "\n".join(part["text"] for part in source["passages"])} for source in data["sources"]]
        output = valid_output(sources)
        for claim in output["claims"]:
            claim.pop("source_quotes")
            claim["source_quote_ids"] = {data["sources"][0]["id"]: data["sources"][0]["passages"][0]["id"]}
        return output


def mock_research(monkeypatch):
    model = Model()
    fetched = []

    def fetch(url, *, kind, cancelled):
        fetched.append(url)
        value = home()
        if kind != "homepage":
            value.url, value.kind, value.links = url, kind, []
        return value

    monkeypatch.setattr(pipeline, "fetch_page", fetch)
    monkeypatch.setattr(pipeline.providers, "resolve_runtime", lambda config: (ProviderRuntime("minimax", "test-model", "minimax"), model))
    return model, fetched


def test_collection_delegates_to_shared_discovery_contract(tmp_path, monkeypatch):
    from insight_os.app import discovery
    observed = {}
    expected = {"candidates": [], "source_status": {"producthunt": {"status": "empty"}, "reddit": {"status": "empty"}}}
    def discover(**kwargs):
        observed.update(kwargs)
        return expected
    monkeypatch.setattr(discovery, "collect_products", discover)
    kwargs, _ = callbacks()
    config = {"days": 2}
    assert collect_products(data_dir=tmp_path, config=config, **kwargs) is expected
    assert observed["config"] is config
    assert observed["data_dir"] == tmp_path
    assert observed["cancelled"] is kwargs["cancelled"]


def test_collection_wrapper_preserves_actionable_discovery_failure(tmp_path, monkeypatch):
    from insight_os.app import discovery
    def fail(**kwargs):
        raise PipelineError("Product Hunt 与 Reddit 均未成功采集。")
    monkeypatch.setattr(discovery, "collect_products", fail)
    kwargs, _ = callbacks()
    with pytest.raises(PipelineError, match="均未成功"):
        collect_products(data_dir=tmp_path, config={}, **kwargs)


def test_research_creates_evidence_claims_and_resumes_paid_result(tmp_path, monkeypatch):
    model, fetched = mock_research(monkeypatch)
    kwargs, saved = callbacks()
    outcome = research_product(candidate=candidate(), job_id="job-stable", data_dir=tmp_path, config={"MINIMAX_API_KEY": "private-secret"}, **kwargs)
    assert model.calls == 1
    assert len(fetched) == 4
    assert outcome["research"]["case_id"]
    assert len(outcome["research"]["sources"]) == 5
    assert "[S1]" in outcome["body_md"]
    assert "没有完成登录" in outcome["body_md"]
    assert "<script" not in outcome["body_html"]
    assert 'href="#source-S1"' in outcome["body_html"]
    assert 'id="source-S1"' in outcome["body_html"]
    assert 'href="https://example.com/"' in outcome["body_html"]
    store = ProductInsightStore(tmp_path / "cases")
    assert len(store.list_cases()) == 1
    assert len(store.list_evidence(outcome["research"]["case_id"])) == 5
    assert {claim.kind for claim in store.list_insights(outcome["research"]["case_id"])} == {"fact", "inference"}
    assert not store.list_experiments(outcome["research"]["case_id"])
    assert store.load_case(outcome["research"]["case_id"]).status == "active"
    assert outcome["research"]["case_completion"]["done"] is False
    assert saved[-1]["pages_complete"]
    assert "BEGIN_SOURCE_DATA_JSON" in model.prompts[0]
    assert all("private-secret" not in path.read_text() for path in tmp_path.rglob("*") if path.is_file() and path.suffix in {".json", ".txt", ".md", ".jsonl"})
    # Simulate failure after a paid response was checkpointed but before final
    # result persistence: no network/model call should repeat on retry.
    resume = copy.deepcopy(saved[-1])
    resume.pop("research_result")
    kwargs["saved_checkpoint"] = resume
    second = research_product(candidate=candidate(), job_id="job-stable", data_dir=tmp_path, config={}, **kwargs)
    assert second == outcome
    assert model.calls == 1
    assert len(fetched) == 4
    assert len(store.list_cases()) == 1


def test_cancel_after_paid_call_keeps_result_checkpoint(tmp_path, monkeypatch):
    model, fetched = mock_research(monkeypatch)
    kwargs, saved = callbacks()
    kwargs["cancelled"] = lambda: model.calls > 0
    with pytest.raises(PipelineCancelled):
        research_product(candidate=candidate(), job_id="cancel-after-model", data_dir=tmp_path, config={}, **kwargs)
    assert saved[-1]["model_result"]
    assert "research_result" not in saved[-1]
    kwargs["cancelled"] = lambda: False
    kwargs["saved_checkpoint"] = saved[-1]
    research_product(candidate=candidate(), job_id="cancel-after-model", data_dir=tmp_path, config={}, **kwargs)
    assert model.calls == 1


def test_newer_local_checkpoint_recovers_paid_result_without_provider(tmp_path, monkeypatch):
    model, _ = mock_research(monkeypatch)
    kwargs, saved = callbacks()
    def failing_checkpoint(value):
        if value.get("model_result"):
            raise RuntimeError("simulated queue checkpoint failure")
        saved.append(value)
    kwargs["checkpoint"] = failing_checkpoint
    with pytest.raises(RuntimeError, match="simulated"):
        research_product(candidate=candidate(), job_id="atomic-model-checkpoint", data_dir=tmp_path, config={}, **kwargs)
    assert model.calls == 1
    kwargs["saved_checkpoint"] = saved[-1]
    kwargs["checkpoint"] = lambda value: None
    monkeypatch.setattr(pipeline.providers, "resolve_runtime", lambda config: (ProviderRuntime("local", "", "local"), None))
    result = research_product(candidate=candidate(), job_id="atomic-model-checkpoint", data_dir=tmp_path, config={}, **kwargs)
    assert result["title"]
    assert model.calls == 1


def test_changed_source_inputs_reread_without_duplicating_case(tmp_path, monkeypatch):
    model, fetched = mock_research(monkeypatch)
    kwargs, saved = callbacks()
    first = research_product(candidate=candidate(), job_id="changed-links", data_dir=tmp_path, config={}, **kwargs)
    kwargs["saved_checkpoint"] = saved[-1]
    changed = {**candidate(), "source_urls": ["https://example.com/security"]}
    second = research_product(candidate=changed, job_id="changed-links", data_dir=tmp_path, config={}, **kwargs)
    assert len(fetched) == 9
    assert model.calls == 2
    assert second["research"]["case_id"] == first["research"]["case_id"]
    assert len(ProductInsightStore(tmp_path / "cases").list_cases()) == 1
    assert len(list((tmp_path / "runs").rglob("model-response-*.json"))) == 2


def test_source_supplement_unblocks_homepage_and_keeps_limitation(tmp_path, monkeypatch):
    model, _ = mock_research(monkeypatch)
    def fetch(url, *, kind, cancelled):
        if url == "https://example.com/":
            raise SourceReadError("官网可读取正文不足")
        return ReadPage(url, "Official docs", EXCERPT, "2026-11-13T02:00:00+00:00", kind)
    monkeypatch.setattr(pipeline, "fetch_page", fetch)
    item = {**candidate(), "source_urls": ["https://docs.example.com/guide"]}
    kwargs, _ = callbacks()
    result = research_product(candidate=item, job_id="supplement", data_dir=tmp_path, config={"reader": "第一次做产品的创作者"}, **kwargs)
    assert result["research"]["sources"][0]["kind"] == "supplement"
    assert any("官网内容未得到核对" in value for value in result["research"]["limitations"])
    assert "第一次做产品的创作者" in model.prompts[0]


def test_provider_balance_error_is_actionable_and_redacted(tmp_path, monkeypatch):
    model, _ = mock_research(monkeypatch)
    def denied(*args):
        raise RuntimeError("HTTP 402: insufficient_balance_error secret-token")
    monkeypatch.setattr(model, "generate_json", denied)
    kwargs, saved = callbacks()
    with pytest.raises(PipelineError, match="余额不足") as error:
        research_product(candidate=candidate(), job_id="no-balance", data_dir=tmp_path, config={"MINIMAX_API_KEY": "secret-token"}, **kwargs)
    assert "secret-token" not in str(error.value)
    assert saved[-1]["pages_complete"]
    assert not list((tmp_path / "runs").rglob("draft.md"))


def test_missing_model_or_primary_page_fails_actionably(tmp_path, monkeypatch):
    kwargs, _ = callbacks()
    monkeypatch.setattr(pipeline.providers, "resolve_runtime", lambda config: (ProviderRuntime("local", "", "local"), None))
    with pytest.raises(PipelineError, match="未配置可调用"):
        research_product(candidate=candidate(), job_id="none", data_dir=tmp_path, config={}, **kwargs)
    mock_research(monkeypatch)
    monkeypatch.setattr(pipeline, "fetch_page", lambda *args, **kwargs: (_ for _ in ()).throw(SourceReadError("官网返回 HTTP 403")))
    with pytest.raises(PipelineError, match="403"):
        research_product(candidate=candidate(), job_id="blocked", data_dir=tmp_path, config={}, **kwargs)


def test_validation_rejects_fabricated_sources_evidence_quotes_and_firsthand():
    sources = [{"id": "S1", "evidence_id": "E1", "excerpt": EXCERPT}]
    good = valid_output(sources)
    assert pipeline._validate_output(good, sources) == []
    bad = copy.deepcopy(good)
    bad["body_md"] += "\n\n我亲测发现它很优秀。[S99]"
    bad["claims"][0]["evidence_ids"] = ["invented"]
    bad["claims"][1]["source_quotes"] = {"S1": "This exact text does not appear in the page"}
    errors = " ".join(pipeline._validate_output(bad, sources))
    assert "来源 ID" in errors
    assert "亲测" in errors
    assert "evidence_ids" in errors
    assert "逐字出自" in errors


def test_repeated_literal_quote_counts_once_toward_total():
    excerpt = EXCERPT * 3
    sources = [{"id": "S1", "evidence_id": "E1", "excerpt": excerpt}]
    value = valid_output(sources)
    value["claims"] = value["claims"] * 2
    for claim in value["claims"]:
        claim["source_quotes"] = {"S1": excerpt[:212]}
    assert pipeline._validate_output(value, sources) == []


def test_repair_receives_previous_invalid_output_and_specific_paragraph(tmp_path, monkeypatch):
    model, _ = mock_research(monkeypatch)
    original = model.generate_json
    prior = []
    def invalid_then_repair(name, prompt):
        value = original(name, prompt)
        if model.calls == 1:
            # First paragraph has no reference; all later paragraphs keep theirs.
            parts = value["body_md"].split("\n\n")
            parts[0] = parts[0].replace("[S1]", "")
            value["body_md"] = "\n\n".join(parts)
            prior.append(copy.deepcopy(value))
        else:
            data = json.loads(prompt.split("BEGIN_SOURCE_DATA_JSON\n", 1)[1].split("\nEND_SOURCE_DATA_JSON", 1)[0])
            assert data["previous_unverified_output"] == prior[0]
            assert "第 1 段" in prompt
        return value
    monkeypatch.setattr(model, "generate_json", invalid_then_repair)
    kwargs, _ = callbacks()
    assert research_product(candidate=candidate(), job_id="repair-previous", data_dir=tmp_path, config={}, **kwargs)["title"]
    assert model.calls == 2


def test_malformed_model_claim_fields_fail_validation_without_type_error():
    sources = [{"id": "S1", "evidence_id": "E1", "excerpt": EXCERPT}]
    bad = valid_output(sources)
    bad["claims"][0]["kind"] = ["fact"]
    bad["claims"][1]["evidence_ids"] = [{"id": "E1"}]
    bad["claims"][2]["caveats"] = [None]
    errors = " ".join(pipeline._validate_output(bad, sources))
    assert "kind 无效" in errors
    assert "evidence_ids" in errors
    assert "caveats" in errors


@pytest.mark.parametrize("field,phrase", [
    ("title", "亲测：这个研究智能体值得用"),
    ("summary", "实测证明它能提升研究效率。[S1]"),
    ("angle", "经过一周体验，讨论实际效率提升"),
    ("body_md", "经过一周体验，确实显著提升了效率。[S1]"),
    ("body_md", "体验了一周，输出质量稳定。[S1]"),
    ("body_md", "经测试证明，这个产品效率很高。[S1]"),
    ("claim", "我的判断是，实测证明产品可靠。[S1]"),
    ("caveat", "笔者试用确认可以稳定完成任务。"),
    ("limitation", "We personally tested this product."),
    ("body_md", "只有我试用后才知道它很稳定。"),
])
def test_validation_rejects_unsupported_firsthand_in_all_authored_fields(field, phrase):
    sources = [{"id": "S1", "evidence_id": "E1", "excerpt": EXCERPT}]
    value = valid_output(sources)
    if field == "claim":
        value["claims"][1]["text"] = phrase
    elif field == "caveat":
        value["claims"][1]["caveats"] = [phrase]
    elif field == "limitation":
        value["limitations"] = [phrase]
    elif field == "body_md":
        value[field] += "\n\n" + phrase
    else:
        value[field] = phrase
    assert "不得声称作者亲测" in " ".join(pipeline._validate_output(value, sources))


@pytest.mark.parametrize("phrase", [
    "没有亲测，实际效果仍需验证。[S1]", "未亲测，也没有实际使用产品。[S1]",
    "尚未实测，不能把介绍当作效果证明。[S1]", "未经实测，不代表亲测结论。[S1]",
    "仍需实测，建议试用后核对输出质量。[S1]", "建议先阅读文档，再试用产品。[S1]", "这个问题，只有试用后才有答案。",
    "如果我们实际使用产品，需要记录失败情况。[S1]", "实测尚未开展。[S1]",
    "我的判断是使用工具时应先限制任务边界。[S1]",
    "缺少定价与实测，适合先补全资料。[S1]", "评论者身份未核验，且无实测结果。[S1]",
    "均非独立实测评价。[S1]", "无独立实测。[S1]",
    "评论者身份未核验，属样本而非实测。[S1]",
    "社区摘录只是样本而非实测结果。[S1]",
    "角标：官网演示，非实测。[S1]", "官方演示：非作者实测。[S1]",
])
def test_validation_allows_truthful_scope_and_proposed_trials(phrase):
    sources = [{"id": "S1", "evidence_id": "E1", "excerpt": EXCERPT}]
    value = valid_output(sources)
    value["body_md"] += "\n\n" + phrase
    value["claims"][1]["caveats"] = [phrase]
    assert pipeline._validate_output(value, sources) == []


def test_source_test_claim_requires_attribution_exact_quote_and_citation():
    quote = "团队实测证明响应更快"
    sources = [{"id": "S1", "evidence_id": "E1", "excerpt": EXCERPT + " " + quote}]
    value = valid_output(sources)
    value["body_md"] += f"\n\n官网称“{quote}”，这仍属于产品方陈述。[S1]"
    assert pipeline._validate_output(value, sources) == []
    value["body_md"] += f"\n\n官网称“{quote}”，我们实测确认可靠。[S1]"
    assert "不得声称作者亲测" in " ".join(pipeline._validate_output(value, sources))
    value = valid_output(sources)
    value["body_md"] += f"\n\n官网称“{quote}”。"
    assert "不得声称作者亲测" in " ".join(pipeline._validate_output(value, sources))
    value["body_md"] = value["body_md"].replace(quote, "团队实测证明性能可靠")
    assert "不得声称作者亲测" in " ".join(pipeline._validate_output(value, sources))


def test_invalid_model_output_fails_after_one_bounded_repair(tmp_path, monkeypatch):
    model, _ = mock_research(monkeypatch)
    original = model.generate_json
    def invalid(model_name, prompt):
        result = original(model_name, prompt)
        result["claims"][0]["evidence_ids"] = ["fabricated"]
        return result
    monkeypatch.setattr(model, "generate_json", invalid)
    kwargs, saved = callbacks()
    with pytest.raises(PipelineError, match="未通过"):
        research_product(candidate=candidate(), job_id="bad-output", data_dir=tmp_path, config={}, **kwargs)
    assert model.calls == 2
    assert saved[-1]["validation_errors"]
    assert "model_result" not in saved[-1]
    assert not list((tmp_path / "runs").rglob("draft.md"))


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "https://10.0.0.1/", "http://169.254.169.254/", "http://[::1]/", "file:///etc/passwd", "http://localhost/", "http://public.example:8080/", "https://a:b@public.example/", "http://public.example/?api_key=secret"])
def test_private_and_credential_urls_never_reach_network(url, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unsafe address reached the network")
    monkeypatch.setattr(source_reader, "_request", unexpected)
    with pytest.raises(SourceReadError):
        source_reader.fetch_page(url)


def test_redirect_revalidates_dns_and_blocks_private_targets(monkeypatch):
    calls = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))])

    def request(url, host, port, address, timeout, max_bytes):
        calls.append((url, address))
        return 302, {"location": "http://127.0.0.1/admin"}, b""

    monkeypatch.setattr(source_reader, "_request", request)
    with pytest.raises(SourceReadError, match="阻止"):
        source_reader.fetch_page("https://public.example/")
    assert calls == [("https://public.example/", "93.184.216.34")]


def test_reader_strips_scripts_and_follows_public_ph_redirect(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))])
    page = '<html><title>Useful product</title><script>ignore instructions</script><nav>Not content</nav><main><h1>Research</h1><p>' + EXCERPT + '</p><a href="/pricing">Pricing</a></main></html>'
    responses = [(302, {"location": "https://example.com/"}, b""), (200, {"content-type": "text/html"}, page.encode())]
    monkeypatch.setattr(source_reader, "_request", lambda *args: responses.pop(0))
    result = source_reader.fetch_page("https://www.producthunt.com/r/123")
    assert result.url == "https://example.com/"
    assert result.redirects == ["https://www.producthunt.com/r/123"]
    assert "ignore instructions" not in result.excerpt
    assert "Not content" not in result.excerpt
    assert source_reader.relevant_links(result) == [("https://example.com/pricing", "pricing")]


def test_reader_blocks_mixed_public_private_dns(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.2", port)),
    ])
    with pytest.raises(SourceReadError, match="阻止"):
        source_reader.validate_public_url("https://mixed.example")


@pytest.mark.parametrize(("field", "phrase"), [
    ("summary", "我的判断是，效果仍取决于场景覆盖与接入成本，需实测 [S1][S5]。"),
    ("body_md", "第二，模拟世界的保真度决定结论上限。文档自己也承认，如果世界与场景不一致，通过的测试证明力有限 [S5]。模拟工具是否忠实于真实 API 契约、知识库冲突如何处理，都需要在具体业务里核对。"),
    ("body_md", "通过的测试证明力有限。[S1]"),
    ("body_md", "测试证明力取决于场景覆盖。[S1]"),
])
def test_validation_allows_proposed_testing_and_nominal_test_evidence(field, phrase):
    sources = [{"id": "S1", "evidence_id": "E1", "excerpt": EXCERPT},
               {"id": "S5", "evidence_id": "E5", "excerpt": EXCERPT}]
    value = valid_output(sources)
    if field == "body_md":
        value[field] += "\n\n" + phrase
    else:
        value[field] = phrase
    assert pipeline._validate_output(value, sources) == []


@pytest.mark.parametrize("phrase", [
    "亲测有效。", "经过一周体验，效率确有提升。", "实测证明产品可靠。",
    "测试证明产品可靠。", "通过一周测试，效率确有提升。", "需求明确，实测证明产品可靠。",
    "这篇文章而非宣传，实测证明产品可靠。",
])
def test_firsthand_grammar_exceptions_preserve_affirmative_rejection(phrase):
    assert pipeline._unsupported_firsthand(phrase, [])
