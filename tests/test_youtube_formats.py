"""Local public-entry handoff. No external traffic or browser credentials."""
from pathlib import Path
from email.message import Message
import io
import errno
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/'macos'
sys.path[:0]=[str(APP),str(APP/'network'),str(ROOT/'windows/payload/network')]
import Download as D
import core
import youtube_formats as F
import WindowsNetwork as W
from yt_dlp import YoutubeDL

LINK='https://www.youtube.com/watch?v=XXXXXXXXXXX'
OTHER='https://www.youtube.com/watch?v=YYYYYYYYYYY'
CDN='https://sample.googlevideo.com/videoplayback?fixture='
PLAYLIST='https://manifest.googlevideo.com/api/manifest/hls_playlist/fixture/playlist.m3u8'
FF=APP/'bin'/('ffmpeg.exe' if os.name=='nt' else 'ffmpeg')
QJS=APP/'bin'/('qjs.exe' if os.name=='nt' else 'qjs')


def info():
    return dict(id='X'*11,extractor_key='Youtube',extractor='youtube',webpage_url=LINK,
                duration=1,title='Mostra sense dades personals',availability='public',
                formats=[
                    dict(url=CDN+'audio',protocol='https',format_id='140',ext='m4a',
                         acodec='aac',vcodec='none',abr=128),
                    dict(url=CDN+'video',protocol='https',format_id='18',ext='mp4',
                         vcodec='h264',acodec='aac',height=360,width=640,fps=25)])


class Formats(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file=self.home/F.NAME
        self.entry=info()

    def test_exact_identity_and_private_short_lifetime(self):
        self.assertIsNone(D.PROBE_CACHE_PATH)
        F.store(self.home,LINK+'?ignored',self.entry)
        self.assertFalse(self.file.exists())
        F.store(self.home,LINK+'&si=PRIVATE',self.entry)
        raw=F.from_worker(self.home,LINK)
        self.assertFalse(self.file.exists())
        self.assertNotIn(b'PRIVATE',raw)
        self.assertIsNone(F.read(raw,OTHER))
        self.assertIsNone(F.read(raw,'https://x.com/fixture/status/12345'))
        self.assertEqual(F.read(raw,LINK)['id'],'X'*11)
        now=time.time()
        for stamp in (now-60,now+F.TTL+1):
            with patch.object(F.time,'time',return_value=stamp):
                self.assertIsNone(F.read(raw,LINK))

    def test_refuse_nonpublic_changed_or_malformed_entries(self):
        for extra in ({'extractor_key':'Twitter'},{'extractor':'generic'},{'_type':'playlist'},
                      {'entries':[]},{'has_drm':True},{'age_limit':18},{'is_live':True},
                      {'live_status':'is_upcoming'}, {'availability':'premium_only'},
                      {'availability':'subscriber_only'},{'availability':'private'},{'webpage_url':OTHER},
                      {'duration':float('nan')},{'http_headers':{'Cookie':'SECRET'}},{'cookies':'SECRET'}):
            with self.subTest(extra=extra):
                F.store(self.home,LINK,dict(self.entry,**extra))
                self.assertFalse(self.file.exists())
        for data in (b'{',b'{}',b'[]',b'null',b'X'*(F.MAX_BYTES+1),b'{"created":[],"video":{}}'):
            self.assertIsNone(F.read(data,LINK))

    def test_media_targets_credentials_and_protocol_are_checked_after_serialization(self):
        F.store(self.home,LINK,self.entry)
        raw=json.loads(self.file.read_bytes())
        for extra in (
                {'url':'https://notgooglevideo.com/videoplayback'},
                {'url':CDN.replace('https','http')},
                {'url':'https://a.googlevideo.com@host.invalid/videoplayback'},
                {'url':'https://a.googlevideo.com.example.invalid/videoplayback'},
                {'url':'https://a.googlevideo.com:8443/videoplayback'},
                {'url':CDN.replace('/videoplayback','/other')},
                {'url':CDN+'\nInjected'}, {'format_id':'../other'}, {'ext':'bin'},
                {'protocol':'file'},{'protocol':'m3u8_native'},{'has_drm':True},
                {'fragments':[{}]},{'cookies':'SECRET'},{'http_headers':{'Cookie':'SECRET'}},
                {'http_headers':{'Authorization':'SECRET'}},{'http_headers':{'Proxy-Authorization':'SECRET'}},
                {'http_headers':{'Accept':'video/mp4\r\nCookie: SECRET'}},
                {'http_headers':{'Referer':'https://other.invalid/private'}},
                {'height':'1'},{'height':float('inf')},{'height':-720},{'fps':-1},
                {'url':PLAYLIST.replace('manifest.', 'video.'),'protocol':'m3u8_native'},
                {'url':PLAYLIST.replace('/fixture/', '/../'),'protocol':'m3u8_native'},
                {'http_headers':{'Referer':OTHER}}):
            with self.subTest(extra=extra),patch.dict(raw['video']['formats'][0],extra):
                self.assertIsNone(F.read(json.dumps(raw),LINK))
        raw['video']['formats'][0].update(downloader_options={'test':'SECRET'},
                                         http_headers={'User-Agent':'sample','Session':'SECRET'})
        raw['video']['requested_downloads']=[{'url':'SECRET'}]
        clean=F.read(json.dumps(raw),LINK)
        self.assertNotIn('SECRET',json.dumps(clean))
        self.assertEqual(clean['formats'][0]['http_headers'],{'User-Agent':'sample'})

    def test_explicit_https_port_and_referrer_for_only_the_selected_video(self):
        track=self.entry['formats'][0]
        track.update(url=track['url'].replace('.com/', '.com:443/'),
                     http_headers={'Referer':LINK},preference=-1)
        F.store(self.home,LINK,self.entry)
        self.assertEqual(F.read(F.from_worker(self.home,LINK),LINK)['formats'][0],track)

    def test_marks_never_contain_addresses_and_clear_when_the_link_changes(self):
        p=core.QualityProbe(APP)
        F.store(self.home,LINK,self.entry)
        p.youtube=F.from_worker(self.home,LINK)
        p.url=LINK
        self.assertNotIn(CDN,repr(p))
        self.assertNotIn(CDN,json.dumps(p.state()))
        row=Mock(number=0)
        p.start_media(row,OTHER,'mp4','720')
        self.assertNotIn('youtube',row.start.call_args.kwargs)
        p.reset()
        self.assertIsNone(p.youtube)


class Handoff(unittest.TestCase):
    """The worker reads only its disposable input. yt-dlp still uses WinHTTP."""
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            video=folder/'image.mp4'
            audio=folder/'audio.m4a'
            def ff(*args):
                subprocess.run([FF,'-nostdin','-v','error','-xerror',*args],check=True,timeout=18)
            ff('-f','lavfi','-i','testsrc2=s=640x360:r=25:d=1',
               '-f','lavfi','-i','sine=sample_rate=48000:duration=1','-c:v','libx264','-c:a','aac',video)
            ff('-i',video,'-vn','-c','copy',audio)
            high=folder/'image.ts'
            ff('-i',video,'-vf','scale=1280:720','-c:v','libx264','-preset','ultrafast','-c:a','copy',high)
            playlist=('#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n'
                      '#EXTINF:1.0,\n'+CDN+'part\n#EXT-X-ENDLIST\n').encode()
            cls.sources={CDN+'audio':audio.read_bytes(),CDN+'video':video.read_bytes(),
                         PLAYLIST:playlist,CDN+'part':high.read_bytes()}

    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.probe=core.QualityProbe(APP)
        self.row=core.Row(APP,0)
        self.requests=[]
        self.lookups=[]
        self.entry=info()
        self.refusal=False
        self.enterContext(patch('socket.socket.connect',side_effect=AssertionError('No external network')))
        if os.name!='nt':
            self.enterContext(patch.object(subprocess,'CREATE_NO_WINDOW',0,create=True))
        self.enterContext(patch.object(D,'ytdlp_cache_dir',return_value=False))
        self.enterContext(patch.object(core,'stop_process',return_value=None))
        def metadata(ydl,url,download=True,**kw):
            self.lookups.append(url)
            self.assertEqual(url,LINK)
            self.assertEqual(len(self.lookups),1)
            return ydl.process_ie_result(self.entry,download=download)
        def transfer(client,request):
            self.assertIn(request.url,self.sources)
            return client._request_director.handlers['Windows'].send(request)
        def open_media(url,method,headers,body,timeout):
            self.assertIn(url,self.sources)
            self.assertEqual(method,'GET')
            self.requests.append(url)
            data=b'Forbidden' if self.refusal else self.sources[url]
            hdr=Message()
            hdr['Content-Type']={PLAYLIST:'application/vnd.apple.mpegurl',
                                 CDN+'part':'video/mp2t',CDN+'audio':'audio/mp4'}.get(url,'video/mp4')
            hdr['Content-Length']=str(len(data))
            return io.BytesIO(data),hdr,403 if self.refusal else 200
        self.enterContext(patch.object(W,'_API')).open.side_effect=open_media
        self.enterContext(patch.object(YoutubeDL,'extract_info',metadata))
        self.enterContext(patch.object(YoutubeDL,'urlopen',transfer))
        self.addCleanup(self.close_job)

    def close_job(self):
        if self.row.log and not self.row.log.closed:
            self.row.log.close()
        self.probe.reset()

    def probe_first(self,expected=(360,)):
        work=self.home/'probe'
        work.mkdir()
        D.probe_qualities(LINK,work,QJS)
        self.probe.url=LINK
        self.probe.work=work
        self.probe.process=Mock()
        self.probe.process.poll.return_value=0
        self.probe.loading=True
        self.probe.tick()
        self.assertEqual(self.probe.qualities,list(expected))
        self.assertTrue(self.probe.youtube)
        self.assertFalse((work/F.NAME).exists())

    def prepare(self,fmt,folder,windows=True):
        job=self.home/folder
        job.mkdir()
        self.row.retry_url=LINK
        with patch.object(core.tempfile,'mkdtemp',return_value=str(job)),patch.object(core.subprocess,'Popen') as launch:
            self.probe.start_media(self.row,LINK,fmt,'720')
            self.assertNotIn(CDN,str(launch.call_args))
        with patch.object(D,'os',wraps=os) as platform:
            platform.name='nt' if windows else 'posix'
            out=D.download(LINK,job/'ready',job,ffmpeg=FF,qjs=QJS,media_format=fmt,quality='720')
        self.row.process.poll.return_value=0
        self.probe.tick_row(self.row)
        self.assertTrue(out.is_file())
        self.assertFalse((job/F.NAME).exists())
        self.assertEqual(self.row.ready,str(out))
        subprocess.run([FF,'-nostdin','-v','error','-xerror','-i',out,'-f','null','-'],check=True,timeout=9)

    def test_video_quality_lookup_once_then_two_independent_conversions(self):
        self.probe_first()
        self.prepare('mp4','video')
        self.prepare('mp3','audio')
        self.assertEqual(self.lookups,[LINK])
        self.assertEqual(self.requests,[CDN+'video',CDN+'audio'])

    def test_mixed_protocols_preserve_best_requested_quality_on_both_systems(self):
        self.entry['formats'].append(dict(url=PLAYLIST,protocol='m3u8_native',format_id='95',
            ext='mp4',vcodec='h264',acodec='aac',height=720,width=1280,fps=25,
            http_headers={'Referer':LINK}))
        self.probe_first((720,360))
        for windows in (True,False):
            with self.subTest(windows=windows):
                self.requests.clear()
                self.prepare('mp4','high'+str(windows),windows=windows)
                self.assertEqual(self.lookups,[LINK])
                self.assertEqual(self.requests,[PLAYLIST,CDN+'part'])

    def test_storage_failure_is_local_and_allows_retry_without_second_lookup(self):
        self.probe_first()
        job=self.home/'full'
        job.mkdir()
        self.row.retry_url=LINK
        self.row.mode='prepare'
        self.row.work=job
        self.row.process=Mock()
        self.row.process.poll.return_value=1
        with patch.object(D,'download',side_effect=OSError(errno.ENOSPC,'PRIVATE')), \
                patch.object(sys,'argv',['Download','prepare',LINK,str(job/'ready'),str(job)]):
            self.assertEqual(D.main(),1)
        self.probe.tick_row(self.row)
        self.assertIn('espai',self.row.message)
        self.assertNotIn('PRIVATE',self.row.error)
        self.assertTrue(self.row.local_failure)
        self.assertTrue(self.probe.youtube)
        self.prepare('mp3','retry')
        self.assertFalse(self.row.local_failure)
        self.assertEqual(self.lookups,[LINK])
        self.assertEqual(self.requests,[CDN+'audio'])

    def test_mp3_first_provides_video_choices_without_a_second_lookup(self):
        self.prepare('mp3','audio')
        self.assertTrue(self.probe.youtube)
        self.assertEqual(self.probe.qualities,[360])
        self.prepare('mp4','video')
        self.assertEqual(self.lookups,[LINK])
        self.assertEqual(self.requests,[CDN+'audio',CDN+'video'])

    def test_mac_and_windows_use_identical_media_when_reusing_the_same_choices(self):
        self.probe_first()
        self.prepare('mp4','mac',windows=False)
        self.prepare('mp4','windows')
        self.assertEqual(self.requests,[CDN+'video',CDN+'video'])
        self.assertEqual(self.lookups,[LINK])

    def test_403_during_transfer_has_no_automatic_fallback(self):
        self.probe_first()
        self.refusal=True
        with self.assertRaises(Exception) as error:
            self.prepare('mp3','blocked')
        self.assertIn('403',str(error.exception))
        self.assertEqual(self.lookups,[LINK])
        self.assertEqual(self.requests,[CDN+'audio'])
        self.assertFalse((self.home/'blocked'/F.NAME).exists())
