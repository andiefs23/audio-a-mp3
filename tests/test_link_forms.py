"""Equivalent links must keep their identity through both engines without network access."""
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
import io
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/p) for p in ('macos', 'macos/network', 'windows/payload/network')]
import Download as D
import WindowsNetwork
from platforms import platform_index
from yt_dlp import YoutubeDL
from yt_dlp.extractor import get_info_extractor

VIDEO = 'BaW_jenozKc'
WATCH = 'https://www.youtube.com/watch?v=' + VIDEO
SHARE = 'https://m.instagram.com/share/reel/Testing1/?igsh=PRIVATE'
ORIGIN = 'https://www.instagram.com/share/reel/Testing1/'


def moved(*locations, code=302):
    headers = Message()
    for location in locations:
        headers['Location'] = location
    return code, headers


def browser(urls):
    js = ("const p = require('./macos/ui/platforms.js');"
          "console.log(JSON.stringify(JSON.parse(require('fs').readFileSync(0,'utf-8')).map(p.detect)))")
    return json.loads(subprocess.check_output(['node', '-e', js], cwd=ROOT, input=json.dumps(urls).encode()))


class Forms(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('unexpected network')))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(D, 'PROBE_CACHE_PATH', self.folder/'cache.json'))
        self.enterContext(patch.object(D, 'ytdlp_cache_dir', return_value=False))
        self.enterContext(patch.object(D, 'instagram_session', return_value=None))

    def test_mobile_and_desktop_route_to_the_platform_extractor(self):
        # Keep independent example hosts here, so a change to the trusted list cannot hide lost support.
        urls = []
        indices = []
        def check(hosts, patterns, idx):
            for host in hosts:
                for path, key in patterns:
                    url = 'https://' + host + '/' + path
                    with self.subTest(url=url):
                        self.assertEqual(platform_index(url), idx)
                        self.assertEqual(D.validate_url(url), 'media')
                        dest = D.media_url(url)
                        self.assertTrue(get_info_extractor(key).suitable(dest), (key, dest))
                        self.assertEqual(D.media_url(dest), dest)
                        urls.append(url)
                        indices.append(idx)
        check(('youtube.com', 'm.youtube.com', 'music.youtube.com', 'www.youtube.com'),
              [(p + VIDEO, 'Youtube') for p in ('watch?v=', 'shorts/', 'live/', 'embed/')], 0)
        check(('youtu.be', 'www.youtu.be'), [(VIDEO, 'Youtube')], 0)
        check(('x.com', 'www.x.com', 'twitter.com', 'www.twitter.com', 'm.twitter.com',
               'mobile.twitter.com', 'm.x.com', 'mobile.x.com'),
              [(p + '/113357', 'Twitter') for p in ('news/status', 'news/statuses', 'i/status',
                                                     'i/web/status', 'statuses')], 1)
        check(('instagram.com', 'm.instagram.com', 'www.instagram.com'),
              [('p/Post123/', 'Instagram'), ('reels/Name_1/', 'Instagram'),
               ('stories/channel/123/', 'InstagramStory'), ('and.ie/reel/Movie-1/', 'Instagram')], 2)
        check(('tiktok.com', 'www.tiktok.com', 'm.tiktok.com'),
              [('@user/video/1234', 'TikTok'), ('t/ABCD1234/', 'TikTokVM'), ('v/1234.html', 'TikTok'),
               ('video/1234', 'TikTok'), ('share/video/1234', 'TikTok')], 4)
        check(('vm.tiktok.com', 'vt.tiktok.com'), [('ABCD1234/', 'TikTokVM')], 4)
        self.assertEqual(len(urls), 87)
        self.assertEqual(browser(urls), indices)
        with YoutubeDL(D.options(self.folder, WATCH)) as ydl:
            self.assertNotIn('Generic', ydl._ies)

    def test_same_id_part_and_user_survive_normalization(self):
        for pasted, wanted in [
            ('m.twitter.com/user/statuses/1987/video/2?s=20&t=PRIVATE', 'm.twitter.com/user/status/1987/video/2'),
            ('mobile.x.com/i/web/status/1987/photo/3', 'mobile.x.com/i/web/status/1987/photo/3'),
            ('www.youtu.be:443/'+VIDEO+'?si=PRIVATE&t=3#t=4', 'www.youtube.com/watch?v='+VIDEO+'&t=3#t=4'),
            ('m.instagram.com/u.4/reel/Ab_c-d/?img_index=2&igsh=PRIVATE',
             'www.instagram.com/u.4/reel/Ab_c-d/?img_index=2'),
            ('m.instagram.com/stories/Name.1/456/?igshid=PRIVATE', 'www.instagram.com/stories/Name.1/456/'),
            ('m.tiktok.com/v/1987.html?_r=1&_t=PRIVATE', 'www.tiktok.com/share/video/1987'),
            ('vm.tiktok.com/ZGe-abc12/', 'vm.tiktok.com/ZGe-abc12/'),
            ('www.tiktok.com/t/ZTR-abc12/', 'www.tiktok.com/t/ZTR-abc12/'),
            ('tiktok.com/@artist_4/video/1987?desc=x%26y&_t=PRIVATE', 'www.tiktok.com/@artist_4/video/1987?desc=x%26y'),
        ]:
            with self.subTest(pasted=pasted):
                self.assertEqual(D.media_url('https://'+pasted), 'https://'+wanted)

    def test_unsafe_authorities_rejected_before_probe_or_session(self):
        invalid = ['https://' + host + '/p/ABC/' for host in (
            'instagram.com.invalid', '@instagram.com', 'm.instagram.com:0', 'www.m.instagram.com',
            'instagr%61m.com', 'instagram.com:0443', 'x.com@instagram.com', 'instagram.com:',
            'instagram.com\\@untrusted.invalid', 'instag\x00ram.com', 'instagram.com\n',
        )]
        self.assertEqual(browser(invalid), [-1]*len(invalid))
        for url in invalid:
            with self.subTest(url=url):
                self.assertIsNone(platform_index(url))
                with self.assertRaises(ValueError):
                    D.media_url(url)
        D.instagram_session.assert_not_called()

    def test_not_a_video_or_ambiguous_clip_never_goes_to_generic(self):
        for page in ('m.tiktok.com/@abc/photo/124', 'tiktok.com/music/124', 'tiktok.com/video/1x',
                     'www.tiktok.com/@news/video/12/more', 'vm.tiktok.com/more/1', 'x.com/prof/status/1/other',
                     'x.com/p/statuses/111video', 'x.com/a/status/111/video/0', 'instagram.com/reels/audio/123/',
                     'instagram.com/../p/ABC/', 'instagram.com/stories/highlights/987/',
                     'instagram.com/reel/ABC/?img_index=0', 'instagram.com/p/ABC/?img_index=2&img_index=1',
                     'youtube.com/embed/videoseries', 'youtu.be/'+VIDEO+'?v=bbbbbbbbbbb',
                     'youtube.com/watch?v='+VIDEO+'&v=bbbbbbbbbbb', 'youtube.com/live/short'):
            with self.subTest(page=page), self.assertRaises(D.MediaLinkError):
                D.validate_url('https://' + page)
        with self.assertRaisesRegex(D.MediaLinkError, 'fotos'):
            D.download('https://www.tiktok.com/@abc/photo/124', self.folder/'out', self.folder)
        D.instagram_session.assert_not_called()

    def test_probe_retains_the_original_address_for_the_ui_and_only_the_video_for_the_cache(self):
        url = 'https://www.youtu.be/' + VIDEO + '?si=PRIVATE&t=2'
        audio = dict(url='https://cdn.invalid/audio', protocol='https', format_id='140', filesize=2048,
                     acodec='mp4a', vcodec='none', ext='m4a')
        info = dict(id=VIDEO, title='Prova', formats=[audio])
        with patch.object(YoutubeDL, 'extract_info', return_value=info) as extract:
            data = json.loads(D.probe_qualities(url, self.folder).read_text(encoding='utf-8'))
        extract.assert_called_once_with(WATCH + '&t=2', download=False)
        self.assertEqual(data['url'], url)
        D.save_probe_cache(url, info)
        self.assertNotIn('PRIVATE', D.PROBE_CACHE_PATH.read_text(encoding='utf-8'))
        self.assertEqual(D.load_probe_cache(WATCH, media_format='mp3')['audio_format']['format_id'], '140')
        self.assertIsNone(D.load_probe_cache(WATCH.replace(VIDEO, 'abcdefghijk'), media_format='mp3'))
        D.forget_failed_probe('https://m.youtube.com/shorts/'+VIDEO, {audio['url']})
        self.assertIsNone(D.load_probe_cache(WATCH, media_format='mp3'))

    def test_instagram_only_accepts_explicit_same_site_post(self):
        with patch.object(D, '_share_response', side_effect=[
                moved('/share/TokenAgain/', code=307), moved('https://instagram.com/p/ActualId/?igshid=PRIVATE')
        ]) as follow:
            self.assertEqual(D.validate_url(SHARE), 'share')
            follow.assert_not_called()
            self.assertEqual(D._download_url(SHARE), 'https://www.instagram.com/p/ActualId/')
            self.assertEqual([call.args[0] for call in follow.call_args_list],
                             [ORIGIN, 'https://www.instagram.com/share/TokenAgain/'])
        D.instagram_session.assert_not_called()

    def test_instagram_stops_at_untrusted_or_ambiguous_redirects(self):
        for response in (moved('/accounts/login/?next=/p/test/'), moved('http://www.instagram.com/p/test/'),
                         moved('/stories/user/123/'), moved('//example.invalid/p/test/'), moved(ORIGIN),
                         moved('https://instagram.com@other.invalid/p/test/'), moved('https://x.com/a/status/1'),
                         moved('/p/A/', '/p/B/'), moved('/p/fake/', code=200), moved(code=403), moved(code=407)):
            with self.subTest(code=response[0]), patch.object(D, '_share_response', return_value=response) as step:
                with self.assertRaises(D.MediaLinkError) as err:
                    D._download_url(SHARE)
                step.assert_called_once_with(ORIGIN)
                self.assertNotIn('Testing1', str(err.exception))
                self.assertNotIn('PRIVATE', str(err.exception))
        D.instagram_session.assert_not_called()

    def test_share_uses_winhttp_or_platform_trust_without_opening_a_session(self):
        code, headers = moved('/reel/RealPublicClip/')
        for windows in (True, False):
            with self.subTest(windows=windows), patch.object(D, 'os', SimpleNamespace(name='nt' if windows else 'posix')), \
                    patch.object(WindowsNetwork, 'get_api') as win, patch('urllib.request.build_opener') as build:
                raw = io.BytesIO(b'unused')
                win.return_value.open.return_value = raw, headers, code
                build.return_value.open.side_effect = HTTPError(ORIGIN, code, 'Moved', headers, raw)
                self.assertEqual(D._share_response(ORIGIN), (code, headers))
                self.assertTrue(raw.closed)
                if windows:
                    build.assert_not_called()
                    args = win.return_value.open.call_args.args
                    self.assertEqual(args[:2], (ORIGIN, 'GET'))
                    sent = args[2]
                else:
                    win.assert_not_called()
                    self.assertIsNone(build.call_args.args[0].redirect_request())
                    request = build.return_value.open.call_args.args[0]
                    self.assertEqual(request.full_url, ORIGIN)
                    sent = request.headers
                self.assertEqual(set(k.lower() for k in sent), {'accept', 'accept-encoding', 'user-agent'})

    def test_share_needing_sign_in_explains_how_to_get_a_direct_link_once(self):
        for reply in (moved(code=401), moved('/accounts/login/?next=/reel/Name/')):
            with patch.object(D, '_share_response', return_value=reply) as lookup:
                with self.assertRaisesRegex(D.MediaLinkError, 'compte.*directa'):
                    D.download(SHARE, self.folder/'out', self.folder)
                lookup.assert_called_once_with(ORIGIN)
        D.instagram_session.assert_not_called()

    def test_engine_keeps_photos_in_carousel_slot_numbers(self):
        from yt_dlp.extractor.instagram import InstagramIE
        product = dict(user=dict(username='example'), carousel_media=[
            dict(pk='101', image_versions2=dict(candidates=[dict(url='https://cdn.invalid/still.jpg')])),
            dict(pk='102', video_versions=[dict(url='https://cdn.invalid/first.mp4')]),
            dict(pk='103', video_versions=[dict(url='https://cdn.invalid/last.mp4')])])
        playlist = InstagramIE()._extract_product(product, video_id='example', get_comments=False)
        entries = playlist['entries']
        self.assertEqual(len(entries), 3)
        self.assertFalse(entries[0]['formats'])
        self.assertEqual(entries[1]['formats'][0]['url'], 'https://cdn.invalid/first.mp4')
        self.assertEqual(entries[2]['formats'][0]['url'], 'https://cdn.invalid/last.mp4')
