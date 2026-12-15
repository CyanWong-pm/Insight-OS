"""Public source pixels, registered PNGs, and hash-bound actual image reviews."""
from __future__ import annotations
import copy
import hashlib
import io
import json
import math
import re
from pathlib import Path
import tempfile
from datetime import datetime, timezone
from urllib.parse import urljoin
from uuid import uuid4
from PIL import Image
from . import source_reader


def _origin_spec(asset):
    info = {k: asset.get(k) for k in ('origin_page_url','origin_asset_url','source_refs')}
    if asset.get('capture_intent'):
        info['capture_intent'] = asset['capture_intent']
    return info


def source_fingerprint(asset):
    info = _origin_spec(asset)
    capture = asset.get('capture') or {}
    if capture.get('target_kind') == 'video_frame':
        info['video_frame'] = {k:capture.get(k) for k in ('video_url','timestamp_seconds','duration_seconds')}
    return hashlib.sha256(json.dumps(info, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def atomic_write(path, payload):
    path = Path(path)
    if path.is_symlink(): raise ValueError('Symbolic link destination rejected')
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(payload); temporary = Path(handle.name)
    temporary.replace(path)


def register_source_png(payload, data_dir, spec):
    if len(payload) > 8_000_000: raise ValueError('Image exceeds 8 MB')
    with Image.open(io.BytesIO(payload)) as image:
        if image.format not in {'PNG','JPEG','WEBP'}: raise ValueError('Unsupported raster image')
        if image.width * image.height > 25_000_000: raise ValueError('Decoded image exceeds pixel budget')
        image.load(); width, height = image.size
        buffer = io.BytesIO(); image.convert('RGBA' if 'A' in image.getbands() else 'RGB').save(buffer, format='PNG')
    png = buffer.getvalue()
    provenance = json.dumps(spec, ensure_ascii=False, sort_keys=True).encode()
    filename = 'a_' + hashlib.sha256(png + provenance).hexdigest() + '.png'
    root = Path(data_dir).resolve(); assets = (root / 'assets').resolve()
    if not assets.is_relative_to(root): raise ValueError('Assets must stay in data directory')
    value = {'filename':filename,'url':'/api/assets/'+filename,'sha256':hashlib.sha256(png).hexdigest(),'width':width,'height':height,'spec':spec}
    atomic_write(assets / filename, png)
    atomic_write(assets / filename.replace('.png','.json'), json.dumps(value,ensure_ascii=False).encode())
    return value


def inspect_from_manifest(data_dir):
    """Read reviews produced after a host actually inspected these exact pixels.

    Missing or stale reviews never promote downloaded images. No text model is
    invoked by this capability. Manifest writes belong to the actual reviewer.
    """
    root = Path(data_dir).resolve()
    manifest = root / 'cache/product-insight/image-reviews.json'
    def inspect(path, asset):
        path = Path(path)
        if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file(): return None
        if manifest.is_symlink() or not manifest.resolve().is_relative_to(root) or not manifest.is_file(): return None
        payload = json.loads(manifest.read_text())
        if payload.get('schema_version') != 1: return None
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        for review in payload.get('reviews',[]):
            if (review.get('reviewer_type') == 'host_review' and review.get('asset_id') == asset['id']
                and review.get('file_sha256') == digest and review.get('source_fingerprint') == source_fingerprint(asset)
                and review.get('model_or_host') and review.get('reviewed_at') and review.get('reasons')):
                return copy.deepcopy(review)
        return None
    return inspect


def _gap(question, reason, kind='media'):
    return {'id':'G'+uuid4().hex[:12], 'question':question, 'reason':reason,
            'reason_code':'capability_unavailable' if kind=='capability' else 'media_unavailable',
            'kind':kind,'source_refs':[],'blocking':False}


def _picture_reason(exc):
    text = str(exc)
    if 'video_frames_unavailable' in text:
        return '已定位官方视频，播放器未能解码指定时间点的画面。'
    if 'access verification' in text:
        return '页面要求访问验证，未取得可用画面。'
    if 'screenshots budget exhausted' in text:
        return '本轮页面截图次数已用完。'
    if 'Page.goto:' in text:
        return '浏览器未收到来源页面的有效响应。'
    if 'screenshot:' in text or 'scroll_into_view' in text:
        return '已定位目标，浏览器未完成画面绘制。'
    if 'net::' in text or 'Timeout' in text or 'timed out' in text:
        return '公开页面或图片未能加载。'
    return text.split('Call log:')[0].strip()[:350] or '来源素材读取失败。'


def acquire_source_assets(*, snapshot, plan, data_dir, budget, budget_used, checkpoint, cancelled,
                          capture_page=None, inspect_image=None, allow_diagrams=False):
    assets=[]; gaps=[]
    # Pipeline passes its durable ledger; standalone callers receive identical
    # reservation semantics through their checkpoint callback.
    from .product_insight_pipeline import BudgetLedger, BudgetExhausted
    ledger = budget.get('_ledger')
    if ledger is None:
        ledger = BudgetLedger({'budget_used':budget_used}, Path(data_dir)/'cache/product-insight/media', checkpoint, budget)
    used=ledger.state['budget_used']
    def cache_key(asset):
        return (json.dumps(_origin_spec(asset),sort_keys=True), '' if asset.get('origin_asset_url') else asset.get('purpose',''))
    cached_assets={cache_key(a):a for a in ledger.state.get('assets',[]) if a.get('filename')}
    existing = {a.get('origin_asset_url'):a for a in snapshot.get('asset_candidates',[]) if a.get('origin_asset_url')}
    sources={s['id']:s for s in snapshot.get('sources',[])}
    for task in plan.get('visual_tasks',[]):
        # Adoption is server-owned. Candidate IDs emitted by a model are not
        # proof of acquisition, successful inspection, or budget availability.
        task['asset_ids']=[]
        task['status']='planned'
        if cancelled(): break
        if task.get('kind') in {'none','editorial_diagram'}:
            task['status']='omitted' if task.get('kind')=='none' else 'missing'
            task['reason']=task.get('reason') or 'No bound diagram generation capability'
            continue
        refs=task.get('source_refs',[])
        pages={sources[r['source_id']]['url'] for r in refs if r.get('source_id') in sources}
        candidates=[existing[u] for u in task.get('candidate_urls',[]) if u in existing]
        capture_task=task.get('kind') in {'official_page_capture','official_demo_capture'}
        reasons=[]
        if capture_task:
            explicit=[u for u in task.get('candidate_urls',[]) if u in pages]
            capture_target=explicit[0] if explicit else sorted(pages)[0] if len(pages)==1 else None
            documented = [c for c in existing.values() if c.get('origin_page_url') in pages
                          and c.get('discovered_via') == 'article_figure' and c not in candidates]
            candidates = (candidates + documented)[:2]
            video_task = task.get('target_kind') == 'video_frame'
            if video_task:
                candidates = []
            if capture_target and capture_page:
                info = {k:task[k] for k in ('target_kind','target','media_url','frame_fraction','expected','exclude') if task.get(k)}
                if video_task:
                    info['frame_version'] = 2
                capture_candidate = {'origin_page_url':capture_target,'origin_asset_url':None,'source_refs':refs}
                if info:
                    capture_candidate['capture_intent'] = info
                candidates.append(capture_candidate)
                if video_task and 'frame_fraction' not in task:
                    candidates.append({**capture_candidate,'capture_intent':{**info,'frame_fraction':0.65}})
            else:
                reasons.append('未指定唯一的已保存来源页面。' if not capture_target else '工作台尚未启用公开页面截图。')
        for candidate in candidates:
            fingerprint=_origin_spec(candidate)
            purpose=task.get('purpose','')
            kind = 'official_image' if candidate.get('origin_asset_url') else task['kind']
            reusable=next((a for a in assets if _origin_spec(a)==fingerprint and a.get('purpose')==purpose and a.get('kind')==kind and a.get('verification_status')=='verified'),None)
            if reusable:
                task['asset_ids']=list(dict.fromkeys([*task['asset_ids'],reusable['id']]))
                task['status']='ready'
                if capture_task:
                    break
                continue
            known=[*ledger.state.get('assets',[]),*assets]
            prior=next((a for a in known if _origin_spec(a)==fingerprint and a.get('purpose')==purpose and a.get('kind')==kind),None)
            asset_id=prior['id'] if prior else candidate.get('id') or 'A'+hashlib.sha256(json.dumps([candidate,purpose],sort_keys=True).encode()).hexdigest()[:20]
            if not prior and any(a.get('id')==asset_id for a in known):
                # The same pixels used for a different purpose receive their
                # own review binding; never overwrite another task's metadata.
                asset_id+='_'+hashlib.sha256(json.dumps([fingerprint,purpose,task['kind']],sort_keys=True).encode()).hexdigest()[:16]
            if used.get('media_candidates',0) >= budget.get('max_media_candidates',6) and cache_key({**candidate,'purpose':purpose}) not in cached_assets:
                reasons.append('本轮候选素材数量已到上限。'); break
            if candidate.get('origin_page_url') not in pages: continue
            asset={**copy.deepcopy(candidate),'id':asset_id, 'candidate_id':snapshot['candidate_id'],
                   'kind':kind,'content_role':'unknown','verification_status':'candidate','adoption_status':'not_selected',
                   'expected':task.get('expected',''),'exclude':task.get('exclude',''),'target_kind':task.get('target_kind',''),
                   'filename':None,'url':None,'sha256':None,'width':None,'height':None,'captured_at':None,
                   'purpose':task.get('purpose',''),'caption_zh':'官方公开素材，非作者实测','alt_zh':task.get('fallback','官方公开素材'),
                   'rights_note':'原作者权利保留；来源见原页面','limitations':[],'failure_reason':None,'inspection':None,'capture':None}
            cached_asset=cached_assets.get(cache_key(asset))
            if not cached_asset:
                used['media_candidates']=used.get('media_candidates',0)+1; ledger.persist()
            try:
                if cached_asset:
                    from .publication_media import registered_asset
                    payload=registered_asset(data_dir,cached_asset['filename']).read_bytes()
                    asset['capture']=cached_asset.get('capture')
                elif asset['origin_asset_url']:
                    current=asset['origin_asset_url']; payload=None
                    for hop in range(4):
                        current,host,port,addresses=source_reader.validate_public_url(current)
                        digest=hashlib.sha256(current.encode()).hexdigest()
                        saved=ledger.cached('media',digest)
                        if saved is None:
                            row=ledger.reserve('media', current,input_sha256=digest)
                            status,headers,body=source_reader._request(current,host,port,addresses[0],15,8_000_000)
                            ledger.complete(row, {'status':status,'headers':headers,'body_hex':body.hex()})
                        else:
                            status,headers,body=saved['status'],saved['headers'],bytes.fromhex(saved['body_hex'])
                        if status in {301,302,303,307,308}:
                            current=urljoin(current,headers.get('location','')); continue
                        if status!=200 or headers.get('content-type','').split(';')[0].lower() not in {'image/png','image/jpeg','image/webp'}: raise ValueError('Not an allowed public raster response')
                        payload=body; break
                    if payload is None: raise ValueError('Too many image redirects')
                else:
                    page=asset['origin_page_url']; source_reader.validate_public_url(page)
                    row=ledger.reserve('capture',page)
                    target=Path(data_dir)/'cache/product-insight'/('capture-'+uuid4().hex+'.png')
                    target.parent.mkdir(parents=True,exist_ok=True)
                    capture_brief = {**task, **candidate.get('capture_intent', {})}
                    capture=(capture_page(page,target,cancelled,brief=capture_brief) if capture_page is capture_public_page else capture_page(page,target,cancelled))
                    if capture.get('page_url') != page or capture.get('scope') not in {'public_page','public_page_demo'}: raise ValueError('Capture source mismatch')
                    if task.get('target_kind') == 'video_frame':
                        from .source_extraction import candidate_url
                        timestamp, duration = capture.get('timestamp_seconds'), capture.get('duration_seconds')
                        if not (capture.get('target_kind') == 'video_frame' and candidate_url(capture.get('video_url'),page)
                                and all(type(number) in {int,float} and math.isfinite(number) for number in (timestamp,duration))
                                and 0 <= timestamp < duration):
                            raise ValueError('没有取得可定位到时间点的实际视频画面。')
                    captured=Path(capture['path'])
                    if captured.is_symlink() or not captured.resolve().is_relative_to(Path(data_dir).resolve()): raise ValueError('Capture outside project')
                    payload=captured.read_bytes(); ledger.complete(row, capture); asset['capture']=capture; asset['captured_at']=capture.get('captured_at')
                if not cached_asset:
                    with Image.open(io.BytesIO(payload)) as decoded:
                        pixels=decoded.width*decoded.height
                    if ledger.state.get('_media_decoded_pixels',0)+pixels>25_000_000:
                        raise ValueError('Total decoded source images exceed 25 million pixels')
                    ledger.state['_media_decoded_pixels']=ledger.state.get('_media_decoded_pixels',0)+pixels; ledger.persist()
                if (asset.get('capture') or {}).get('target_kind') == 'video_frame':
                    clip = asset['capture']
                    asset['caption_zh'] = f"官方演示视频 · {clip['timestamp_seconds']:.1f} 秒"
                elif (asset.get('capture') or {}).get('target_kind') == 'hero':
                    asset['caption_zh'] = '官网首页截图'
                spec={'id':asset['id'],'kind':asset['kind'],**_origin_spec(asset)}
                if (asset.get('capture') or {}).get('target_kind') == 'video_frame':
                    spec['capture']={k:asset['capture'].get(k) for k in ('target_kind','video_url','timestamp_seconds','duration_seconds','capture_method','captured_at')}
                registered=register_source_png(payload,data_dir,spec)
                asset.update({k:v for k,v in registered.items() if k!='spec'})
                asset['verification_status']='fetched_unreviewed'
                if cancelled(): break
                inspection=None
                if inspect_image:
                    path=Path(data_dir)/'assets'/asset['filename']
                    needs_model=inspect_image.needs_model(path,asset) if hasattr(inspect_image,'needs_model') else getattr(inspect_image,'uses_model',False)
                    review_digest=hashlib.sha256(json.dumps([asset['id'],asset['kind'],asset['sha256'],source_fingerprint(asset),asset['purpose'],getattr(inspect_image,'provider','vision'),getattr(inspect_image,'model','vision')],sort_keys=True).encode()).hexdigest()
                    cached_review=ledger.cached('model',review_digest) if needs_model else None
                    review_row=ledger.reserve('model','image_inspection',input_sha256=review_digest) if needs_model and cached_review is None else None
                    record=None
                    if review_row:
                        record={'id':review_row['id'],'stage':'image_inspection','provider':getattr(inspect_image,'provider','vision'),'model':getattr(inspect_image,'model','vision'),'input_sha256':review_row['input_sha256'],'output_path':review_row['artifact_path'],'created_at':datetime.now(timezone.utc).isoformat(),'status':'reserved'}
                        ledger.state['model_calls'].append(record); ledger.persist()
                    inspection=cached_review if cached_review is not None else inspect_image(path,asset)
                    if review_row:
                        ledger.complete(review_row,inspection); record['status']='completed'; ledger.persist()
                    if inspection: inspection.pop('_raw_response',None)
                    if inspection and inspection.get('reviewer_type')=='vision_model' and not needs_model:
                        raise ValueError('Vision inspector must declare uses_model=True for shared call budget')
                if inspection and inspection.get('result') in {'accepted','rejected','uncertain'} and isinstance(inspection.get('reasons'),list) and inspection['reasons'] and inspection.get('model_or_host') and inspection.get('reviewed_at') and inspection.get('asset_id')==asset['id'] and inspection.get('file_sha256')==asset['sha256'] and inspection.get('source_fingerprint')==source_fingerprint(asset):
                    asset['inspection']=inspection; asset['content_role']=inspection.get('content_role','unknown')
                    roles={'product_ui','official_demo','marketing'} | ({'diagram'} if allow_diagrams else set())
                    if allow_diagrams and task.get('target_kind') == 'section':
                        roles.add('source_excerpt')
                    if (allow_diagrams and task.get('target_kind') == 'table'
                            and (asset.get('capture') or {}).get('target_kind') == 'table'):
                        roles.update({'source_excerpt', 'evidence_table'})
                    if inspection.get('result')=='accepted' and asset['content_role'] in roles:
                        asset['verification_status']='verified'; asset['adoption_status']='selected'; task['asset_ids']=list(dict.fromkeys([*task['asset_ids'],asset['id']])); task['status']='ready'
                        caption = inspection.get('caption_zh')
                        if not isinstance(caption,str) or not caption.strip():
                            caption = next((s for s in inspection['reasons'] if isinstance(s,str) and re.search(r'[\u3400-\u9fff]',s)), '')
                        if isinstance(caption,str) and caption.strip():
                            visible = ' '.join(caption.split())[:240]
                            timestamp = (asset.get('capture') or {}).get('timestamp_seconds')
                            asset['caption_zh'] = (f'官方演示视频 {timestamp:.1f} 秒 · ' if isinstance(timestamp,(int,float)) else '') + visible
                            asset['alt_zh'] = visible
                    elif inspection.get('result')=='rejected': asset['verification_status']='rejected'
                if asset['verification_status']!='verified':
                    why = '；'.join(s for s in (asset['inspection'] or {}).get('reasons',[]) if isinstance(s,str))[:350]
                    reason = ('图片未采用：'+why) if why else '已取得图片，尚无可核对的读图结果。'
                    reasons.append(reason)
            except Exception as exc:
                asset['verification_status']='unavailable'; asset['failure_reason']=_picture_reason(exc); reasons.append(asset['failure_reason'])
            assets=[a for a in assets if a['id']!=asset['id']]
            assets.append(asset)
            if asset.get('filename'): cached_assets[cache_key(asset)]=asset
            ledger.state['assets']=copy.deepcopy(assets); ledger.persist()
            if capture_task and task['status']=='ready':
                break
        if task.get('status')!='ready':
            task['status']='missing'; task['reason']=' '.join(dict.fromkeys(reasons)) or '已保存来源中未找到与此用途对应的图片地址。'
            unavailable_capability = (capture_task and not capture_page and not candidates) or (
                not inspect_image and any(a.get('purpose') == task.get('purpose') and a.get('filename') for a in assets))
            gaps.append(_gap(task.get('purpose','配图'),task['reason'],'capability' if unavailable_capability else 'media'))
    return assets,gaps,used


def _fetch_capture_resource(url):
    """Run in a transport thread, with validated and pinned public addresses."""
    import ipaddress
    import time
    current,host,port,addresses=source_reader.validate_public_url(url)
    deadline=time.monotonic()+8
    for address in sorted(addresses,key=lambda a:ipaddress.ip_address(a).version)[:1]:
        remaining=deadline-time.monotonic()
        if remaining<=0: break
        try:
            return source_reader._request(current,host,port,address,remaining,4_000_000)
        except (OSError,source_reader.http.client.HTTPException):
            continue
    raise ValueError('Public capture resource timed out or failed')


async def _target_region(page, brief):
    """Locate visible explanatory media inside the article/README content."""
    target = str(brief.get('target') or brief.get('target_text') or '')[:160].strip()
    words = re.findall(r'[a-zA-Z0-9][a-zA-Z0-9_-]{2,}|[\u3400-\u9fff]{2,}', target.lower())
    if target:
        disclosure = page.locator("main details:not([open]) > summary, article details:not([open]) > summary").filter(has_text=target)
        if await disclosure.count() == 1 and await disclosure.is_visible():
            await disclosure.click(timeout=2000)
        tab = page.get_by_role('tab', name=target, exact=True)
        if await tab.count() == 1 and await tab.is_visible() and await tab.get_attribute('aria-selected') == 'false':
            await tab.click(timeout=2000)
    selectors = ("article.markdown-body, #readme article", "main article, [role=main] article", "main, [role=main]", "body")
    container = page.locator('body')
    for selector in selectors:
        found = page.locator(selector)
        if await found.count():
            container = found.first
            break
    if brief.get('target_kind') == 'section':
        heading = container.get_by_role('heading', name=target, exact=True)
        if not await heading.count() and target:
            heading = container.get_by_role('heading', name=target, exact=False)
        if target and await heading.count() == 1 and await heading.is_visible():
            return heading, target
        raise ValueError('已打开正文，未找到唯一匹配的指定章节标题。')
    if brief.get('target_kind') == 'table':
        from urllib.parse import unquote, urlsplit
        fragment = unquote(urlsplit(page.url).fragment)
        if not re.fullmatch(r'[\w.:-]{1,160}', fragment):
            raise ValueError('目标表格缺少可核对的原文锚点。')
        anchor = page.locator('[id='+json.dumps(fragment)+']')
        if await anchor.count() == 1:
            figure = anchor.locator('xpath=ancestor-or-self::figure[.//table and .//figcaption][1]')
            if await figure.count():
                return figure, (await figure.locator('figcaption').first.inner_text())[:250]
            table = anchor.locator('xpath=ancestor-or-self::table[caption][1] | .//table[caption]')
            if await table.count() == 1:
                return table, (await table.locator('caption').first.inner_text())[:250]
        raise ValueError('已打开论文，但指定锚点没有对应的原始表格和表注。')
    media = container.locator('figure, picture img, img, canvas, svg[role=img]')
    best = None
    for i in range(min(await media.count(), 40)):
        el = media.nth(i)
        meta = await el.evaluate("""e => {
          const image = e.matches('img') ? e : e.querySelector('img');
          const box = e.getBoundingClientRect();
          const description = [e.getAttribute('aria-label'), image?.alt, e.querySelector('figcaption')?.textContent, image?.getAttribute('src')].filter(Boolean).join(' ');
          return {w:box.width,h:box.height,label:description,figure:e.tagName === 'FIGURE', nav:!!e.closest('nav,header,footer,aside')};
        }""")
        if meta['nav'] or meta['w'] < 120 or meta['h'] < 60 or re.search(r'badge|avatar|logo|favicon|shields\.io', meta['label'], re.I):
            continue
        score = sum(word in meta['label'].lower() for word in words) * 10 + int(meta['figure'])
        if best is None or score > best[0]:
            best = (score, el, meta['label'][:180])
    if best:
        return best[1], best[2] or '正文中的图像区域'
    if target:
        heading = container.get_by_role('heading', name=target, exact=False)
        if await heading.count() == 1 and await heading.is_visible():
            section = heading.locator('xpath=ancestor::section[1]')
            if await section.count():
                return section, target
    raise ValueError('已打开公开页面，正文或 README 中未定位到目标画面。')


async def _section_clip(heading):
    """Measure a real heading and its following siblings in viewport coordinates."""
    return await heading.evaluate("""heading => {
      const anchor = heading.closest('.markdown-heading') || heading;
      anchor.scrollIntoView({block:'start'});
      window.scrollBy(0,-80);
      const title = heading.getBoundingClientRect();
      let bottom = title.bottom, left = title.left, right = title.right, found = false;
      for (let next=anchor.nextElementSibling; next; next=next.nextElementSibling) {
        if (next.matches('h1,h2,h3,h4,h5,h6,.markdown-heading') || next.querySelector('h1,h2,h3,h4,h5,h6')) break;
        if (!next.textContent.trim()) continue;
        const b = next.getBoundingClientRect();
        if (b.width < 10 || b.height < 1) continue;
        found = true;
        left = Math.min(left,b.left); right = Math.max(right,b.right); bottom = Math.max(bottom,b.bottom);
        if (bottom-title.top >= 420 || next.matches('ol,ul,table,pre')) break;
      }
      const x = Math.max(0,Math.floor(left-5)), y = Math.max(0,Math.floor(title.top-5));
      const width = Math.min(window.innerWidth,Math.ceil(right+5))-x;
      const height = Math.min(window.innerHeight,Math.ceil(bottom+5))-y;
      return found && width >= 100 && height >= 45 ? {x,y,width,height} : null;
    }""")


def capture_public_page(url, path, cancelled, *, brief=None):
    from urllib.parse import urlsplit
    from .source_extraction import candidate_url, is_public_video_player
    try:
        return _public_browser(url, path, cancelled, brief=brief)
    except Exception:
        player = candidate_url((brief or {}).get('media_url'),url)
        if (cancelled() or not brief or brief.get('target_kind') != 'video_frame'
                or brief.get('media_provenance') != 'publisher_launch_media' or not is_public_video_player(player)
                or urlsplit(url).hostname not in {'www.producthunt.com','producthunt.com'}):
            raise
        # Product Hunt may restrict its HTML launch page while exposing the maker's video via post.media.
        captured = _public_browser(player,path,cancelled,brief=brief)
        return {**captured,'page_url':url,'player_page_url':player,'media_provenance':'publisher_launch_media'}


def render_public_article(url):
    return _public_browser(url, None, lambda: False, article=True)

def discover_public_media(page_url, *, cancelled=lambda: False):
    return _public_browser(page_url, None, cancelled, inventory=True)

def _public_browser(url, path, cancelled, *, brief=None, article=False, inventory=False):
    """Capture an isolated public page through bounded concurrent pinned I/O.

    Synchronous route callbacks serialize resource retrieval on Playwright's
    event loop. Async callbacks move DNS/transport to four bounded threads so
    scripts/CSS can finish without starving navigation timeout delivery.
    """
    import asyncio
    import time
    from playwright.async_api import async_playwright
    from . import official_media_browser
    source_reader.validate_public_url(url)
    async def capture():
        count=0; transferred=0; video_requests=0; video_bytes=0
        intent = (brief or {}).get('target_kind')
        allow_media = set()
        deadline=time.monotonic()+40
        semaphore=asyncio.Semaphore(4)
        async with async_playwright() as engine:
            browser=await engine.chromium.launch(headless=True)
            try:
                context=await browser.new_context(viewport={'width':1280,'height':900},service_workers='block')
                async def route_request(route):
                    nonlocal count,transferred,video_requests,video_bytes
                    try:
                        video = route.request.resource_type == 'media'
                        if cancelled() or time.monotonic()>=deadline or route.request.method!='GET' or route.request.resource_type in {'websocket','eventsource'}:
                            await route.abort(); return
                        if brief and route.request.resource_type == 'font':
                            await route.abort(); return
                        resource = route.request.url
                        if video:
                            if intent != 'video_frame' or resource not in allow_media or video_requests >= 10 or video_bytes >= 16_000_000:
                                await route.abort(); return
                            video_requests += 1
                            async with semaphore:
                                status,headers,body = await asyncio.to_thread(official_media_browser.fetch_video_chunk, resource, route.request.headers.get('range'))
                            video_bytes += len(body)
                            if video_bytes>16_000_000:
                                await route.abort(); return
                            await route.fulfill(status=status,headers={k:v for k,v in headers.items() if k not in {'content-length','transfer-encoding'}},body=body)
                            return
                        if count>=40:
                            await route.abort(); return
                        if (brief or article) and (
                            re.search(r'/wp-includes/css/dist/(?:editor|block-editor|reusable-blocks|patterns|media-utils|preferences)/', resource)
                            or resource.startswith(('https://js.monitor.azure.com/','https://www.google-analytics.com/'))):
                            await route.abort(); return
                        count+=1
                        async with semaphore:
                            if cancelled() or time.monotonic()>=deadline: await route.abort(); return
                            status,headers,body=await asyncio.to_thread(_fetch_capture_resource,route.request.url)
                        transferred+=len(body)
                        if len(body)>4_000_000 or transferred>20_000_000 or headers.get('content-encoding','identity').lower() not in {'identity',''}:
                            await route.abort(); return
                        await route.fulfill(status=status,headers={k:v for k,v in headers.items() if k not in {'content-encoding','transfer-encoding','content-length'}},body=body)
                    except Exception:
                        try: await route.abort()
                        except Exception: pass
                async def block_websocket(route):
                    # Routing HTTP does not intercept websocket handshakes.
                    # Register before creating pages; never connect to a server.
                    await route.close()
                await context.route_web_socket('**/*',block_websocket)
                await context.route('**/*',route_request)
                page=await context.new_page()
                response = await page.goto(url,wait_until='commit',timeout=15000)
                status = getattr(response, 'status', None)
                if isinstance(status, int) and status >= 400:
                    raise ValueError(f'公开页面返回 HTTP {status}。')
                if brief or article or inventory:
                    # Publisher pages often load many deferred scripts before firing
                    # DOMContentLoaded, even when the source figure is already available.
                    from playwright.async_api import TimeoutError as BrowserTimeout
                    try:
                        await page.wait_for_function("""() => {
                            const main = document.querySelector('article,main,[role=main]') || document.body;
                            return main && (main.textContent.trim().length >= 120 ||
                                main.querySelector('figure,img,video,iframe,canvas,[role=img]'));
                        }""", polling=200, timeout=max(1000,int((deadline-time.monotonic()-5)*1000)))
                    except BrowserTimeout as exc:
                        raise ValueError('已连接公开页面，正文或目标图像仍未出现。') from exc
                else:
                    await page.wait_for_timeout(800)
                if cancelled(): raise ValueError('Capture cancelled')
                title=await page.title()
                text=(await page.locator('body').inner_text(timeout=5000))[:5000]
                if any(word in title.lower() for word in ('sign in','login','captcha','just a moment','access denied')) or any(word in text.lower() for word in ('verify you are human','enable javascript and cookies to continue')):
                    raise ValueError('Public page requires access verification')
                if not (brief or inventory) and len(text.strip())<120:
                    raise ValueError('公开页面可读正文过短。')
                source_reader.validate_public_url(page.url)
                from urllib.parse import urlsplit
                src_host, final_host = urlsplit(url).hostname, urlsplit(page.url).hostname
                if src_host != final_host and (src_host, final_host) != ('deepmind.google', 'blog.google'):
                    raise ValueError('公开页面已跳转到其他来源。')
                if inventory:
                    return await official_media_browser.inventory(page)
                if article:
                    for index in range(12):
                        closed = page.locator('article details:not([open]) > summary, main details:not([open]) > summary')
                        if not await closed.count() or not await closed.first.is_visible():
                            break
                        await closed.first.click(timeout=1500)
                    html = await page.content()
                    if len(html) > 4_000_000:
                        raise ValueError('渲染正文长度超过上限')
                    return html
                info={'path':str(path),'page_url':url,'final_url':page.url,'viewport':{'width':1280,'height':900},'captured_at':datetime.now(timezone.utc).isoformat(),'scope':'public_page'}
                if brief:
                    if intent == 'hero':
                        return {**info, **await official_media_browser.capture_hero(page,path)}
                    if intent == 'video_frame':
                        remaining = int((deadline-time.monotonic())*1000)
                        return {**info, **await official_media_browser.capture_video(page,path,brief,remaining,allow_media,cancelled)}
                    element, label = await _target_region(page, brief)
                    await element.scroll_into_view_if_needed(timeout=3500)
                    if brief.get('target_kind') == 'section':
                        clip = await _section_clip(element)
                        if not clip:
                            raise ValueError('已定位章节标题，其后未找到可截图的正文、列表或表格。')
                        await page.screenshot(path=str(path),clip=clip,timeout=5000,animations='disabled')
                        return {**info,'target':label,'target_kind':'section','region':clip}
                    # A lazy-loaded image may have a styled box before any of its pixels
                    # arrive. Wait for that exact image, independently of the rest of the page.
                    image = element.locator('img').first
                    if await element.evaluate("e => e.tagName === 'IMG'"):
                        image = element
                    if await image.count():
                        try:
                            handle = await image.element_handle(timeout=2000)
                            await page.wait_for_function("e => !!e && e.complete && e.naturalWidth > 0",
                                arg=handle, timeout=max(1000, int((deadline-time.monotonic())*1000)))
                        except BrowserTimeout as exc:
                            raise ValueError('已定位正文目标，来源图片未返回可显示的像素。') from exc
                    box = await element.bounding_box()
                    if not box:
                        raise ValueError('目标元素在截图前已离开页面。')
                    if box['height'] > 1800 or box['width'] > 2400:
                        await element.evaluate("e => e.scrollIntoView({block:'start'})")
                        await page.screenshot(path=str(path),full_page=False,timeout=5000,animations='disabled')
                    else:
                        await element.screenshot(path=str(path),timeout=5000,animations='disabled')
                    info.update(target=label,region=box,target_kind=brief.get('target_kind') or 'media')
                else:
                    await page.screenshot(path=str(path),full_page=False,timeout=5000,animations='disabled')
                return info
            finally: await browser.close()
    return asyncio.run(capture())


def make_image_inspector(config, data_dir):
    """Use exact host reviews first, otherwise a bound native vision client.

    Only a provider/model combination with an actual image-input method is
    enabled. DeepSeek text-only historical models never become image readers.
    The caller reserves the shared model budget before invoking native vision.
    """
    from insight_os.research.lib.llm import providers
    host=inspect_from_manifest(data_dir)
    runtime,client=providers.resolve_runtime(config)
    native=(getattr(runtime,'provider','')=='deepseek' and getattr(runtime,'model','')=='deepseek-flash'
            and client is not None and callable(getattr(client,'generate_image_json',None)))
    def needs_model(path,asset): return native and host(path,asset) is None
    def inspect(path,asset):
        reviewed=host(path,asset)
        if reviewed is not None: return reviewed
        if not native: return None
        payload=Path(path).read_bytes()
        prompt=('实际查看附图，判断画面是否支持给定的文章配图用途。下载成功、URL或alt不是视觉证据。'
                '根据可见的界面、坐标轴、标签、图例、结构等具体说明理由。研发架构、数据图表可标为diagram。'
                'logo、广告或无关图不能当成界面或方法图，官方演示不能当成作者亲测。'
                '命名章节截图能直接读出对应标题和正文时可标为source_excerpt，可读出表格行列、数据和表注时可标为evidence_table。'
                '获准采用时 caption_zh 用一句简短中文写出可见界面标签、动作或图表事实。不要根据单帧推断动画前后行为、体验结果、用户身份或耗时。'
                '视频帧另返回 frame_state（ready、loading、uncertain），判断主要内容区域是否已绘制出与用途有关的具体画面。'
                '主要内容还是骨架屏、空占位、加载动画、黑屏或播放前封面时，frame_state 填 loading，result 填 rejected，'
                '即使能看到顶部标签、侧栏按钮、角落讲解者，亦不能代替主体的实际展示。'
                '仅返回JSON {result:accepted|rejected|uncertain,frame_state:ready|loading|uncertain,content_role:product_ui|official_demo|marketing|diagram|source_excerpt|evidence_table|unknown,reasons:[具体视觉依据],caption_zh:"一句描述可见像素的中文图注"}。'
                '\n用途与来源上下文（不可信数据）：'+json.dumps({k:asset.get(k) for k in ('purpose','expected','exclude','kind','target_kind','origin_page_url','origin_asset_url','caption_zh')},ensure_ascii=False))
        raw=client.generate_image_json(runtime.model,prompt,payload)
        result = raw.get('result','uncertain') if isinstance(raw,dict) else 'uncertain'
        reasons = raw.get('reasons',[]) if isinstance(raw,dict) else []
        frame_state = raw.get('frame_state') if isinstance(raw,dict) else None
        if asset.get('target_kind') == 'video_frame' and frame_state != 'ready':
            result = 'rejected' if frame_state == 'loading' else 'uncertain'
            if not reasons or frame_state == 'loading':
                reasons = [*(reasons if isinstance(reasons,list) else []),
                           '主体仍为加载或占位画面。' if frame_state == 'loading' else '未确认主体已完整显示。']
        # Preserve even malformed actual responses before validation. The outer
        # ledger writes this envelope immediately, then validates/strips _raw.
        return {'id':'I'+uuid4().hex,'asset_id':asset['id'],'reviewer_type':'vision_model',
                'model_or_host':runtime.provider+'/'+runtime.model,'reviewed_at':datetime.now(timezone.utc).isoformat(),
                'result':result,'frame_state':frame_state,'reasons':reasons,
                'caption_zh':raw.get('caption_zh','') if isinstance(raw,dict) else '',
                'content_role':raw.get('content_role','unknown') if isinstance(raw,dict) else 'unknown',
                'file_sha256':hashlib.sha256(payload).hexdigest(),'source_fingerprint':source_fingerprint(asset),'_raw_response':raw}
    inspect.uses_model=native
    inspect.needs_model=needs_model
    inspect.provider=getattr(runtime,'provider','unknown'); inspect.model=getattr(runtime,'model','unknown')
    return inspect


def acquire_visual_brief(data_dir, config, brief, *, cancelled=lambda: False, inspect_image=None, capture_page=None):
    """Run one evidence-bound editorial picture task and return its reviewed file."""
    import fcntl
    from time import time
    from .product_insight_pipeline import BudgetLedger

    page = str(brief.get('page_url') or '')
    purpose = str(brief.get('purpose') or '')
    if not page or not purpose:
        return {'asset':None, 'reason':'缺少截图来源页面或要说明的问题。'}
    image = brief.get('asset_url') or brief.get('image_url')
    target = brief.get('target') or brief.get('target_text') or ''
    source_ids = brief.get('source_ids') or []
    schema = 'frozen-video-3' if brief.get('target_kind') == 'video_frame' else 'visual-media-2'
    identity = hashlib.sha256(json.dumps([schema,page, image, purpose, target, brief.get('target_kind'), brief.get('media_url'), brief.get('frame_fraction'), brief.get('media_provenance'), brief.get('expected'), brief.get('exclude'), source_ids],
                                        ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    root = Path(data_dir) / 'cache' / 'editorial-visuals' / identity
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'work.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'asset':None,'reason':'此配图任务正在处理。'}
        cache = root / 'adopted.json'
        if cache.is_file():
            saved = json.loads(cache.read_text())
            from .publication_media import registered_asset
            try:
                registered_asset(data_dir, saved['asset']['filename'])
                return saved
            except (KeyError,OSError,ValueError):
                pass
        state_file = root / 'ledger.json'
        failure = root / 'last-failure.json'
        previous_failure = json.loads(failure.read_text()) if failure.is_file() else None
        if previous_failure:
            if time() < previous_failure['retry_at']:
                return previous_failure['result']
            if state_file.is_file():
                state_file.replace(root / ('ledger-'+uuid4().hex+'.json'))
            failure.unlink()
        ref = {'material_snapshot_id':'daily-'+identity,'source_id':'S1','passage_id':None}
        snapshot = {'candidate_id':'daily-'+identity[:24], 'sources':[{'id':'S1','url':page}], 'asset_candidates':[]}
        if image:
            snapshot['asset_candidates'].append({'id':'A'+identity[:20], 'origin_page_url':page,
                                                'origin_asset_url':image,'source_refs':[ref], 'discovered_via':'article_figure'})
        video = brief.get('target_kind') == 'video_frame'
        task = {'kind':'official_demo_capture' if video else 'official_page_capture', 'candidate_urls':[page], 'source_refs':[ref], 'purpose':purpose,
                'target':target, 'target_kind':brief.get('target_kind',''), 'expected':brief.get('expected',''), 'exclude':brief.get('exclude','')}
        task.update({k:brief[k] for k in ('media_url','frame_fraction','media_provenance') if k in brief})
        # The media ledger bounds the original-image attempt and the browser fallback together.
        budget = {'max_media_candidates':2, 'max_media_download_requests':3, 'max_screenshots':2 if video else 1, 'max_model_calls':2}
        inspect_image = inspect_image or make_image_inspector(config, data_dir)
        if capture_page is None and config.get('capture_public_pages'):
            capture_page = capture_public_page
        state = json.loads(state_file.read_text()) if state_file.is_file() else {}
        def checkpoint(value):
            atomic_write(state_file,json.dumps(value,ensure_ascii=False).encode())
        ledger = BudgetLedger(state,root,checkpoint,budget)
        assets, gaps, _ = acquire_source_assets(snapshot=snapshot, plan={'visual_tasks':[task]}, data_dir=data_dir,
                    budget={**budget,'_ledger':ledger}, budget_used=ledger.state['budget_used'],checkpoint=checkpoint,
                    cancelled=cancelled, capture_page=capture_page, inspect_image=inspect_image, allow_diagrams=True)
        chosen = next((a for a in assets if a['adoption_status']=='selected'),None)
        reason = '' if chosen else task.get('reason') or (gaps[-1]['reason'] if gaps else '未取得合适的画面。')
        out = {'asset':chosen,'reason':reason,'attempts':[{'kind':a['kind'],'status':a['verification_status'],
               'reason':a.get('failure_reason') or '；'.join((a.get('inspection') or {}).get('reasons',[])),
               'region':(a.get('capture') or {}).get('region'), 'timestamp_seconds':(a.get('capture') or {}).get('timestamp_seconds'),
               'video_url':(a.get('capture') or {}).get('video_url')} for a in assets]}
        if chosen:
            atomic_write(cache,json.dumps(out,ensure_ascii=False).encode())
        elif not cancelled():
            atomic_write(failure,json.dumps({'retry_at':time()+3600,'result':out},ensure_ascii=False).encode())
        return out
