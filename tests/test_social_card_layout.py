"""Behavior checks for the shared offline browser layout (no network/model calls)."""
from io import BytesIO
from pathlib import Path

from bs4 import BeautifulSoup
from PIL import Image
import pytest

from insight_os.app.social_cards import finalize_social_layout, render_layout_pngs


def png():
    out = BytesIO()
    Image.new('RGB', (300, 180), '#4578ac').save(out, format='PNG')
    return out.getvalue()


def test_rich_layout_continues_without_lost_text_and_exports_same_pages(tmp_path):
    long = '可核对的中文，强调内容。' * 240
    html = '<h2>机制与边界</h2><p>起点<strong>重点</strong><a href="https://example.com">[S1]</a></p>'
    html += '<ol start="3"><li>' + long + '</li><li>后续步骤</li></ol>'
    html += '<table><thead><tr><th>维度</th><th>说明</th></tr></thead><tbody><tr><td>机制</td><td>' + long + '</td></tr></tbody></table>'
    html += '<p>图片之前</p><img src="/api/assets/a.png" alt="图示"><p>图片之后</p>'
    layout = finalize_social_layout('中文产品洞察', html, asset_resolver=lambda src: png())
    soup = BeautifulSoup(layout.document, 'html.parser')
    contents = soup.select('.card-content')
    text = ''.join(node.get_text() for node in contents)
    assert text.count('可核对的中文，强调内容。') == 480
    assert text.index('图片之前') < text.index('图片之后')
    assert soup.select('strong') and soup.select('table th') and soup.select('ol[start="3"]')
    assert len(soup.select('img')) == 1 and soup.img['src'].startswith('data:image/png;base64,')
    assert not soup.select('script')
    assert len(contents) == layout.page_count > 3
    files = render_layout_pngs(layout, tmp_path)
    assert len(files) == layout.page_count
    assert all(Image.open(tmp_path / name).size == (1080, 1440) for name in files)


def test_marker_is_shared_by_preview_and_png_but_only_exact_hr():
    for boundary, included in [('<hr id="publication-scope">', False), ('<p id="publication-scope">正文</p>', True), ('', True)]:
        layout = finalize_social_layout('标题', '<h2>正文</h2><p>保留</p>' + boundary + '<h2>来源</h2><p>附录时间戳</p>')
        assert ('附录时间戳' in layout.document) is included


@pytest.mark.parametrize('src', ['https://evil.example/track.png', 'file:///etc/passwd', '../secret.png', 'data:image/svg+xml;base64,PHN2Zz4='])
def test_unregistered_resources_are_rejected_before_browser(src):
    with pytest.raises(ValueError, match='入库|素材'):
        finalize_social_layout('标题', f'<img src="{src}">')


def test_cache_uses_asset_bytes_and_removes_active_content():
    raw = '<script>fetch("https://evil.example")</script><p onclick="alert(1)">安全正文</p><img src="/api/assets/a.png">'
    first = finalize_social_layout('标题', raw, asset_resolver=lambda src: png())
    second = finalize_social_layout('标题', raw, asset_resolver=lambda src: png())
    assert first is second
    assert 'fetch(' not in first.document and 'onclick' not in first.document
    image = BytesIO(); Image.new('RGB', (10, 10), 'red').save(image, format='PNG')
    assert finalize_social_layout('标题', raw, asset_resolver=lambda src: image.getvalue()).fingerprint != first.fingerprint


def test_browser_denies_external_and_file_requests():
    from insight_os.app.social_cards import _browser_page
    with _browser_page() as (page, _):
        failures = []
        page.on('requestfailed', lambda request: failures.append(request.url))
        page.set_content('<p>只读的本地测试</p>')
        for url in ['https://example.invalid/private', 'http://127.0.0.1:1/private', 'file:///etc/passwd']:
            result = page.evaluate("url => fetch(url).then(() => 'unexpected').catch(() => 'blocked')", url)
            assert result == 'blocked'
        assert 'https://example.invalid/private' in failures
        assert 'http://127.0.0.1:1/private' in failures


def test_limits_and_missing_asset_fail_explicitly():
    with pytest.raises(ValueError, match='100000'):
        finalize_social_layout('标题', '中' * 100001)
    with pytest.raises(ValueError, match='标题过长'):
        finalize_social_layout('标题' * 200, '<p>内容</p>')
    with pytest.raises(ValueError, match='缺失|校验失败'):
        finalize_social_layout('标题', '<img src="/api/assets/missing.png">', asset_resolver=lambda _: (_ for _ in ()).throw(KeyError()))


def test_missing_browser_error_is_actionable(monkeypatch):
    from insight_os.app.social_cards import _browser_page
    from playwright.sync_api import BrowserType, Error
    def fail(*args, **kwargs):
        raise Error('Executable missing /private/sensitive/path')
    monkeypatch.setattr(BrowserType, 'launch', fail)
    with pytest.raises(ValueError, match='playwright install chromium') as exc:
        with _browser_page():
            pytest.fail('must not fall back to another renderer')
    assert '/private/sensitive' not in str(exc.value)


def test_long_heading_and_merged_table_fail_without_clipping():
    # Ordinary long headings are continued without losing any character.
    heading = '中文长标题' * 100
    layout = finalize_social_layout('标题', '<h2>' + heading + '</h2><p>结束正文</p>')
    soup = BeautifulSoup(layout.document, 'html.parser')
    assert ''.join(e.get_text() for e in soup.select('.card-content h2')) == heading
    # Cross-row merges cannot safely retain their meaning across isolated cards.
    with pytest.raises(ValueError, match='跨行合并'):
        finalize_social_layout('标题', '<table><tr><td rowspan="2">合并维度</td><td>' + '长内容' * 1000 + '</td></tr><tr><td>末行</td></tr></table>')


def test_intact_rowspan_table_moves_to_fresh_card_after_long_paragraph():
    table = '<table><tr><td rowspan="2">共同维度</td><td>第一行</td></tr><tr><td>第二行</td></tr></table>'
    assert finalize_social_layout('标题', table).page_count == 1
    body = '<p>' + ('前置内容<br>' * 18) + '</p>' + table
    layout = finalize_social_layout('标题', body)
    soup = BeautifulSoup(layout.document, 'html.parser')
    cards = soup.select('.card-content')
    assert len(cards) == 2
    assert cards[0].get_text() == '前置内容' * 18
    assert not cards[0].select('table')
    tables = cards[1].select('table')
    assert len(tables) == 1
    assert [row.get_text() for row in tables[0].select('tr')] == ['共同维度第一行', '第二行']
    assert tables[0].select_one('td[rowspan="2"]').get_text() == '共同维度'
