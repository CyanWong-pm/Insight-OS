import base64
import json
from threading import Event, Thread

import pytest

from insight_os.app.daily_insights import prepare_insights, get_insight, _review_paper
from insight_os.app.store import AppStore


DAY = "2026-11-24"
SHA = "d"*40


def entry(key, url, **kw):
    return {"id": key, "title": key, "url": url, "summary": "Source description",
            "content": "Source description of the original item.", "source_url": url, **kw}


def run(tmp_path, board, item, **kw):
    store = AppStore(tmp_path/"data")
    states = prepare_insights(store,tmp_path,DAY,{board:{"items":[item]}},config={},**kw)
    return states[board], get_insight(store,DAY,board,item["id"])


def test_github_pins_sources_and_preserves_distinct_editorial_assignments(tmp_path):
    readme = """# Demo
A small example demonstrating the workflow.
## Architecture
The server and client exchange signed messages.
[Example](examples/intro.md)
"""
    data = {
        "/commits?per_page=1": [{"sha":SHA}],
        "/readme?ref="+SHA: {"path":"README.md","content":base64.b64encode(readme.encode()).decode()},
        "/examples/intro.md": "# Example\nMessages can be sent using the example client.",
        "/repos/sample/repo": {"language":"Python","license":{"spdx_id":"MIT"},"archived":False},
        "/releases.atom": '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>v1.0</title><link href="https://github.com/sample/repo/releases/tag/v1"/><content>Public release</content></entry></feed>',
        "/issues?state=open&per_page=3": [{"number":3,"html_url":"https://github.com/sample/repo/issues/3","title":"Add Linux docs"}],
    }
    fetched=[]
    def fetch(url):
        fetched.append(url)
        out = next(v for k,v in data.items() if url.endswith(k))
        return (out if isinstance(out,str) else json.dumps(out)).encode()
    i=entry("github:sample/repo","https://github.com/sample/repo")
    state, result=run(tmp_path,"github",i,fetch=fetch)
    assert result["status"]=="ready" and result["commit"]==SHA
    assert len(result["analyzers"])==3 and all(t["status"]=="completed" for t in result["analyzers"])
    assert {"release","repository_file","community_issue"} <= {s["kind"] for s in result["sources"]}
    assert all(SHA in s["url"] for s in result["sources"] if s["kind"]=="repository_file")
    brief, = result["visual_tasks"]
    assert brief["target_kind"] == "section" and brief["target"] == "Architecture"
    assert SHA in brief["page_url"] and brief["source_ids"]
    n=len(fetched)
    assert run(tmp_path,"github",i,fetch=fetch)[0]=={"cached":1} and len(fetched)==n


def test_paper_uses_full_sections_and_captions_with_separate_gui_verdict(tmp_path):
    url="https://arxiv.org/abs/2611.27983"
    html="""<article class="ltx_document"><section id="s1"><h2>Method</h2>
<p>We train a linear estimator that is robust when observation noise has unknown variance.</p></section>
<section id="s2"><h2>Results</h2><p>The bound for the estimator holds under the moment assumptions specified by the authors.</p></section>
<figure id="F1"><img src="2611.27983/x1.png"><figcaption>Figure 1. Comparison of the estimators on the evaluation set.</figcaption></figure></article>"""
    captures=[]
    def capture(_,cfg,brief):
        captures.append(brief)
        return {"asset":None,"reason":"图中文字太小，未能核实坐标轴。"}
    _,r=run(tmp_path,"paper",entry("arxiv:2611.27983",url),fetch=lambda _:html.encode(),capture=capture)
    assert r["status"]=="ready" and len(captures)==1
    assert "s1" in r["sources"][1]["url"] and r["visual_tasks"][0]["status"]=="missing"
    assert r["figures"][0]["url"]=="https://arxiv.org/html/2611.27983/x1.png"
    assert r["figures"][0]["status"]=="source_figure"


def test_blog_partial_translation_binds_to_version_and_credible_model_evidence(tmp_path):
    item=entry("blog:a","https://example.org/post")
    p="The authors detail the design of a local reader and describe its limits."
    def blog(*args,**kwargs):
        return {"article_id":item["id"],"url":item["url"],"version":"v1","scope":"full","status":"partial",
                "total":2,"translated":1,"blocks":[{"id":"P1","kind":"paragraph","text":p,"zh":"作者介绍了本地阅读器的设计和局限。"}]}
    def model(prompt):
        assert "该领域已执行的分析任务" in prompt
        return {"sections":[{"role":"内容解读","heading":"阅读器的设计","body":"作者介绍了本地阅读器的设计及其局限。",
                              "citations":[{"source_id":"S1","quote":"design of a local reader"}]},
                            {"role":"内容解读","heading":"不存在","body":"无依据","citations":[{"source_id":"S99","quote":"invented"}]}]}
    _,r=run(tmp_path,"blogs",item,blog_prepare=blog,model_call=model)
    assert r["blog_version"]=="v1" and r["translation"]["translated"]==1
    assert r["status"]=="partial" and r["editor_method"]=="model"
    assert len(r["sections"])==1 and r["sections"][0]["source_ids"]==["S1"]


def test_archive_reads_do_not_trigger_network_and_incomplete_paper_keeps_abstract(tmp_path):
    i=entry("arxiv:2611.00000","https://arxiv.org/abs/2611.00000")
    def fail(_): raise TimeoutError()
    _,r=run(tmp_path,"paper",i,fetch=fail)
    assert r["status"]=="partial" and r["figures"]==[]
    assert len(r["sources"])==1 and r["sources"][0]["kind"]=="abstract"
    assert run(tmp_path,"paper",i,fetch=lambda _: pytest.fail("unexpected repeat"))[0]=={"cached":1}
    assert get_insight(AppStore(tmp_path/"data"),"2026-11-23","paper",i["id"]) is None


def test_paper_reviewer_corrects_the_scope_of_a_mathematical_guarantee():
    report = {"analyzers":[{"role":"研究问题","source_ids":["S1"]}],
              "sources":[{"id":"S1","excerpt":"The reduction is agnostic to the noise scale. The bound depends on the scale."}]}
    draft = [{"role":"研究问题","heading":"适用条件","body":"该误差界与噪声尺度无关。","source_ids":["S1"]}]
    def review(prompt):
        assert "误差界对参数的依赖" in prompt and "bound depends" in prompt
        return {"checks":[{"index":0,"verdict":"corrected","heading":"无需预知噪声尺度","body":"算法无需预知尺度，误差界仍依赖它。",
                           "citations":[{"source_id":"S1","quote":"The bound depends on the scale."}]}]}
    corrected, = _review_paper(report,draft,review)
    assert corrected["body"] == "算法无需预知尺度，误差界仍依赖它。"
    assert _review_paper(report,draft,lambda _:{"checks":[{"index":0,"verdict":"unsupported"}]}) == []


def test_abstract_role_cannot_describe_a_full_text_edition_as_abstract_only():
    from insight_os.app.daily_insights import _paper_scope
    report = {"board":"paper","sources":[{"kind":"abstract"},{"kind":"paper_section"}],
              "sections":[{"body":"本文只读到摘要，未核验证明细节。"}], "summary":"本文只读到摘要。"}
    _paper_scope(report)
    assert report["sections"][0]["body"]=="这里引用作者摘要，未核验证明细节。"
    assert report["summary"]=="这里引用作者摘要。"


def test_paper_reads_appendix_experiment_theorem_formula_and_actual_table_cells(tmp_path):
    html = """<article><section id="method"><h2>Method</h2><p>We develop an efficient estimator under finite moments and a positive-definite covariance matrix.</p></section>
    <section id="proof"><h2>Proofs</h2><p>We prove that the estimator satisfies the high probability theorem under the original assumptions.</p></section>
    <section id="appendix"><h2>Appendix H Numerical Experiment</h2><p>To compare the two procedures, we sample two thousand data points and compare against an oracle.</p></section>
    <div id="T1" class="ltx_theorem_theorem"><h5>Theorem 1</h5>The error bound depends on <math alttext="nu">noisy hidden duplicate</math>.</div>
    <figure id="tab"><figcaption>Table 1. Conditions used in competitor approaches.</figcaption>
    <table><tr><th>Method</th><th>Adaptive</th></tr><tr><td>This paper</td><td>yes</td></tr></table></figure>
    <figure id="plot"><figcaption>Figure 1. Measured errors across all runs.</figcaption><img src="2611.27983v1/figure.png"></figure></article>"""
    _, r = run(tmp_path,"paper",entry("arxiv:2611.27983","https://arxiv.org/abs/2611.27983"),fetch=lambda _:html.encode())
    by_kind = {s["kind"]:s for s in r["sources"]}
    assert by_kind["paper_section"]["url"].endswith("#appendix")
    assert "This paper | yes" in by_kind["paper_table"]["excerpt"]
    assert "nu" in by_kind["paper_theorem"]["excerpt"] and "hidden duplicate" not in by_kind["paper_theorem"]["excerpt"]
    assert r["visual_tasks"][0]["target_kind"]=="table"
    assert r["figures"][0]["url"]=="https://arxiv.org/html/2611.27983v1/figure.png"


def test_concurrent_on_demand_and_morning_tasks_claim_once(tmp_path):
    store=AppStore(tmp_path/"data")
    item=entry("arxiv:2611.12813","https://arxiv.org/abs/2611.12813")
    boards={"paper":{"items":[item]}}
    started,finish=Event(),Event()
    def fetch(_):
        started.set()
        assert finish.wait(4)
        return b"<html>no article</html>"
    thread=Thread(target=lambda:prepare_insights(store,tmp_path,DAY,boards,config={},fetch=fetch))
    thread.start()
    try:
        assert started.wait(2)
        assert get_insight(store,DAY,"paper",item["id"])["status"]=="running"
        assert prepare_insights(store,tmp_path,DAY,boards,board="paper",item_id=item["id"],config={},fetch=fetch)=={"paper":{"running":1}}
    finally:
        finish.set()
        thread.join(5)
    assert not thread.is_alive()


def test_manually_selected_archive_resumes_same_blog_version(tmp_path):
    i=entry("blog:archived","https://example.org/article")
    calls=[]
    def blog(store,root,item,**options):
        calls.append(options)
        completed = len(calls)>1
        return {"article_id":item["id"],"version":"frozen-post","scope":"full","status":"ready" if completed else "partial",
                "translated":2 if completed else 1,"total":2,"blocks":[{"id":"P1","kind":"paragraph","text":"The source discusses the costs of a complete implementation.","zh":"作者讨论完整实现的成本。"}]}
    out,first=run(tmp_path,"blogs",i,blog_prepare=blog)
    assert first["translation"]["pending"] and first["next_retry_at"]>0
    _,final=run(tmp_path,"blogs",i,blog_prepare=blog,continue_translation=True)
    assert final["blog_version"]=="frozen-post" and not final["translation"]["pending"]
    assert "version" not in calls[0] and calls[1]["version"]=="frozen-post"


def test_product_reuses_reviewed_claim_and_proposes_the_actual_visual_target(tmp_path):
    from insight_os.app.daily_analyzers import Analysis, _product
    class Store:
        def get_product_insight(self,_):
            return {"current":{"id":"v4","material_snapshot_id":"M1","blocks":[{"title":"产品使用","body_md":"可在侧栏查看浏览器。",
                        "source_refs":[{"source_id":"S2","passage_id":"Q1"}]}],
                        "plan":{"visual_tasks":[{"kind":"official_page_capture","purpose":"同时看到应用的主区与右侧栏。",
                                                "source_refs":[{"source_id":"S2"}], "candidate_urls":["https://example.org/docs"]}]}}}
        def get_material_snapshot(self,_):
            return {"sources":[{"id":"S2","title":"官方文档","kind":"docs","url":"https://example.org/docs","excerpt":"Users can open the browser in the sidebar.",
                                "passages":[{"id":"Q1","text":"Users can open the browser in the sidebar."}]}]}
    item=entry("product:a","https://example.org/launch",candidate_id="c")
    report=Analysis("products",item)
    _product(report,Store(),None)
    data=report.report()
    assert data["product_revision_id"]=="v4" and data["sections"][0]["body"]=="可在侧栏查看浏览器。"
    visual,=data["visual_tasks"]
    assert visual["target"]=="同时看到应用的主区与右侧栏。" and visual["page_url"]=="https://example.org/docs"


def test_public_pinned_repo_file_is_available_when_rest_is_rate_limited(tmp_path):
    from insight_os.app.daily_analyzers import _default_commit, _readme
    api="https://api.github.com/repos/sample/repo"
    site="https://github.com/sample/repo"
    raw=f"https://raw.githubusercontent.com/sample/repo/{SHA}/"
    def fetch(url):
        if url.startswith(api): raise TimeoutError()
        if url==site: return ('<script type="application/json">'+json.dumps({"payload":{"codeViewRepoRoute":{"refInfo":{"currentOid":SHA}}}})+'</script>').encode()
        if url==raw+"README.md": return b"# README\nOur first version."
        raise AssertionError(url)
    assert _default_commit(api,site,fetch)==SHA
    assert _readme(api,SHA,raw,fetch)[1].startswith("# README")
