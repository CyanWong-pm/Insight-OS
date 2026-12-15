import json
import hashlib
import socket
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import URLError
from zipfile import ZipFile

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from insight_os.app import daily_publication
from insight_os.app.api import create_app
from insight_os.app.daily_brief import BEIJING
from insight_os.app.pipeline import PipelineCancelled, PipelineError
from insight_os.app.source_assets import register_source_png, source_fingerprint


@pytest.mark.parametrize("board", ["products", "blogs", "github", "paper"])
def test_select_daily_article_write_edit_reopen_and_export(tmp_path, monkeypatch, board):
    reviewed = board == "products"
    app = create_app(tmp_path, start_worker=False)
    store = app.state.store
    app.state.daily_brief.clock = lambda: datetime(2026, 11, 23, 9, tzinfo=BEIJING)
    entry = {"id": "owner-repo" if reviewed else "owner/repo", "title": "Graph Notes", "source": "GitHub",
             "url": "https://github.com/example/graph", "content": "The tool turns documents into a graph. A diagram can be exported for sharing."}
    if reviewed:
        entry.update(source="Product Hunt", url="https://graphnotes.example/",
                     discovery_sources=[{"title": "Graph Notes repository", "url": entry["url"]}])
    with store.connection(write=True) as db:
        boards = {key: {"status": "ok", "items": [entry]} for key in ("products", "blogs", "github", "paper")}
        db.execute("INSERT INTO daily_editions VALUES (?,?)", ("2026-11-23", json.dumps({"boards": boards})))
    monkeypatch.setattr(daily_publication, "_research", lambda *args: {"sources": [], "sections": [], "limitations": ["仅依据项目文档。"]})
    calls = []
    class Writer:
        def generate_json(self, model, prompt):
            calls.append(prompt)
            if "独立审稿的科学编辑" in prompt:
                material = json.loads(prompt.splitlines()[-1])
                article = material["manuscript"]
                checked = [{**section, "question": planned["reader_question"], "kind":"fact", "claim":claim["text"],
                            "passage_ids":["S1-Q1"], "review_note":"已逐句核对"}
                           for section,claim,planned in zip(article["sections"], material["claims"], material["sections"])]
                return {**article,"angle":material["angle"],"sections":checked}
            if "选题策划，把证据" in prompt:
                return {"angle": "如何把文档变为可分享的图", "sections": [
                    {"title": "从文档开始", "question": "如何工作？", "claim": "文档可以转为图结构。", "passage_id": "S1-Q1"},
                    {"title": "怎样分享", "question": "结果如何展示？", "claim": "可导出图示。", "passage_id": "S1-Q1"}]}
            return {"title": "文档如何变成一张图", "sections": [
                {"id": "sec1", "title": "从文档开始", "body_md": "项目文档说明，工具把文档转换成图结构。文章依据项目公开说明整理。[S1]"},
                {"id": "sec2", "title": "怎样分享", "body_md": "项目称结果可以导出为图示并分享。这里仍需结合实际材料核对。[S1]"}],
                    "diagrams": [{"visual_id": "explainer", "title": "输入与输出", "nodes": [
                        {"title": "文档", "detail": "读取文档内容"}, {"title": "图示", "detail": "导出后可分享"}],
                                  "source_ids": ["S1"], "claim_ids": ["C1", "C2"]}]}
    monkeypatch.setattr(daily_publication.providers, "resolve_runtime", lambda config: (SimpleNamespace(model="test"), Writer()))
    body = {"board": board, "edition_date": "2026-11-23", "item_id": entry["id"]}
    def approve(revision):
        report = {"title":"已核实的文档产品", "summary":"产品的输入与输出", "sources":[{"id":"S9", "kind":"homepage",
                  "url":"https://example.org/verified", "title":"已审原文", "excerpt":"The approved tool turns documents into graphs."}],
                  "sections":[{"id":"section-1", "heading":"输入与输出", "body":"来自审稿通过的报告 "+revision, "source_ids":["S9"]}],
                  "figures":[], "limitations":[],"approved_revision_id":revision}
        with store.connection(write=True) as db:
            db.execute("INSERT INTO product_editorial_reports VALUES(?,?,?,?,?,?)",
                       (revision, body["edition_date"], entry["id"], json.dumps(report), '{"decision":"approved"}', "today"))
            db.execute("UPDATE product_editorial_items SET approved_revision_id=?,state='revising' WHERE item_id=?", (revision,entry["id"]))
        return report

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/daily/wechat", json={**body, "item_id":"unknown"}).status_code == 404
        assert client.post("/api/daily/wechat", json={**body, "edition_date":"2026-11-24"}).status_code == 404
        if reviewed:
            from insight_os.app.product_editorial import register_items
            with store.connection(write=True) as db:
                register_items(db,body["edition_date"],[entry])
            # Both public writing routes must honor the independent approval.
            assert client.post("/api/daily/wechat", json=body).status_code == 409
            assert client.post("/api/candidates/owner-repo/research", json={}).status_code == 409
            assert store.list_jobs() == []
            approved = approve("reviewed-1")
            assert client.post("/api/daily/wechat", json={**body,"approved_revision_id":"reviewed-old"}).status_code == 409
        if board == "github":
            # A queued job from before the role selector has the original key and no role option.
            digest = hashlib.sha256("\n".join((body["edition_date"], board, body["item_id"])).encode()).hexdigest()
            historic = store.create_job("research", candidate_id="daily_" + digest[:32], request_key=digest,
                                        options={"platform":"wechat", "daily_origin":body}, daily_entry=entry)
        with ThreadPoolExecutor(max_workers=2) as workers:
            jobs = list(workers.map(lambda _: client.post("/api/daily/wechat", json=body).json(), range(2)))
        assert jobs[0]["id"] == jobs[1]["id"]
        if board == "github":
            assert jobs[0]["id"] == historic["id"]
        assert store.list_candidates() == []
        assert "daily_entry" not in jobs[0]["options"]
        if reviewed:
            assert jobs[0]["options"]["daily_origin"]["approved_revision_id"] == "reviewed-1"
            approve("reviewed-2")
            # The frozen product report and its sources survive a chief-editor
            # lookup failure, even if a newer report is already approved.
            job_url = "/api/jobs/" + jobs[0]["id"]
            with monkeypatch.context() as outage:
                offline = Mock(side_effect=URLError(socket.gaierror(socket.EAI_NONAME, "host not found")))
                outage.setattr(Writer, "generate_json", offline)
                outage.setattr(daily_publication, "sleep", lambda _: None)
                assert app.state.worker.run_once() and offline.call_count == 3
            failed = client.get(job_url).json()
            assert failed["status"] == "failed" and "文章大纲策划" in failed["error"]
            assert [s["url"] for s in client.get(job_url + "/materials").json()["sources"]] == ["https://example.org/verified"]
            retried = client.post(job_url + "/retry").json()
            assert retried["id"] == jobs[0]["id"] and retried["status"] == "queued"
        assert app.state.worker.run_once()
        result = client.get("/api/jobs/" + jobs[0]["id"]).json()
        assert result["status"] == "completed", result.get("error")
        draft_id = result["result"]["draft_id"]
        draft = client.get("/api/drafts/" + draft_id).json()
        assert "/api/assets/a_" in draft["body_html"] and 'id="source-S1"' in draft["body_html"]
        expected_origin = {**body, "approved_revision_id":"reviewed-1"} if reviewed else body
        assert draft["research"]["daily_origin"] == expected_origin and draft["research"]["editorial_checks"]["checks"]
        if reviewed:
            assert sum(event["phase"] == "reading" for event in result["events"]) == 1
            assert draft["research"]["approved_product"]["sections"][0]["body"] == approved["sections"][0]["body"]
            assert [s["url"] for s in draft["research"]["sources"]] == ["https://example.org/verified"]
            assert all("reviewed-2" not in prompt for prompt in calls)
        expected_calls = 3 if board == "paper" else 2
        assert draft["content_plan"]["sections"][0]["reader_question"] and len(calls) == expected_calls
        if board == "paper":
            assert len(draft["research"]["scientific_review"]) == 2
        assert draft["content_plan"]["author_role"] == "领域编辑"
        update = client.put("/api/drafts/" + draft_id, json={"base_revision":1,"title":"已修改的标题","body_html":draft["body_html"]})
        assert update.status_code == 200, update.text
        again = client.post("/api/daily/wechat", json=body).json()
        if reviewed:
            # New approvals have their own writing inputs. A previously edited article remains frozen.
            assert again["id"] != jobs[0]["id"] and again["options"]["daily_origin"]["approved_revision_id"] == "reviewed-2"
        else:
            assert again["result"]["draft_id"] == draft_id and len(calls) == expected_calls
        explicit_default = client.post("/api/daily/wechat", json={**body, "author_role":"domain_editor"}).json()
        assert explicit_default["id"] == again["id"]
        assert client.get("/api/drafts/" + draft_id).json()["title"] == "已修改的标题"
        assert len(client.get("/api/jobs/" + jobs[0]["id"] + "/materials").json()["sources"]) == 1
        exported = client.post("/api/drafts/" + draft_id + "/export", json={"revision":2})
        assert exported.status_code == 200, exported.text
        path = next((store.data_dir/"exports").rglob("*.zip"))
        with ZipFile(BytesIO(path.read_bytes())) as z:
            assert any(name.endswith(".png") for name in z.namelist())
            assert "已修改的标题" in z.read("article.md").decode()
        if board == "github":
            drafts = {draft_id}
            for role in ("practitioner", "technical"):
                request = {**body, "author_role":role}
                role_job = client.post("/api/daily/wechat", json=request).json()
                assert role_job["id"] != again["id"] and role_job["options"]["author_role"] == role
                assert app.state.worker.run_once()
                role_result = client.get("/api/jobs/" + role_job["id"]).json()
                role_draft = role_result["result"]["draft_id"]
                assert role_draft not in drafts
                drafts.add(role_draft)
                saved = client.get("/api/drafts/" + role_draft).json()
                name, guidance = daily_publication.AUTHOR_ROLES[role]
                assert saved["content_plan"]["author_role"] == name
                assert all(name in prompt and guidance in prompt for prompt in calls[-2:])
                assert client.put("/api/drafts/" + role_draft, json={"base_revision":1, "title":name+"已修改",
                                  "body_html":saved["body_html"]}).status_code == 200
                reopened = client.post("/api/daily/wechat", json=request).json()
                assert reopened["result"]["draft_id"] == role_draft
                assert client.get("/api/drafts/" + role_draft).json()["title"] == name+"已修改"
            assert len(calls) == 6
            assert client.post("/api/daily/wechat", json={**body, "author_role":"unknown"}).status_code == 422
        if board == "paper":
            # A stale review cannot overwrite a revision saved by the user.
            from insight_os.app.store import ConflictError
            evidence = {**draft["research"], "summary":"经原文复核的结论"}
            kwargs = dict(title=draft["title"],body_html=draft["body_html"],body_md=draft["body_md"],
                          restored_metadata={**draft, "research":evidence},reason="scientific_review")
            with pytest.raises(ConflictError):
                store.save_draft(draft_id,base_revision=1,**kwargs)
            store.save_draft(draft_id,base_revision=2,**kwargs)
            assert store.get_revision(draft_id, 2)["research"] == draft["research"]
            assert store.get_revision(draft_id, 3)["research"]["summary"] == "经原文复核的结论"
            assert store.restore_draft(draft_id, revision=2, base_revision=3)["research"] == draft["research"]
        other_board = "blogs" if board == "github" else "github"
        other = client.post("/api/daily/wechat", json={**body, "board":other_board}).json()
        assert other["candidate_id"] != jobs[0]["candidate_id"]


def test_legacy_product_reopens_existing_draft_and_requires_review_for_new_writing(tmp_path):
    app = create_app(tmp_path, start_worker=False)
    store = app.state.store
    app.state.daily_brief.clock = lambda: datetime(2026, 11, 23, 9, tzinfo=BEIJING)
    origin = {"edition_date":"2026-11-22", "board":"products", "item_id":"product-1"}
    entry = {"id":"product-1","title":"Graph Notes","summary":"Saved listing","url":"https://example.org/graph"}
    with store.connection(write=True) as db:
        db.execute("INSERT INTO daily_editions VALUES (?,?)", (origin["edition_date"],json.dumps({"boards":{"products":{"items":[entry]}}})))
    digest = hashlib.sha256("\n".join(origin.values()).encode()).hexdigest()
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/daily/wechat", json=origin).status_code == 409
        old = store.create_job("research", candidate_id="daily_"+digest[:32], request_key=digest,
                               options={"daily_origin":origin}, daily_entry=entry)
        assert store.claim_job()["id"] == old["id"]
        old = store.complete_research(old["id"], {"title":"已保存的稿件","body_html":"<p>原稿</p>","body_md":"原稿","research":{}})
        response = client.post("/api/daily/wechat", json=origin)
        assert response.json()["result"]["draft_id"] == old["result"]["draft_id"]
        assert client.post("/api/daily/wechat", json={**origin,"author_role":"technical"}).status_code == 409
        item = client.get("/api/daily/2026-11-22/insight/products?item_id=product-1").json()
        assert item["legacy_drafts"]["domain_editor"]["draft_id"] == old["result"]["draft_id"]


def test_writer_reuses_only_registered_reviewed_pixels(tmp_path, monkeypatch):
    from insight_os.app import source_assets
    pixels = BytesIO()
    Image.new("RGB", (10, 10), "#23669a").save(pixels, format="PNG")
    origin = "https://example.org/article"
    asset = {**register_source_png(pixels.getvalue(), tmp_path, {"purpose": "fig1"}), "id": "A1",
             "purpose": "作者比较的两种输入", "origin_page_url": origin, "origin_asset_url": origin + "/figure.png",
             "source_refs": ["S8"], "adoption_status": "selected", "verification_status": "verified"}
    asset["inspection"] = {"result": "accepted", "file_sha256": asset["sha256"], "source_fingerprint": source_fingerprint(asset)}
    brief = {"page_url": origin, "purpose": "复核比较条件", "target": "Figure 1", "expected": "两个输入",
             "exclude": "导航", "source_ids": ["S8"]}
    insight = {"assets": [asset], "visual_tasks": [brief]}
    args = (SimpleNamespace(data_dir=tmp_path), {}, insight, {"S8":"S1"}, [{"id":"S1", "url":origin}], lambda:False)
    selected, log = daily_publication._prepare_visuals(*args)
    assert selected[0]["source_ids"] == ["S1"] and log[0]["status"] == "reused"
    asset["inspection"]["file_sha256"] = "stale"
    requests = []
    def capture(data_dir, config, task, *, cancelled):
        requests.append(task)
        return {"asset": None, "reason":"图中无比较条件", "attempts":[{"kind":"official_page_capture","status":"rejected"}]}
    monkeypatch.setattr(source_assets, "acquire_visual_brief", capture)
    selected, log = daily_publication._prepare_visuals(*args)
    assert not selected and requests == [{**brief, "source_ids":["S1"]}]
    assert log[0]["target"] == "Figure 1" and log[0]["attempts"][0]["status"] == "rejected"


def test_explicit_retry_can_repair_a_previously_rejected_response(tmp_path):
    attempts = iter([{}, {}, {"angle":"ok"}])
    client = SimpleNamespace(generate_json=lambda *_:next(attempts))
    def validate(value):
        return [] if value.get("angle") else ["缺少角度"]
    args = (tmp_path, "edit", "稿件", client, "test", validate, lambda:False)
    with pytest.raises(PipelineError):
        daily_publication._request(*args, generation=1)
    assert daily_publication._request(*args, generation=2)["angle"] == "ok"


def test_daily_writer_recovers_after_dns_error_and_reuses_saved_response(tmp_path, monkeypatch):
    error = URLError(socket.gaierror(socket.EAI_NONAME, "host not found"))
    answer = {"angle": "已保存"}
    generate = Mock(side_effect=[error, answer])
    client = SimpleNamespace(name="deepseek", generate_json=generate)
    progress = Mock()
    monkeypatch.setattr(daily_publication, "sleep", lambda _: None)
    args = (tmp_path, "chief-editor", "已审核的资料", client, "test", lambda value: [], lambda: False)
    assert daily_publication._request(*args, generation=1, progress=progress) == answer
    assert daily_publication._request(*args, generation=2, progress=progress) == answer
    assert generate.call_count == 2
    assert generate.call_args_list[0] == generate.call_args_list[1]
    assert progress.call_count == 1
    assert progress.call_args.args[0] == "planning" and "自动重试" in progress.call_args.args[1]


def test_daily_writer_stops_after_two_dns_retries(tmp_path, monkeypatch):
    dns_error = socket.gaierror(socket.EAI_AGAIN, "temporary failure")
    generate = Mock(side_effect=URLError(dns_error))
    client = SimpleNamespace(name="minimax", generate_json=generate)
    sleep = Mock()
    monkeypatch.setattr(daily_publication, "sleep", sleep)
    args = (tmp_path, "wechat-writer", "正文", client, "test", lambda value: [], lambda: False)
    with pytest.raises(PipelineError, match="公众号正文写作.*minimax.*网络地址解析失败.*已自动重试 2 次.*已保存阶段"):
        daily_publication._request(*args, generation=1)
    assert generate.call_count == 3
    assert sum(c.args[0] for c in sleep.call_args_list) == 3
    assert not list(tmp_path.glob("*.json"))


def test_daily_writer_can_cancel_dns_retry(tmp_path, monkeypatch):
    generate = Mock(side_effect=URLError(socket.gaierror(socket.EAI_AGAIN, "offline")))
    client = SimpleNamespace(name="deepseek", generate_json=generate)
    sleep = Mock()
    monkeypatch.setattr(daily_publication, "sleep", sleep)
    args = (tmp_path, "chief-editor", "大纲", client, "test", lambda value: [], lambda: sleep.called)
    with pytest.raises(PipelineCancelled):
        daily_publication._request(*args, generation=1)
    assert generate.call_count == 1


@pytest.mark.parametrize("error", [URLError(TimeoutError("read timed out")), RuntimeError("HTTP 401")])
def test_daily_writer_keeps_other_request_errors_without_replaying(tmp_path, error):
    generate = Mock(side_effect=error)
    args = (tmp_path, "chief-editor", "大纲", SimpleNamespace(generate_json=generate), "test", lambda value: [], lambda: False)
    with pytest.raises(type(error)) as failure:
        daily_publication._request(*args, generation=1)
    assert failure.value is error and generate.call_count == 1


def test_daily_writer_does_not_replay_original_post_after_redirect(tmp_path, monkeypatch):
    def redirected_lookup(request, **kwargs):
        request.redirect_dict = {"https://example.invalid/model": 1}
        raise URLError(socket.gaierror(socket.EAI_NONAME, "host not found"))
    request = Mock(side_effect=redirected_lookup)
    monkeypatch.setattr(daily_publication.providers.urllib.request, "urlopen", request)
    client = daily_publication.providers.DeepSeekClient("test")
    with pytest.raises(RuntimeError, match="重定向.*跳转地址解析失败"):
        daily_publication._request(tmp_path, "chief-editor", "大纲", client, "test", lambda value: [], lambda: False, 1)
    assert request.call_count == 1


def test_bound_independence_requires_agreement_with_published_formula():
    from insight_os.app.paper_copyedit import _contradicts_formula
    sources = [{"excerpt": r"Without knowing α or ν, the error satisfies $e \lesssim_α ν^{1/α}n^{(1-α)/α}$."}]
    assert _contradicts_formula("得到与 α、ν 无关的高概率误差界。", sources)
    assert _contradicts_formula("误差界与 α 和 ν 无关。", sources)
    assert _contradicts_formula("误差界不依赖于 ν。", sources)
    assert not _contradicts_formula("算法不依赖 α、ν 的输入。该误差界仍然依赖这些参数。", sources)
    assert not _contradicts_formula("这不意味着误差界与 α 和 ν 无关。", sources)


def test_scientific_review_repairs_the_manuscript_and_its_research_claim():
    from insight_os.app.paper_copyedit import review_paper_article
    from insight_os.app.quotations import source_passages
    source = {"id":"S1","title":"Theorem","evidence_id":"e1",
              "excerpt":r"Without knowing α or ν, the error satisfies $e \lesssim_α ν^{1/α}n^{(1-α)/α}$."}
    catalog = {p["id"]:p["text"] for p in source_passages("S1",source["excerpt"])}
    old = "作者给出与 α、ν 无关的高概率误差界。"
    corrected = "算法运行时无须知道 α 或 ν，其误差界仍包含 ν 的幂，样本数的指数取决于 α。"
    plan = {"sections":[{"id":"sec1","reader_question":"误差有多大？","source_ids":["S1"],"visual_ids":[]}],
            "narrative":{"alternatives":[{"angle":"研究结论"}]},"visuals":[]}
    originals = [{"id":"C1","text":old,"source_ids":["S1"]}]
    def request(prompt, validate):
        section = {"id":"sec1","title":"理论保证","question":"误差界依赖什么？","body_md":old+" [S1]",
                   "claim":old,"kind":"fact","passage_ids":["S1-Q1"],"review_note":"核对定理"}
        answer = {"title":"算法保证","angle":"方法解读","sections":[section],"diagrams":[]}
        assert validate(answer)
        section.update(body_md=corrected+" [S1]", claim=corrected)
        assert not validate(answer)
        return answer
    article, corrected_plan, claims, notes = review_paper_article({},plan,originals,[source],catalog,request)
    assert corrected in article["sections"][0]["body_md"] and claims[0]["text"] == corrected
    assert claims[0]["source_quotes"]["S1"] == source["excerpt"] and notes[0]["passage_ids"] == ["S1-Q1"]
    assert corrected_plan["sections"][0]["reader_question"] == "误差界依赖什么？"
