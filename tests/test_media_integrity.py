"""Regression cases for incomplete audio in an otherwise valid movie."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'macos'), str(ROOT/'macos/network')]
import Download as D

FFMPEG = ROOT/'macos/bin'/('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')


def ff(*args):
    return subprocess.check_output([str(FFMPEG), '-hide_banner', '-nostdin', '-v', 'error',
                                    '-xerror', '-y', *map(str, args)], timeout=25,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def tone(file):
    ff('-f', 'lavfi', '-i', 'sine=frequency=600:sample_rate=48000:duration=0.5',
       '-c:a', 'pcm_s16le', file)


@unittest.skipUnless(FFMPEG.is_file(), 'FFmpeg required')
class PreparedMedia(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_existing_audio_is_never_replaced_on_failure(self):
        prior = self.dir/'Desat.mp3'
        prior.write_bytes(b'original')
        with self.assertRaises(D.MediaConversionError):
            D.convert_media(self.dir/'Missing.mp4',prior,FFMPEG)
        self.assertEqual(prior.read_bytes(),b'original')

    def test_bad_picture_no_partial_output_or_overwrite(self):
        source, broken = self.dir/'font.mp4', self.dir/'danyat.mp4'
        output = self.dir/'resultat.mp4'
        ff('-f','lavfi','-i','testsrc2=s=160x96:r=25:d=3','-f','lavfi','-i','sine=r=48000:d=3',
           '-c:v','libx264','-c:a','aac',source)
        ff('-i',source,'-c','copy','-bsf:v','noise=amount=1','-movflags','+faststart',broken)
        with self.assertRaises(D.MediaConversionError):
            D.convert_video_mp4(broken,output,FFMPEG,vcodec_hint='h264',acodec_hint='aac',duration=3)
        self.assertFalse(output.exists())
        output.write_bytes(b'prior')
        with self.assertRaises(D.MediaConversionError) as caught:
            D.convert_video_mp4(source,output,FFMPEG)
        self.assertEqual(caught.exception.kind,'output')
        self.assertEqual(output.read_bytes(),b'prior')

    def test_complete_container_with_damaged_audio_is_not_ready_or_silent(self):
        source = self.dir/'Parla.mp4'
        ff('-f','lavfi','-i','testsrc2=s=160x96:r=25:d=3','-f','lavfi','-i','sine=r=48000:d=3',
           '-c:v','libx264','-c:a','aac','-movflags','+faststart',source)
        # All sizes, track headers and video packets remain intact. Only
        # compressed audio is damaged, either throughout or after 2 seconds.
        for label, corruption in (('all','1'),('last',r'if(gt(pts\,96000)\,1\,0)')):
            damaged = self.dir/(label + '.mp4')
            ff('-i',source,'-c','copy','-bsf:a','noise=amount='+corruption,'-movflags','+faststart',damaged)
            D.validate_mp4(damaged)
            with self.subTest(case=label, fmt='mp3'), self.assertRaises(D.MediaConversionError) as caught:
                D.convert_media(damaged,self.dir/(label+'.mp3'),FFMPEG)
            self.assertNotEqual(caught.exception.kind, 'no_audio')
            self.assertFalse((self.dir/(label+'.mp3')).exists())
            for duration in (0, 3, 90):
                output = self.dir/'Comprovat.mp4'
                with self.subTest(case=label, duration=duration), self.assertRaises(D.MediaConversionError) as caught:
                    D.convert_video_mp4(damaged,output,FFMPEG,vcodec_hint='h264',acodec_hint='aac',
                                        work=self.dir,duration=duration)
                self.assertEqual(caught.exception.kind,'decode')
                self.assertFalse(output.exists())
                self.assertNotIn(str(self.dir),str(caught.exception))
        print('[copy] rejected damaged audio at the start and end of intact MP4 containers')

    def test_copy_check_does_not_change_frames_or_require_sound(self):
        picture, sound = self.dir/'Mut.mp4', self.dir/'Veu.m4a'
        ff('-f','lavfi','-i','testsrc2=s=160x96:r=25:d=3','-c:v','libx264','-an',picture)
        ff('-f','lavfi','-i','sine=r=48000:d=3','-c:a','aac',sound)
        reference = ff('-i',picture,'-map','0:v:0','-f','rawvideo','-')
        self.assertEqual(len(reference),75*160*96*3//2)
        for audio in (None,sound):
            output = self.dir/('Imatge.mp4' if not audio else 'Junts.mp4')
            D.mux_video_audio_mp4(picture,audio,output,FFMPEG,vcodec_hint='h264',
                                  acodec_hint='aac' if audio else 'none',work=self.dir,duration=120)
            self.assertEqual(ff('-i',output,'-map','0:v:0','-f','rawvideo','-'),reference)
            if audio:
                self.assertEqual(ff('-i',output,'-map','0:a:0','-f','s16le','-'),
                                 ff('-i',audio,'-map','0:a:0','-f','s16le','-'))
        self.assertFalse((self.dir/'ffmpeg.err').exists())
        print('[copy] all 75 pictures unchanged, with or without separate audio')

    def test_truncated_recordings_never_become_ready(self):
        valid = self.dir/'Full.mp4'
        video, sound = self.dir/'Part.mp4', self.dir/'Tros.wav'
        ff('-f','lavfi','-i','testsrc2=s=160x96:r=25:d=2','-f','lavfi','-i','sine=r=48000:d=2',
           '-c:v','libx264','-c:a','aac','-movflags','+faststart',valid)
        video.write_bytes(valid.read_bytes()[:valid.stat().st_size//2])
        tone(sound)
        sound.write_bytes(sound.read_bytes()[:sound.stat().st_size//2])
        for src in (video, sound):
            with self.subTest(src=src.name), self.assertRaises(D.MediaConversionError):
                D.convert_media(src,self.dir/(src.name+'.mp3'), FFMPEG)
        with self.assertRaises(D.MediaConversionError):
            D.convert_video_mp4(video,self.dir/'output.mp4',FFMPEG)
        self.assertFalse(D.incomplete_input('[info] title: partial file\n[info] corrupt input packet'))
        self.assertTrue(D.incomplete_input('[in#0 @ 0x1234] [error] stream 0, offset 0x100: partial file'))
