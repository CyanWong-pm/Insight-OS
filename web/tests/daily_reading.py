"""Offline browser regression. Build web, then run .venv/bin/python -B web/tests/daily_reading.py."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


DIST = Path(__file__).resolve().parents[1] / "dist"
DATES = ["2026-12-14", "2026-12-13", "2026-12-12", "2026-12-11"]
LONG_TITLE = "Routing Across Contexts " + "LongTitle" * 10
BOOTSTRAP = dict(candidates=[], jobs=[], drafts=[], preferences={}, source_status={}, settings={})


def project(name, rank, state):
    labels = {"new": "近期新发现", "returning": "再次出现", "repeat": "近 7 天已见", "stale": "沿用旧榜", "baseline": "首期样本"}
    return dict(id=f"github:example/{name}", title=f"example/{name}", rank=rank, url="https://example.test/",
                source="GitHub", summary="给开发者的版本比较工具。", discovery_state=state,
                discovery_label=labels[state], last_seen_date=DATES[1] if state == "repeat" else None)


def edition(day):
    def board(items):
        return dict(status="ok", data_date=day, sources=[], items=items)

    def story(name):
        return dict(id=name, title=name, title_zh="上下文路由", summary="作者讨论了跨上下文的推理问题。",
                    source="Example", url="https://example.test")

    repos = board([project("old", 1, "repeat"), project("again", 2, "returning"), project("recent", 3, "new")])
    repos.update(discovery_window_days=7, related_repositories=[dict(project("extra", 12, "new"), listing_kind="trending_supplement")])
    if day == DATES[1]:
        repos.update(items=[project("old", 1, "repeat")], related_repositories=[])
    elif day == DATES[2]:
        repos.update(status="stale", items=[project("base", 1, "stale")], data_date=DATES[3],
                     related_repositories=[dict(project("extra", None, "new"), listing_kind="discovered")])
    elif day == DATES[3]:
        repos.update(items=[project("base", 1, "baseline")], related_repositories=[])
    # Existing app servers may still attach a legacy title feed. Never render it as a fifth list.
    legacy = dict(observed_at=day, sources=[], items=[dict(id="post", source="V2EX", title="外部热帖",
                         url="https://example.test/legacy", change_label="新见分享")])
    products = board([dict(story("Product"), source="Product Hunt", editorial_version=1, editorial={"state": "candidate"})])
    if day == DATES[0]:
        products["product_day"] = DATES[1]
        products["items"][0].update(product_rank=7, published_at="2026-12-13T22:00:00Z")
        products["items"].append(dict(story("No rank"), source="Product Hunt", product_rank=None))
    return dict(date=day, available_dates=DATES, trends=legacy, boards=dict(
        github=repos, blogs=board([story(LONG_TITLE)]), paper=board([story("Paper Title")]),
        products=products))


def discussion(path):
    def item(kind, platform, text):
        return dict(platform=platform, title=LONG_TITLE if kind == "video" else "阅读原始内容",
                    excerpt=text, url=f"https://example.test/{kind}", published_at=DATES[1], kind=kind)

    result = dict(days=30, checked_at="2026-12-14T01:00:00Z", items=[], sources=[])
    if path.endswith("/blogs"):
        result["sources"] = [dict(name="Hacker News", status="failed", count=0)]
    elif path.endswith("/paper"):
        result["sources"] = [dict(name="Hacker News", status="empty", count=0)]
    else:
        result["items"] = [dict(item("maker", "Product Hunt", "作者介绍了如何导出。"), author="demo"),
                           item("comment", "Hacker News", "社区里有人反映导出较慢。"),
                           item("article", "DEV", "部署笔记"), item("video", "YouTube", "操作演示"),
                           dict(item("discussion", "Forum", "不展示无效链接"), url="javascript:alert(1)")]
        result["sources"] = [dict(name=s["platform"], status="ok", count=1) for s in result["items"][:4]]
        result["sources"].append(dict(name="Reddit", status="failed", count=0))
    return result


def detail(path, query):
    name = parse_qs(query)["item_id"][0]
    reading = path.endswith("/products")
    stale = DATES[2] in path and name.endswith("/base")
    sections = [dict(heading="为什么有用", body=f"{name} 的完整解读与证据。")]
    if path.endswith("/blogs"):
        sections.insert(0, dict(heading="原文结构", role="正文采集", body="原文共有四节。"))
    response = dict(insight_ref="ref:" + name, insight=dict(status="ready", sections=sections, reading_only=reading or stale,
                    reused_from=DATES[3] if stale else DATES[2] if path.endswith("/github") else None),
                    editorial={"state": "candidate"} if reading else None)
    if DATES[0] in path:
        response["community"] = discussion(path)
    if name in ("No rank", "Paper Title"):
        response["insight"] = None
    return response


def check(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 860}, service_workers="block")
    page.set_default_timeout(4000)
    failures = []
    operations = []
    page.on("pageerror", lambda exc: failures.append(str(exc)))

    def route(request):
        url = urlsplit(request.request.url)
        path = url.path
        if url.hostname == "reader.test" and path == "/api/works" and request.request.method == "POST":
            operations.append(request.request.post_data_json)
            if len(operations) == 1:
                return request.fulfill(status=503, json={"detail": "模拟响应丢失"})
            return request.fulfill(json={"id": "test-work"})
        if url.hostname != "reader.test" or request.request.method != "GET":
            failures.append(request.request.url)
            return request.abort()
        if path == "/api/bootstrap":
            return request.fulfill(json=BOOTSTRAP)
        if path == "/api/works/test-work":
            source = dict(edition_date=DATES[0], board="products", item_id="Product", title="Product", summary="",
                          insight_ref="ref:Product", can_write=False)
            return request.fulfill(json=dict(id="test-work", title="Product", revision=1, question="", note="",
                                             updated_at=DATES[0], sources=[source], drafts=[]))
        if "/insight/" in path:
            return request.fulfill(json=detail(path, url.query))
        if path.startswith("/api/daily/"):
            return request.fulfill(json=edition(DATES[0] if path.endswith("latest") else path.split("/")[-1]))
        if path == "/" or path.startswith("/assets/"):
            return request.fulfill(path=DIST / (path.lstrip("/") or "index.html"))
        request.abort()

    def check_layout():
        assert page.locator(".daily-scroll").evaluate("el => el.scrollWidth <= el.clientWidth + 1")

    page.route("**/*", route)
    page.goto("https://reader.test/#/daily")
    expect(page.get_by_role("navigation", name="主导航").get_by_role("link")).to_have_text(["每日四榜", "创作台"])
    github = page.locator(".daily-board-github")
    projects = github.locator(".daily-entry-title")
    expect(projects).to_have_text(["example/recent", "example/extra", "example/again"])
    expect(page.locator(".daily-board")).to_have_count(4)
    expect(page.get_by_text("中文选题线索")).to_have_count(0)
    expect(page.get_by_text("外部热帖")).to_have_count(0)
    expect(page.locator(".daily-board-blogs")).to_contain_text(LONG_TITLE)
    products = page.locator(".daily-board-products")
    expect(products).to_contain_text(f"{DATES[1]}（太平洋时间）")
    expect(products).to_contain_text("原榜第 7 名")
    expect(products.locator(".daily-number")).to_have_text(["07", ""])
    community = page.get_by_role("region", name="原文之外的讨论")
    expect(community).to_have_count(0)
    products.get_by_text("查看更多").click()
    expect(products.get_by_text("打开今日产品工作区")).to_have_count(0)
    products.locator(".daily-entry-title").last.click()
    expect(page.locator(".daily-reader-meta")).not_to_contain_text("原榜第")
    expect(page.locator(".daily-reader-guide")).to_be_visible()
    expect(community).to_contain_text("社区里有人反映导出较慢。")
    page.locator(".daily-back").click()
    page.locator(".daily-back").click()
    page.locator(".daily-board-paper .daily-entry-title").click()
    expect(community).to_contain_text("本次检索未找到直接相关的讨论")
    page.locator(".daily-back").click()
    check_layout()
    github.locator(".daily-fresh-link").click()
    expect(projects).to_have_text(["example/again", "example/recent", "example/extra"])
    page.go_back()
    expect(projects).to_have_text(["example/recent", "example/extra", "example/again"])
    projects.first.click()
    page.get_by_text("下一篇").click()
    expect(page.locator(".daily-reader h1")).to_have_text("example/extra")
    expect(community).to_be_visible()
    page.locator(".daily-back").click()
    github.get_by_text("查看更多").click()
    expect(projects).to_have_text(["example/old", "example/again", "example/recent", "example/extra"])
    expect(github).to_contain_text("原榜第 12 名")
    expect(github).to_contain_text("上次见于 2026-12-13")
    github.locator(".daily-filter").get_by_text("新增与回归").click()
    expect(projects).to_have_text(["example/again", "example/recent", "example/extra"])
    check_layout()
    projects.last.click()
    expect(page.locator(".daily-reader h1")).to_have_text("example/extra")
    expect(page.locator(".daily-reused")).to_contain_text(DATES[2])
    page.locator(".daily-bookmark").click()
    page.locator(".daily-personal summary").click()
    note = page.locator(".daily-personal textarea")
    note.fill("对照仓库两次发布的变化。")
    page.get_by_text("清空笔记").click()
    expect(note).to_have_value("")
    page.get_by_text("撤销清空").click()
    expect(note).to_have_value("对照仓库两次发布的变化。")
    page.get_by_text("上一篇").click()
    expect(page.locator(".daily-reader h1")).to_have_text("example/recent")
    check_layout()
    page.locator(".daily-back").click()
    expect(projects).to_have_count(3)
    page.reload()
    shelf = page.locator(".daily-shelf")
    expect(shelf).to_contain_text("继续阅读 · example/recent")
    expect(shelf).to_contain_text("本榜收藏与笔记 · 1")
    shelf.locator("summary").click()
    expect(shelf).to_contain_text("对照仓库两次发布的变化。")
    shelf.get_by_text("取消收藏", exact=True).click()
    expect(github.locator(".daily-bookmark[aria-pressed=true]")).to_have_count(0)
    shelf.get_by_text("撤销取消收藏").click()
    expect(github.locator(".daily-bookmark[aria-pressed=true]")).to_have_count(1)
    page.locator(".daily-view-toggle").click()
    page.locator(".daily-stream").wait_for()
    page.locator(".daily-scroll").evaluate("el => el.scrollTop = el.scrollHeight")
    expect(page.locator(".daily-stream .daily-research")).to_have_count(3)
    expect(community).to_have_count(0)
    expect(page.locator(".daily-stream")).not_to_contain_text("example/old")
    check_layout()
    page.locator(".daily-view-toggle").click()
    page.locator(".daily-back").click()
    products.locator(".daily-entry-title").first.click()
    expect(page.locator(".daily-reader-meta")).to_contain_text("原榜第 7 名")
    expect(page.locator(".daily-reader-meta")).to_contain_text(f"{DATES[1]}（太平洋时间）")
    expect(community).to_contain_text("作者自述")
    expect(community).to_contain_text("社区评论")
    expect(community).to_contain_text("近 30 天 · 4 条")
    expect(community.locator("a").first).to_have_attribute("href", "https://example.test/maker")
    expect(community.get_by_text("相关文章")).not_to_be_visible()
    expect(community).not_to_contain_text("不展示无效链接")
    community.get_by_text("其余 2 条", exact=False).click()
    expect(community.get_by_text("相关文章")).to_be_visible()
    expect(community.get_by_text("相关视频")).to_be_visible()
    community.get_by_text("检索记录", exact=False).click()
    expect(community.get_by_text("Reddit · 检索失败")).to_be_visible()
    check_layout()
    expect(page.locator(".daily-research")).to_contain_text("Product 的完整解读与证据")
    expect(page.get_by_text("生成公众号文章")).to_have_count(0)
    expect(page.locator(".daily-research")).not_to_contain_text("已审稿")
    page.locator(".daily-personal summary").click()
    page.locator(".daily-personal textarea").fill("未经选择不要上传这条笔记")
    assert not operations
    page.get_by_text("开始创作").click()
    expect(page.get_by_text("模拟响应丢失")).to_be_visible()
    page.get_by_text("开始创作").click()
    expect(page).to_have_url("https://reader.test/#/works/test-work")
    expect(page.get_by_text("带入阅读笔记")).to_be_visible()
    expect(page.get_by_text("生成公众号初稿")).to_be_disabled()
    desk_note = page.locator(".wk-field textarea").last
    expect(desk_note).to_have_value("")
    page.get_by_text("带入阅读笔记").click()
    expect(desk_note).to_have_value("未经选择不要上传这条笔记")
    desk_note.fill("")
    assert len(operations) == 2 and operations[0] == operations[1]
    assert operations[0] == {"edition_date": DATES[0], "board": "products", "item_id": "Product",
                             "insight_ref": "ref:Product", "request_key": operations[0]["request_key"]}
    assert operations[0]["request_key"]
    page.goto("https://reader.test/#/daily")
    page.locator(".daily-board-blogs .daily-entry-title").click()
    expect(community).to_contain_text("本次检索失败")
    expect(page.locator(".daily-research")).to_contain_text("为什么有用")
    expect(page.get_by_text("原文共有四节。", exact=False).last).not_to_be_visible()
    check_layout()
    page.locator(".daily-back").click()
    picker = page.locator("#daily-edition")
    picker.select_option(DATES[1])
    expect(github).to_contain_text("暂无新增或回归项目")
    expect(products).not_to_contain_text("太平洋时间")
    expect(shelf).to_contain_text("本期收藏与笔记 · 0")
    expect(shelf).not_to_contain_text("继续阅读")
    expect(projects).to_have_count(0)
    picker.select_option(DATES[2])
    expect(projects).to_have_text(["example/extra"])
    expect(github).to_contain_text(DATES[3])
    github.get_by_text("查看更多").click()
    projects.first.click()
    expect(page.get_by_text("开始创作")).to_be_enabled()
    expect(page.get_by_text("补查本期资料")).to_be_visible()
    expect(community).to_have_count(0)
    page.get_by_text("原期详情", exact=False).last.click()
    expect(page.locator(".daily-reader h1")).to_have_text("example/base")
    expect(page).to_have_url("https://reader.test/#/daily/2026-12-11/github/github%3Aexample%2Fbase")
    page.locator(".daily-back").click()
    page.locator(".daily-back").click()
    picker.select_option(DATES[3])
    expect(projects).to_have_text(["example/base"])
    page.add_init_script("Object.defineProperty(window, 'localStorage', {get: () => { throw new Error('disabled'); }});")
    page.reload()
    expect(shelf).to_contain_text("浏览器无法保存")
    github.locator(".daily-bookmark").click()
    projects.first.click()
    expect(page.locator(".daily-personal")).to_contain_text("已收藏")
    expect(page.locator(".daily-personal")).to_contain_text("浏览器无法保存")
    assert not failures, failures
    page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        for size in (1280, 375):
            check(chromium, size)
            print(f"daily reader checks passed at {size}px")
        chromium.close()
