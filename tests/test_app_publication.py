from pathlib import Path
from types import SimpleNamespace
import json
from zipfile import ZipFile

from PIL import Image
import pytest

from insight_os.app.exports import canonical_content, export_revision
from insight_os.app.publication import finish_publication, publication_errors
from insight_os.app.publication_media import registered_asset, render_diagram, render_social_cards, social_sections, xiaohongshu_document
from insight_os.app.store import AppStore


def diagram():
    return {"title": "检查动作之后的状态", "nodes": [{"title": "工具执行", "detail": "示例状态发生变化"}, {"title": "核对结果", "detail": "对照业务预期检查状态"}], "source_ids": ["S1"], "claim_ids": ["C1"]}


def test_registered_media_is_content_addressed_and_rejects_tampering(tmp_path):
    item = render_diagram(diagram(), tmp_path)
    path = registered_asset(tmp_path, item["filename"])
    assert Image.open(path).width == 1080
    assert render_diagram(diagram(), tmp_path)["filename"] == item["filename"]
    path.with_suffix(".json").unlink()
    render_diagram(diagram(), tmp_path)
    assert registered_asset(tmp_path, item["filename"]) == path
    assert render_diagram({**diagram(), "sources": [{"url": "https://other.example"}]}, tmp_path)["filename"] != item["filename"]
    with pytest.raises(KeyError):
        registered_asset(tmp_path, "../app.sqlite3")
    path.write_bytes(b"changed")
    with pytest.raises(KeyError):
        registered_asset(tmp_path, item["filename"])


def test_cards_paginate_long_edited_content_without_dropping_text(tmp_path):
    body = "<h2>当前编辑后的分页</h2><p>" + "需要保留的正文。" * 300 + "</p><h2>最后结论</h2><p>这是最后结论。</p>"
    pages = social_sections(body)
    assert pages[0]["title"] == "当前编辑后的分页" and pages[-1]["title"] == "最后结论"
    files = render_social_cards("示例产品", body, tmp_path)
    assert len(files) > 2
    assert all(Image.open(tmp_path / name).size == (1080, 1440) for name in files)
    first_pixels = (tmp_path / files[0]).read_bytes()
    render_social_cards("用户改过的标题", body, tmp_path)
    assert (tmp_path / files[0]).read_bytes() != first_pixels


def test_old_revision_export_includes_only_its_assets_and_edited_xhs_pages(tmp_path, monkeypatch):
    monkeypatch.setattr("insight_os.app.exports.render_wewrite_variant", lambda *args: False)
    store = AppStore(tmp_path)
    candidate = store.upsert_candidates([{"id": "product", "name": "示例产品", "url": "https://example.com"}])[0]
    first = render_diagram(diagram(), tmp_path)
    job = store.create_job("research", candidate_id=candidate["id"], options={"platform": "xiaohongshu"})
    running = store.claim_job()
    html, md = canonical_content(f'<h2>历史页面</h2><p>旧版内容[S1]</p><p><img src="{first["url"]}" alt="状态示意"></p>')
    store.complete_research(job["id"], {"platform": "xiaohongshu", "title": "历史标题", "body_html": html, "body_md": md,
                                      "research": {"report_md": "底稿", "sources": []}}, expected_attempt_id=running["attempt_id"])
    draft = store.get_draft(store.get_job(job["id"])["result"]["draft_id"])
    store.save_draft(draft["id"], base_revision=1, title="新标题", body_html="<h2>新页面</h2><p>新内容</p>", body_md="## 新页面\n新内容")
    selected = store.get_revision(draft["id"], 1)
    preview = xiaohongshu_document(selected["title"], selected["body_html"], asset_resolver=lambda src: registered_asset(tmp_path, src.removeprefix('/api/assets/')).read_bytes())
    old = export_revision(store, draft["id"], 1)
    with ZipFile(Path(old["path"]) / "publication.zip") as archive:
        assert first["filename"] in archive.namelist()
        assert "page-01.png" in archive.namelist()
        assert "历史页面" in archive.read("article.html").decode()
        assert "新页面" not in archive.read("article.html").decode()
        assert "/api/assets/" not in archive.read("article.html").decode()
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["platform"] == "xiaohongshu"
        assert archive.read("cards.html").decode() == preview
        assert manifest["cards"]["renderer"] == "playwright-chromium"
        assert manifest["cards"]["template_version"] == "insight-social-html-1"
        assert manifest["cards"]["page_count"] == len(manifest["cards"]["files"])
        import hashlib
        assert manifest["cards"]["layout_sha256"] == hashlib.sha256(archive.read("cards.html")).hexdigest()
    new = export_revision(store, draft["id"], 2)
    with ZipFile(Path(new["path"]) / "publication.zip") as archive:
        assert first["filename"] not in archive.namelist()
        assert "新页面" in archive.read("article.html").decode()


def test_publication_checks_source_and_plan_bindings():
    sources = [{"id": "S1", "excerpt": "Public mechanism description"}]
    plan = {"sections": [{"id": "mechanism"}], "visuals": [{"id": "V1", "type": "diagram", "availability": "available", "status": "planned", "source_ids": ["S1"], "claim_ids": ["C1"]}]}
    value = {"title": "机制分析", "sections": [{"id": "mechanism", "title": "关键机制", "body_md": "官网说明该机制共享状态。[S1]"}], "diagrams": [{**diagram(), "visual_id": "V1"}]}
    assert publication_errors(value, sources, plan, "wechat") == []
    value["diagrams"][0]["nodes"][0]["detail"] = "过长" * 100
    assert any("节点过密" in e for e in publication_errors(value, sources, plan, "wechat"))
    value["diagrams"][0]["nodes"] = diagram()["nodes"]
    value["diagrams"][0]["claim_ids"] = ["invented"]
    assert publication_errors(value, sources, plan, "wechat")
    value["sections"][0]["body_md"] = "我实测了这个产品，效果很好。[S1]"
    assert any("亲测" in error for error in publication_errors(value, sources, plan, "wechat"))


def test_platform_writing_resumes_saved_model_result_without_new_paid_call(tmp_path):
    source = {"id": "S1", "url": "https://example.com", "title": "示例文档", "excerpt": "Shared state", "kind": "docs", "fetched_at": "2026-11-14T00:00:00Z", "evidence_id": "E1"}
    raw = {"title": "研究初稿", "summary": "公开机制[S1]", "angle": "状态", "claims": [{"text": "官网说明共享状态[S1]", "kind": "fact", "source_ids": ["S1"], "evidence_ids": ["E1"], "caveats": ["未实测"]}], "limitations": ["未实测"], "body_md": "官网说明共享状态[S1]"}
    base = {"title": raw["title"], "body_md": raw["body_md"], "research": {"case_id": "case1", "claims": [{"id": "C1", **raw["claims"][0]}], "sources": [source], "limitations": ["未实测"]}}
    plan = {"sections": [{"id": "s1", "title": "机制"}], "visuals": []}
    state = {"reader": "业务负责人", "model_result": raw, "content_plan": plan}
    class Client:
        calls = 0
        def generate_json(self, *args):
            self.calls += 1
            return {"title": "小红书分页稿", "sections": [{"id": "s1", "title": "先看关键机制", "body_md": "官网称工具共享状态，效果仍待验证。[S1]"}], "diagrams": []}
    client = Client()
    args = dict(output=base, candidate={"name": "示例"}, job_id="job1", platform="xiaohongshu", state=state, data_dir=tmp_path,
                run_dir=tmp_path, runtime=SimpleNamespace(model="test"), client=client, progress=lambda *args: None, save=lambda: None, cancelled=lambda: False)
    first = finish_publication(**args)
    second = finish_publication(**{**args, "client": None})
    assert client.calls == 1 and first == second
    assert first["platform"] == "xiaohongshu" and "先看关键机制" in first["body_html"]

@pytest.mark.parametrize('boundary,appendix_in_cards',[
    ('<hr id="publication-scope">',False),
    ('',True),
    ('<p id="publication-scope">用户正文</p>',True),
])
def test_social_cards_exclude_only_marked_machine_research_appendix(tmp_path,monkeypatch,boundary,appendix_in_cards):
    from insight_os.app import publication_media
    from insight_os.app.publication_media import xiaohongshu_document
    body='<h2>正文重点</h2><p>正文保留标识。</p>'+boundary+'<h2>资料来源</h2><p>附录原始时间戳标识：2026-11-16T13:26:48+00:00。</p>'
    from bs4 import BeautifulSoup
    from insight_os.app.exports import wechat_document
    original = body
    preview = xiaohongshu_document('编辑后的产品标题', body)
    text = BeautifulSoup(preview, 'html.parser').main.get_text()
    files = render_social_cards('编辑后的产品标题', body, tmp_path)
    assert '正文保留标识' in text
    assert ('附录原始时间戳标识' in text) is appendix_in_cards
    assert ('资料来源' in text) is appendix_in_cards
    assert len(files) == (2 if appendix_in_cards else 1)
    assert body == original
    assert '附录原始时间戳标识' in wechat_document('标题', body)
