"""Verify WinHTTP selection and existing integrity checks without Internet access."""
from pathlib import Path
from unittest.mock import patch, Mock
from urllib.error import HTTPError
import hashlib
import io
import json
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'macos'), str(ROOT/'windows')]
sys.path.append(str(ROOT/'windows/payload/network'))
import app_win
import updater
import auto_update
import WindowsNetwork

RELEASES = 'https://api.github.com/repos/andiefs23/audio-a-mp3/releases/latest'
PYPI = 'https://pypi.org/pypi/yt-dlp/json'
WHEEL = 'https://files.pythonhosted.org/packages/yt_dlp-1.2-py3-none-any.whl'
FILE = 'El-Baixador-49.0-x64-Setup.exe'
SETUP = 'https://github.com/andiefs23/audio-a-mp3/releases/download/v49.0/' + FILE
ASSET = 'https://release-assets.githubusercontent.com/download/fixture?value=1'
DATA = b'MZ' + b'x' * 3586
DIGEST = hashlib.sha256(DATA).hexdigest()


class ShortReads(io.BytesIO):
    def read(self, n):
        return super().read(min(n, 37))


def response(body, code=200, **headers):
    return ShortReads(body), headers, code


class NativeRequests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.enterContext(patch.object(auto_update,'UPDATES',self.folder))
        self.native = self.enterContext(patch.object(WindowsNetwork,'_API')).open
        self.enterContext(patch.object(updater.sys, 'platform','win32'))
        self.direct = self.enterContext(patch('urllib.request.urlopen', side_effect=AssertionError('Direct request')))
        self.opener = self.enterContext(patch('urllib.request.build_opener', side_effect=AssertionError('Direct opener')))

    def tearDown(self):
        self.direct.assert_not_called()
        self.opener.assert_not_called()

    def release(self):
        return dict(version='49.0',available=True,size=len(DATA),digest='sha256:'+DIGEST,url=SETUP)

    def test_metadata_and_verified_installer(self):
        data = dict(tag_name='v49.0', draft=False, prerelease=False, assets=[
            dict(name=FILE, state='uploaded', size=len(DATA), digest='sha256:'+DIGEST, browser_download_url=SETUP)])
        calls = [response(json.dumps(data).encode()),response(b'',302,Location=ASSET),
                 response(DATA,**{'Content-Length':str(len(DATA))})]
        self.native.side_effect = calls
        release = updater.check_app_update('4.8.0',updater.OFFICIAL_REPO)
        self.assertEqual(self.native.call_count, 1)
        self.assertEqual(release['url'], SETUP)
        saved = auto_update.download(release,'4.8.0',Mock())
        self.assertEqual(saved.read_bytes(),DATA)
        self.assertTrue(all(c[0].closed for c in calls))
        self.assertEqual([x.args[0] for x in self.native.call_args_list],[RELEASES,SETUP,ASSET])
        for item in self.native.call_args_list:
            _, method, headers, body, _ = item.args
            self.assertEqual((method,body,headers['Accept-Encoding']),('GET',b'','identity'))
            self.assertLessEqual({k.lower() for k in headers},{'user-agent','accept','accept-encoding'})

    def test_app_redirects_checked_before_next_hop(self):
        for target in ('http://github.com/file','https://github.com.invalid/','https://x@github.com/',
                       '//other.invalid/', 'https://github.com:443/a', 'https://github.com:80/a'):
            with self.subTest(target=target):
                self.native.reset_mock()
                step = response(b'',307, Location=target)
                self.native.return_value = step
                with self.assertRaises(ValueError):
                    auto_update.download(self.release(),'4.8.0',Mock())
                self.native.assert_called_once()
                self.assertTrue(step[0].closed)
                self.assertFalse(list(self.folder.iterdir()))

    def test_abandon_redirect_loop_and_tampered_asset(self):
        self.native.side_effect = [response(b'', 302, Location='/loop') for _ in range(6)]
        with self.assertRaises(ValueError):
            auto_update.download(self.release(),'4.8.0',Mock())
        self.assertEqual(self.native.call_count, 6)
        for data, code in ((DATA[:-1], 200), (DATA+b'!',200), (b'Y'+DATA[1:],200), (DATA,206),
                           (b'',404), (b'',502)):
            step = response(data,code)
            self.native.side_effect = [step]
            with self.assertRaises(ValueError):
                auto_update.download(self.release(),'4.8.0',Mock())
            self.assertTrue(step[0].closed)
            self.assertFalse(list(self.folder.iterdir()))

    def test_pypi_and_verified_wheel(self):
        step = dict(info={'version':'1.2'},urls=[dict(packagetype='bdist_wheel',filename='yt_dlp-1.2-py3-none-any.whl',
                    digests={'sha256':DIGEST},url=WHEEL)])
        self.native.side_effect = [response(json.dumps(step).encode()),response(DATA),response(DATA+b'.')]
        self.assertEqual(updater._latest_pypi_wheel('yt-dlp'), ('1.2', WHEEL,DIGEST))
        dest = self.folder/'fixture.whl'
        updater._download_verified(WHEEL,dest,DIGEST)
        self.assertEqual(dest.read_bytes(), DATA)
        with self.assertRaisesRegex(RuntimeError,'SHA-256'):
            updater._download_verified(WHEEL,dest,DIGEST)
        self.assertFalse(dest.exists())
        self.assertEqual([x.args[0] for x in self.native.call_args_list],[PYPI,WHEEL,WHEEL])

    def test_untrusted_or_incomplete_metadata(self):
        for url in ('https://github.com/a','http://pypi.org/x','https://pypi.org.invalid/x'):
            with self.assertRaises(ValueError):
                updater._fetch_json(url)
        with self.assertRaises(ValueError):
            updater._download_verified(PYPI,self.folder/'tmp',DIGEST)
        self.native.assert_not_called()
        for step in (response(b'{}', **{'Content-Length':'3'}),
                     response(b'{}', **{'Content-Length':'16777217'}),
                     response(b'',302,Location=ASSET),response(b'{}',403),response(b'{}',206)):
            self.native.return_value = step
            with self.assertRaises((ValueError, HTTPError)):
                updater._fetch_json(RELEASES)
            self.assertTrue(step[0].closed)

    def test_tls_failure_does_not_change_transport(self):
        self.native.side_effect = OSError(12175, 'TLS')
        with self.assertRaises(OSError):
            updater.check_app_update('4.7',updater.OFFICIAL_REPO)
        self.native.assert_called_once()


class UpdatesInProgress(unittest.TestCase):
    def test_no_restart_while_sending_suggestion(self):
        c = app_win.WindowsController()
        c.ready = True
        c.window = Mock()
        gate = threading.Event()
        done = threading.Event()
        with patch('app_settings.send_suggestion', side_effect=lambda _: gate.wait(2) and 'sent'), \
                patch.object(app_win,'_msgbox',return_value=6) as prompt, \
                patch.object(auto_update,'install') as install:
            c.handle(dict(action='settingsSuggest',message='Hola'))
            c.offer_update(dict(version='49.0'),silent=True)
            prompt.assert_not_called()
            self.assertIsNotNone(c.update_pending)
            gate.set()
            self.assertEqual(c.settings.events.get(timeout=3)['notice'],'sent')
            c.window.destroy.side_effect = done.set
            c.poll_once()
            self.assertTrue(done.wait(3))
            prompt.assert_called_once()
            install.assert_called_once()

    def test_hold_message_while_prompt_is_open(self):
        c = app_win.WindowsController()
        c.update_prompt = True
        with patch('app_settings.send_suggestion') as send:
            c.handle(dict(action='settingsSuggest',message='Hola'))
            send.assert_not_called()
            self.assertEqual(c.settings.events.get_nowait()['notice'],'unsent')
