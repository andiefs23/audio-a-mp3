"""Offline X transfer through yt-dlp and the Windows handler with synthetic bytes."""
from email.message import Message
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'macos'), str(ROOT/'macos/network'), str(ROOT/'windows/payload/network')]
import Download as D
import WindowsNetwork as W
from yt_dlp import YoutubeDL
from yt_dlp.networking import Request

POST = 'https://x.com/fixture/status/123456789'
MEDIA = 'https://video.twimg.com/fixture/clip.mp4?token=PRIVATE'
PAGE = b'<body onload="window.example()">PRIVATE</body>'.ljust(378, b' ')
FFMPEG = ROOT/'macos/bin'/('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')


class XResponse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def transfer(self, fmt, mime, body, *, backup=None):
        work = self.root / 'work'
        output = self.root / 'ready'
        stream = io.BytesIO(body)
        headers = Message()
        headers['Content-Type'] = mime
        headers['Content-Length'] = str(len(body))
        api = Mock()
        api.open.return_value = (stream, headers, 200)
        api.proxy_summary.return_value = 'WinHTTP de prova'
        urls = [MEDIA]
        formats = [{'url':MEDIA, 'format_id':'mp4', 'ext':'mp4', 'height':720,
                    'width':1280, 'vcodec':'h264', 'acodec':'aac'}]
        if backup is not None:
            urls.append(MEDIA.replace('clip.', 'alternate.'))
            formats.append({**formats[0], 'url':urls[1], 'format_id':'backup','height':360,'width':640})
            other = Message()
            other['Content-Type'] = mime
            other['Content-Length'] = str(len(backup))
            api.open.side_effect = [(stream,headers,200),(io.BytesIO(backup),other,200)]

        def metadata(ydl, url, download=True, **kwargs):
            self.assertEqual(url, POST)
            return ydl.process_ie_result({
                'id': '123456789', 'title': 'Prova X', 'extractor': 'twitter',
                'extractor_key': 'Twitter', 'webpage_url': POST, 'duration': 1,
                'formats': [f.copy() for f in formats],
            }, download=download)

        def send(ydl, request):
            self.assertIn(request.url, urls)
            return ydl._request_director.handlers['Windows'].send(request)

        argv = ['worker', 'prepare', POST, str(output), str(work), '--format', fmt]
        with patch.object(W, '_API', api), patch.object(YoutubeDL, 'extract_info', metadata), \
                patch.object(YoutubeDL, 'urlopen', send), patch.object(sys, 'argv', argv):
            code = D.main()
        result = (work/'result.txt').read_text(encoding='utf-8')
        self.assertEqual([call.args[0] for call in api.open.call_args_list],urls,result)
        for call in api.open.call_args_list:
            self.assertEqual(call.args[1], 'GET')
            self.assertNotIn('range', {k.lower() for k in call.args[2]})
        self.assertFalse((work/'media').exists())
        return code, result, stream.closed

    @unittest.skipUnless(FFMPEG.is_file(), 'FFmpeg required')
    def test_bad_audio_is_not_silence_and_fallback_uses_another_file(self):
        source, broken = self.root/'clip.mp4', self.root/'error.mp4'
        subprocess.run([FFMPEG,'-v','error','-f','lavfi','-i','testsrc2=s=160x96:r=25:d=1',
                        '-f','lavfi','-i','sine=r=48000:d=1','-c:v','libx264','-c:a','aac',source],
                       check=True,timeout=15)
        subprocess.run([FFMPEG,'-v','error','-i',source,'-c','copy','-bsf:a','noise=amount=1',broken],
                       check=True,timeout=15)
        for fmt in ('mp3','mp4'):
            with self.subTest(fmt=fmt):
                code, result, _ = self.transfer(fmt,'video/mp4',broken.read_bytes())
                self.assertEqual(code,1,result)
                self.assertIn('àudio',result.splitlines()[1])
                self.assertNotRegex(result, 'no té so|PRIVATE|buida|twimg')
                self.assertFalse(list((self.root/'work').glob('converted.*')))
                code, result, _ = self.transfer(fmt,'video/mp4',broken.read_bytes(),backup=source.read_bytes())
                self.assertEqual(code,0,result)
                ready = Path(result.splitlines()[1])
                subprocess.run([FFMPEG,'-v','error','-xerror','-i',ready,'-map','0:a:0','-f','null','-'],
                               check=True,timeout=15)
        print('[X] single GET on damaged audio, distinct playable fallback for MP3 and MP4')

    @unittest.skipUnless(FFMPEG.is_file(), 'FFmpeg required')
    def test_digital_silence_is_reported_without_disabling_save(self):
        from core import Row
        clip = self.root/'post.mp4'
        subprocess.run([str(FFMPEG),'-v','error','-f','lavfi','-i','color=s=160x96:r=25:d=1',
                        '-f','lavfi','-i','anullsrc=r=44100:cl=stereo:d=1',
                        '-c:v','libx264','-c:a','aac',clip], check=True, timeout=15)
        code, result, _ = self.transfer('mp3','video/mp4',clip.read_bytes())
        self.assertEqual(code,0,result)
        row = Row(ROOT/'macos',1,mode='prepare',work=self.root/'work',process=Mock())
        row.tick()
        self.assertIn('silenci',row.message)
        self.assertTrue(row.ready)
        self.assertFalse(row.error or row.auth_needed)
        path = self.root/'Silenci.mp3'
        D.save_prepared(Path(row.ready),path,row.work)
        self.assertEqual(path.read_bytes(),Path(row.ready).read_bytes())

    def test_silent_video_is_not_retried_as_audio(self):
        clip = self.root/'silent.mp4'
        subprocess.run([str(FFMPEG),'-v','error','-f','lavfi','-i','testsrc2=size=160x96:rate=25:duration=1',
                        '-an','-c:v','libx264',str(clip)],check=True,timeout=15)
        code, result, _ = self.transfer('mp3','video/mp4',clip.read_bytes())
        self.assertEqual(code,1)
        self.assertIn('no té so',result)

    def test_windows_uses_configured_client_even_with_a_warm_cache(self):
        # A second HTTP stack inside the fast path used to ignore the
        # Windows automatic proxy during playback and downloads.
        posts = (POST, 'https://youtu.be/abcdefghijk', 'https://www.instagram.com/p/ABC/',
                 'https://www.tiktok.com/@demo/video/123456789')
        class StopHere(Exception):
            pass
        for platform in ('nt', 'posix'):
            for url in posts:
                if platform != 'nt' and 'youtu.be/' in url:
                    continue
                for fmt in ('mp3', 'mp4'):
                    with self.subTest(platform=platform, url=url, fmt=fmt), \
                            patch.object(D,'os',wraps=os) as runtime, \
                            patch.object(D,'load_probe_cache') as cache, \
                            patch.object(D,'fast_download_stream') as fast, \
                            patch.object(D,'options',return_value={}), \
                            patch.object(YoutubeDL, 'extract_info',side_effect=StopHere) as get:
                        runtime.name = platform
                        with self.assertRaises(StopHere):
                            D.download(url,self.root/'output',self.root,FFMPEG,media_format=fmt)
                        cache.assert_not_called()
                        fast.assert_not_called()
                        # The alternate public URL must still go through the configured
                        # client, for this exact video, on both output paths.
                        expected = ('https://www.youtube.com/watch?v=abcdefghijk'
                                    if url == 'https://youtu.be/abcdefghijk' else url)
                        get.assert_called_once_with(expected, download=True)

    def test_interstitial_never_reaches_converter(self):
        for fmt in ('mp3', 'mp4'):
            for mime, body in [('video/mp4', PAGE), ('application/octet-stream', PAGE),
                               ('text/HTML; charset=utf-8', b'PRIVATE'.ljust(378))]:
                with self.subTest(fmt=fmt, mime=mime), patch.object(D, 'convert_media') as audio, \
                        patch.object(D, 'convert_video_mp4') as video, patch.dict(sys.modules, {'BrowserMedia': Mock()}):
                    code, result, closed = self.transfer(fmt, mime, body)
                    self.assertEqual(code, 1, result)
                    self.assertTrue(result.startswith('ERROR\nX/Twitter ('+fmt.upper()+')'), result)
                    self.assertIn('HTML', result)
                    self.assertIn('378 bytes', result)
                    self.assertNotRegex(result, 'PRIVATE|onload|Instagram|al Mac|FFmpeg|moov|twimg|SIGNIN')
                    self.assertFalse((self.root/'ready').exists())
                    self.assertTrue(closed)
                    from core import Row
                    row = Row(ROOT/'macos', 1, mode='prepare', work=self.root/'work', process=Mock())
                    row.tick()
                    self.assertIn('X/Twitter ('+fmt.upper()+')', row.message)
                    self.assertIn('pàgina web',row.message)
                    self.assertNotRegex(row.message,'378|HTML')
                    self.assertIn('HTML',row.error)
                    self.assertIn('378 bytes',row.error)
                    self.assertFalse(row.auth_needed or row.ready or row.busy)
                    audio.assert_not_called()
                    video.assert_not_called()
                    sys.modules['BrowserMedia'].public_media.assert_not_called()

    def test_other_prefixes_and_binary(self):
        path = self.root/'sample'
        for page in [b'', b'\xef\xbb\xbf \r\n<BODY>', b'<!-- redirect -->', b'<script>', b'<!DOCTYPE html>',
                     b'{"error":403}', b'<?xml version="1.0"?>', '<head>'.encode('utf-16')]:
            path.write_bytes(page)
            with self.assertRaises(D.UnexpectedMediaResponse):
                D.check_media_file(path)
        for header in (b'RIFF', b'ID3', b'\x1aE\xdf\xa3', b'\x00\x00\x00\x18ftypisom', b'G'+bytes(187)):
            path.write_bytes(header)
            D.check_media_file(path)

    def test_playlist_and_redirects(self):
        from yt_dlp.networking import Response
        manifest = 'https://video.twimg.com/fixture/list.m3u8'
        for mime, data in [('application/vnd.apple.mpegurl', PAGE), ('text/html', b'PRIVATE'), ('text/plain', b''), ('text/plain', b'    ')]:
            ydl = Mock()
            response = Response(io.BytesIO(data), url=manifest, headers={'Content-Type':mime})
            ydl.urlopen.return_value = response
            with self.assertRaises(D.UnexpectedMediaResponse), D.protect_media_download(ydl, 'X/Twitter (MP4)'):
                ydl.urlopen(Request('https://x.com/redirect')).read()
            self.assertTrue(response.closed)
        data = b'#EXTM3U\n#EXT-X-ENDLIST\n'
        ydl = Mock()
        ydl.urlopen.return_value = Response(io.BytesIO(data), url=manifest, headers={})
        with D.protect_media_download(ydl, 'X/Twitter (MP4)'):
            response = ydl.urlopen(Request(manifest))
            self.assertEqual(response.read(4) + response.read(), data)

    def test_fast_paths_and_story_validate_before_conversion(self):
        def receive(url, headers, target, *args, **kwargs):
            target.write_bytes(PAGE)
            return True

        info = dict(url=MEDIA, protocol='https', filesize=len(PAGE), ext='mp4')
        with patch.object(D, 'fast_download_stream', receive), patch.object(D, 'convert_media') as audio, \
                patch.object(D, 'mux_video_audio_mp4') as video:
            with self.assertRaises(D.UnexpectedMediaResponse):
                D.try_fast_mp3_download({'audio_format':info}, self.root, FFMPEG)
            with self.assertRaises(D.UnexpectedMediaResponse):
                D.try_fast_mp4_download(info, self.root, FFMPEG)
            story = self.root/'story.mp4'
            story.write_bytes(PAGE)
            with self.assertRaises(D.UnexpectedMediaResponse):
                D.validate_mp4(story)
            audio.assert_not_called()
            video.assert_not_called()

    def test_api_json_is_not_media(self):
        ydl = Mock()
        ydl.urlopen.return_value.headers = {'Content-Type':'application/json'}
        response = ydl.urlopen.return_value
        with D.protect_media_download(ydl, 'X/Twitter (MP3)'):
            self.assertIs(ydl.urlopen(Request('https://api.x.com/fixture')), response)
        response.close.assert_not_called()

    def test_x_query_cannot_trigger_instagram(self):
        url = POST + '?ref=instagram.com'
        with patch.object(sys, 'argv', ['worker','prepare',url,str(self.root),str(self.root)]), \
                patch.object(D, 'download', side_effect=ValueError('login required')):
            self.assertEqual(D.main(), 1)
        result = (self.root/'result.txt').read_text(encoding='utf-8')
        self.assertTrue(result.startswith('ERROR\n'))
        self.assertNotIn('Instagram', result)

    @unittest.skipUnless(FFMPEG.is_file(), 'FFmpeg required')
    def test_prepare_save_and_decode(self):
        clip = self.root/'test.mp4'
        subprocess.run([str(FFMPEG), '-v','error','-f','lavfi','-i','testsrc2=size=160x96:rate=25:duration=1',
                        '-f','lavfi','-i','sine=frequency=440:duration=1','-c:v','libx264','-c:a','aac',str(clip)],
                       check=True, timeout=15)
        for fmt in ('mp3','mp4'):
            with self.subTest(fmt=fmt):
                code, result, _ = self.transfer(fmt, 'video/mp4', clip.read_bytes())
                self.assertEqual(code, 0, result)
                ready = Path(result.splitlines()[1])
                target = self.root / ('desat.' + fmt)
                D.save_prepared(ready, target, self.root/'work')
                self.assertEqual(target.read_bytes(), ready.read_bytes())
                args = ['-map', '0:v:0'] if fmt == 'mp4' else []
                subprocess.run([str(FFMPEG), '-v','error','-nostdin','-xerror','-i',str(target),
                                '-map','0:a:0',*args,'-f','null','-'], check=True, timeout=15)
