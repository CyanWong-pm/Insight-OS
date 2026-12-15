"""Exercise actual prompt packets and code boundaries without a provider."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from insight_os.app import (
    daily_analyzers, daily_insights, daily_publication, daily_role_analysis,
    product_editorial_research, product_editorial_selection, role_prompts,
)
from insight_os.app.store import AppStore
from insight_os.product_insight import role_runner, roles


def test_domains_have_distinct_requirements_and_role_specific_guidance():
    domains = set(daily_analyzers.ROLES)
    assert domains == set(role_prompts.BEATS)
    tasks = {role for _, pairs in daily_analyzers.ROLES.values() for role, _ in pairs}
    assert tasks == set(role_prompts.ANALYST_TASKS)
    assert len({role_prompts.analyst_instruction(role) for role in tasks}) == len(tasks)
    assert "排名" in role_prompts.editor_instruction("github")
    assert "基线" in role_prompts.editor_instruction("paper")
    assert "采集进度" in role_prompts.editor_instruction("blogs")
    assert "使用者" in role_prompts.editor_instruction("products")
    for board in domains:
        text = role_prompts.editor_instruction(board)
        assert role_prompts.EVIDENCE_RULES in text
        assert role_prompts.BEATS[board] in text
        assert "source_ids" in text and "excerpt" in text
    assert role_prompts.SCOUT_BRIEF in product_editorial_selection.LEADER_PROMPT
    assert role_prompts.REVIEW_BRIEF in product_editorial_research.REVIEWER
    assert role_prompts.AUTHOR_BOUNDARY in daily_publication.SOURCE_RULES


def test_analyst_cannot_cite_a_source_outside_its_visible_packet(tmp_path):
    store = AppStore(tmp_path)
    daily_insights._schema(store)
    sources = [{"id": f"S{i}", "excerpt": f"evidence {i}"} for i in range(5)]
    task = {"role": "翻译核对", "question": "保留否定了吗？",
            "source_ids": [s["id"] for s in sources],
            "translated_samples": [{"source_id": s["id"], "translation": "译文"} for s in sources]}
    report = {"title": "note", "leader": "editor", "analyzers": [task], "sources": sources}
    seen = []

    def generate(prompt):
        seen.append(json.loads(prompt.splitlines()[-1]))
        return {"source_id": "S4", "quote": "evidence 4", "finding": "未提供的材料"}

    daily_role_analysis.research_roles(store, report, "fake", generate)
    packet, = seen
    assert len(packet["sources"]) == len(packet["translated_samples"]) == 4
    assert task["analysis_state"] == "partial" and "citation" not in task


def test_captions_do_not_displace_article_and_invisible_source_is_rejected(tmp_path):
    store = AppStore(tmp_path)
    daily_insights._schema(store)
    captions = [{"id": f"C{i}", "kind": "caption", "excerpt": f"caption {i}"} for i in range(24)]
    paragraph = {"id": "P1", "kind": "article", "excerpt": "Our workload is bursty."}
    sources = [*captions, paragraph]
    report = {"board": "blogs", "title": "Notes", "leader": "主编", "sources": sources,
              "analyzers": [{"role": "内容解读", "source_ids": [s["id"] for s in sources]}],
              "sections": [], "limitations": [], "visual_tasks": []}
    seen = []

    def generate(prompt):
        seen.append(json.loads(prompt.splitlines()[-1]))
        return {"sections": [
            {"role": "内容解读", "heading": "图注", "body": "摘录未提供",
             "citations": [{"source_id": "C23", "quote": "caption 23"}]},
            {"role": "内容解读", "heading": "负载", "body": "作者观察到突发负载。",
             "citations": [{"source_id": "P1", "quote": "workload is bursty"}]},
        ]}

    assert daily_insights._edit(store, report, {}, model_call=generate) == "model"
    packet, = seen
    assert paragraph in packet["sources"] and "C23" not in packet["analyzers"][0]["source_ids"]
    assert [s["heading"] for s in report["sections"]] == ["负载"]


@pytest.mark.parametrize("search_enabled, prior, available", [(False, 0, False), (True, 3, False), (True, 0, True)])
def test_product_planner_is_offered_only_remaining_actions(tmp_path, search_enabled, prior, available):
    item = {"id": "item", "title": "Example", "url": "https://example.org", "content": "An example item."}
    store = SimpleNamespace(data_dir=tmp_path)
    checkpoint = product_editorial_research._seed(item, store)
    checkpoint["actions"] = [{"round": 0, "action": "search", "network_search": True}] * prior
    calls = []

    def model(stage, prompt):
        calls.append((stage, prompt))
        return {"action": "finish", "reason": "无法核实"}

    result = product_editorial_research.run_research(
        item, {"question": "核心功能是什么？"}, store=store, config={"codex_web_search": search_enabled},
        checkpoint=checkpoint, save=lambda *_: None, cancelled=lambda: False, model_call=model,
    )
    assert result["state"] == "needs_materials"
    (stage, prompt), = calls
    instructions = prompt.rsplit("\n", 1)[0]
    assert stage == "analyzer_action"
    assert ('"action":"search"' in instructions) is available
    assert '"action":"visual"' not in instructions
    assert '"action":"finish"' in instructions
    assert role_prompts.EVIDENCE_RULES in instructions


def test_writer_cannot_label_unknown_claim_kind_as_fact():
    section = {"title": "例子", "question": "如何用？", "claim": "来源陈述", "passage_id": "S1-Q1"}
    plan = {"angle": "示例", "sections": [section, {**section, "kind": "unknown"}]}
    assert daily_publication._plan_errors(plan, {"S1-Q1": "evidence"})
    plan["sections"][1]["kind"] = "inference"
    assert not daily_publication._plan_errors(plan, {"S1-Q1": "evidence"})


@pytest.mark.parametrize("role,names", [
    (roles.CRITIC, ["web_search"]),
    (roles.SCOUT, ["web_search", "fetch_page"]),
])
def test_cli_role_rejects_undeclared_tool_before_any_execution(monkeypatch, role, names):
    called = []
    monkeypatch.setattr(role_runner, "call_tool", lambda *args: called.append(args))

    def generate_messages(*args, **kwargs):
        return {"stop_reason": "tool_use",
                "content": [{"type": "tool_use", "name": name, "input": {}} for name in names]}

    runner = role_runner.RoleRunner(SimpleNamespace(generate_messages=generate_messages), "fake", None)
    run = runner.run(role)
    assert not called and "未授权" in run.error
    assert not run.output


def test_cli_evidence_does_not_send_local_asset_paths():
    local_path = "/private/recordings/debug.png"
    evidence = SimpleNamespace(id="E1", kind="fact", observation="page", supports=[], contradicts=[],
                               reliability=0.8, source=SimpleNamespace(title="source", url=None, captured_at="now"),
                               assets=[SimpleNamespace(id="A1", kind="image", path=local_path)])
    experiment = SimpleNamespace(task="demo", expected="", observed="", result="", status="done",
                                 steps=[], screenshot_refs=[local_path])
    store = SimpleNamespace(list_evidence=lambda _: [evidence], list_experiments=lambda _: [experiment])
    packet = role_runner.RoleRunner(None, "fake", store)._readable_layers(roles.REPORTER, "case")
    assert local_path not in json.dumps(packet)
    assert packet["evidence"][0]["assets"] == [{"id": "A1", "kind": "image"}]
    assert packet["experiments"][0]["screenshot_count"] == 1
