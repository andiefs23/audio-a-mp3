"""Reproduce the real order of native YouTube events without an external request."""
from pathlib import Path
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/p) for p in ('macos','macos/network','windows','windows/payload/network')]
import Download as D
import SpotifyMatch as M
import app_win
import youtube_check as Y
from yt_dlp import YoutubeDL
from yt_dlp.networking import Response


class YouTubeRequests(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(D, 'PROBE_CACHE_PATH', self.home/'cache.json'))
        self.host=app_win.WindowsController()
        self.host.ready=True
        self.host.window=Mock()
        self.host.next_update_check=float('inf')
        self.enterContext(patch('session_state.connected',return_value=False))
        self.enterContext(patch.dict(sys.modules,webview=Mock()))
        self.row=self.host.rows[0]
        self.launch=self.enterContext(patch.object(self.row,'start'))
        self.probe=self.host.probe
        self.probe.url=Y.CLIP
        self.probe.loading=True
        self.probe.work=self.home/'probe'
        self.probe.work.mkdir()
        self.probe.process=Mock()
        self.probe.process.poll.return_value=None
        self.enterContext(patch('core.stop_process',return_value=None))
        self.addCleanup(self.probe.reset)

    def convert(self,**kw):
        self.host.handle(dict(action='prepare',row=0,url=Y.CLIP,format='mp4',choice=1,**kw))

    def resolve(self,reason):
        work=self.probe.work
        with patch.object(D,'probe_qualities',side_effect=ValueError(reason)), \
             patch.object(sys,'argv',['worker.py','probe',Y.CLIP,str(work/'probe.json'),str(work)]):
            self.assertEqual(D.main(),1)
        self.probe.process.poll.return_value=1
        self.host.poll_once()
        self.assertIsNone(self.host.pending_prepare)
        self.assertFalse(self.row.busy)

    def test_denial_while_waiting_does_not_repeat_and_can_be_retried_manually(self):
        self.convert()
        self.assertTrue(self.row.busy)
        self.assertIsNotNone(self.host.pending_prepare)
        self.resolve('Sign in to confirm you’re not a bot https://invalid.example/a?token=SECRET')
        self.launch.assert_not_called()
        self.assertEqual(self.row.message,Y.MESSAGES['verification'])
        self.assertIsNone(self.row.progress)
        self.assertNotIn('SECRET',json.dumps([self.row.state(),self.probe.state()]))
        self.host.poll_once()
        self.launch.assert_not_called()
        self.convert(retryProbe=True)
        self.launch.assert_called_once()
        self.assertFalse(self.probe.state().get('notice'))

    def test_late_click_and_format_change_cannot_repeat_a_denied_probe(self):
        self.resolve('Private video. Sign in if you have access.')
        self.assertEqual(self.probe.state().get('notice'),Y.MESSAGES['private'])
        with patch('subprocess.Popen') as child:
            self.host.handle(dict(action='probe',url=Y.CLIP))
            child.assert_not_called()
        self.convert()
        self.launch.assert_not_called()
        self.host.handle(dict(action='urlChanged',url='',choice=2))
        self.assertFalse(self.probe.state().get('notice'))
        self.convert()
        self.launch.assert_called_once()

    def test_superseded_request_never_starts_after_probe_cancelled(self):
        self.convert()
        self.host.handle(dict(action='urlChanged',url='https://x.com/fixture/status/12345',choice=2))
        self.host.poll_once()
        self.launch.assert_not_called()
        self.assertFalse(self.row.busy)

    def test_denial_of_a_manual_retry_is_remembered_for_the_next_format_change(self):
        self.resolve('HTTP 403')
        self.convert(retryProbe=True)
        self.launch.assert_called_once()
        self.row.mode='prepare'
        self.row.work=self.home
        self.row.process=Mock()
        self.row.process.poll.return_value=1
        (self.home/'result.txt').write_text('ERROR\n'+Y.MESSAGES['verification']+'\nYouTube',encoding='utf-8')
        self.host.poll_once()
        self.host.handle(dict(action='urlChanged',url=Y.CLIP,choice=2))
        with patch('subprocess.Popen') as child:
            self.host.handle(dict(action='probe',url=Y.CLIP))
            child.assert_not_called()
        self.assertEqual(self.probe.state()['notice'],Y.MESSAGES['verification'])

    def test_refusal_expires_only_that_video_in_the_mac_cache(self):
        other='https://youtu.be/XXXXXXXXXXX'
        info=dict(formats=[dict(url='https://sample.invalid/a',protocol='https',filesize=1000,
                                vcodec='none',acodec='aac',ext='m4a')])
        for page in (Y.CLIP,other):
            D.save_probe_cache(page,info)
            self.assertIsNotNone(D.load_probe_cache(page,media_format='mp3'))
        with patch.object(D,'os',wraps=D.os) as env:
            env.name='posix'
            self.resolve('HTTP 403')
        self.assertIsNone(D.load_probe_cache(Y.CLIP,media_format='mp3'))
        self.assertIsNotNone(D.load_probe_cache(other,media_format='mp3'))

    def test_unknown_probe_error_is_not_displayed_and_is_not_an_access_block(self):
        self.convert()
        self.resolve('No format selected SECRET')
        self.assertFalse(self.probe.state().get('notice'))
        self.launch.assert_called_once()
        self.assertNotIn('SECRET',json.dumps(self.probe.state()))

    def test_authorized_probe_moves_on_once(self):
        self.convert()
        (self.probe.work/'probe.json').write_text(json.dumps({'url':Y.CLIP,'qualities':[720]}))
        self.probe.process.poll.return_value=0
        self.host.poll_once()
        self.host.poll_once()
        self.launch.assert_called_once()
        self.assertEqual(self.probe.qualities,[720])

    def test_no_retry_after_proxy_tls_or_throttle(self):
        for error,reason in [('HTTP Error 407: Proxy Authentication Required','proxy'),
                             ('SSL: CERTIFICATE_VERIFY_FAILED','tls'),('HTTP Error 429','temporary'),
                             ('HTTP Error 403','access'),('Sign in to confirm your age','restricted')]:
            with self.subTest(error=error):
                with patch.object(D,'probe_qualities',side_effect=ValueError(error)), \
                     patch.object(sys,'argv',['worker.py','probe',Y.CLIP,str(self.home/'probe.json'),str(self.home)]):
                    self.assertEqual(D.main(),1)
                self.assertEqual((self.home/'result.txt').read_text(encoding='utf-8').splitlines()[1],Y.MESSAGES[reason])
        self.probe.process.poll.return_value=0

    def test_spotify_final_transfer_denial_not_a_generic_matching_failure(self):
        track=M.Track('X'*22,'Prova de veu',('Estudi',),56)
        chosen={'id':'X'*11}
        for msg in ('Sign in to confirm you’re not a bot','Sign in to view this video'):
            with self.subTest(msg=msg), patch.object(M,'resolve',return_value=(track,chosen)), \
                 patch.object(YoutubeDL,'extract_info',side_effect=ValueError(msg+' https://invalid.example/SECRET')) as read, \
                 patch.object(D,'ytdlp_cache_dir',return_value=False):
                with self.assertRaises(M.SpotifyError) as problem:
                    D.download(track.url,self.home/'out',self.home)
                self.assertEqual(problem.exception.stage,'Descàrrega de YouTube')
                self.assertIn('YouTube',problem.exception.user_message)
                self.assertNotIn('SECRET',str(problem.exception))
                read.assert_called_once()
        self.probe.process.poll.return_value=0

    def test_all_youtube_stages_in_spotify_keep_the_service_and_reason(self):
        for error,reason in [(subprocess.TimeoutExpired('COMMAND',5),'temps de connexió'),
                             (ValueError('HTTP 429'),'més tard'), (ValueError('HTTP 403'),'denegat'),
                             (ValueError('SSL: CERTIFICATE_VERIFY_FAILED'),'segura'),
                             (ValueError('HTTP 407'),'autenticació')]:
            for stage in ('Cerca de YouTube','Fitxa de YouTube','Descàrrega de YouTube'):
                with self.subTest(stage=stage,reason=reason):
                    problem=M.request_failure(error,stage)
                    self.assertIn(reason,problem.user_message)
                    self.assertEqual(problem.stage,stage)
                    self.assertNotIn('COMMAND',str(problem))


class SharedSpeech(unittest.TestCase):
    """Two genuine encodes, saves, complete decodes and distinct input tracks."""
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app=ROOT/'macos'
        self.ffmpeg=self.app/'bin'/('ffmpeg.exe' if os.name=='nt' else 'ffmpeg')
        self.work=self.home/'work'
        self.work.mkdir()
        self.enterContext(patch.object(Y,'engine',return_value=True))
        self.enterContext(patch.object(D,'ytdlp_cache_dir',return_value=False))
        self.enterContext(patch.object(D,'try_fast_mp4_download',return_value=None))
        self.enterContext(patch.object(D,'load_probe_cache',side_effect=AssertionError('Use fresh public metadata')))
        self.enterContext(patch.object(D,'save_probe_cache',side_effect=AssertionError('Do not persist test URLs')))
        self.enterContext(patch('socket.socket.connect',side_effect=AssertionError('No network during test')))
        self.audio='https://sample.invalid/audio.m4a'
        self.video='https://sample.invalid/movie.mp4'
        self.lookups=[]
        self.transfers=[]
        self.entries=dict(id=Y.CLIP.split('=')[-1],title='Prova de veu',duration=56,extractor='youtube',
                          extractor_key='Youtube',webpage_url=Y.CLIP,availability='public',
                          formats=[dict(format_id='sound',url=self.audio,ext='m4a',acodec='aac',vcodec='none'),
                                   dict(format_id='movie',url=self.video,ext='mp4',acodec='aac',vcodec='h264',
                                        width=64,height=48,fps=5)])
        self.files={}
        def metadata(ydl,url,download=True,**kw):
            self.lookups.append((url,download,kw.get('process',True)))
            if len(self.lookups)>1:
                raise ValueError('Sign in to confirm you’re not a bot')
            return self.entries if not kw.get('process',True) else ydl.process_ie_result(self.entries,download)
        def receive(ydl,request):
            url=request.url if not isinstance(request,str) else request
            self.transfers.append(url)
            data=self.files[url]
            if isinstance(data,Exception):
                raise data
            return Response(io.BytesIO(data),url=url,headers={'Content-Type':'video/mp4',
                                                             'Content-Length':str(len(data))})
        self.enterContext(patch.object(YoutubeDL,'extract_info',metadata))
        self.enterContext(patch.object(YoutubeDL,'urlopen',receive))

    def sound(self):
        for url,name in [(self.audio,'sound.m4a'),(self.video,'movie.mp4')]:
            cmd=[self.ffmpeg,'-nostdin','-v','error','-f','lavfi','-i','sine=r=48000:d=56']
            if url==self.video:
                cmd.extend(['-f','lavfi','-i','testsrc2=s=64x48:r=5:d=56','-c:v','libx264'])
            file=self.home/name
            subprocess.run([*cmd,'-c:a','aac',file],check=True,timeout=18)
            self.files[url]=file.read_bytes()

    def test_one_metadata_query_two_sources_and_no_persistent_data(self):
        self.sound()
        result=Y.run(self.app,self.work)
        self.assertEqual(self.lookups,[(Y.CLIP,False,False)])
        self.assertEqual(self.transfers,[self.audio,self.video])
        self.assertEqual(result,0)
        self.assertEqual(list(self.work.iterdir()),[self.work/'youtube.json'])
        self.assertNotIn('sample.invalid',(self.work/'youtube.json').read_text())

    def test_verification_on_second_media_stops_without_another_query(self):
        self.sound()
        self.files[self.video]=ValueError('Verify you are human https://invalid.example/SECRET')
        self.assertEqual(Y.run(self.app,self.work),1)
        self.assertEqual(self.lookups,[(Y.CLIP,False,False)])
        self.assertEqual(self.transfers,[self.audio,self.video])
        result=json.loads((self.work/'youtube.json').read_text())
        self.assertEqual((result['stage'],result['result']),('mp4','verification'))
        self.assertNotIn('SECRET',str(result))

    def test_no_download_for_another_video_playlist_restriction_or_live_feed(self):
        for extra in ({'id':'X'*11},{'_type':'playlist'},{'is_live':True},{'availability':'private'},
                      {'live_status':'is_upcoming'}, {'has_drm':True}, {'extractor':'unrelated'}):
            with self.subTest(extra=extra),patch.dict(self.entries,extra):
                self.lookups.clear()
                self.transfers.clear()
                self.assertEqual(Y.run(self.app,self.work),1)
                self.assertEqual(self.transfers,[])
                self.assertEqual(len(self.lookups),1)
