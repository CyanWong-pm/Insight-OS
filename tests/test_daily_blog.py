import json
import os
from pathlib import Path

import pytest

from insight_os.app import daily_blog, source_assets
from insight_os.app.store import AppStore

ITEM = {'id':'blog:test','url':'https://openai.com/index/report','title':'An article','summary':'Feed teaser.'}
PARA = 'The authors describe their model and its evaluation under several operating conditions. '
HTML = ('<main><article><h1>An article</h1><p>' + PARA * 4 + 'Use <code>train()</code>.</p>'
        '<pre>def train(x):\n    return x</pre><figure><img src="/diagram.png" alt="training diagram">'
        '<figcaption>The training diagram</figcaption></figure>'
        '<table><tr><th>Name</th><th>Value</th></tr><tr><td>latency</td><td>12</td></tr></table>'
        '<math alttext="x=y">x=y</math><p>Each public appendix describes the measurements.</p></article></main>')


def translations(prompt):
    records = json.loads(prompt.split('\n', 1)[1])
    def translate(row):
        if row['kind'] == 'table':
            return '名称 | 数值\n延迟 | 12'
        return '论文作者说明模型与评测方法、实验条件和公开资料中所列的结果。' + ('`train()`' if 'train()' in row['text'] else '')
    return {'translations':[{'id':row['id'],'zh':translate(row)} for row in records]}


def test_article_structure_and_classification(tmp_path):
    store = AppStore(tmp_path)
    result = daily_blog.prepare_blog(store,tmp_path,ITEM,fetch=lambda _:HTML.encode(),model_call=translations)
    assert result['scope']=='full' and result['status']=='ready' and result['translated']==result['total']
    blocks = {b['kind']:b for b in result['blocks']}
    assert blocks['table']['rows'] == [['Name','Value'],['latency','12']]
    assert blocks['image']['url']=='https://openai.com/diagram.png'
    assert blocks['code']['text']=='def train(x):\n    return x' and 'zh' not in blocks['code']
    assert blocks['formula']['text']=='x=y'
    assert daily_blog.read_blog(store,ITEM['id'],result['version']) == result
    assert daily_blog.extract_blocks('<div class="paywall"></div>'+HTML,ITEM['url']) == []
    assert daily_blog.extract_blocks('<main><h1>Other story</h1><p>'+PARA*3+'</p><p>New.</p></main>',ITEM['url'],expected_title='An article')==[]


def test_deepmind_reads_rich_text_and_figures_without_related_story_cards():
    html = ('<body class="template-blog-page"><nav>Menu</nav><main><h1>An article</h1>'
            '<section><div class="rich-text"><p>First paragraph. ' + PARA*3 + '</p></div></section>'
            '<section><figure><video>Video unsupported.</video><figcaption>Author diagram.</figcaption></figure></section>'
            '<section><div class="rich-text"><p>Second paragraph.</p></div></section>'
            '<section><div class="news-group-section"><article class="card"><h2>Related</h2>'
            '<div class="rich-text"><p>Other article.</p></div></article></div></section></main></body>')
    blocks = daily_blog.extract_blocks(html, 'https://deepmind.google/blog/an-article/', expected_title="An article")
    assert [b["kind"] for b in blocks] == ["heading", "paragraph", "caption", "paragraph"]
    assert blocks[-1]["text"] == "Second paragraph."


def test_resume_translation_and_reuse_unchanged_blocks(tmp_path):
    store=AppStore(tmp_path)
    raw=('<article><h1>An article</h1>'+''.join(f'<p>Section {i}: '+PARA*2+'</p>' for i in range(15))+'</article>')
    calls=[]
    def translate(prompt):
        rows=json.loads(prompt.split('\n',1)[1]);calls.extend(r['text'] for r in rows)
        return {'translations':[{'id':r['id'],'zh':'研究团队在这一段讨论模型评估与实验条件。 '+''.join(c for c in r['text'] if c.isdigit())} for r in rows]}
    first=daily_blog.prepare_blog(store,tmp_path,ITEM,fetch=lambda _:raw.encode(),model_call=translate,max_batches=1)
    assert first['translated']==10 and first['status']=='partial'
    second=daily_blog.prepare_blog(store,tmp_path,ITEM,fetch=lambda _:pytest.fail("unnecessary refetch"),model_call=translate)
    assert second['translated']==16 and second['status']=='ready' and len(calls)==16
    changed=daily_blog.prepare_blog(store,tmp_path,{**ITEM,'summary':'source updated'},fetch=lambda _:raw.replace('Section 3:', 'Edited section 3:').encode(),model_call=translate)
    assert changed['version'] != second['version'] and len(calls)==17
    assert daily_blog.read_blog(store,ITEM['id'],second['version'])['status']=='ready'


def test_excerpt_does_not_upgrade_to_full_even_when_all_translated(tmp_path):
    store=AppStore(tmp_path)
    item={**ITEM,'content':'The original abstract is all the publisher provided.'}
    brief=daily_blog.prepare_blog(store,tmp_path,item,fetch=lambda _:b'<html>Not an article</html>',model_call=translations)
    assert brief['scope']=='excerpt' and brief['status']!='ready' and brief['translated']==brief['total']


def test_historical_article_can_finish_without_replacing_current_version(tmp_path):
    store = AppStore(tmp_path)
    old = daily_blog.prepare_blog(store, tmp_path, ITEM, fetch=lambda _: HTML.encode(), max_batches=0)
    new = daily_blog.prepare_blog(store, tmp_path, {**ITEM,'summary':'edited'}, max_batches=0,
                                  fetch=lambda _: HTML.replace("training diagram","public figure").encode())
    translated = daily_blog.prepare_blog(store, tmp_path, ITEM, version=old['version'],
                                         fetch=lambda _: pytest.fail("historical snapshot must not be refetched"),
                                         model_call=translations)
    assert translated['status'] == 'ready' and translated['version'] == old['version']
    assert daily_blog.read_blog(store, ITEM['id'])['version'] == new['version']


def test_search_recovers_same_official_article_preserving_original_evidence(tmp_path):
    from insight_os.app import daily_sources
    store = AppStore(tmp_path)
    item = {**ITEM, "url": "https://deepmind.google/blog/an-article/", "published_at": "2026-11-23T15:00:00+00:00",
            "source": "Google DeepMind", "content": "Only the RSS teaser."}
    alternate = "https://blog.google/ai/an-article/"
    seen = []
    def fetch(url):
        seen.append(url)
        if url == alternate:
            return ('<meta property="article:published_time" content="2026-11-23">' + HTML).encode()
        raise daily_sources.SourceError("来源读取超时")
    searches = []
    def search(query, **options):
        searches.append(options)
        return {"status": "ok", "results": [{"url": "https://outside.test/repost"}, {"url": alternate}]}
    first = daily_blog.prepare_blog(store, tmp_path, item, fetch=fetch, max_batches=0)
    assert first["scope"] == "excerpt"
    recovered = daily_blog.prepare_blog(store, tmp_path, item, fetch=fetch, search=search, max_batches=0, supplement=True)
    trace = recovered["web_search"]
    assert searches[0]["allowed_domains"] == ("deepmind.google", "blog.google")
    assert trace["status"] == "verified" and trace["url"] == recovered["source_url"] == alternate
    assert trace["previous_chars"] == len("Only the RSS teaser.")
    assert trace["body_chars"] > trace["previous_chars"] and any(trace["excerpt"] in b["text"] for b in recovered["blocks"])
    assert recovered["scope"] == "full" and "https://outside.test/repost" not in seen
    assert daily_blog.verified_search_version(store, item["id"]) == recovered["version"]
    assert daily_blog.read_blog(store, item["id"], first["version"])["scope"] == "excerpt"
    again = daily_blog.prepare_blog(store, tmp_path, item, fetch=fetch, search=search, max_batches=0, supplement=True)
    assert len(searches) == 1 and again == recovered


def test_search_rejects_wrong_article_date_and_never_promotes_snippet(tmp_path):
    from insight_os.app import daily_sources
    store = AppStore(tmp_path)
    item = {**ITEM, "url": "https://deepmind.google/blog/report", "published_at": "2026-11-23T15:00:00+00:00"}
    wrong = "https://blog.google/another-post"
    def fetch(url):
        if url == wrong:
            return ('<meta property="article:published_time" content="2025-11-23">' + HTML).encode()
        raise daily_sources.SourceError("来源读取超时")
    calls = []
    def search(*args, **options):
        calls.append(True)
        return {"status": "ok", "results": [{"url": wrong, "snippet": "Another article’s text"}]}
    first = daily_blog.prepare_blog(store, tmp_path, item, fetch=fetch, search=search, max_batches=0)
    assert first["scope"] == "excerpt" and first["web_search"]["status"] == "unverified"
    assert first["web_search"]["results"][0]["status"] == "标题或发布日期未能核对"
    assert all(b["text"] != "Another article’s text" for b in first["blocks"])
    daily_blog.prepare_blog(store, tmp_path, {**item, "content": "Updated RSS teaser."}, fetch=fetch, search=search, max_batches=0)
    assert calls == [True]


def test_domain_insight_picks_up_newly_verified_blog_before_its_retry(tmp_path):
    from datetime import datetime, time
    from insight_os.app.daily_brief import BEIJING, DailyBrief
    from insight_os.app.daily_insight_clock import InsightClock
    from insight_os.app.daily_insights import prepare_insights
    day = datetime.now(BEIJING).date()
    store = AppStore(tmp_path / "data")
    item = {**ITEM, "published_at": day.isoformat(), "source": "OpenAI News", "content": "Original short abstract."}
    brief = DailyBrief(store, lambda: {}, project_root=tmp_path, clock=lambda: datetime.combine(day, time(8), BEIJING))
    with store.connection(write=True) as db:
        db.execute("INSERT INTO daily_editions VALUES (?, ?)", (day.isoformat(), json.dumps({"boards": {"blogs":{"items": [item]}}})))
    clock = InsightClock(brief)
    def prepare(*args, **opts):
        return daily_blog.prepare_blog(*args, **{**opts, "max_batches": 0}, fetch=lambda _: b"Feed temporarily down")
    def run():
        prepare_insights(store, tmp_path, day, {"blogs": {"items": [item]}}, board="blogs", item_id=item["id"],
                         config={}, blog_prepare=prepare)
    run()
    assert clock.detail(day, "blogs", item["id"])["blog"]["scope"] == "excerpt"
    recovered = daily_blog.prepare_blog(store, tmp_path, item, supplement=True, max_batches=0, fetch=lambda _: HTML.encode(),
                                        search=lambda *a, **k: {"status": "ok", "results":[{"url": item["url"]}]})
    run()
    detail = clock.detail(day, "blogs", item["id"])
    assert detail["blog"]["web_search"]["status"] == "verified"
    assert detail["insight"]["blog_version"] == recovered["version"]
    # Older reports mistook the editor's three sampled citations for the whole stored article.
    with store.connection(write=True) as db:
        legacy = json.loads(db.execute("SELECT payload FROM daily_domain_insights").fetchone()[0])
        legacy.pop("article_structure", None)
        legacy["sources"] = [s for s in legacy["sources"] if s["kind"] != "article_structure"]
        legacy["sections"].insert(0, {"role":"正文采集","heading":"仅见片段","body":"没有取得完整正文。","source_ids":["S1"]})
        legacy["summary"] = legacy["sections"][0]["body"]
        db.execute("UPDATE daily_domain_insights SET payload=?, retry_at=0", (json.dumps(legacy),))
    run()
    result = clock.detail(day, "blogs", item["id"])["insight"]
    assert result["sections"][0]["heading"] == "原文结构"
    assert len(result["sections"]) == len(legacy["sections"])
    # The structure is still available for auditing, but it isn't the article's lead.
    assert result["summary"].startswith("The authors describe their model")
    assert result["summary"] != result["article_structure"]["description"]
    assert result["article_structure"]["block_count"] == len(recovered["blocks"])
    with store.connection() as db:
        saved = json.loads(db.execute("SELECT payload FROM daily_domain_insights").fetchone()[0])
        assert saved["sections"][0]["citations"][0]["source_id"] == "blog-structure"


def test_official_recovery_retries_on_host_connection_and_checks_redirects(monkeypatch):
    import httpx
    from insight_os.app import blog_web_search, daily_sources, runtime
    url = "https://deepmind.google/blog/an-article/"
    mirror = "https://blog.google/articles/report"
    calls = []
    native_client = httpx.Client
    def client(**options):
        proxy = options.pop("proxy", None)
        def respond(req):
            calls.append((str(req.url), proxy))
            if len(calls) == 1:
                raise httpx.ReadTimeout("read timeout")
            if str(req.url) == url:
                return httpx.Response(302, headers={"location": mirror})
            return httpx.Response(200, text=HTML)
        return native_client(transport=httpx.MockTransport(respond), **options)
    monkeypatch.setattr(httpx, "Client", client)
    monkeypatch.setattr(runtime, "host_proxy_environment", lambda: {"HTTPS_PROXY": "http://proxy.test", "NO_PROXY": "blog.google"})
    item = {**ITEM, "url": url, "published_at": "2026-11-23"}
    blocks, trace = blog_web_search.recover(item, None, "原文读取超时", fetch=daily_sources._fetch,
        search=lambda *a, **k: {"status": "ok", "results": [{"url": url}]}, extract=daily_blog.extract_blocks)
    assert trace["status"] == "verified" and blocks
    assert trace["results"][0]["original_fetch_error"] == "来源读取超时"
    assert calls == [(url, None), (url, "http://proxy.test"), (mirror, None)]


def test_native_reader_does_not_guess_for_missing_visual(monkeypatch,tmp_path):
    monkeypatch.setattr(source_assets.source_reader,'validate_public_url', lambda url:(url,'example.test',443,['93.184.216.34']))
    import io
    from PIL import Image
    buf=io.BytesIO(); Image.new('RGB',(160,100),'blue').save(buf,format='PNG')
    monkeypatch.setattr(source_assets.source_reader,'_request',lambda *args:(200,{'content-type':'image/png'},buf.getvalue()))
    def reject(path,asset):
        return {'result':'rejected','reviewer_type':'host_review','asset_id':asset['id'],'reasons':['画面只出现了全站导航。'],
                'file_sha256':asset['sha256'],'source_fingerprint':source_assets.source_fingerprint(asset),
                'model_or_host':'fixture','reviewed_at':'2026-11-24','content_role':'unknown'}
    brief={'page_url':'https://example.test/doc','asset_url':'https://example.test/image.png','purpose':'核对侧栏'}
    result=source_assets.acquire_visual_brief(tmp_path, {}, brief, inspect_image=reject)
    assert result['asset'] is None and '全站导航' in result['reason']
    assert result['attempts'][0]['status']=='rejected'


@pytest.mark.skipif(os.getenv('INSIGHT_TEST_TARGETED_CAPTURE')!='1',reason='requires local Chromium')
def test_live_browser_crops_readme_figure(monkeypatch,tmp_path):
    from PIL import Image
    html = ('<html><title>Example UI</title><body><nav style="height:1600px;">Navigation</nav>'
            '<main><article class="markdown-body"><h1>Plugin manual</h1><p>'+ PARA*3 +
            '</p><figure style="width:320px;height:160px;background:#116688;margin:0">'
            '<figcaption>Editor sidebar demo</figcaption></figure></article></main></body></html>')
    monkeypatch.setattr(source_assets.source_reader,'validate_public_url',lambda u:(u,'example.test',443,['93.184.216.34']))
    monkeypatch.setattr(source_assets,'_fetch_capture_resource',lambda _:(200,{'content-type':'text/html'},html.encode()))
    capture=source_assets.capture_public_page('https://example.test/readme',tmp_path/'evidence.png',lambda:False,
                                               brief={'target':'sidebar demo','purpose':'inspect the sidebar'})
    assert capture['region']['width']==320
    with Image.open(capture['path']) as pixels:
        # Chromium rounds a fractional document-coordinate edge outwards.
        assert pixels.width == 320 and abs(pixels.height - 160) <= 1
        assert pixels.getpixel((10,100))[:3] == (17,102,136)


@pytest.mark.skipif(os.getenv('INSIGHT_TEST_TARGETED_CAPTURE')!='1',reason='requires local Chromium')
def test_browser_crops_named_readme_section_and_its_list(monkeypatch,tmp_path):
    from PIL import Image
    html = ('<title>Project README</title><nav style="height:1200px">Menu</nav>'
            '<article class="markdown-body" style="width:580px"><figure style="height:150px"></figure>'
            '<div class="markdown-heading"><h2>Basic Workflow</h2></div>'
            '<ol style="background:#227766;height:150px"><li>Plan the changes</li><li>Run tests</li></ol>'
            '<h2>Other material</h2><p>'+PARA*3+'</p></article>')
    monkeypatch.setattr(source_assets.source_reader,'validate_public_url',lambda u:(u,'example.test',443,['93.184.216.34']))
    monkeypatch.setattr(source_assets,'_fetch_capture_resource',lambda _:(200,{'content-type':'text/html'},html.encode()))
    capture=source_assets.capture_public_page('https://example.test/readme',tmp_path/'section.png',lambda:False,
                                               brief={'target':'Basic Workflow','target_kind':'section'})
    assert capture['target']=='Basic Workflow' and capture['target_kind']=='section'
    with Image.open(capture['path']) as pixels:
        assert 550 <= pixels.width <= 600 and 175 <= pixels.height <= 240
        assert pixels.getpixel((80,130))[:3] == (34,119,102)


@pytest.mark.skipif(os.getenv('INSIGHT_TEST_TARGETED_CAPTURE')!='1',reason='requires local Chromium')
def test_browser_crops_only_anchored_paper_table(monkeypatch,tmp_path):
    html = ('<title>Research paper</title><main><p>'+PARA*3+'</p>'
            '<figure id="S1.T1" style="width:320px"><figcaption>Table 1. Relative error.</figcaption>'
            '<table><tr><th>Model</th><th>Error</th></tr><tr><td>M1</td><td>2%</td></tr></table></figure></main>')
    monkeypatch.setattr(source_assets.source_reader,'validate_public_url',lambda u:(u,'example.test',443,['93.184.216.34']))
    monkeypatch.setattr(source_assets,'_fetch_capture_resource',lambda _:(200,{'content-type':'text/html'},html.encode()))
    capture=source_assets.capture_public_page('https://example.test/paper#S1.T1',tmp_path/'table.png',lambda:False,
                                               brief={'target':'Table 1','target_kind':'table'})
    assert capture['target_kind']=='table' and capture['region']['width']==320
    assert capture['target']=='Table 1. Relative error.'
