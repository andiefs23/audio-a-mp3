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
                    'https://open.spotify.com/track/short']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                D.validate_url(url)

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
            urls = [URLS[0][0], URLS[2][0], URLS[4][0], 'https://open.spotify.com/track/' + track.id]
            for i, url in enumerate(urls):
                work = base / str(i); work.mkdir()
                with self.subTest(url=url), patch.object(yt_dlp, 'YoutubeDL', Extractor), patch.object(D, 'options', return_value={}), patch.object(S, 'resolve', return_value=(track, info)):
                    ready = D.download(url, work / 'ready', work, ffmpeg)
                    self.assertTrue(ready.is_file())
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


if __name__ == '__main__':
    unittest.main()
