"""Real yt-dlp downloader/merger, local MP3/MP4 output, entirely in-memory HTTP fixtures."""
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/p) for p in ('macos','macos/network','windows','windows/payload/network')]
from yt_dlp import YoutubeDL
from yt_dlp.networking import Response
import Download as D
import os

FFMPEG = ROOT/"macos/bin"/("ffmpeg.exe" if os.name == "nt" else "ffmpeg")

POSTS = (
    ('Instagram', 'https://www.instagram.com/reel/Fixture123/', 'video.cdninstagram.com'),
    ('TikTok', 'https://www.tiktok.com/@fixture/video/123456789', 'video.tiktokcdn.com'),
    ('X', 'https://x.com/fixture/status/123456789', 'video.twimg.com'),
    ('YouTube', 'https://www.youtube.com/watch?v=abcdefghijk', 'video.googlevideo.com'),
)
HTML = b'<body onload="window.PRIVATE">'.ljust(378, b' ')


def ff(*args):
    return subprocess.check_output([str(FFMPEG), '-hide_banner','-nostdin','-v','error',
                                    '-xerror',*map(str,args)], timeout=25, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


class SocialMedia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        video,audio,low = (cls.root/s for s in ('v.mp4','a.m4a','lo.mp4'))
        ff('-f','lavfi','-i','testsrc2=size=360x640:rate=30000/1001:duration=1.5',
           '-an','-c:v','libx264','-preset','veryfast','-movflags','+faststart',video)
        ff('-f','lavfi','-i','sine=frequency=523:sample_rate=48000:duration=1.5',
           *D.encode_aac(),audio)
        ff('-i',video,'-i',audio,'-vf','scale=180:320','-c:v','libx264','-c:a','copy',low)
        cls.files = {p.name:p.read_bytes() for p in (video,audio,low)}

    def setUp(self):
        self.enterContext(patch('socket.socket.connect',side_effect=AssertionError('unexpected network')))
        self.enterContext(patch.object(D, 'PROBE_CACHE_PATH', self.root/'cache.json'))
        self.enterContext(patch.object(D, 'instagram_session',return_value=None))

    def convert(self, site, fmt, *, offer_low=False, broken=None, quality='best', known_sizes=False,
                original=None, carousel=False):
        name, page, cdn = site
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        work = folder/'work'
        received = []
        def extract(ydl, url, download=True, **kwargs):
            self.assertEqual(url,page)
            def track(filename, video, audio, width=None, height=None):
                return dict(format_id=filename.split('.')[0],url='https://'+cdn+'/'+filename+'?token=PRIVATE',
                            ext=filename.split('.')[-1],protocol='https', width=width,height=height,
                            filesize=len(self.files[filename]) if known_sizes else None,
                            vcodec='avc1.42E01E' if video else 'none', acodec='mp4a.40.2' if audio else 'none')
            formats = [track('v.mp4',True,False,360,640),track('a.m4a',False,True)]
            if offer_low:
                formats.insert(0, track('lo.mp4',True,True,180,320))
            data = dict(id='abcdefghijk', title='Prova vertical', extractor=name.lower(),
                        extractor_key=name,webpage_url=page,duration=1.5,formats=formats)
            if carousel:
                # The first item deliberately cannot be downloaded.
                data = dict(_type='playlist', id='example', title='Prova',
                            extractor='instagram', extractor_key='Instagram',
                            entries=[dict(data, id='still', formats=[]), data])
            return ydl.process_ie_result(data, download=download)

        def transfer(ydl,request):
            target = request.url.split('?',1)[0].split('/')[-1]
            received.append(target)
            body = HTML if target==broken else self.files[target]
            mime = 'audio/mp4' if target.endswith('m4a') else 'video/mp4'
            return Response(io.BytesIO(body),url=request.url,headers={
                'Content-Length':str(len(body)),'Content-Type':mime})

        argv = ['worker','prepare',original or page,str(work/'ready'),str(work),'--format',fmt,'--quality',quality]
        with patch.object(YoutubeDL,'extract_info',extract), patch.object(YoutubeDL,'urlopen',transfer), \
                patch.object(sys,'argv',argv):
            code = D.main()
        lines = (work/'result.txt').read_text(encoding='utf-8').splitlines()
        self.assertEqual(code, int(bool(broken)), [name, received, lines[:3]])
        if broken:
            self.assertIn('pàgina web',lines[1])
            self.assertIn('HTML',lines[2])
            self.assertIn(name,lines[1])
            self.assertNotIn('PRIVATE',' '.join(lines))
            self.assertEqual(received.count(broken),1)
            self.assertFalse((work/'ready').exists())
            return
        self.assertEqual(lines[0],'OK')
        output = folder/('Desat.'+fmt)
        D.save_prepared(Path(lines[1]),output,work)
        raw = ff('-i',output,'-vn','-ar','48000','-ac','1','-f','s16le','-')
        self.assertLessEqual(abs(len(raw)//2 - 72000),1024)
        self.assertGreater(max(memoryview(raw).cast('h')),100)
        if fmt == 'mp4':
            frames = ff('-i',output,'-an','-pix_fmt','gray','-f','rawvideo','-')
            self.assertEqual(len(frames),45*360*640, [name,received])
            self.assertCountEqual(received, ['v.mp4','a.m4a'])
        else:
            self.assertEqual(received, ['a.m4a'])
        return Path(lines[1]),work

    def test_vertical_split_tracks(self):
        for site in POSTS:
            for fmt in ('mp3','mp4'):
                with self.subTest(service=site[0],format=fmt):
                    self.convert(site,fmt)

    def test_mobile_links_reach_the_same_clip_in_both_formats(self):
        examples = ('https://m.instagram.com/reel/Fixture123/?igsh=PRIVATE',
                    'https://m.tiktok.com/@fixture/video/123456789?_t=PRIVATE',
                    'https://x.com/fixture/statuses/123456789?s=20',
                    'https://www.youtu.be/abcdefghijk?si=PRIVATE')
        for site, link in zip(POSTS, examples, strict=True):
            for fmt in ('mp3', 'mp4'):
                with self.subTest(service=site[0],format=fmt):
                    self.convert(site, fmt, original=link)

    def test_link_to_second_carousel_item_does_not_download_first(self):
        site = ('Instagram', 'https://www.instagram.com/p/Fixture123/?img_index=2', POSTS[0][2])
        for fmt in ('mp3', 'mp4'):
            with self.subTest(format=fmt):
                self.convert(site, fmt, carousel=True,
                             original='https://m.instagram.com/p/Fixture123/?igsh=PRIVATE&img_index=2')
