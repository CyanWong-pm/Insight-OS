"""Offline Chromium + real FastAPI/SQLite work flow. Build web before running this file."""
from datetime import datetime
from pathlib import Path
import json
import os
import tempfile
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from insight_os.app.api import create_app
from insight_os.app.daily_brief import BEIJING
from insight_os.app.daily_insights import _schema, _store_report


DIST = Path(__file__).resolve().parents[1] / "dist"
DAY = "2026-12-14"


def seed(store):
    _schema(store)
    boards = {}
    for key, title, lead in [
        ("github", "example/graph-notes", "从公开文档生成一张可以逐条查回原文的关系图。"),
        ("blogs", "How teams evaluate retrieval", "检索命中以后，团队怎样核对答案中的引用？"),
    ]:
        item = {"id": key + ":example", "title": title, "summary": lead, "url": "https://example.org/" + key,
                "source": "示例材料"}
        boards[key] = dict(status="ok", items=[item], data_date=DAY, sources=[], method="offline")
        insight = dict(title=title, summary=lead, board=key, item_id=item["id"], edition_date=DAY,
                       sources=[dict(id="S1", title=title, excerpt=lead, url=item["url"], kind="article")],
                       sections=[dict(body=lead, heading="实际使用", source_ids=["S1"])], status="ready")
        _store_report(store, (DAY, key, item["id"]), "example", insight, 0)
    with store.connection(write=True) as db:
        db.execute("INSERT INTO daily_editions VALUES (?,?)", (DAY, json.dumps({"boards": boards})))


def run(browser, width, tmp):
    app = create_app(tmp, start_worker=False)
    app.state.daily_brief.clock = lambda: datetime(2026, 12, 14, 9, tzinfo=BEIJING)
    store = app.state.store
    seed(store)
    page = browser.new_page(viewport={"width": width, "height": 915}, service_workers="block")
    page.set_default_timeout(5500)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def capture(view):
        assert page.locator(".wk-scroll").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        if os.environ.get("WORK_SHOTS"):
            page.screenshot(path=Path(os.environ["WORK_SHOTS"]) / f"{view}-{width}.png")

    with TestClient(app, base_url="http://localhost") as client:
        def route(req):
            url = urlsplit(req.request.url)
            if url.hostname != "localhost":
                errors.append("external " + req.request.url)
                return req.abort()
            if url.path.startswith("/api/"):
                resp = client.request(req.request.method, url.path + "?" + url.query, content=req.request.post_data,
                                      headers={"content-type": "application/json"})
                if resp.status_code >= 400:
                    errors.append((url.path, resp.text[:200]))
                return req.fulfill(status=resp.status_code, body=resp.content, content_type="application/json")
            if url.path == "/" or url.path.startswith("/assets/"):
                return req.fulfill(path=DIST / (url.path.lstrip("/") or "index.html"))
            return req.abort()
        page.route("**/*", route)
        page.goto("http://localhost/#/daily")
        page.locator(".daily-board-github .daily-entry-title").first.click()
        page.get_by_text("开始创作", exact=True).first.click()
        expect(page.get_by_label("作品名称")).to_have_value("example/graph-notes")
        page.get_by_label("作品名称").fill("做知识库之前，先看引用能不能查回去")
        page.get_by_role("textbox", name="我的笔记", exact=True).fill("只留在本机的作者想法")
        page.get_by_text("保存修改", exact=True).click()
        page.get_by_role("button", name="添加", exact=True).click()
        page.locator(".wk-pick").filter(has_text="How teams").click()
        expect(page.locator(".wk-sources article")).to_have_count(2)
        page.reload()
        expect(page.get_by_role("textbox", name="我的笔记", exact=True)).to_have_value("只留在本机的作者想法")
        expect(page.locator(".wk-sources article")).to_have_count(2)
        assert store.list_jobs() == []
        capture("work")
        permalink = page.url
        page.get_by_text("生成公众号初稿", exact=True).click()
        page.wait_for_url("**/workbench?job=*")
        page.get_by_role("button", name="返回作品").click()
        expect(page.get_by_role("button", name="正在起稿")).to_be_disabled()
        page.get_by_role("link", name="查看起稿进度").click()
        page.wait_for_url("**/workbench?job=*")
        job = store.claim_job()
        assert job and job["kind"] == "research"
        frozen = job["checkpoint"]["daily_entry"]["_work"]
        assert len(frozen["sources"]) == 2 and not frozen.get("note")
        # Replace the model only. Ownership, storage and publication are real.
        complete = store.complete_research(job["id"], {"title": "引用能不能查回去", "body_md": "依据",
            "body_html": "<p>依据</p>", "research": {"sources": [], "work_id": frozen["work_id"]}},
            expected_attempt_id=job["attempt_id"])
        try:
            page.wait_for_url("**/workbench/" + complete["result"]["draft_id"] + "?mode=draft", timeout=12000)
            page.get_by_role("button", name="返回作品").click()
            expect(page).to_have_url(permalink)
            expect(page.get_by_role("link", name="查看起稿进度")).to_have_count(0)
            page.get_by_text("登记发布", exact=True).click()
        except Exception:
            print(page.url, errors, page.locator("body").inner_text()[:1000])
            raise
        page.get_by_text("确认登记", exact=True).click()
        expect(page.locator(".wk-draft")).to_contain_text("已发布")
        page.get_by_role("link", name="全部作品").click()
        page.get_by_role("button", name="已发布", exact=True).click()
        expect(page.locator("a.wk-row")).to_have_count(1)
        capture("list")
        assert len(store.list_jobs()) == 1
        assert not errors, errors
        page.close()


if __name__ == "__main__":
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as tmp:
        browser = pw.chromium.launch()
        for width in (1440, 375):
            run(browser, width, Path(tmp) / str(width))
            print(f"work flow passed at {width}px")
        browser.close()
