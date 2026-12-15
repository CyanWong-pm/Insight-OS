"""Bounded DOM media inventory and timestamped captures in the public browser."""
import ipaddress
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from . import source_reader
from .source_extraction import candidate_url, discover_official_media


def fetch_video_chunk(url, request_range):
    """Forward bounded single byte ranges through the public-address transport."""
    segment = re.fullmatch(r'bytes=(\d{1,15})-(\d{0,15})', request_range or 'bytes=0-')
    if not segment:
        raise ValueError('视频播放器请求了不支持的字节范围。')
    start = int(segment[1])
    end = min(int(segment[2]) if segment[2] else start + 1_999_999, start + 1_999_999)
    if end < start:
        raise ValueError('视频字节范围无效。')
    current = url
    for _ in range(3):
        current, host, port, addresses = source_reader.validate_public_url(current)
        choices = sorted(addresses,key=lambda value:ipaddress.ip_address(value).version)
        for address in (choices + choices)[:2]:
            try:
                status, headers, body = source_reader._request(current,host,port,address,8,4_000_000,byte_range=f'bytes={start}-{end}')
                break
            except (OSError,source_reader.http.client.HTTPException) as exc:
                connection_error = exc
        else:
            raise ValueError('来源视频的该字节片段未返回。') from connection_error
        if status in (301, 302, 303, 307, 308):
            current = urljoin(current, headers.get('location', ''))
            continue
        mime = headers.get('content-type','').split(';')[0].strip().lower()
        if (status not in (200,206) or not (mime.startswith('video/') or mime == 'application/octet-stream')
                or len(body) > 4_000_000 or status == 200 and start > 0):
            raise ValueError('公开播放器的视频数据不可用或超过单次读取预算。')
        return status, headers, body
    raise ValueError('视频地址多次跳转。')


def _indexed_mp4(file, size, load, ffprobe, options, fraction):
    """Stage only the MP4 sample index and the keyframe group covering the requested instant."""
    cursor = 0
    for _ in range(30):
        if cursor + 8 > size:
            raise ValueError('公开 MP4 中没有可用的片段索引。')
        load(cursor,min(size-1,cursor+15))
        with file.open('rb') as stream:
            stream.seek(cursor)
            header = stream.read(16)
        length = int.from_bytes(header[:4],'big')
        if length == 1:
            length = int.from_bytes(header[8:16],'big')
        if length < 8 or cursor+length>size:
            raise ValueError('官方视频索引格式不完整。')
        if header[4:8] == b'moov':
            if length > 6_000_000:
                raise ValueError('视频索引超过采样预算。')
            load(cursor,cursor+length-1)
            break
        cursor += length
    else:
        raise ValueError('官方视频的片段索引未定位。')
    common=[ffprobe,'-v','quiet',*options,'-fflags','+noparse+nofillin','-select_streams','v:0']
    duration=float(subprocess.check_output([*common,'-show_entries','format=duration','-of','csv=p=0',str(file)],timeout=6))
    if not math.isfinite(duration) or duration<=0:
        raise ValueError('视频索引缺少有效片长。')
    instant=duration*fraction
    packets = json.loads(subprocess.check_output([*common,'-read_intervals',f'{instant}%+#700',
                           '-show_packets','-show_entries','packet=pos,size,pts_time,flags','-of','json',str(file)],timeout=8))['packets']
    if not packets or 'K' not in packets[0].get('flags','') or float(packets[0]['pts_time']) > instant + 0.1:
        raise ValueError('未找到指定时间点之前可解码的关键帧。')
    begin,end=size,0
    for packet in packets:
        position,length=int(packet['pos']),int(packet['size'])
        if position < 0 or length<=0 or position+length>size:
            raise ValueError('视频索引的区间无效。')
        begin,end = min(begin,position), max(end,position+length)
        if float(packet['pts_time'])>instant+1.5:
            break
    if end<=begin or end-begin>16_000_000:
        raise ValueError('指定时间点的关键帧组超过采样预算。')
    load(begin,end-1)


def _media_executable(name):
    executable = shutil.which(name)
    if not executable and sys.platform == 'darwin':
        # launchd commonly omits the Homebrew bin directories from PATH.
        executable = shutil.which(name,path=os.pathsep.join(('/opt/homebrew/bin','/usr/local/bin')))
    return str(Path(executable).absolute()) if executable else None


def decode_public_file(url, path, fraction, cancelled):
    """Fallback for browser codecs. Only size-checked local bytes go to the decoder."""
    ffmpeg, ffprobe = _media_executable('ffmpeg'), _media_executable('ffprobe')
    if not ffmpeg or not ffprobe:
        raise ValueError('浏览器未解出目标画面，本机亦未配置视频解码工具。')
    deadline = time.monotonic() + 45
    limit, chunk = 48_000_000, 2_000_000

    def read(start,stop):
        if cancelled() or time.monotonic()>deadline:
            raise ValueError('公开视频读取已取消或超过本次采样时限。')
        status,headers,body = fetch_video_chunk(url,f'bytes={start}-{stop}')
        if headers.get('content-encoding','identity').lower() not in ('','identity'):
            raise ValueError('视频源未提供可核对的字节范围。')
        if status == 200 and start == 0 and len(body)<=4_000_000:
            return len(body),body
        location = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)',headers.get('content-range',''),re.I)
        if not location:
            raise ValueError('视频源未提供可核对的字节范围。')
        first,last,total = (int(v) for v in location.groups())
        if first != start or last != min(stop,total-1) or len(body)!=last-first+1 or not 0<total<=limit:
            raise ValueError('视频文件超出本次 48 MB 采样预算或响应片段不完整。')
        return total,body

    size, first = read(0,chunk-1)
    # Accept self-contained containers only. This excludes playlists that could reference other files.
    if first[4:8] == b'ftyp':
        demuxer = ['-f','mov','-enable_drefs','0','-use_absolute_path','0']
    elif first.startswith(bytes.fromhex('1a45dfa3')):
        demuxer = ['-f','matroska']
    else:
        raise ValueError('来源视频并非可在本地独立解码的 MP4 或 WebM。')
    with tempfile.TemporaryDirectory(prefix='insight-video-',dir=Path(path).parent) as tmp:
        file = Path(tmp)/'source.video'
        with file.open('wb') as out:
            out.truncate(size)
            out.write(first)
        loaded={0}
        def load(begin,end):
            pending=[start for start in range(begin//chunk*chunk,end+1,chunk) if start not in loaded]
            def rest(start):
                total,body = read(start,min(size-1,start+chunk-1))
                if total!=size:
                    raise ValueError('采样过程中视频源长度发生变化。')
                return body
            if pending:
                with ThreadPoolExecutor(max_workers=4) as pool, file.open('r+b') as out:
                    for start,body in zip(pending,pool.map(rest,pending)):
                        out.seek(start); out.write(body); loaded.add(start)
        options = ['-protocol_whitelist','file','-max_alloc','67108864','-max_pixels','33000000','-threads','1',*demuxer]
        if size>6_000_000 and first[4:8]==b'ftyp' and len(first)<size:
            _indexed_mp4(file,size,load,ffprobe,options,fraction)
        elif len(first)<size:
            load(0,size-1)
        if cancelled():
            raise ValueError('视频采样已取消。')
        probe = subprocess.run([ffprobe,'-v','error',*options,'-i',str(file),'-select_streams','v:0',
                                '-show_entries','stream=width,height,start_time:format=duration','-of','json'],
                               timeout=8,check=True,capture_output=True)
        meta=json.loads(probe.stdout); stream=meta['streams'][0]; duration=float(meta['format']['duration'])
        if not math.isfinite(duration) or duration<=0 or stream['width']*stream['height']>33_000_000:
            raise ValueError('视频片长或解码尺寸不符合本次采样条件。')
        seek=duration*fraction
        result=subprocess.run([ffmpeg,'-nostdin','-v','info','-xerror','-err_detect','explode','-ss',str(seek),'-copyts',*options,
                               '-i',str(file),'-map','0:v:0','-frames:v','1','-vf',"showinfo,scale='min(1280,iw)':-2",
                               '-threads','1','-an','-sn','-dn','-y',str(path)],timeout=12,check=True,capture_output=True)
        pts=re.search(rb'\bn:\s*0\s+pts:\s*-?\d+\s+pts_time:([\d.eE+-]+)',result.stderr)
        if not pts or not Path(path).is_file():
            raise ValueError('解码器未返回可核对的画面时间戳。')
        timestamp=float(pts[1])-float(stream.get('start_time') or 0)
        if not math.isfinite(timestamp) or abs(timestamp-seek)>1.1 or timestamp<0:
            raise ValueError('返回的视频帧与目标时间不符。')
    return {'timestamp_seconds':timestamp,'duration_seconds':duration,'video_width':stream['width'],'video_height':stream['height'],
            'target_kind':'video_frame','scope':'public_page_demo','video_url':url,'target':'官方演示视频',
            'capture_method':'local_decoded_frame','region':None}


async def inventory(page):
    # Browser-selected sources may differ from lazy placeholders in the HTML.
    html = await page.locator('body').evaluate(r"""body => {
        const container = document.createElement('div');
        const selector = 'img,video,iframe[src],a[href],[data-bg],[data-background-image],[style*="url("]';
        const main = body.querySelector('article,main,[role=main]');
        const elements = new Set([...(main ? main.querySelectorAll(selector) : []),...body.querySelectorAll(selector)]);
        for (const original of Array.from(elements).slice(0,600)) {
          if (original.closest('nav,footer,aside,[role=banner],[role=navigation]') ||
              (original.closest('header') && !original.closest('article,main,[role=main]'))) continue;
          const el = original.cloneNode(original.tagName === 'VIDEO');
          if (original.currentSrc && /^(https?:)/.test(original.currentSrc)) {
            el.setAttribute('src',original.currentSrc);
            const picture = original.closest('picture')?.querySelector('source[srcset]');
            if (!el.hasAttribute('srcset') && picture) el.setAttribute('srcset',picture.srcset);
          }
          if (!original.matches('img,video,iframe,a')) {
            const rect = original.getBoundingClientRect();
            if (rect.width < 180 || rect.height < 90) continue;
            const background = getComputedStyle(original).backgroundImage.match(/url\(["']?([^"')]+)["']?\)/);
            if (background) el.setAttribute('data-background-image',background[1]);
          }
          if (!el.getAttribute('aria-label')) {
            const caption = original.closest('figure')?.querySelector('figcaption')?.textContent || original.title ||
                            (original.tagName === 'A' ? original.textContent : '');
            if (caption) el.setAttribute('aria-label',caption.trim().slice(0,200));
          }
          container.appendChild(el);
        }
        return container.innerHTML.slice(0,1200000);
    }""")
    return discover_official_media(html, page.url)


async def capture_video(page, path, brief, timeout_ms, allow_media,cancelled):
    requested = brief.get('media_url')
    targets = await inventory(page)
    declared = {entry['url']:entry for entry in targets if entry['kind'] in ('video','embed')}
    host = urlsplit(page.url).hostname
    if host in {'www.youtube.com','youtube.com','www.youtube-nocookie.com','youtu.be','player.vimeo.com','vimeo.com'}:
        own = candidate_url(page.url, page.url)
        declared.setdefault(own, {'url':own, 'label':await page.title(), 'kind':'embed'})
    if requested and candidate_url(requested, page.url) not in declared:
        raise ValueError('来源页面中未找到指定的官方视频链接。')
    desired = declared.get(candidate_url(requested, page.url)) if requested else None
    selected = None
    if desired and desired['url'] == candidate_url(page.url,page.url) and await page.locator('video').count():
        selected = page.locator('video').first
    if selected is None and (desired and desired['kind'] == 'embed' or (not desired and not await page.locator('video').count())):
        embeds = [desired] if desired and desired['kind'] == 'embed' else [r for r in declared.values() if r['kind'] == 'embed']
        for embed in embeds:
            inner = next((f for f in page.frames if f != page.main_frame and f.url.split('#')[0] == embed['url']), None)
            if inner and await inner.locator('video').count():
                selected = inner.locator('video').first
                desired = embed
                break
        if embeds and selected is None and not any(item['kind'] == 'video' for item in declared.values()):
            raise ValueError('官网链接了外部演示播放器，当前页面未提供可解码和定位的视频帧。')
    if selected is None:
        videos = page.locator('video')
        for i in range(min(await videos.count(),12)):
            video = videos.nth(i)
            urls = await video.evaluate("""e=>[e.currentSrc, e.src, ...Array.from(e.querySelectorAll('source'),s=>s.src)].filter(Boolean)""")
            if desired and desired['url'] not in urls or not await video.is_visible():
                continue
            if not desired:
                desired = next((declared.get(url) for url in urls if url in declared), None)
            if desired:
                selected = video
                break
    if selected is None:
        # A publisher may offer a direct file via a link rather than an inline player.
        desired = desired or next((r for r in declared.values() if r['kind'] == 'video'), None)
        if not desired or desired['kind'] != 'video':
            raise ValueError('官网未提供可解码的公开视频。')
        await page.evaluate("""src => {
          const v=document.createElement('video'); v.setAttribute('data-insight-video',''); v.src=src;
          v.muted=true; v.preload='auto'; document.body.appendChild(v);
        }""",desired['url'])
        selected = page.locator('video[data-insight-video]')
    allow_media.update(url for url in await selected.evaluate("""v=>[v.currentSrc,v.src,...Array.from(v.querySelectorAll('source'),s=>s.src)]""")
                       if candidate_url(url, page.url) and url.startswith(('http://','https://')))
    allow_media.add(desired['url'])
    fraction = float(brief.get('frame_fraction', 0.25))
    if not math.isfinite(fraction) or not 0 < fraction < 1:
        raise ValueError('视频采样位置必须在片长之内。')
    import asyncio
    # A declared, self-contained media file gives a reproducible mapping between decoded pixels and PTS.
    # Page scripts can restart, replace, or seek an embedded player independently of our browser actions.
    local_failure = None
    if desired['kind'] == 'video' and _media_executable('ffmpeg') and _media_executable('ffprobe'):
        try:
            return await asyncio.to_thread(decode_public_file,desired['url'],path,fraction,cancelled)
        except (ValueError,OSError,IndexError,KeyError,subprocess.SubprocessError) as exc:
            if cancelled():
                raise
            local_failure = exc
    remaining = min(max(1000,timeout_ms),12000)
    try:
        sample = await selected.evaluate_handle("""async (v, opts) => {
          v.removeAttribute('autoplay'); v.muted=true; v.pause(); v.preload='auto';
          if (v.readyState<1) v.load();
          const limit = performance.now()+opts.wait;
          while (!(Number.isFinite(v.duration) && v.duration>0 && v.videoWidth>0)) {
            if(v.error || performance.now()>=limit) throw new Error('video_frames_unavailable');
            await new Promise(r=>setTimeout(r,60));
          }
          if (!v.requestVideoFrameCallback) throw new Error('video_frames_unavailable');
          const target = v.duration*opts.fraction;
          const canvas = v.ownerDocument.createElement('canvas');
          canvas.width=Math.min(v.videoWidth,1280);
          canvas.height=Math.max(1,Math.round(canvas.width*v.videoHeight/v.videoWidth));
          const ctx=canvas.getContext('2d');
          // Copy the decoded frame in its presentation callback. A later autoplay or scroll cannot
          // replace the captured pixels while the screenshot is being written.
          return await new Promise((resolve,reject)=>{
            const timeout=setTimeout(()=>reject(new Error('video_frames_unavailable')),opts.wait);
            const observe=(now,meta)=>{
              if(v.paused && !v.seeking && v.readyState>=2 && Math.abs(v.currentTime-target)<0.03 &&
                   Math.abs(meta.mediaTime-v.currentTime)<0.15){
                ctx.drawImage(v,0,0,canvas.width,canvas.height);
                clearTimeout(timeout);
                canvas.style.cssText='all:initial!important;display:block!important;position:fixed!important;left:0!important;top:0!important;z-index:2147483647!important;pointer-events:none!important;';
                const scale=Math.min(1,innerWidth/canvas.width,innerHeight/canvas.height);
                canvas.style.setProperty('width',canvas.width*scale+'px','important');
                canvas.style.setProperty('height',canvas.height*scale+'px','important');
                v.ownerDocument.body.appendChild(canvas);
                resolve({canvas, timestamp_seconds:meta.mediaTime,duration_seconds:v.duration,
                         video_width:v.videoWidth,video_height:v.videoHeight});
              } else if(performance.now()<limit) v.requestVideoFrameCallback(observe);
            };
            v.pause(); v.requestVideoFrameCallback(observe); v.currentTime=target;
          });
        }""", {'fraction':fraction,'wait':remaining})
        metadata = await sample.evaluate("({canvas,...metadata})=>metadata")
        frozen = (await sample.get_property('canvas')).as_element()
        # Capture the immutable canvas itself. This also supports cross-origin video with no canvas readback.
        await frozen.screenshot(path=str(path),timeout=5000,animations='disabled')
        region = await frozen.bounding_box()
    except Exception as exc:
        if desired['kind'] == 'video' and not cancelled():
            if local_failure:
                raise ValueError(f'公开播放器与本地解码均未返回指定帧：{local_failure}') from exc
            return await asyncio.to_thread(decode_public_file,desired['url'],path,fraction,cancelled)
        raise ValueError('已找到外部演示播放器，未取得可验证时间点的视频像素。') from exc
    return {**metadata,'target_kind':'video_frame','scope':'public_page_demo','video_url':desired['url'],
            'capture_method':'browser_frozen_video_frame','target':desired['label'] or '官方演示视频','region':region}


async def capture_hero(page, path):
    await page.evaluate('window.scrollTo(0,0)')
    await page.evaluate("""async () => {
      const images = Array.from(document.images).filter(img=>{
        const r=img.getBoundingClientRect();
        return r.width>160 && r.height>70 && r.top<window.innerHeight && r.bottom>0;
      }).slice(0,8);
      if(images.length) await Promise.race([Promise.allSettled(images.map(i=>i.decode())),new Promise(r=>setTimeout(r,1800))]);
      await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
    }""")
    await page.screenshot(path=str(path),full_page=False,timeout=5000,animations='disabled')
    return {'target_kind':'hero', 'target':'官网首页首屏', 'region':{'x':0,'y':0,**page.viewport_size}}
