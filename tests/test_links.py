"""Routing, Spotify identity checks and real FFmpeg/save integration.

The extractor fixture uses a generated tone; it does not prove live site access.
"""
from pathlib import Path
import json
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
            self.assertIn(f'height<={q}', sel)
            self.assertNotIn('avc1', sel)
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
        ffmpeg = ROOT / 'macos/bin/ffmpeg'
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
                def __init__(self, opts): self.opts = opts
                def __enter__(self): return self
                def __exit__(self, *args): pass
                def extract_info(self, url, download=True):
                    return {**info, 'requested_downloads': [{'filepath': str(tone)}]}
            urls = [URLS[0][0], URLS[2][0], URLS[4][0], 'https://open.spotify.com/track/' + track.id, URLS[7][0]]
            for i, url in enumerate(urls):
                work = base / str(i); work.mkdir()
                with self.subTest(url=url), patch.object(yt_dlp, 'YoutubeDL', Extractor), patch.object(D, 'options', return_value={}), patch.object(S, 'resolve', return_value=(track, info)):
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
        ffmpeg = ROOT / 'macos/bin/ffmpeg'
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
                with self.subTest(url=url), patch.object(yt_dlp, 'YoutubeDL', Extractor), patch.object(D, 'options', return_value={}):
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
