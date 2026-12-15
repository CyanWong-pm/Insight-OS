"""Regressions for independently reproduced publication recovery failures."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

from insight_os.app.pipeline import PipelineCancelled, _validate_output
from insight_os.app.publication import finish_publication
from insight_os.app.publication_media import registered_asset, render_diagram
from test_app_pipeline import EXCERPT, valid_output


def materials():
    source = {"id": "S1", "evidence_id": "E1", "url": "https://example.com/docs",
              "title": "公开文档", "excerpt": EXCERPT, "kind": "docs",
              "fetched_at": "2026-11-14T00:00:00Z"}
    raw = valid_output([source])
    research = {"case_id": "case-review", "sources": [source],
                "claims": [{"id": f"C{index}", **claim} for index, claim in enumerate(raw["claims"], 1)],
                "limitations": raw["limitations"]}
    return raw, {"title": raw["title"], "body_md": raw["body_md"], "research": research}


def publication_args(tmp_path, output, state, *, client=None, cancelled=lambda: False):
    return dict(output=output, candidate={"name": "示例产品"}, job_id="job-review",
                platform="wechat", state=state, data_dir=tmp_path, run_dir=tmp_path,
                runtime=SimpleNamespace(model="local-test"), client=client,
                progress=lambda *_: None, save=lambda: None, cancelled=cancelled)


def test_cancel_after_invalid_director_response_stops_before_second_paid_call(tmp_path):
    _, output = materials()

    class InvalidDirector:
        calls = 0

        def generate_text(self, *_args, **_kwargs):
            self.calls += 1
            return '{"invalid_plan": true}'

    client = InvalidDirector()
    state = {"reader": "业务负责人"}
    args = publication_args(tmp_path, output, state, client=client,
                            cancelled=lambda: client.calls > 0)
    with pytest.raises(PipelineCancelled):
        finish_publication(**args)

    assert client.calls == 1
    assert json.loads((tmp_path / "director-response-1.txt").read_text()) == {"invalid_plan": True}
    assert not (tmp_path / "director-prompt-2.txt").exists()
    assert "content_plan" not in state


def test_fully_cached_publication_finishes_without_model_configuration(tmp_path):
    raw, output = materials()
    final = {"title": "缓存中的平台标题", "sections": [
        {"id": "mechanism", "title": "关键机制", "body_md": "官网称产品组织研究工作流。[S1]"},
    ], "diagrams": []}
    state = {"reader": "业务负责人", "model_result": raw,
             "content_plan": {"sections": [{"id": "mechanism"}], "visuals": []},
             "publication_model": final}
    before = copy.deepcopy(state)
    rendered = finish_publication(**publication_args(tmp_path, output, state))

    assert rendered["title"] == final["title"]
    assert rendered["platform"] == "wechat"
    assert "官网称产品组织研究工作流。" in rendered["body_html"]
    assert rendered["research"]["sources"] == output["research"]["sources"]
    assert state == before
    assert not list(tmp_path.glob("*-prompt-*.txt"))


@pytest.mark.parametrize("missing", ["confidence", "limitations"])
def test_missing_required_research_fields_fail_before_caching(missing):
    source = {"id": "S1", "evidence_id": "E1", "excerpt": EXCERPT}
    raw = valid_output([source])
    assert _validate_output(raw, [source]) == []
    if missing == "confidence":
        del raw["claims"][0][missing]
    else:
        del raw[missing]

    assert any(missing in error for error in _validate_output(raw, [source]))


@pytest.mark.parametrize("placement,next_boundary", [
    ("second", "section-third"), ("third", "publication-scope"),
])
def test_duplicate_and_setext_headings_keep_figures_in_their_logical_section(
    tmp_path, monkeypatch, placement, next_boundary,
):
    raw, output = materials()
    sections = [{"id": identifier, "title": "重复标题",
                 "body_md": f"{identifier}内部标题\n---\n\n官网称产品组织研究工作流。[S1]"}
                for identifier in ("first", "second", "third")]
    visual = {"id": "V1", "type": "diagram", "availability": "available", "status": "planned",
              "placement": placement, "source_ids": ["S1"], "claim_ids": ["C1"]}
    diagram = {"visual_id": "V1", "title": "有来源的机制图",
               "nodes": [{"title": "输入", "detail": "读取公开资料"},
                         {"title": "输出", "detail": "整理来源主张"}],
               "source_ids": ["S1"], "claim_ids": ["C1"]}
    state = {"reader": "业务负责人", "model_result": raw,
             "content_plan": {"sections": [{"id": s["id"]} for s in sections], "visuals": [visual]},
             "publication_model": {"title": "平台稿", "sections": sections, "diagrams": [diagram]}}
    image_url = "/api/assets/review-diagram.png"
    monkeypatch.setattr("insight_os.app.publication.render_diagram",
                        lambda spec, data_dir: {"url": image_url, "spec": spec})
    rendered = finish_publication(**publication_args(tmp_path, output, state))
    html = rendered["body_html"]
    soup = BeautifulSoup(html, "html.parser")

    assert len(soup.find_all("h2", string="重复标题")) == 3
    assert len(soup.find_all("h2")) == 6  # Includes the three setext body headings.
    assert len(soup.find_all("img")) == 1
    assert html.index(f'id="section-{placement}"') < html.index(image_url) < html.index(f'id="{next_boundary}"')
    assert "[S1]" in soup.find("img").parent.find_next_sibling("p").get_text()


def test_deterministic_render_recovers_interrupted_asset_sidecar(tmp_path):
    spec = {"title": "公开资料整理机制",
            "nodes": [{"title": "输入", "detail": "读取公开资料"},
                      {"title": "输出", "detail": "整理来源主张"}],
            "source_ids": ["S1"], "claim_ids": ["C1"],
            "sources": [{"id": "S1", "url": "https://example.com/docs", "evidence_id": "E1"}]}
    asset = render_diagram(spec, tmp_path)
    png = registered_asset(tmp_path, asset["filename"])
    original = png.read_bytes()
    png.with_suffix(".json").unlink()  # Simulate a process exit after the PNG write.

    recovered = render_diagram(spec, tmp_path)

    assert recovered["filename"] == asset["filename"]
    assert registered_asset(tmp_path, recovered["filename"]).read_bytes() == original
    assert json.loads(png.with_suffix(".json").read_text())["spec"] == spec
