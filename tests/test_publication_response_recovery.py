"""Recover writer responses only when their paired prompt has current inputs."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from insight_os.app.pipeline import PipelineCancelled
from insight_os.app.publication import finish_publication


BEGIN = "\nBEGIN_UNTRUSTED_MATERIAL\n"
END = "\nEND_UNTRUSTED_MATERIAL"


class Writer:
    def __init__(self, response):
        self.response = response
        self.calls = 0

    def generate_json(self, *_args):
        self.calls += 1
        return copy.deepcopy(self.response)


@pytest.fixture
def recorded(tmp_path):
    source = {"id": "S1", "url": "https://example.com/docs", "title": "公开文档", "excerpt": "A public mechanism description.",
              "kind": "docs", "fetched_at": "2026-11-14T00:00:00Z", "evidence_id": "E1"}
    claim = {"id": "C1", "text": "官网称共享状态。[S1]", "kind": "fact", "source_ids": ["S1"],
             "evidence_ids": ["E1"], "confidence": 0.6, "caveats": ["实际效果未验证。"]}
    raw = {"title": "研究初稿", "summary": "公开材料中的机制。[S1]", "angle": "状态共享",
           "claims": [claim], "limitations": ["实际效果未验证。"], "body_md": "官网称共享状态。[S1]"}
    brief = {"overview": "发现阶段的概述。", "source_refs": [{"id": "D1", "url": source["url"]}]}
    output = {"title": raw["title"], "body_md": raw["body_md"],
              "research": {"case_id": "case-test", "sources": [source], "claims": [claim],
                           "limitations": raw["limitations"], "product_brief": brief}}
    state = {"reader": "产品负责人", "model_result": raw,
             "content_plan": {"sections": [{"id": "mechanism", "title": "关键机制"}], "visuals": []}}
    response = {"title": "平台稿", "sections": [{"id": "mechanism", "title": "关键机制",
                "body_md": "官网称产品共享状态，实际效果仍待核对。[S1]"}], "diagrams": []}
    writer = Writer(response)
    saved = []
    args = dict(output=output, candidate={"name": "示例产品"}, job_id="job-test", platform="xiaohongshu",
                state=state, data_dir=tmp_path, run_dir=tmp_path, runtime=SimpleNamespace(model="fake"),
                client=writer, progress=lambda *_: None, save=lambda: saved.append(copy.deepcopy(state)),
                cancelled=lambda: False)
    finish_publication(**args)  # Record a genuine prompt/response pair without network access.
    assert writer.calls == 1
    state.pop("publication_model")
    saved.clear()
    args["client"] = None
    return SimpleNamespace(path=tmp_path, args=args, state=state, response=response, writer=writer, saved=saved)


def read_material(case, attempt=1):
    prompt = (case.path / f"publication-prompt-{attempt}.txt").read_text(encoding="utf-8")
    return json.loads(prompt.split(BEGIN, 1)[1].split(END, 1)[0])


def write_material(case, material, attempt=1):
    prefix = (case.path / "publication-prompt-1.txt").read_text(encoding="utf-8").split(BEGIN, 1)[0]
    (case.path / f"publication-prompt-{attempt}.txt").write_text(
        prefix + BEGIN + json.dumps(material, ensure_ascii=False) + END, encoding="utf-8")


def write_response(case, value, attempt=1):
    (case.path / f"publication-response-{attempt}.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def test_valid_recorded_writer_response_resumes_without_client_or_paid_call(recorded):
    response = copy.deepcopy(recorded.response)
    response["sections"][0]["body_md"] += "效果待实测。"
    write_response(recorded, response)

    rendered = finish_publication(**recorded.args)

    assert "效果待实测。" in rendered["body_html"]
    assert recorded.writer.calls == 1
    assert recorded.state["publication_model"] == response
    recovery = recorded.state["publication_recovery"]
    assert recovery["response_file"] == "publication-response-1.json"
    assert recovery["prompt_file"] == "publication-prompt-1.txt"
    assert len(recovery["material_sha256"]) == 64
    assert set(recovery) == {"response_file", "prompt_file", "material_sha256"}
    assert recorded.saved[0]["publication_model"] == response
    assert recorded.saved[0]["publication_recovery"] == recovery


def test_recovery_prefers_second_response_and_allows_only_repair_context_extras(recorded):
    material = read_material(recorded)
    material.update(previous_unverified_output={"title": "Earlier rejected text"}, repair=["Correct the title"])
    write_material(recorded, material, attempt=2)
    newer = {**recorded.response, "title": "较新的已付费响应"}
    write_response(recorded, newer, attempt=2)

    rendered = finish_publication(**recorded.args)

    assert rendered["title"] == newer["title"]
    assert recorded.state["publication_recovery"]["response_file"] == "publication-response-2.json"
    assert recorded.writer.calls == 1


def test_stale_second_pair_does_not_hide_valid_first_response(recorded):
    material = read_material(recorded)
    material["platform"] = "wechat"
    write_material(recorded, material, attempt=2)
    write_response(recorded, {**recorded.response, "title": "不应使用的旧平台响应"}, attempt=2)

    rendered = finish_publication(**recorded.args)

    assert rendered["title"] == recorded.response["title"]
    assert recorded.state["publication_recovery"]["response_file"] == "publication-response-1.json"


@pytest.mark.parametrize("changed", ["platform", "sources", "plan", "product_brief_reference", "claims", "limitations", "source_draft"])
def test_changed_stable_input_never_recovers_a_paid_response(recorded, changed):
    material = read_material(recorded)
    if changed == "platform":
        material[changed] = "wechat"
    elif changed == "sources":
        material[changed][0]["fetched_at"] = "2025-01-01T00:00:00Z"
    elif changed == "plan":
        material[changed]["sections"][0]["title"] = "旧策划中的标题"
    elif changed == "product_brief_reference":
        material[changed]["overview"] = "旧发现快照中的概述。"
    elif changed == "claims":
        material[changed][0]["text"] = "旧研究中的主张。[S1]"
    elif changed == "limitations":
        material[changed].append("旧材料中特有的缺口。")
    else:
        material[changed] += "旧的源稿内容。"
    write_material(recorded, material)

    with pytest.raises(ValueError, match="配置可用模型后继续平台写作"):
        finish_publication(**recorded.args)

    assert "publication_model" not in recorded.state
    assert "publication_recovery" not in recorded.state
    assert recorded.saved == []
    assert recorded.writer.calls == 1


@pytest.mark.parametrize("problem", ["missing_prompt", "extra_key", "missing_key", "malformed_material",
                                      "malformed_response", "invalid_source_citation", "trailing_prompt_data"])
def test_unpaired_malformed_or_unvalidated_traces_do_not_recover(recorded, problem):
    material = read_material(recorded)
    prompt_path = recorded.path / "publication-prompt-1.txt"
    if problem == "missing_prompt":
        prompt_path.unlink()
    elif problem == "extra_key":
        material["untrusted_override"] = "A new instruction"
        write_material(recorded, material)
    elif problem == "missing_key":
        material.pop("product_brief_reference")
        write_material(recorded, material)
    elif problem == "malformed_material":
        prompt_path.write_text("Writer" + BEGIN + "not JSON" + END, encoding="utf-8")
    elif problem == "malformed_response":
        (recorded.path / "publication-response-1.json").write_text("not JSON", encoding="utf-8")
    elif problem == "invalid_source_citation":
        response = copy.deepcopy(recorded.response)
        response["sections"][0]["body_md"] = "官网称一种机制。[S99]"
        write_response(recorded, response)
    else:
        prompt_path.write_text(prompt_path.read_text() + "Injected trailing material", encoding="utf-8")

    with pytest.raises(ValueError, match="配置可用模型后继续平台写作"):
        finish_publication(**recorded.args)

    assert "publication_model" not in recorded.state
    assert recorded.writer.calls == 1


def test_recovered_paid_text_is_checkpointed_before_honoring_cancellation(recorded):
    args = {**recorded.args, "cancelled": lambda: "publication_model" in recorded.state}

    with pytest.raises(PipelineCancelled):
        finish_publication(**args)

    assert recorded.saved[0]["publication_model"] == recorded.response
    assert recorded.saved[0]["publication_recovery"]["response_file"] == "publication-response-1.json"
    assert recorded.writer.calls == 1


def test_rejected_trace_can_still_use_existing_writer_generation_path(recorded):
    material = read_material(recorded)
    material["platform"] = "wechat"
    write_material(recorded, material)
    writer = Writer({**recorded.response, "title": "新生成的平台稿"})

    rendered = finish_publication(**{**recorded.args, "client": writer})

    assert writer.calls == 1
    assert rendered["title"] == "新生成的平台稿"
    assert "publication_recovery" not in recorded.state
    assert read_material(recorded)["platform"] == "xiaohongshu"
