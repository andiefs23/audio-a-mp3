"""Synthetic yt-dlp transfers. Never connect to a publisher or read a browser profile."""
from pathlib import Path
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from email.message import Message

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'macos'), str(ROOT/'macos/network'), str(ROOT/'windows/payload/network')]
import Download as D
import WindowsNetwork as W
from yt_dlp import YoutubeDL

FF = ROOT/'macos/bin'/('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
POST = 'https://x.com/fixture/status/183321'
WATCH = 'https://www.youtube.com/watch?v=abcdefghijk'
CDN = 'https://video.twimg.com/fixture/'
YT_CDN = 'https://media.googlevideo.com/fixture/'

def ff(*args):
    return subprocess.check_output([str(FF), '-nostdin', '-hide_banner', '-v', 'error', '-xerror',
                                    *map(str,args)], timeout=25,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


@unittest.skipUnless(FF.is_file(), 'Needs FFmpeg')
class MediaRetry(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(D, 'PROBE_CACHE_PATH', self.root/'cache.json'))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('unexpected network request')))
        self.video = self.root/'Veu.mp4'
        self.silent = self.root/'Mut.mp4'
        self.audio = self.root/'Incomplet.m4a'
        ff('-f','lavfi','-i','testsrc2=s=160x96:r=25:d=1','-f','lavfi','-i','sine=r=48000:d=1',
           '-c:v','libx264','-c:a','aac','-movflags','+faststart',self.video)
        ff('-i',self.video,'-an','-c','copy',self.silent)
        ff('-i',self.video,'-vn','-c','copy','-bsf:a','noise=amount=1',self.audio)

    def transfer(self, page, fmt, formats, responses, *, job='one', allow_fast=False):
        work = self.root/job
        work.mkdir()
        output = work/'ready'
        opened = []
        def open_media(url,method,headers,body,timeout):
            self.assertEqual(method, 'GET')
            self.assertIn(url, responses)
            opened.append(url)
            data = responses[url]
            hdr = Message()
            hdr['Content-Type'] = 'video/mp4'
            hdr['Content-Length'] = str(len(data))
            return io.BytesIO(data),hdr,200

        def metadata(ydl, url, download=True, **kwargs):
            self.assertEqual(url,page)
            name = 'Youtube' if page == WATCH else 'Twitter'
            return ydl.process_ie_result({
                'id':'abcdefghijk' if page == WATCH else '183321', 'title':'Prova', 'duration':1,
                'extractor_key':name, 'extractor':name.lower(), 'webpage_url':url,
                'formats':[dict(f) for f in formats]}, download=download)

        def send(ydl,request):
            self.assertIn(request.url,responses)
            return ydl._request_director.handlers['Windows'].send(request)

        def fast(url,headers,target,*args,**kwargs):
            self.assertTrue(allow_fast)
            self.assertIn(url,responses)
            opened.append(url)
            target.write_bytes(responses[url])
            return True

        args=['worker','prepare',page,str(output),str(work),'--format',fmt]
        with patch.object(W,'_API') as w, patch.object(YoutubeDL,'extract_info',metadata), \
                patch.object(YoutubeDL,'urlopen',send), patch.object(sys,'argv',args), \
                patch.object(D,'fast_download_stream',side_effect=fast):
            w.open.side_effect=open_media
            w.proxy_summary.return_value='WinHTTP de prova'
            code = D.main()
        lines=(work/'result.txt').read_text(encoding='UTF-8').splitlines()
        return code,lines,opened

    def test_silent_fallback_preserves_every_picture(self):
        urls = [CDN+'broken.mp4',CDN+'working.mp4']
        formats = [dict(url=url, format_id=str(i), height=720 if not i else 360,
                        width=1280 if not i else 640, ext='mp4',vcodec='h264',acodec='none')
                   for i,url in enumerate(urls)]
        data = self.silent.read_bytes()
        code, result, opened = self.transfer(POST,'mp4',formats,{urls[0]:data[:len(data)//2],urls[1]:data})
        self.assertEqual(code,0,(result[:2],opened))
        self.assertEqual(opened,urls)
        def decoded(path):
            return ff('-i',path,'-map','0:v:0','-f','rawvideo','-')
        self.assertEqual(decoded(result[1]),decoded(self.silent))

    def test_no_silent_replacement_for_a_damaged_soundtrack(self):
        urls = [CDN+'voice.mp4',CDN+'mute.mp4']
        formats = [dict(url=url, format_id=str(i), height=720 if not i else 360,
                        width=1280 if not i else 640, ext='mp4',vcodec='h264',acodec='none' if i else 'aac')
                   for i,url in enumerate(urls)]
        data = self.video.read_bytes()
        code, result, opened = self.transfer(POST,'mp4',formats,{urls[0]:data[:len(data)//2],urls[1]:self.silent.read_bytes()})
        self.assertEqual(code,1,result[:2])
        self.assertEqual(opened,urls[:1])

    def test_invalid_cached_audio_does_not_repeat_on_the_next_conversion(self):
        audio,video,good = [YT_CDN+n for n in ('stale.m4a','stale.mp4','fresh.mp4')]
        responses={audio:self.audio.read_bytes(),video:self.silent.read_bytes(),good:self.video.read_bytes()}
        old=[dict(url=audio,filesize=len(responses[audio]),protocol='https',format_id='a',
                  vcodec='none',acodec='aac',ext='m4a'),
             dict(url=video,filesize=len(responses[video]),protocol='https',format_id='v',
                  vcodec='h264',acodec='none',height=96,width=160,ext='mp4')]
        current=[dict(url=good,height=96,width=160,format_id='new',ext='mp4',vcodec='h264',acodec='aac')]
        for fmt in ('mp3','mp4'):
            with self.subTest(fmt=fmt):
                D.save_probe_cache(WATCH,dict(title='Prova',duration=1,formats=old))
                other=WATCH.replace('abcdefghijk','kjihgfedcba')
                D.save_probe_cache(other,dict(title='Altre',duration=1,formats=old))
                self.assertIsNotNone(D.load_probe_cache(WATCH,media_format=fmt))
                for repeat in range(2):
                    code,result,opened=self.transfer(WATCH,fmt,current,responses,job=fmt+str(repeat),allow_fast=True)
                    self.assertEqual(code,0,(result[:2],opened))
                    self.assertEqual(opened.count(good),1)
                    expected_fast = 0 if os.name == 'nt' else 1-repeat
                    self.assertEqual(opened.count(audio),expected_fast)
                    self.assertEqual(opened.count(video),expected_fast if fmt=='mp4' else 0)
                    self.assertIsNotNone(D.load_probe_cache(other,media_format=fmt))
                    sound=ff('-i',result[1],'-vn','-ac',1,'-ar',48000,'-f','s16le','-')
                    self.assertLessEqual(abs(len(sound)//2-48000),1024)
                    self.assertGreater(max(memoryview(sound).cast('h')),100)

    def test_denial_page_is_never_an_invitation_to_retry(self):
        urls = [CDN+'interstitial.mp4',CDN+'other.mp4']
        formats = [dict(url=url, format_id=str(i), height=720 if not i else 360,
                        width=1280 if not i else 640, ext='mp4',vcodec='h264',acodec='aac')
                   for i,url in enumerate(urls)]
        data = b'<body onload="window.private">'.ljust(378,b' ')
        for fmt in ('mp3','mp4'):
            with self.subTest(fmt=fmt):
                code,result,opened=self.transfer(POST,fmt,formats,{urls[0]:data,urls[1]:self.video.read_bytes()},job=fmt)
                self.assertEqual(code,1,result[:2])
                self.assertEqual(opened,urls[:1])
                self.assertRegex(result[1],r'pàgina web|HTML')
                self.assertIn('HTML',str(result))
                self.assertNotRegex(str(result),r'window\.private|twimg|FFmpeg|moov|Instagram')

    def test_refreshed_cache_ignores_a_stale_failure(self):
        cached, replaced = YT_CDN+'v1.m4a',YT_CDN+'v2.m4a'
        def write(url):
            f=dict(url=url,filesize=1500,protocol='https',format_id='a',vcodec='none',acodec='aac',ext='m4a')
            D.save_probe_cache(WATCH,dict(title='Now',duration=1,formats=[f]))
        write(cached)
        write(replaced)
        D.forget_failed_probe(WATCH,{cached})
        self.assertEqual(D.load_probe_cache(WATCH,media_format='mp3')['audio_format']['url'],replaced)
        D.forget_failed_probe(WATCH,{replaced})
        self.assertIsNone(D.load_probe_cache(WATCH,media_format='mp3'))

    def test_bad_cache_no_repeated_request_or_false_success(self):
        url = YT_CDN+'bad.m4a'
        bad = self.audio.read_bytes()
        f=dict(url=url,filesize=len(bad),protocol='https',format_id='audio',
               vcodec='none',acodec='aac',ext='m4a')
        D.save_probe_cache(WATCH,dict(title='Prova',duration=1,formats=[f]))
        code,result,opened=self.transfer(WATCH,'mp3',[f],{url:bad},allow_fast=True)
        self.assertEqual(code,1,result[:2])
        self.assertEqual(opened,[url])
        self.assertFalse((self.root/'one'/'ready').exists())
        self.assertIn('àudio',result[1])
        self.assertNotRegex(str(result),'googlevideo|/fixture/')

    def test_output_failure_never_fetches_an_alternate(self):
        urls = [CDN+'voice.mp4',CDN+'alternate.mp4']
        formats = [dict(url=url,format_id=str(i),height=720 if not i else 360,
                        width=1280 if not i else 640,ext='mp4',vcodec='h264',acodec='aac')
                   for i,url in enumerate(urls)]
        err = D.MediaConversionError('No es pot escriure.','Sortida','output')
        with patch.object(D,'convert_media',side_effect=err):
            code,result,opened=self.transfer(POST,'mp3',formats,{u:self.video.read_bytes() for u in urls})
        self.assertEqual(code,1,result[:2])
        self.assertEqual(opened,urls[:1])
        self.assertIn('No es pot escriure',result[1])

    def test_backup_cannot_hide_a_lost_audio_track_behind_a_codec_label(self):
        urls = [CDN+'voice.mp4',CDN+'badlabel.mp4']
        formats = [dict(url=url,format_id=str(i),height=720 if not i else 360,
                        width=1280 if not i else 640,ext='mp4',vcodec='h264',acodec='aac')
                   for i,url in enumerate(urls)]
        data=self.video.read_bytes()
        code,result,opened=self.transfer(POST,'mp4',formats,{urls[0]:data[:len(data)//2],urls[1]:self.silent.read_bytes()})
        self.assertEqual(opened,urls)
        self.assertEqual(code,1,result[:2])
        self.assertIn('àudio',result[1])
        self.assertFalse((self.root/'one'/'ready').exists())

    def test_real_sound_available_when_first_file_was_mistakenly_marked_aac(self):
        urls = [CDN+'badlabel.mp4',CDN+'voice.mp4']
        formats = [dict(url=url,format_id=str(i),height=720 if not i else 360,
                        width=1280 if not i else 640,ext='mp4',vcodec='h264',acodec='aac')
                   for i,url in enumerate(urls)]
        for fmt in ('mp3','mp4'):
            with self.subTest(fmt=fmt):
                code,result,opened=self.transfer(POST,fmt,formats,{urls[0]:self.silent.read_bytes(),urls[1]:self.video.read_bytes()},job=fmt)
                self.assertEqual(opened,urls)
                self.assertEqual(code,0,result[:2])
                sound=ff('-i',result[1],'-vn','-map','0:a:0','-ac',1,'-ar',48000,'-f','s16le','-')
                self.assertLessEqual(abs(len(sound)//2-48000),1024)
                self.assertGreater(max(memoryview(sound).cast('h')),100)

    def split_case(self,page,kind,*,cached=False,backup='sound'):
        cdn = YT_CDN if page==WATCH else CDN
        v,bad,good=[cdn+n for n in ('clip.mp4','broken.m4a','next.mp4' if backup=='together' else 'next.m4a')]
        clean=self.root/'clean.m4a'
        ff('-i',self.video,'-vn','-c','copy',clean)
        damaged=self.audio.read_bytes() if kind=='decode' else clean.read_bytes()[:900]
        data={v:self.silent.read_bytes(),bad:damaged,
              good:self.video.read_bytes() if backup=='together' else clean.read_bytes()}
        formats=[dict(url=v,format_id='v',height=720,width=1280,vcodec='h264',acodec='none',ext='mp4'),
                 dict(url=bad,format_id='failed',vcodec='none',acodec='aac',ext='m4a',abr=192)]
        if backup=='sound':
            formats.append(dict(url=good,format_id='a',vcodec='none',acodec='aac',ext='m4a',abr=96))
        if backup=='together':
            formats.append(dict(url=good,format_id='av',vcodec='h264',acodec='aac',ext='mp4',height=360,width=640))
        if cached:
            old=[dict(f,protocol='https',filesize=len(data[f['url']])) for f in formats[:2]]
            D.save_probe_cache(page,dict(title='Prova',duration=1,formats=old))
        code,result,opened=self.transfer(page,'mp4',formats,data,allow_fast=True)
        self.assertEqual(opened.count(bad),1,(result[:2],opened))
        if backup=='none':
            self.assertEqual(code,1,(result[:2],opened))
            self.assertIn('àudio',result[1])
            return
        self.assertEqual(code,0,(result[:2],opened))
        self.assertEqual(opened.count(good),1,(result[:2],opened))
        self.assertEqual(opened.count(v),1,(result[:2],opened))
        sound=ff('-i',result[1],'-vn','-ar',48000,'-ac',1,'-f','s16le','-')
        self.assertGreater(max(memoryview(sound).cast('h')),100)
        self.assertLessEqual(abs(len(sound)//2-48000),1024)
        self.assertEqual(ff('-i',result[1],'-an','-f','rawvideo','-'),
                         ff('-i',self.silent,'-an','-f','rawvideo','-'))

    def test_bad_audio_keeps_only_working_video_in_cache_selection(self):
        self.split_case(WATCH,'decode',cached=True)

    def test_bad_audio_keeps_only_working_video_after_merging(self):
        self.split_case(POST,'decode')

    def test_bad_audio_is_not_downloaded_again_without_an_alternative(self):
        self.split_case(POST,'decode',backup='none')

    def test_split_track_truncated_before_merge_can_use_combined_source(self):
        self.split_case(POST,'truncate',backup='together')

    def test_truncated_split_track_can_be_replaced_on_youtube(self):
        self.split_case(WATCH,'truncate')

    def test_damaged_split_track_can_be_replaced_on_youtube(self):
        self.split_case(WATCH,'decode')

    def picture_case(self,page,*,cached=False,truncate=False):
        cdn = YT_CDN if page==WATCH else CDN
        sound,first,next_url=[cdn+n for n in ('voice.m4a','broken.mp4','next.mp4')]
        clean=self.root/'clean.m4a'
        ff('-i',self.video,'-vn','-c','copy',clean)
        picture=self.root/'bad.mp4'
        ff('-i',self.silent,'-c','copy','-bsf:v','noise=amount=33',picture)
        data={first:picture.read_bytes()[:800] if truncate else picture.read_bytes(),
              sound:clean.read_bytes(),next_url:self.silent.read_bytes()}
        formats=[dict(url=first,format_id='v',height=720,width=1280,vcodec='h264',acodec='none',ext='mp4'),
                 dict(url=sound,format_id='audio',vcodec='none',acodec='aac',ext='m4a',abr=192),
                 dict(url=next_url,format_id='backup',height=360,width=640,vcodec='h264',acodec='none',ext='mp4')]
        if cached:
            old=[dict(f,protocol='https',filesize=len(data[f['url']])) for f in formats[:2]]
            D.save_probe_cache(page,dict(title='Prova',duration=1,formats=old))
        code,result,opened=self.transfer(page,'mp4',formats,data,allow_fast=True)
        self.assertEqual(opened.count(first),1,(result[:2],opened))
        self.assertEqual(code,0,(result[:3],opened))
        self.assertEqual(opened.count(next_url),1,(result[:2],opened))
        self.assertEqual(opened.count(sound),1,(result[:2],opened))
        self.assertEqual(ff('-i',result[1],'-vn','-f','s16le','-'),
                         ff('-i',clean,'-vn','-f','s16le','-'))
        self.assertEqual(ff('-i',result[1],'-an','-f','rawvideo','-'),
                         ff('-i',self.silent,'-an','-f','rawvideo','-'))

    def test_bad_image_keeps_only_working_audio_in_cache_selection(self):
        self.picture_case(WATCH,cached=True)

    def test_bad_image_keeps_only_working_audio_after_merging(self):
        self.picture_case(POST)

    def test_bad_image_is_detected_before_merging(self):
        self.picture_case(WATCH,truncate=True)

    def test_bad_image_is_detected_before_merging_with_cache(self):
        self.picture_case(WATCH,cached=True,truncate=True)

    def test_youtube_fresh_mp3_can_use_different_audio(self):
        bad,good=[YT_CDN+n for n in ('broken.m4a','backup.m4a')]
        clean=self.root/'clean.m4a'
        ff('-i',self.video,'-vn','-c','copy',clean)
        data={bad:self.audio.read_bytes(),good:clean.read_bytes()}
        formats=[dict(url=bad,format_id='a',vcodec='none',acodec='aac',ext='m4a',abr=192),
                 dict(url=good,format_id='b',vcodec='none',acodec='aac',ext='m4a',abr=96)]
        code,result,opened=self.transfer(WATCH,'mp3',formats,data)
        self.assertEqual(code,0,(result[:2],opened))
        self.assertEqual(opened,[bad,good])
        samples=ff('-i',result[1],'-vn','-ar',48000,'-ac',1,'-f','s16le','-')
        self.assertGreater(max(memoryview(samples).cast('h')),100)
        self.assertLessEqual(abs(len(samples)//2-48000),1024)

    def test_denial_of_parallel_sound_is_not_hidden_by_cancelled_picture(self):
        tracks = [dict(url=YT_CDN+ext,protocol='https',filesize=1000,ext=ext)
                  for ext in ('mp4','m4a')]
        def fetch(url,*args,**kw):
            if url == tracks[1]['url']:
                raise D.UnexpectedMediaResponse('HTML','YouTube · MP4',378)
            return False
        with patch.object(D,'fast_download_stream',side_effect=fetch), \
                patch.object(D,'mux_video_audio_mp4') as merge, self.assertRaises(D.UnexpectedMediaResponse):
            D.try_fast_mp4_download({'requested_formats':tracks},self.root,FF)
        merge.assert_not_called()

    def test_retained_tracks_use_only_local_job_files_and_the_same_url(self):
        folder=self.root/'media'
        folder.mkdir()
        tracks=D.SplitTracks(self.root)
        video=dict(url=YT_CDN+'v.mp4',vcodec='h264',acodec='none')
        audio=dict(url=YT_CDN+'a.m4a',vcodec='none',acodec='aac')
        both=[dict(requested_formats=[video,audio])]
        tracks.remember(video,self.silent)
        self.assertEqual(tracks.remaining(both),both)
        local=folder/'image.mp4'
        local.write_bytes(self.silent.read_bytes())
        tracks.remember(dict(video,has_drm=True),local)
        self.assertEqual(tracks.remaining(both),both)
        tracks.remember(dict(video,url=video['url']+'?other'),local)
        self.assertEqual(tracks.remaining(both),both)
        tracks.remember(video,local)
        self.assertEqual(tracks.remaining(both),[audio])
        local.unlink()
        self.assertEqual(tracks.remaining(both),both)
        self.assertIsNone(tracks.pair)

    def test_output_is_not_removed_if_it_belongs_to_someone_else(self):
        for fmt,convert in [('mp4',D.convert_video_mp4),('mp3',D.convert_media)]:
            with self.subTest(fmt=fmt):
                target=self.root/('Existing.'+fmt)
                target.write_bytes(b'original')
                with self.assertRaises(D.MediaConversionError) as error:
                    convert(self.video,target,FF)
                self.assertEqual(error.exception.kind,'output')
                self.assertEqual(target.read_bytes(),b'original')

    def test_mp4_does_not_fetch_audio_if_all_pictures_have_failed(self):
        image,sound=YT_CDN+'truncated.mp4',YT_CDN+'sound.m4a'
        formats=[dict(url=image,format_id='v',height=720,width=1280,vcodec='h264',acodec='none',ext='mp4'),
                 dict(url=sound,format_id='a',vcodec='none',acodec='aac',ext='m4a',abr=192)]
        clean=self.root/'Voice.m4a'
        ff('-i',self.video,'-vn','-c','copy',clean)
        data={image:self.silent.read_bytes()[:800],sound:clean.read_bytes()}
        code,result,opened=self.transfer(WATCH,'mp4',formats,data)
        self.assertEqual(opened,[image],(result[:2],opened))
        self.assertEqual(code,1,result[:2])
        self.assertIn('incomplet',result[1])

    def test_silent_fallback_when_progress_only_contains_one_track(self):
        original=YoutubeDL.add_progress_hook
        def add(ydl,hook):
            def progress(event):
                info={k:v for k,v in event.get('info_dict',{}).items() if k not in ('formats','requested_formats')}
                return hook(dict(event,info_dict=info))
            return original(ydl,progress)
        with patch.object(YoutubeDL,'add_progress_hook',add):
            self.test_silent_fallback_preserves_every_picture()

    def test_bad_audio_only_fallback_with_drm_is_ignored(self):
        bad,protected=CDN+'truncated.mp4',CDN+'protected.mp4'
        formats=[dict(url=bad,format_id='av',height=720,width=1280,vcodec='h264',acodec='aac',ext='mp4'),
                 dict(url=protected,format_id='drm',height=360,width=640,vcodec='h264',acodec='aac',ext='mp4',has_drm=True)]
        for fmt in ('mp3','mp4'):
            with self.subTest(fmt=fmt):
                code,result,opened=self.transfer(POST,fmt,formats,{bad:self.video.read_bytes()[:800]},job=fmt)
                self.assertEqual(opened,[bad],(result[:2],opened))
                self.assertEqual(code,1,result[:2])
                self.assertFalse((self.root/fmt/'ready').exists())
