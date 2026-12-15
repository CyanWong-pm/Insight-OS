"""Offline public-reader extraction contracts; no source or model requests."""
from __future__ import annotations

import json

import pytest

from insight_os.app import source_reader
from insight_os.app.quotations import source_passages


def read(monkeypatch, html, *, kind='homepage', content_type='text/html'):
    calls = []
    monkeypatch.setattr(source_reader, 'validate_public_url', lambda u, **kw: (u, 'example.com', 443, ['93.184.216.34']))
    def request(*args):
        calls.append(args)
        return 200, {'content-type': content_type}, html.encode()
    monkeypatch.setattr(source_reader, '_request', request)
    page = source_reader.fetch_page('https://example.com/', kind=kind)
    assert len(calls) == 1
    return page


def test_article_excludes_sidebars_cookies_and_comments(monkeypatch):
    paragraphs = ''.join(f'<p>Research finding {i}: the product lets teams compare saved workflow results and inspect original documents before exporting a report.</p>' for i in range(7))
    page = read(monkeypatch, '<title>Research</title><body><aside>Sidebar noise subscribe today</aside><div id="cookie-banner">Cookie settings accept everything</div><div class="article-body"><h1>Workflow research</h1>' + paragraphs + '</div><div id="comments"><p>Comment spam buy now</p></div></body>')
    assert 'Research finding 6' in page.excerpt
    assert all(noise not in page.excerpt for noise in ('Sidebar noise', 'Cookie settings', 'Comment spam'))
    assert page.extraction['method'] == 'trafilatura'


def test_short_pricing_table_and_safe_links_survive(monkeypatch):
    page = read(monkeypatch, '<title>Plans</title><nav>Sign in</nav><main><h1>Plans</h1><table><tr><th>Plan</th><th>Monthly</th></tr><tr><td>Starter</td><td>$9</td></tr><tr><td>Team</td><td>$29</td></tr></table><p>Includes 3 projects.</p><a href="/docs">Documentation</a></main>', kind='pricing')
    assert all(text in page.excerpt for text in ('Starter', '$9', 'Team', '$29', '3 projects', 'Documentation'))
    assert page.links == ['https://example.com/docs']
    assert page.extraction['method'] in {'trafilatura', 'visible_text_fallback'}


def test_metadata_images_are_bounded_unverified_candidates(monkeypatch):
    structured = {'@context':'https://schema.org', '@type':'SoftwareApplication', 'name':'Actual Product', 'description':'Structured description only', 'image':{'@type':'ImageObject', 'url':'/ui.png'}, 'offers':{'@type':'Offer','price':'19','priceCurrency':'USD'}, 'secret':'never persist me'}
    page = read(monkeypatch, '<meta property="og:title" content="OG product"><meta property="og:image" content="/social.png"><script type="application/ld+json">' + json.dumps(structured) + '</script><script>execute_secret()</script><main><h1>Product</h1><p>' + ('Public visible workflow details. ' * 9) + '</p></main>')
    assert page.metadata['opengraph']['og:title'] == 'OG product'
    assert page.metadata['jsonld'][0]['offers']['price'] == '19'
    assert 'secret' not in json.dumps(page.metadata)
    assert 'Structured description only' not in page.excerpt
    assert {image['url'] for image in page.images} == {'https://example.com/ui.png', 'https://example.com/social.png'}
    assert all(image['verification_status'] == 'unverified_candidate' and image['page_url'] == page.url for image in page.images)
    assert 'execute_secret' not in page.excerpt


def test_sensitive_and_nonpublic_extracted_urls_are_discarded(monkeypatch):
    unsafe = ['https://example.com/ui.png?api_key=secret', 'http://127.0.0.1/a', 'http://[::1]/a', 'https://user:pass@example.com/a', 'file:///etc/passwd', 'https://example.com:8080/a', 'https://host.internal/a', 'javascript:alert(1)']
    html = ''.join(f'<a href="{url}">link</a><img src="{url}"><meta property="og:image" content="{url}">' for url in unsafe)
    page = read(monkeypatch, '<main><p>' + ('Visible product specifications. ' * 9) + '</p>' + html + '</main>')
    assert page.links == [] and page.images == []
    assert 'secret' not in json.dumps(page.metadata)


def test_parser_failure_uses_visible_text_not_embedded_metadata(monkeypatch):
    import extruct
    import trafilatura
    def broken(*args, **kwargs):
        raise ValueError('controlled parser failure')
    monkeypatch.setattr(trafilatura, 'extract', broken)
    monkeypatch.setattr(extruct, 'extract', broken)
    page = read(monkeypatch, '<title>Product</title><script type="application/ld+json">{"description":"invented facts"}</script><main><h1>Visible product</h1><p>' + ('Visible workflow includes exports and review. ' * 5) + '</p></main>')
    assert 'Visible workflow' in page.excerpt and 'invented facts' not in page.excerpt
    assert page.extraction['method'] == 'visible_text_fallback'
    assert page.extraction['warnings'] == ['metadata_parser_failed', 'body_parser_failed']


def test_text_plain_preserves_literal_comparisons_and_quote_text(monkeypatch):
    original = 'Product constraints\nPrice < $20 for teams & exports > 5 per day.\n' + ('Use the saved source text to review exact product claims.\n' * 3)
    page = read(monkeypatch, original, content_type='text/plain; charset=utf-8')
    assert page.excerpt == original.strip()
    assert page.extraction['method'] == 'plain_text'
    assert all(passage['text'] in page.excerpt for passage in source_passages('S1', page.excerpt))


def test_metadata_size_and_image_count_are_bounded(monkeypatch):
    html = '<meta property="og:description" content="' + ('x' * 5000) + '">' + ''.join(f'<img src="/image-{i}.png" alt="screenshot">' for i in range(100))
    html += '<script type="application/ld+json">' + json.dumps({'@type':'Product','name':'x'*70000}) + '</script>'
    page = read(monkeypatch, html + '<main><p>' + ('Readable public facts. ' * 10) + '</p></main>')
    assert len(page.images) <= 6
    assert len(json.dumps(page.metadata)) < 20000
    assert len(page.metadata.get('opengraph', {}).get('og:description', '')) <= 2000


def test_old_readpage_dict_remains_compatible():
    old = {'url':'https://example.com/', 'title':'Title', 'excerpt':'Excerpt', 'fetched_at':'2026-11-17T00:00:00Z'}
    page = source_reader.ReadPage(**old)
    assert page.metadata == {} and page.extraction == {}
    assert source_reader.ReadPage(**page.to_dict()).to_dict() == page.to_dict()


def test_short_homepage_product_cards_without_main_are_readable(monkeypatch):
    page = read(monkeypatch, '<title>Product cards</title><body><div><h1>Team workflow</h1><ul><li>Compare 3 saved projects</li><li>Export Markdown reports</li><li>Starter $9 monthly</li></ul></div></body>')
    assert 'Starter $9 monthly' in page.excerpt
    assert 'Compare 3 saved projects' in page.excerpt
    assert page.extraction['method'] == 'visible_text_fallback'


def test_empty_script_shell_is_not_mistaken_for_body_evidence(monkeypatch):
    with pytest.raises(source_reader.SourceReadError, match='正文不足'):
        read(monkeypatch, '<title>Product</title><script type="application/ld+json">{"@type":"Product","description":"' + ('Structured only. ' * 40) + '"}</script><main></main>')


def test_oversized_text_reports_truncation_without_changing_quote_contract(monkeypatch):
    original = 'Product usage constraints and boundary conditions.\n' * 400
    page = read(monkeypatch, original, content_type='text/plain')
    assert page.truncated and len(page.excerpt) == 14000
    assert all(p['text'] in page.excerpt for p in source_passages('S1', page.excerpt))


@pytest.mark.parametrize(('html', 'kind', 'expected'), [
    ('<body><div><h1>ReviewLab</h1><h2>Team plans</h2><div><strong>Starter $9 / month</strong></div><div><strong>Pro $29 / month</strong></div></div></body>', 'homepage', ('Starter $9 / month', 'Pro $29 / month')),
    ('<main><h1>Plans</h1><table><tr><td>Free</td><td>$0</td></tr><tr><td>Pro</td><td>$9/mo</td></tr></table></main>', 'pricing', ('Free', '$0', 'Pro', '$9/mo')),
])
def test_complete_short_price_cards_survive_reader_boundary(monkeypatch, html, kind, expected):
    page = read(monkeypatch, html, kind=kind)
    assert all(text in page.excerpt for text in expected)
    assert page.extraction['method'] == 'visible_text_fallback'
    assert all(p['text'] in page.excerpt for p in source_passages('S1', page.excerpt))


@pytest.mark.parametrize('html', [
    '<main><h1>Plans</h1><p>Loading...</p></main>',
    '<main><h1>Plans</h1><div><strong>Pro $9</strong></div></main>',
    '<main><div><h1>Plans</h1><div><strong>Pro $9</strong></div></div></main>',
    '<h1>Plans</h1><script type="application/ld+json">{"offers":[{"name":"Free","price":"$0"},{"name":"Pro","price":"$9"}]}</script>',
])
def test_short_shells_and_single_price_do_not_bypass_minimum(monkeypatch, html):
    with pytest.raises(source_reader.SourceReadError, match='正文不足'):
        read(monkeypatch, html, kind='pricing')
