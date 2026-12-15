"""Source-first image discovery, and controlled pixel checks with a real player."""
import os
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import pytest
from PIL import Image

from insight_os.app import official_media_browser, source_assets, source_extraction


PAGE = 'https://publisher.example/product'


def test_collect_picture_gallery_video_and_external_player_separately():
    html = """<nav><img src='/wordmark.png'></nav>
    <picture><source srcset='/small.webp 180w, /launch.webp 1080w'><img src='/placeholder.png' alt='Dashboard with two modes'></picture>
    <figure><img data-src='/timeline.png'><figcaption>Timeline and editor</figcaption></figure>
    <video poster='/poster.jpg'><source src='/demo.webm'></video>
    <iframe src='https://www.youtube.com/embed/abc'></iframe><img src='/logo.svg'>"""
    media = source_extraction.discover_official_media(html,PAGE)
    assert [(row['kind'],row['url']) for row in media] == [
        ('video','https://publisher.example/demo.webm'),('image','https://publisher.example/poster.jpg'),
        ('embed','https://www.youtube.com/embed/abc'),('image','https://publisher.example/launch.webp'),
        ('image','https://publisher.example/timeline.png')]
    assert media[1]['discovered_via'] == 'video_poster'
    assert media[-1]['label'] == 'Timeline and editor'
    assert all(row['page_url'] == PAGE for row in media)


def test_media_range_pins_redirects_and_bounds_each_chunk(monkeypatch):
    seen=[]
    monkeypatch.setattr(source_assets.source_reader, 'validate_public_url', lambda url:(url,'publisher.example',443,['93.184.216.34']))
    def request(url,host,port,ip,timeout,limit,*,byte_range):
        seen.append((url,ip,limit,byte_range))
        if len(seen)==1: return 302,{'location':'/final.webm'},b''
        return 206,{'content-type':'video/webm'},b'frame data'
    monkeypatch.setattr(source_assets.source_reader,'_request',request)
    assert official_media_browser.fetch_video_chunk(PAGE,'bytes=32-')[0]==206
    assert [s[0] for s in seen] == [PAGE,'https://publisher.example/final.webm']
    assert all(s[1:]==('93.184.216.34',4_000_000,'bytes=32-2000031') for s in seen)
    with pytest.raises(ValueError):
        official_media_browser.fetch_video_chunk(PAGE,'bytes=0-,9-')


def test_video_review_binds_actual_file_and_timestamp():
    a = {'origin_page_url':PAGE, 'source_refs':[{'source_id':'S1'}], 'capture_intent':{'target_kind':'video_frame'},
         'capture':{'target_kind':'video_frame','video_url':PAGE+'/demo.webm','timestamp_seconds':2.25,'duration_seconds':5}}
    intent = source_assets._origin_spec(a)
    original = source_assets.source_fingerprint(a)
    for change in ({'timestamp_seconds':2.2501}, {'video_url':PAGE+'/other.webm'}, {'duration_seconds':5.1}):
        changed = {**a,'capture':{**a['capture'],**change}}
        assert source_assets._origin_spec(changed) == intent
        assert source_assets.source_fingerprint(changed) != original


def test_registered_video_carries_pixel_review_caption_pts_and_origin(tmp_path, monkeypatch):
    monkeypatch.setattr(source_assets.source_reader,'validate_public_url',lambda u:(u,'publisher.example',443,['93.184.216.34']))
    def capture(url,path,cancelled):
        Image.new('RGB',(320,180),'navy').save(path)
        return {'path':str(path),'page_url':url,'scope':'public_page_demo','target_kind':'video_frame',
                'timestamp_seconds':5.25,'duration_seconds':20,'video_url':'https://publisher.example/example.mp4'}
    def review(path,asset):
        return {'reviewer_type':'host_review','asset_id':asset['id'],'file_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                'source_fingerprint':source_assets.source_fingerprint(asset),'reviewed_at':'today','model_or_host':'fixture',
                'result':'accepted','content_role':'official_demo','reasons':['蓝色示例画面。'],'caption_zh':'蓝色示例画面。'}
    result = source_assets.acquire_visual_brief(tmp_path,{},dict(page_url=PAGE,purpose='核对画面',target_kind='video_frame'),
                                               inspect_image=review,capture_page=capture)
    asset=result['asset']
    assert asset['caption_zh'].endswith('蓝色示例画面。') and asset['alt_zh']=='蓝色示例画面。'
    metadata=json.loads((tmp_path/'assets'/asset['filename']).with_suffix('.json').read_text())
    assert metadata['spec']['capture']['timestamp_seconds']==5.25
    assert metadata['spec']['capture']['video_url']==asset['capture']['video_url']
    def unexpected(*args):
        pytest.fail('verified bytes should be reused for the same media and purpose')
    cached = source_assets.acquire_visual_brief(tmp_path,{},dict(page_url=PAGE,purpose='核对画面',target_kind='video_frame'),
                                               inspect_image=unexpected,capture_page=unexpected)
    assert cached['asset']['inspection']['source_fingerprint'] == source_assets.source_fingerprint(asset)


def test_loading_review_discards_first_sample_and_selects_second(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from insight_os.research.lib.llm import providers
    monkeypatch.setattr(source_assets.source_reader,'validate_public_url',lambda u:(u,'publisher.example',443,['93.184.216.34']))
    samples = []
    def capture(url,path,cancelled):
        timestamp = 5 if not samples else 13
        samples.append(timestamp)
        Image.new('RGB',(320,180),'white' if timestamp==5 else 'blue').save(path)
        return {'path':str(path),'page_url':url,'scope':'public_page_demo','target_kind':'video_frame',
                'timestamp_seconds':timestamp,'duration_seconds':20,'video_url':PAGE+'/demo.mp4','capture_method':'local_decoded_frame'}
    class Client:
        def generate_image_json(self,model,prompt,image):
            assert '骨架屏' in prompt
            state = 'loading' if len(samples)==1 else 'ready'
            return {'result':'accepted','frame_state':state,'content_role':'official_demo',
                    'reasons':['可见主要区域'],'caption_zh':'已绘制的角色卡。'}
    monkeypatch.setattr(providers,'resolve_runtime',lambda _:(SimpleNamespace(provider='deepseek',model='deepseek-flash'),Client()))
    out = source_assets.acquire_visual_brief(tmp_path,{},dict(page_url=PAGE,purpose='查看已绘制内容',target_kind='video_frame'),
                                            capture_page=capture)
    assert samples==[5,13] and out['asset']['capture']['timestamp_seconds']==13
    assert out['attempts'][0]['status']=='rejected' and '占位' in out['attempts'][0]['reason']
    assert out['asset']['inspection']['frame_state']=='ready'


def test_transient_failure_is_cooled_down_then_retried(tmp_path,monkeypatch):
    monkeypatch.setattr(source_assets.source_reader,'validate_public_url',lambda u:(u,'publisher.example',443,['93.184.216.34']))
    attempts = []
    def capture(url,path,cancelled):
        attempts.append(url)
        raise ValueError('临时读取失败')
    brief = dict(page_url=PAGE,purpose='官网首屏',target_kind='hero')
    def run():
        return source_assets.acquire_visual_brief(tmp_path,{},brief,inspect_image=lambda *_:None,capture_page=capture)
    assert '临时读取失败' in run()['reason'] and len(attempts)==1
    assert '临时读取失败' in run()['reason'] and len(attempts)==1
    failure = next(tmp_path.rglob('last-failure.json'))
    failure.write_text(json.dumps({**json.loads(failure.read_text()),'retry_at':0}))
    assert '临时读取失败' in run()['reason'] and len(attempts)==2
    assert list(failure.parent.glob('ledger-*.json'))


def test_media_tools_prefer_path_and_always_pass_absolute_binary(tmp_path,monkeypatch):
    monkeypatch.chdir(tmp_path)
    tools_dir = tmp_path/'overrides'
    tools_dir.mkdir()
    monkeypatch.setenv('PATH','overrides')
    for name in ('ffmpeg','ffprobe'):
        binary=tools_dir/name
        binary.touch(mode=0o700)
        assert official_media_browser._media_executable(name)==str(binary)


@pytest.mark.parametrize('launchd',[False,True],ids=['interactive','launchd-path'])
def test_sparse_mp4_reads_indexed_frame_without_downloading_full_source(tmp_path,monkeypatch,launchd):
    if launchd:
        if official_media_browser.sys.platform != 'darwin':
            pytest.skip('macOS launchd')
        monkeypatch.setenv('PATH','/usr/bin:/bin:/usr/sbin:/sbin')
        if not all(shutil.which(name,path='/usr/bin:/opt/homebrew/bin:/usr/local/bin') for name in ('ffmpeg','ffprobe')):
            pytest.skip('requires a locally installed macOS media decoder')
    ffmpeg = official_media_browser._media_executable('ffmpeg')
    ffprobe = official_media_browser._media_executable('ffprobe')
    if not launchd and (not ffmpeg or not ffprobe):
        pytest.skip('requires local media decoder')
    assert ffmpeg and ffprobe and Path(ffmpeg).is_absolute() and Path(ffprobe).is_absolute()
    clip = tmp_path/'small.mp4'
    subprocess.run([ffmpeg,'-v','error','-f','lavfi','-i','color=green:s=224x128:r=8:d=2',
                    '-c:v','mpeg4','-movflags','+faststart',str(clip)],check=True,timeout=15)
    size = 7_000_000
    base = clip.read_bytes()
    body = base + (size-len(base)).to_bytes(4,'big') + b'free' + bytes(size-len(base)-8)
    ranges = []
    def read(url,requested):
        start,end = (int(s) for s in requested[6:].split('-'))
        final = min(size-1,end)
        ranges.append((start,final))
        return 206,{'content-range':f'bytes {start}-{final}/{size}'},body[start:final+1]
    monkeypatch.setattr(official_media_browser,'fetch_video_chunk',read)
    image = tmp_path/'frame.png'
    result = official_media_browser.decode_public_file(PAGE+'/demo.mp4',image,0.25,lambda:False)
    assert 0.49 <= result['timestamp_seconds'] <= 0.63 and result['duration_seconds']==2
    assert sum(end-start+1 for start,end in ranges)<=2_000_000
    with Image.open(image) as decoded:
        assert decoded.convert('RGB').getpixel((10,10))[1] >= 100


@pytest.mark.skipif(os.environ.get('INSIGHT_TEST_TARGETED_CAPTURE') != '1', reason='requires real Chromium')
def test_public_browser_hero_and_decoded_frames_have_different_pixels(tmp_path,monkeypatch):
    ffmpeg=shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('ffmpeg needed to create the offline test video')
    clip=tmp_path/'demo.webm'
    subprocess.run([ffmpeg,'-loglevel','error','-y','-f','lavfi','-i','color=red:s=224x128:r=12:d=1',
                    '-f','lavfi','-i','color=blue:s=224x128:r=12:d=1','-filter_complex','concat=n=2:v=1:a=0',
                    '-c:v','libvpx','-b:v','100k',str(clip)],check=True,timeout=15)
    html = """<html><title>Public workflow demo</title><main><h1>Compose a scene</h1>
              <p>Choose scenes and arrange the story in the timeline.</p>
              <video preload='metadata' style='width:224px;height:128px' src='/demo.webm'></video></main>
              <script>new MutationObserver(() => {
                if (document.querySelector('canvas')) {
                  const video=document.querySelector('video'); video.currentTime=0.01; video.play().catch(()=>{});
                }
              }).observe(document.body,{childList:true,subtree:true});</script></html>"""
    body=clip.read_bytes()
    monkeypatch.setattr(source_assets.source_reader,'validate_public_url',lambda u:(u,'publisher.example',443,['93.184.216.34']))
    monkeypatch.setattr(source_assets,'_fetch_capture_resource',lambda u:(200,{'content-type':'text/html'},html.encode()))
    monkeypatch.setattr(official_media_browser,'fetch_video_chunk',lambda u,r:(206,{'content-type':'video/webm','accept-ranges':'bytes',
                      'content-range':f'bytes 0-{len(body)-1}/{len(body)}'},body))
    hero=source_assets.capture_public_page(PAGE,tmp_path/'home.png',lambda:False,brief={'target_kind':'hero'})
    assert hero['target_kind']=='hero' and Image.open(tmp_path/'home.png').size==(1280,900)
    rows=source_assets.discover_public_media(PAGE)
    first_video=next(r for r in rows if r['kind']=='video')
    local_resolver = official_media_browser._media_executable
    monkeypatch.setattr(official_media_browser,'_media_executable',lambda _:None)
    for fraction,color in ((0.25,'red'),(0.65,'blue')):
        image=tmp_path/(color+'.png')
        captured=source_assets.capture_public_page(PAGE,image,lambda:False,
                    brief={'target_kind':'video_frame','frame_fraction':fraction,'media_url':first_video['url']})
        assert captured['target_kind']=='video_frame' and captured['video_url']==first_video['url']
        assert captured['capture_method']=='browser_frozen_video_frame'
        assert captured['timestamp_seconds'] == pytest.approx(2*fraction,abs=0.15)
        assert captured['duration_seconds'] == pytest.approx(2,abs=0.15)
        with Image.open(image) as shot:
            red,_,blue = shot.convert('RGB').getpixel((shot.width//2,shot.height//2))
        assert (red>180 and blue<40) if color=='red' else (blue>180 and red<40)
    local = tmp_path/'fallback.png'
    monkeypatch.setattr(official_media_browser,'_media_executable',local_resolver)
    result = official_media_browser.decode_public_file(first_video['url'],local,0.65,lambda:False)
    assert result['capture_method'] == 'local_decoded_frame'
    assert 1.2 < result['timestamp_seconds'] < 1.5
    with Image.open(local) as decoded:
        assert decoded.convert('RGB').getpixel((100,50))[2] > 180
