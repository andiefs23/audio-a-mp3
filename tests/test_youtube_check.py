"""No external requests. The two positive media tracks are generated locally."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/'macos'
sys.path[:0]=[str(ROOT/p) for p in ('macos','macos/network','windows','windows/payload/network')]
import Download as D
import app_win
import youtube_check as Y


class YouTubeCheck(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work=self.home/'private'
        self.work.mkdir()
        self.engine=self.enterContext(patch.object(Y,'engine',return_value=True))
        self.job=self.enterContext(patch.object(D,'download'))
        self.ffmpeg=APP/'bin'/('ffmpeg.exe' if os.name=='nt' else 'ffmpeg')

    def check(self, stage, result):
        self.assertEqual(Y.run(APP,self.work),0 if result=='ok' else 1)
        self.assertEqual(list(self.work.iterdir()),[self.work/'youtube.json'])
        raw=(self.work/'youtube.json').read_text(encoding='utf-8')
        self.assertNotRegex(raw,r'https?://|SECRET|cookie|profile|(?i:token)')
        payload=json.loads(raw)
        self.assertEqual((payload['stage'],payload['result']),(stage,result))
        return '\n'.join(Y.report(payload,'abcde123'))

    def test_verification_stops_before_second_download_and_does_not_expose_link(self):
        self.job.side_effect=RuntimeError('Sign in to confirm you’re not a bot. https://invalid.example/a?token=SECRET')
        message=self.check('mp3','verification')
        self.assertIn('verificació humana',message)
        self.assertNotIn('compte',message)
        self.assertNotIn('SECRET',message)
        self.job.assert_called_once()
        self.assertEqual(self.job.call_args.args[0],Y.CLIP)
        self.assertIs(self.job.call_args.kwargs['use_probe_cache'],False)

    def test_engine_must_work_before_any_media_request(self):
        self.engine.return_value=False
        self.assertIn('motor',self.check('motor','engine'))
        self.job.assert_not_called()

    def test_button_uses_the_same_worker_and_never_takes_a_caller_link(self):
        with patch.object(Y,'run') as check, patch.object(sys,'argv',[
                'worker.py','youtube-check','https://invalid.example/',str(self.work),str(self.work)]):
            self.assertEqual(D.main(),2)
            check.assert_not_called()
        with patch.object(Y,'run',return_value=0) as check, patch.object(sys,'argv',[
                'worker.py','youtube-check','nasa',str(self.work),str(self.work)]):
            self.assertEqual(D.main(),0)
            check.assert_called_once_with(APP,self.work)

    def test_verification_and_restricted_video_and_transport_are_distinct(self):
        for text,reason in (
            ('Sign in to confirm you’re not a bot','verification'),
            ("Sign in to confirm you're not a bot",'verification'),
            ('Sign in to confirm your age','restricted'),
            ('Private video. Sign in if you have access.','private'),
            ('Sign in to view','account'),
            ('HTTP Error 401: Unauthorized','account'),
            ('HTTP Error 403','access'),
            ('HTTP Error 407: Proxy Authentication Required','proxy'),
            ('[WinError 10054]','network'),
            ('[SSL: CERTIFICATE_VERIFY_FAILED]','tls'),
            ('HTTP Error 429','temporary'),
            ('This video is not available in your country','location'),
            ('No supported JavaScript runtime','engine'),
        ):
            with self.subTest(text=text):
                self.assertEqual(Y.failure(ValueError(text)),reason)
        self.assertEqual(Y.access_reason('https://host.invalid/private?sign-in=bot'),'')

    def test_normal_download_gives_context_and_keeps_specific_media_failures(self):
        for error,approved in [
            (ValueError('Sign in to confirm you’re not a bot. https://invalid.example/a?token=SECRET'),
             Y.MESSAGES['verification']),
            (D.MediaConversionError('Error de la pista concreta.', 'Video: sign in','decode'),
             'Error de la pista concreta.')]:
            self.job.side_effect=error
            with patch.object(sys,'argv',['worker.py','prepare',Y.CLIP,str(self.work/'out'),str(self.work)]):
                self.assertEqual(D.main(),1)
            raw=(self.work/'result.txt').read_text(encoding='utf-8')
            self.assertEqual(raw.splitlines()[1],approved)
            self.assertNotIn('SECRET',raw)
            self.assertNotIn('Instagram',raw)

    def generate(self, url, output, work, *, media_format, **kwargs):
        self.assertEqual(url,Y.CLIP)
        self.assertFalse(kwargs['use_probe_cache'])
        output.mkdir()
        out=output/('Prova.'+media_format)
        cmd=[self.ffmpeg,'-nostdin','-v','error','-f','lavfi','-i','sine=sample_rate=48000:duration=56']
        if media_format=='mp4':
            cmd+=['-f','lavfi','-i','testsrc2=s=64x48:r=5:d=56','-c:v','libx264','-c:a','aac']
        subprocess.run([*cmd,out],check=True,timeout=18)
        return out

    def test_save_and_decode_both_complete_files_then_discard(self):
        self.job.side_effect=self.generate
        self.assertIn('MP3 i MP4',self.check('mp4','ok'))
        self.assertEqual([x.kwargs['media_format'] for x in self.job.call_args_list],['mp3','mp4'])

    def test_html_or_a_short_recording_must_never_pass(self):
        for is_html in (True,False):
            def broken(_url, _output, work, **kw):
                p=work/'incorrect.mp3'
                if is_html:
                    p.write_bytes(b'<body onload="window.example()">'.ljust(378,b' '))
                else:
                    subprocess.run([self.ffmpeg,'-nostdin','-v','error','-f','lavfi','-i','sine=duration=2',p],
                                   timeout=15,check=True)
                return p
            self.job.side_effect=broken
            self.assertIn('fitxer complet',self.check('mp3','decode'))

    def test_mp3_success_and_mp4_denial_are_reported_separately(self):
        def one(*args, **kwargs):
            if kwargs['media_format']=='mp4':
                raise ValueError('HTTP Error 403')
            return self.generate(*args, **kwargs)
        self.job.side_effect=one
        msg=self.check('mp4','access')
        self.assertIn('MP3 correcte',msg)
        self.assertNotIn('funciona',msg)

    def test_silent_video_is_not_a_positive_result(self):
        p=self.home/'silent.mp4'
        subprocess.run([self.ffmpeg,'-nostdin','-v','error','-f','lavfi','-i','anullsrc=r=8000:d=56',
                        '-f','lavfi','-i','testsrc2=s=64x48:r=5:d=56','-c:v','libx264','-c:a','aac',p],
                       check=True,timeout=18)
        self.assertFalse(Y.decode(self.ffmpeg,p))

    def test_worker_status_and_claimed_result_must_both_match(self):
        for data,rc in (('{"result":"ok","stage":"mp4"}',1),('{"result":"verification"}',0),
                        ('{"result":[]}',0),('x'*1200,0),('not json',0)):
            task=Y.Check(APP)
            task.work=Path(tempfile.mkdtemp(dir=self.home))
            task.job=Mock()
            task.job.poll.return_value=rc
            old=task.work
            (task.work/'youtube.json').write_text(data,encoding='utf-8')
            self.assertEqual(task.poll(),{'result':'failure'})
            self.assertFalse(task.busy)
            self.assertFalse(old.exists())

    def test_launch_failure_and_timeout_clear_state(self):
        test=Y.Check(APP)
        with patch.object(subprocess,'Popen',side_effect=OSError('private')):
            with self.assertRaises(OSError):
                test.start()
        self.assertFalse(test.busy)
        self.assertIsNone(test.work)
        with patch('core.stop_process') as stop,patch.object(subprocess,'Popen') as launch:
            test.start()
            job,work=test.job,test.work
            self.addCleanup(work.rmdir)
            launch.return_value.poll.return_value=None
            self.assertFalse(test.start())
            self.assertIsNone(test.poll())
            test.deadline=0
            self.assertEqual(test.poll(),{'result':'timeout'})
            stop.assert_called_once_with(job,work)
            self.assertFalse(test.busy)

    def test_windows_confirmation_decline_cancel_and_quit(self):
        c=app_win.WindowsController()
        c._youtube_message=Mock(side_effect=[7,6,7,6])
        with patch.object(c.youtube,'start') as start,patch.object(c.youtube,'cancel') as stop:
            c.check_youtube()
            start.assert_not_called()
            c.check_youtube()
            start.assert_called_once()
            c.youtube.job=Mock()
            self.assertTrue(c._work_in_progress())
            c.check_youtube()
            stop.assert_not_called()
            c.check_youtube()
            stop.assert_called_once()
            self.assertTrue(c.on_closing())
            self.assertEqual(stop.call_count,2)

    def test_windows_result_cannot_stack_or_race_a_close(self):
        host=app_win.WindowsController()
        host.next_update_check=float('inf')
        entered,finish=threading.Event(),threading.Event()
        def message(*args):
            entered.set()
            finish.wait(3)
        host._youtube_message=Mock(side_effect=message)
        with patch.object(host.youtube,'poll',return_value={'result':'verification'}):
            try:
                host.poll_once()
                self.assertTrue(entered.wait(2))
                self.assertFalse(host.on_closing())
                host.check_youtube()
                host.poll_once()
                host._youtube_message.assert_called_once()
            finally:
                finish.set()
        deadline=time.monotonic()+2
        while host.youtube_prompt and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertFalse(host.youtube_prompt)
        self.assertTrue(host.on_closing())
