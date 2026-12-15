"""Offline extraction from an already bounded public response.

Metadata is page-authored, unverified data, never body evidence. URL filtering
here is lexical only: DNS validation remains mandatory at the transport boundary.
Neither parser is allowed to fetch a page or dereference a JSON-LD context.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit

import extruct
import trafilatura
from bs4 import BeautifulSoup


@dataclass
class ExtractedPage:
    excerpt: str
    links: list[str] = field(default_factory=list)
    images: list[dict] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    extraction: dict = field(default_factory=dict)
    minimum_length: int = 120


def candidate_url(value: object, page_url: str) -> str:
    """Bound untrusted references without DNS or extra requests."""
    if not isinstance(value, str) or len(value) > 2048 or re.search(r'[\x00-\x20\x7f\\]', value):
        return ''
    try:
        parts = urlsplit(urljoin(page_url, value))
        host = (parts.hostname or '').rstrip('.').encode('idna').decode('ascii').lower()
        if (parts.scheme.lower() not in {'http', 'https'} or not host or parts.username or parts.password
                or parts.port not in {None, 80, 443} or '.' not in host and ':' not in host
                or host == 'localhost' or host.endswith(('.local', '.internal', '.localhost'))):
            return ''
        if any(re.search(r'(?:token|secret|password|api.?key|authorization|signature|credential)', key, re.I)
               for key, _ in parse_qsl(parts.query)):
            return ''
        try:
            if not ipaddress.ip_address(host).is_global:
                return ''
        except ValueError:
            # Alternative numeric forms can be interpreted as loopback by URL
            # consumers. Candidate extraction never needs to retain them.
            if re.fullmatch(r'[0-9.]+|0x[0-9a-f]+', host, re.I):
                return ''
        return urlunsplit(parts._replace(fragment=''))
    except (ValueError, UnicodeError):
        return ''


def _text(value: object, limit: int = 2000) -> str:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ''
    return re.sub(r'\s+', ' ', BeautifulSoup(str(value)[:limit * 2], 'html.parser').get_text(' ', strip=True))[:limit]


def is_public_video_player(value):
    parts = urlsplit(value)
    return (parts.hostname in {'www.youtube.com','youtube.com','www.youtube-nocookie.com','youtube-nocookie.com'}
            and (parts.path.startswith(('/embed/','/shorts/')) or parts.path == '/watch')
            or parts.hostname == 'youtu.be' and bool(parts.path.strip('/'))
            or parts.hostname == 'player.vimeo.com' and parts.path.startswith('/video/')
            or parts.hostname == 'vimeo.com' and parts.path.strip('/').isdigit())


def discover_official_media(html_or_soup, page_url):
    """Read the publisher's image and video declarations without fetching any bytes."""
    soup = html_or_soup if isinstance(html_or_soup, BeautifulSoup) else BeautifulSoup(html_or_soup, 'html.parser')
    result = []
    seen = set()

    def add(kind, value, label, via):
        if not value or not isinstance(value, str) or value.startswith('#'):
            return
        url = candidate_url(value.strip(), page_url)
        if not url or (kind, url) in seen or sum(row['kind'] == kind for row in result) >= 12:
            return
        label = ' '.join(str(label or '').split())[:240]
        if kind == 'image' and re.search(r'(?:favicon|shields\.io|avatar|(?:[/_. -])(?:badges?|logos?|icons?)(?:[/_. -]|$))', url+' '+label, re.I):
            return
        seen.add((kind, url))
        result.append({'kind':kind, 'url':url, 'page_url':page_url, 'label':label, 'discovered_via':via})

    for el in soup.select('video, iframe[src], a[href]')[:400]:
        label = el.get('aria-label') or el.get('title') or el.get_text(' ', strip=True)
        if el.name == 'video':
            for src in [el.get('src'), *(s.get('src') for s in el.select('source[src]'))]:
                add('video', src, label, 'html_video')
            add('image', el.get('poster'), label, 'video_poster')
        else:
            src = el.get('src') or el.get('href') or ''
            parts = urlsplit(candidate_url(src, page_url))
            if parts.path.lower().endswith(('.mp4', '.webm', '.ogv', '.m4v')):
                add('video', src, label, 'video_link')
            elif is_public_video_player(parts.geturl()):
                add('embed', src, label, 'video_embed' if el.name == 'iframe' else 'video_link')
    images = soup.select('article img, main img, [role=main] img') + soup.select('img')
    for img in images[:320]:
        if img.find_parent(['nav','footer','aside']) or img.find_parent(attrs={'role':re.compile('^(?:banner|navigation)$')}) or (
                img.find_parent('header') and not img.find_parent(['article','main'])):
            continue
        label = img.get('alt') or img.get('aria-label') or img.get('title') or ''
        fig = img.find_parent('figure')
        if fig and fig.find('figcaption'):
            label = fig.find('figcaption').get_text(' ', strip=True) or label
        via = 'article_figure' if fig or img.find_parent(class_='markdown-body') else 'homepage_image'
        # Lazy galleries often use an empty placeholder src and a real data-src/srcset.
        src = img.get('data-canonical-src')
        srcset = img.get('data-srcset') or img.get('srcset') or ''
        picture = img.find_parent('picture')
        if picture and not srcset:
            source = picture.find('source', srcset=True)
            srcset = source.get('srcset') if source else ''
        if not src and srcset:
            choices = [part.strip().split() for part in srcset.split(',') if part.strip()]
            ranked = []
            for choice in choices:
                if candidate_url(choice[0],page_url):
                    rank = re.fullmatch(r'([\d.]+)[wx]',choice[1]) if len(choice)>1 else None
                    if rank:
                        try:
                            ranked.append((float(rank[1]),choice[0]))
                        except ValueError:
                            continue
                    else:
                        ranked.append((0,choice[0]))
            if ranked:
                src = max(ranked,key=lambda item:item[0])[1]
        add('image', src or img.get('data-src') or img.get('src'), label, via)
    for el in soup.select('main [style*="url("],article [style*="url("],[data-bg],[data-background-image]')[:80]:
        background = re.search(r'''background(?:-image)?\s*:[^;]*?url\(\s*["']?([^"')]+)''',el.get('style',''),re.I)
        source = el.get('data-background-image') or el.get('data-bg') or (background[1].strip() if background else '')
        add('image',source,el.get('aria-label') or el.get('title'),'homepage_background')
    for meta in soup.select('meta[property="og:image"], meta[property="og:video"], meta[property="og:video:url"]'):
        kind = 'image' if meta['property'] == 'og:image' else 'video'
        if kind == 'video' and is_public_video_player(candidate_url(meta.get('content'),page_url)):
            kind = 'embed'
        add(kind, meta.get('content'), '', 'opengraph')
    return result


def _metadata(soup: BeautifulSoup, url: str, warnings: list[str]) -> dict:
    # Only these two data-only syntaxes are needed. Do not pass arbitrary scripts
    # or RDFa to parsers; bound JSON input before parsing, not just after it.
    fragments = [str(tag) for tag in soup.find_all('meta', limit=100)]
    size = 0
    for tag in soup.find_all('script', attrs={'type': re.compile(r'^application/ld\+json$', re.I)}, limit=12):
        raw = str(tag)
        if len(raw) > 65536 or size + len(raw) > 131072:
            warnings.append('structured_metadata_input_limited')
            continue
        fragments.append(raw)
        size += len(raw)
    try:
        raw = extruct.extract(''.join(fragments), base_url=url,
                              syntaxes=['json-ld', 'opengraph'], errors='ignore')
    except Exception:
        warnings.append('metadata_parser_failed')
        return {}
    result: dict = {'opengraph': {}, 'jsonld': []}
    og_fields = {'og:title', 'og:description', 'og:type', 'og:site_name', 'og:url', 'og:image', 'og:image:url', 'og:image:secure_url'}
    for record in raw.get('opengraph', [])[:12]:
        for key, value in record.get('properties', [])[:100]:
            if key in og_fields:
                cleaned = candidate_url(value, url) if key == 'og:url' or key.startswith('og:image') else _text(value)
                if cleaned:
                    result['opengraph'].setdefault(key, cleaned)
    fields = {'@type', 'name', 'headline', 'datePublished', 'description', 'url', 'image', 'logo', 'screenshot', 'contentUrl', 'offers', 'price', 'priceCurrency', 'availability', 'applicationCategory', 'operatingSystem', '@graph'}
    url_fields = {'url', 'contentUrl', 'availability'}
    image_fields = {'image', 'logo', 'screenshot'}
    budget = [120, 12000]
    def clean(value, depth=0, key=''):
        if depth > 5 or budget[0] <= 0 or budget[1] <= 0:
            return None
        budget[0] -= 1
        if isinstance(value, dict):
            output = {}
            for name, item in list(value.items())[:100]:
                if name in fields:
                    child = clean(item, depth + 1, name)
                    if child is not None and child != '':
                        output[name] = child
            return output or None
        if isinstance(value, list):
            return [item for child in value[:12] if (item := clean(child, depth + 1, key)) is not None]
        cleaned = candidate_url(value, url) if key in url_fields | image_fields else _text(value)
        if not cleaned:
            return None
        cleaned = cleaned[:budget[1]]
        budget[1] -= len(cleaned)
        return cleaned
    for record in raw.get('json-ld', [])[:12]:
        value = clean(record)
        if value:
            result['jsonld'].append(value)
    return result


def extract_page(text: str, url: str, *, kind: str, content_type: str,
                 soup: BeautifulSoup | None = None) -> ExtractedPage:
    if content_type.startswith('text/plain'):
        return ExtractedPage(text.strip(), extraction={'method': 'plain_text', 'warnings': []})
    soup = soup if soup is not None else BeautifulSoup(text, 'html.parser')
    warnings: list[str] = []
    metadata = _metadata(soup, url, warnings)
    if kind == 'discovery_event':
        # The publishing date of this page, never the crawl time, update time
        # or dates on related cards. Preserve the publisher's original precision.
        publication = soup.select_one('head meta[property="article:published_time"], head meta[itemprop="datePublished"]')
        if publication:
            metadata['published_at'] = str(publication.get('content', ''))[:80]
        elif len(soup.select('article')) == 1:
            article = soup.select_one('article')
            times = article.select('header time[datetime], time[itemprop="datePublished"][datetime], time[pubdate][datetime]')
            if len(times) == 1:
                metadata['published_at'] = str(times[0].get('datetime', ''))[:80]
    media = discover_official_media(soup, url)
    if media:
        metadata['visual_media'] = media
    if urlsplit(url).hostname == 'github.com':
        # GitHub's navigation commonly precedes the README by 100+ anchors.
        # Keep maintainer-authored links separate from platform navigation.
        repo_links = [candidate_url(a['href'], url) for a in soup.select(
            'article.markdown-body a[href], #readme a[href], a.Link--primary[rel~="nofollow"][href]'
        )]
        metadata['repository_links'] = list(dict.fromkeys(u for u in repo_links if u))[:100]
    images: list[dict] = []
    links: list[str] = []
    def image(value: object, origin: str, alt: object = '') -> None:
        target = candidate_url(value, url)
        if target and len(images) < 6 and all(row['url'] != target for row in images):
            images.append({'url': target, 'page_url': url, 'alt': _text(alt, 500),
                           'discovered_via': origin, 'verification_status': 'unverified_candidate'})
    for tag in soup.select("article.markdown-body img, #readme img, article figure img, main figure img"):
        src = tag.get('data-canonical-src') or tag.get('data-src') or tag.get('src')
        alt = str(tag.get('alt') or '')
        if not re.search(r'badge|shields\.io|avatar|favicon|logo|img\.shields', f'{src} {alt}', re.I):
            image(src, 'article_figure', alt)
    for key, value in metadata.get('opengraph', {}).items():
        if key.startswith('og:image'):
            image(value, 'opengraph')
    def find_images(value: object, is_image: bool = False, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(value, list):
            for item in value:
                find_images(item, is_image, depth + 1)
        elif isinstance(value, dict):
            for key, item in value.items():
                if key in {'image', 'logo', 'screenshot'}:
                    find_images(item, True, depth + 1)
                elif is_image and key in {'url', 'contentUrl'}:
                    image(item, 'jsonld')
                elif isinstance(item, (list, dict)):
                    find_images(item, False, depth + 1)
        elif is_image:
            image(value, 'jsonld')
    find_images(metadata.get('jsonld', []))
    for tag in soup.find_all('img', limit=200):
        image(tag.get('src') or tag.get('data-src'), 'html_img', tag.get('alt', ''))
    for tag in soup.find_all('a', href=True):
        target = candidate_url(tag['href'], url)
        if target and target not in links:
            links.append(target)
        if len(links) >= 200:
            break
    for tag in soup(['script', 'style', 'noscript', 'svg', 'nav', 'footer', 'header', 'form', 'iframe', 'template', 'aside']):
        tag.decompose()
    # Remove explicit ancillary widgets before both parsers and fallback.
    for tag in list(soup.find_all(attrs={'id': re.compile(r'^(?:cookie[-_]?banner|cookie[-_]?consent|comments?|disqus_thread)$', re.I)})):
        tag.decompose()
    semantic_root = soup.find('main') or soup.find('article')
    root = semantic_root or soup.body or soup
    visible = '\n'.join(re.sub(r'\s+', ' ', line).strip() for line in root.get_text('\n', strip=True).splitlines() if line.strip())
    try:
        extracted = trafilatura.extract(str(soup), url=url, include_comments=False,
                                         include_tables=True, include_links=False,
                                         favor_recall=True, output_format='txt') or ''
    except Exception:
        warnings.append('body_parser_failed')
        extracted = ''
    # Article heuristics can discard short marketing cards or table cells. For
    # explicit main/article roots and pricing pages prefer the actual visible
    # copy when substantive lines were lost. Never add metadata into evidence.
    short_product = kind in {'homepage', 'product'} and root.find(['h1', 'h2']) is not None and root.find(['p', 'li', 'td']) is not None
    # Complete named plan/price pairs are substantive even when their entire
    # table is shorter than a prose-length floor. Count distinct visible blocks
    # after removing scripts; wrapper/strong duplicates count only once.
    price_cards: set[str] = set()
    if (kind in {'homepage', 'product', 'pricing'} and len(visible) < 120
            and root.find(['h1', 'h2']) is not None):
        price_pattern = re.compile(r'(?:[$€£¥￥]\s*\d+(?:[.,]\d+)*|\d+(?:[.,]\d+)*\s*(?:USD|EUR|GBP|CNY|RMB)\b)', re.I)
        blocks = []
        for tag in root.find_all(['tr', 'div', 'strong', 'p', 'li', 'section'], limit=100):
            label = tag.get_text(' ', strip=True)
            prices = list(price_pattern.finditer(label))
            if len(prices) == 1 and re.search(r'[^\W\d_]{2,}', label[:prices[0].start()], re.UNICODE):
                blocks.append((tag, re.sub(r'\s+', ' ', label)))
        for tag, label in blocks:
            if not any(any(parent is tag for parent in child.parents) for child, _ in blocks if child is not tag):
                price_cards.add(label)
    complete_price_cards = len(price_cards) >= 2
    missing = any(line not in extracted for line in visible.splitlines() if len(line) >= 2)
    use_fallback = (not extracted.strip() or len(extracted.strip()) < 120
                    or (missing and (kind == 'pricing' or semantic_root is not None and len(visible) <= 4000)))
    excerpt = visible if use_fallback else extracted.strip()
    minimum_length = 40 if semantic_root is not None or kind == 'pricing' or short_product else 120
    if complete_price_cards:
        minimum_length = 1  # Content completeness replaces the prose-length gate.
    return ExtractedPage(excerpt, links, images, metadata,
                         {'method': 'visible_text_fallback' if use_fallback else 'trafilatura',
                          'warnings': list(dict.fromkeys(warnings)), 'metadata_status': 'unverified_page_authored'},
                         minimum_length)
