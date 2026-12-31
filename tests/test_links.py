"""Routing, Spotify identity checks and real FFmpeg/save integration.

The extractor fixture uses a generated tone; it does not prove live site access.
"""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'macos'), str(ROOT / 'macos/network')]
import Download as D
import SpotifyMatch as S
from platforms import platform_index

URLS = [
    ('https://youtu.be/BaW_jenozKc', 0),
    ('https://music.youtube.com/watch?v=BaW_jenozKc', 0),
    ('https://x.com/test/status/12345', 1),
    ('https://mobile.twitter.com/test/status/12345', 1),
    ('https://www.instagram.com/reel/Chunk8-jurw/', 2),
    ('https://instagram.com/stories/example/12345/', 2),
    ('https://open.spotify.com/intl-es/track/4cOdK2wGLETKBW3PvgPWqT?si=x', 3),
    ('https://www.tiktok.com/@example/video/7123456789012345678', 4),
    ('https://vm.tiktok.com/ZM8example/', 4),
    ('https://vt.tiktok.com/ZS8example/', 4),
]


class Links(unittest.TestCase):
    def test_routing_agrees_with_browser(self):
        js = "const p=require('./macos/ui/platforms.js'); console.log(JSON.stringify(JSON.parse(process.argv[1]).map(p.detect)))"
        detected = json.loads(subprocess.check_output(['node', '-e', js, json.dumps([url for url, _ in URLS])], cwd=ROOT))
        self.assertEqual(detected, [i for _, i in URLS])
        for url, index in URLS:
            with self.subTest(url=url):
                self.assertEqual(platform_index(url), index)
                self.assertEqual(D.validate_url(url), 'spotify' if index == 3 else 'media')

    def test_rejects_spoofed_or_unsafe_urls(self):
        urls = ['http://youtu.be/a', 'https://youtube.com.evil.test/watch?v=a',
                'https://youtube.com@evil.test/watch?v=a', 'https://user@youtube.com/watch?v=a',
                'https://youtube.com:444/watch?v=a', 'https://youtube.com:bad/watch?v=a',
                'file:///etc/passwd', 'javascript:alert(1)', '//youtu.be/a', 'garbage']
        for url in urls:
            with self.subTest(url=url):
                self.assertIsNone(platform_index(url))
                with self.assertRaises(ValueError):
                    D.validate_url(url)

    def test_direct_content_required(self):
        for url in ['https://youtube.com/', 'https://x.com/profile', 'https://instagram.com/profile/',
                    'https://open.spotify.com/playlist/4cOdK2wGLETKBW3PvgPWqT',
                    'https://open.spotify.com/track/short',
                    'https://www.tiktok.com/', 'https://www.tiktok.com/@profile']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                D.validate_url(url)

    def test_mp4_quality_selectors(self):
        self.assertEqual(D.normalize_quality('2160p'), '2160')
        self.assertEqual(D.normalize_quality('1080p'), '1080')
        self.assertEqual(D.normalize_quality('invalid'), 'best')
        for q in ('2160', '1440', '1080', '720', '480', '360'):
            sel = D.mp4_format_selector(q, social=False)
            self.assertIn(f'height<={q}][aspect_ratio>=1]', sel)
            self.assertIn(f'width<={q}][aspect_ratio<1]', sel)
            self.assertNotIn('avc1', sel)
        social_sel = D.mp4_format_selector('1080', social=True)
        self.assertIn('width<=1080][aspect_ratio<1]', social_sel)
        best_sel = D.mp4_format_selector('best', social=False)
        self.assertNotIn('height<=', best_sel)
        self.assertNotIn('avc1', best_sel)
        # Resolution always takes priority so 4K/2K is never capped to 1080p H.264.
        self.assertEqual(D.mp4_format_sort('best')[0], 'res')
        self.assertEqual(D.mp4_format_sort('2160')[0], 'res:2160')
        self.assertIn('vcodec:vp9', D.mp4_format_sort('2160'))
        self.assertEqual(D.mp4_format_sort('1080')[0], 'res:1080')
        self.assertIn('vcodec:avc', D.mp4_format_sort('1080'))
        self.assertTrue(D.is_quicktime_video_codec('avc1.640028'))
        self.assertTrue(D.is_quicktime_video_codec('hvc1.1.6.L120.90'))
        self.assertFalse(D.is_quicktime_video_codec('av01.0.13M.10'))
        self.assertFalse(D.is_quicktime_video_codec('vp09.00.51.08'))
        self.assertFalse(D.is_quicktime_video_codec(None))

    def test_extract_available_qualities(self):
        formats = [
            {'vcodec': 'none', 'acodec': 'mp4a.40.2', 'height': None},
            {'vcodec': 'av01.0.12M.08', 'format_note': '2160p60', 'width': 3840, 'height': 2160},
            {'vcodec': 'vp9', 'format_note': '1440p', 'width': 2560, 'height': 1440},
            {'vcodec': 'avc1.640028', 'format_note': '1080p', 'width': 1920, 'height': 1080},
            {'vcodec': 'avc1.4d401f', 'width': 1280, 'height': 720},
            {'vcodec': 'avc1.4d401e', 'width': 640, 'height': 360},
        ]
        self.assertEqual(D.extract_available_qualities(formats), [2160, 1440, 1080, 720, 360])
        # Portrait Short (1080x1920) should resolve to 1080p, not 1920p.
        self.assertEqual(D.extract_available_qualities([{'vcodec': 'avc1', 'width': 1080, 'height': 1920}]), [1080])

    def test_probe_cache_roundtrip(self):
        url = 'https://youtu.be/BaW_jenozKc'
        info = {
            'title': '4K Test',
            'duration': 120,
            'formats': [
                {'format_id': '315', 'url': 'https://cdn.example/v4k', 'ext': 'webm', 'vcodec': 'vp9', 'acodec': 'none', 'width': 3840, 'height': 2160, 'fps': 60, 'tbr': 20000, 'filesize': 50_000_000, 'protocol': 'https'},
                {'format_id': '137', 'url': 'https://cdn.example/v1080', 'ext': 'mp4', 'vcodec': 'avc1', 'acodec': 'none', 'width': 1920, 'height': 1080, 'fps': 30, 'tbr': 4000, 'filesize': 10_000_000, 'protocol': 'https'},
                {'format_id': '140', 'url': 'https://cdn.example/a140', 'ext': 'm4a', 'vcodec': 'none', 'acodec': 'mp4a.40.2', 'abr': 128, 'filesize': 2_000_000, 'protocol': 'https'},
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            cache_file = Path(td) / 'probe-cache.json'
            with patch.object(D, 'PROBE_CACHE_PATH', cache_file):
                D.save_probe_cache(url, info)
                hit4k = D.load_probe_cache(url, '2160')
                self.assertIsNotNone(hit4k)
                self.assertEqual(hit4k['requested_formats'][0]['format_id'], '315')
                self.assertEqual(hit4k['requested_formats'][1]['format_id'], '140')
                hit1080 = D.load_probe_cache(url, '1080')
                self.assertEqual(hit1080['requested_formats'][0]['format_id'], '137')
                hit_mp3 = D.load_probe_cache(url, media_format='mp3')
                self.assertIsNotNone(hit_mp3)
                self.assertEqual(hit_mp3['audio_format']['format_id'], '140')
                # Multi-URL LRU keeps previous URL when a second URL is cached
                url2 = 'https://youtu.be/jNQXAC9IVRw'
                D.save_probe_cache(url2, info)
                self.assertIsNotNone(D.load_probe_cache(url, '1080'))
                self.assertIsNotNone(D.load_probe_cache(url2, '2160'))

    def test_fast_download_stream_parallel_range_http(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        payload = bytes(range(256)) * 1024  # 256 KB deterministic payload

        failed_once = {'done': False}

        class RangeHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                rng = self.headers.get('Range', '')
                # Simulate a transient 503 on the very first request to verify retry + byte accounting
                if not failed_once['done']:
                    failed_once['done'] = True
                    self.send_response(503)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                if rng.startswith('bytes='):
                    s_str, _, e_str = rng[6:].partition('-')
                    start = int(s_str)
                    end = int(e_str) if e_str else len(payload) - 1
                    chunk = payload[start:end + 1]
                    self.send_response(206)
                    self.send_header('Content-Range', f'bytes {start}-{end}/{len(payload)}')
                    self.send_header('Content-Length', str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                else:
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), RangeHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                dest = work / 'out.bin'
                ok = D.fast_download_stream(
                    f'http://127.0.0.1:{port}/video.mp4', {}, dest, len(payload), work,
                    workers=4, chunk_size=65536,
                )
                self.assertTrue(ok)
                self.assertEqual(dest.read_bytes(), payload)
        finally:
            server.shutdown()
            server.server_close()

    def test_fast_download_verifies_offsets_before_writing(self):
        from unittest.mock import MagicMock
        url = 'https://video.example.invalid/media.mp4?token=SECRET'
        for content_range, payload in [('bytes 3-5/6',b'abc'),('bytes 0-2/9',b'abc'),
                                       ('',b'abc'), ('bytes 0-2/6',b'abcd')]:
            with self.subTest(content_range=content_range),tempfile.TemporaryDirectory() as td:
                root = Path(td)
                response = MagicMock(status_code=206,headers={'Content-Range':content_range})
                response.__enter__.return_value = response
                response.iter_content.return_value = [payload]
                with patch('requests.Session.get',return_value=response) as get:
                    self.assertFalse(D.fast_download_stream(url,{},root/'out',6,root,workers=1,chunk_size=3))
                self.assertFalse((root/'out').exists())
                get.assert_called_once()

    def test_fast_download_no_retry_or_downgrade_on_denial(self):
        from unittest.mock import MagicMock
        import requests
        url = 'https://video.example.invalid/media.mp4?token=SECRET'
        for code, mime, error in [(403,'text/html',requests.HTTPError),(429,'text/html',requests.HTTPError),
                                   (200,'text/html',D.UnexpectedMediaResponse),(200,'application/json',D.UnexpectedMediaResponse)]:
            with self.subTest(code=code,mime=mime),tempfile.TemporaryDirectory() as td:
                root = Path(td)
                response = MagicMock(status_code=code, headers={'Content-Type':mime})
                response.__enter__.return_value = response
                response.iter_content.return_value = [b'abc']
                with patch('requests.Session.get',return_value=response) as get, self.assertRaises(error) as caught:
                    D.fast_download_stream(url,{},root/'out',3,root,workers=1,chunk_size=3)
                self.assertFalse((root/'out').exists())
                self.assertNotIn('SECRET', str(caught.exception))
                get.assert_called_once()

    def test_local_files_conversion_and_apfs_publish(self):
        ffmpeg = ROOT / 'macos/bin' / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
        if not ffmpeg.is_file():
            self.skipTest('FFmpeg is required for LocalFiles test')
        from core import LocalFiles
        import time
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            wav = base / 'sample.wav'
            subprocess.run([str(ffmpeg), '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', str(wav)], check=True)
            lf = LocalFiles(ffmpeg)
            lf.add([str(wav)])
            lf.start()
            deadline = time.monotonic() + 15
            while lf.busy and time.monotonic() < deadline:
                lf.tick()
                time.sleep(0.05)
            self.assertFalse(lf.busy)
            self.assertEqual(lf.items[0]['status'], 'Completat')
            self.assertTrue(Path(lf.output).is_file())
            self.assertEqual(Path(lf.output).suffix, '.mp3')
            self.assertTrue(wav.is_file())

    def test_updater_versions_state_and_broken_override_rollback(self):
        import updater as U
        self.assertGreater(U.parse_version('v4.6.0'), U.parse_version('4.5'))
        self.assertGreater(U.parse_version('2026.12.6'), U.parse_version('2026.10.26'))
        self.assertEqual(U.parse_version('4.5.0'), (4, 5, 0))
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            state_file = base / 'update_state.json'
            self.assertTrue(U.should_auto_check(72.0, state_path=state_file))
            U.mark_auto_checked(state_path=state_file)
            self.assertFalse(U.should_auto_check(72.0, state_path=state_file))
            # Simulate a broken engine override -> activate_engine_override must roll it back cleanly
            broken_dir = base / 'engine'
            (broken_dir / 'yt_dlp').mkdir(parents=True)
            (broken_dir / 'yt_dlp' / '__init__.py').write_text('raise RuntimeError("corrupt")\n', encoding='utf-8')
            saved_mods = {k: sys.modules.pop(k) for k in list(sys.modules) if k == 'yt_dlp' or k.startswith('yt_dlp.')}
            try:
                ok = U.activate_engine_override(broken_dir)
                self.assertFalse(ok)
                self.assertFalse(broken_dir.exists())
                self.assertTrue((base / 'engine.broken').is_dir())
            finally:
                sys.modules.update(saved_mods)

    def test_extract_quality_details_estimates_times(self):
        info = {
            'duration': 600,
            'formats': [
                {'vcodec': 'vp9', 'acodec': 'none', 'width': 3840, 'height': 2160, 'fps': 30, 'filesize': 400_000_000, 'protocol': 'https'},
                {'vcodec': 'avc1.640028', 'acodec': 'none', 'width': 1920, 'height': 1080, 'fps': 30, 'filesize': 100_000_000, 'protocol': 'https'},
                {'vcodec': 'none', 'acodec': 'mp4a.40.2', 'filesize': 10_000_000, 'protocol': 'https'},
            ],
        }
        details = D.extract_quality_details(info)
        self.assertEqual([d['height'] for d in details], [2160, 1080])
        self.assertTrue(details[0]['needsConvert'])
        self.assertFalse(details[1]['needsConvert'])
        self.assertGreater(details[0]['seconds'], 120)
        self.assertLess(details[1]['seconds'], 20)

    def test_spotify_rejects_wrong_recordings(self):
        track = S.Track('4cOdK2wGLETKBW3PvgPWqT', 'Example', ('Artist',), 180)
        info = dict(id='BaW_jenozKc', title='Example', channel='Artist - Topic', duration=180)
        self.assertIsNotNone(S.match_score(track, info))
        for change in [dict(duration=190), dict(title='Example (Live)'), dict(channel='Other - Topic'),
                       dict(title='Example (Remix)'), dict(is_live=True), dict(id='../../bad')]:
            with self.subTest(change=change):
                self.assertIsNone(S.match_score(track, {**info, **change}))

    def test_all_platforms_convert_and_save_real_mp3(self):
        ffmpeg = ROOT / 'macos/bin' / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
        if not ffmpeg.is_file():
            self.skipTest('FFmpeg is required for conversion integration')
        import yt_dlp
        track = S.Track('4cOdK2wGLETKBW3PvgPWqT', 'Example', ('Artist',), 2)
        info = dict(id='BaW_jenozKc', title='Example', channel='Artist - Topic', duration=2)
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            tone = base / 'tone.wav'
            subprocess.run([str(ffmpeg), '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2', str(tone)], check=True)
            class Extractor:
                urlopen = None  # The fixture returns a finished local file.
                def add_progress_hook(self, hook): pass
                def __init__(self, opts): self.opts = opts
                def __enter__(self): return self
                def __exit__(self, *args): pass
                def extract_info(self, url, download=True):
                    return {**info, 'requested_downloads': [{'filepath': str(tone)}]}
            urls = [URLS[0][0], URLS[2][0], URLS[4][0], 'https://open.spotify.com/track/' + track.id, URLS[7][0]]
            for i, url in enumerate(urls):
                work = base / str(i); work.mkdir()
                with self.subTest(url=url), patch.object(D, 'PROBE_CACHE_PATH', base / 'no-cache.json'), patch.object(yt_dlp, 'YoutubeDL', Extractor), patch.object(D, 'options', return_value={}), patch.object(S, 'resolve', return_value=(track, info)):
                    ready = D.download(url, work / 'ready', work, ffmpeg)
                    self.assertTrue(ready.is_file())
                    self.assertEqual(ready.suffix, '.mp3')
                    target = work / 'saved.mp3'
                    D.save_prepared(ready, target, work)
                    self.assertEqual(ready.read_bytes(), target.read_bytes())
                    from mutagen.mp3 import MP3
                    audio = MP3(target)
                    self.assertEqual(audio.info.channels, 2)
                    self.assertAlmostEqual(audio.info.bitrate, 320000, delta=1000)
                    self.assertGreater(audio.info.length, 1.9)
                    if i == 3:
                        self.assertEqual(str(audio.tags['TIT2']), track.title)
                        self.assertTrue((work / 'match.json').is_file())

    def test_video_platforms_prepare_and_save_real_mp4(self):
        ffmpeg = ROOT / 'macos/bin' / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
        if not ffmpeg.is_file():
            self.skipTest('FFmpeg is required for MP4 integration')
        import yt_dlp
        info = dict(id='BaW_jenozKc', title='Sample Video', channel='Example', duration=2)
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            clip = base / 'clip.mp4'
            subprocess.run([
                str(ffmpeg), '-v', 'error',
                '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=15:duration=1',
                '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1',
                '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                '-c:a', 'aac', '-b:a', '128k',
                '-movflags', '+faststart', str(clip),
            ], check=True)
            seen_formats = []
            class Extractor:
                urlopen = None  # The fixture returns a finished local file.
                def add_progress_hook(self, hook): pass
                def __init__(self, opts):
                    self.opts = opts
                    seen_formats.append(opts.get('format'))
                def __enter__(self): return self
                def __exit__(self, *args): pass
                def extract_info(self, url, download=True):
                    return {**info, 'requested_downloads': [{'filepath': str(clip)}]}
            video_urls = [URLS[0][0], URLS[2][0], URLS[4][0], URLS[7][0]]
            for i, url in enumerate(video_urls):
                work = base / f'v{i}'; work.mkdir()
                with self.subTest(url=url), patch.object(D, 'PROBE_CACHE_PATH', base / 'no-cache.json'), patch.object(yt_dlp, 'YoutubeDL', Extractor), patch.object(D, 'options', return_value={}):
                    ready = D.download(url, work / 'ready', work, ffmpeg, media_format='mp4', quality='720')
                    self.assertTrue(ready.is_file())
                    self.assertEqual(ready.suffix, '.mp4')
                    D.validate_mp4(ready)
                    target = work / 'saved.mp4'
                    D.save_prepared(ready, target, work)
                    self.assertEqual(ready.read_bytes(), target.read_bytes())
            self.assertTrue(all(f and 'height<=720' in f for f in seen_formats))


if __name__ == '__main__':
    unittest.main()
