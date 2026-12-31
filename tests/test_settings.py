"""No external calls. Exercise the same native handlers used by the gear."""
import json
import hashlib
import io
import tempfile
from urllib.response import addinfourl
from pathlib import Path
import plistlib
import sys
import time
import unittest
from unittest.mock import patch, Mock
from urllib.error import HTTPError
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'macos'), str(ROOT / 'windows')]
import app_win
import updater
import release_asset
from app_settings import Settings, send_suggestion, SUGGESTIONS, _NoRedirect

if sys.platform == 'darwin':
    import App


def release(version='4.7'):
    assets = []
    for suffix in ('arm64.dmg', 'x64-Setup.exe'):
        name = f'El-Baixador-{version}-{suffix}'
        assets.append(dict(name=name, state='uploaded', size=123,
            browser_download_url=f'https://github.com/andiefs23/audio-a-mp3/releases/download/v{version}/{name}'))
    return dict(tag_name='v'+version, draft=False, prerelease=False, assets=assets)


class SettingsTests(unittest.TestCase):
    def test_platform_only_release_uses_latest_compatible_stable_asset(self):
        for system, index in [('darwin', 0), ('win32', 1)]:
            latest = release('4.9.0')
            latest['assets'].pop(index)
            history = [latest, dict(release('5.1.0'), draft=True),
                       dict(release('5.0.0'), prerelease=True), release('4.7'), release('4.8.0')]
            with patch.object(updater.sys, 'platform', system), patch.object(
                    updater, '_fetch_json', side_effect=[latest, history, latest, history]):
                check = updater.check_app_update('4.7', updater.OFFICIAL_REPO)
                self.assertEqual(check['url'], release('4.8.0')['assets'][index]['browser_download_url'])
                self.assertFalse(updater.check_app_update('4.8.0', updater.OFFICIAL_REPO)['available'])

    @unittest.skipUnless(sys.platform == 'darwin', 'Cocoa only')
    def test_mac_downloads_only_after_consent_and_opens_verified_image(self):
        app = App.Controller.alloc().init()
        app.app_version, app.github_repo = app._read_bundle_meta()
        app.update_transfer = False
        app.update_result = None
        app.ready = False
        app.alert = Mock(return_value=App.A.NSAlertSecondButtonReturn)
        data = release('99.1')
        image = b'installer fixture'
        asset = data['assets'][0]
        asset.update(size=len(image), digest='sha256:' + hashlib.sha256(image).hexdigest())
        with patch.object(updater, '_fetch_json', return_value=data):
            offered = updater.check_app_update(app.app_version, app.github_repo)
        with (tempfile.TemporaryDirectory() as tmp, patch.object(App, 'UPDATES', Path(tmp)),
              patch.object(release_asset, '_open', return_value=addinfourl(
                  io.BytesIO(image), {}, offered['url'], 200)) as net,
              patch.object(App.A, 'NSWorkspace') as workspace):
            app.present_update_dialog((True, {}, '', offered, ''))
            net.assert_not_called()
            app.alert.return_value = App.A.NSAlertFirstButtonReturn
            app.present_update_dialog((True, {}, '', offered, ''))
            end = time.monotonic() + 3
            while not app.update_result and time.monotonic() < end:
                time.sleep(.01)
            self.assertTrue(app.update_result)
            self.assertEqual(app.update_result[0].read_bytes(), image)
            app.poll_update_transfer()
            net.assert_called_once_with(asset['browser_download_url'])
            workspace.sharedWorkspace().openURL_.assert_called_once()
            self.assertFalse(app.update_transfer)

    def exercise(self, platform):
        browser = Mock(return_value=True)
        confirm = Mock(return_value=False)
        if platform == 'darwin':
            controller = App.Controller.alloc().init()
            version, repo = controller._read_bundle_meta()
            self.assertEqual(repo, updater.OFFICIAL_REPO)
            controller.settings = Settings(version, browser, confirm)
        else:
            controller = app_win.WindowsController()
            version = controller.settings.version
            controller.settings.open_browser = browser
            controller.settings.offer_update = confirm
        expected = (plistlib.loads((ROOT/'macos/Info.plist').read_bytes())['CFBundleShortVersionString']
                    if platform == 'darwin' else (ROOT/'windows/VERSION').read_text().strip())
        self.assertEqual(version, expected)
        events = []
        def flush():
            controller.settings.flush(lambda js: events.append(json.loads(js.removeprefix('window.settingsChanged(')[:-1])))
        def check(data):
            with patch.object(updater, '_fetch_json', return_value=data, side_effect=data if isinstance(data, Exception) else None):
                controller.handle(dict(action='settingsCheck'))
                deadline = time.monotonic() + 2
                while controller.settings.checking and time.monotonic() < deadline:
                    time.sleep(.005)
                flush()
                self.assertEqual(events[-2]['state'], 'checking')
                self.assertEqual(events[-1]['installed'], version)
                return events[-1]['state']
        with patch.object(updater.sys, 'platform', platform), patch.object(updater, 'update_engine') as engine:
            self.assertEqual(check(release(version)), 'current')
            self.assertEqual(check(release('4.6.0')), 'current')
            self.assertEqual(check(release('4.5')), 'current')
            controller.handle(dict(action='settingsDownload'))
            confirm.assert_not_called()
            self.assertEqual(check(release('99.1')), 'available')
            controller.handle(dict(action='settingsDownload'))
            if platform == 'darwin':
                confirm.assert_called_once_with('99.1')
            else:
                self.assertEqual(confirm.call_args.args[0]['version'], '99.1')
                confirm.assert_called_once()
            browser.assert_not_called()
            confirm.return_value = True
            controller.handle(dict(action='settingsDownload', url='https://invalid.example'))
            if platform == 'darwin':
                browser.assert_called_once_with(release('99.1')['assets'][0]['browser_download_url'])
            else:
                self.assertEqual(confirm.call_args.args[0]['url'], release('99.1')['assets'][1]['browser_download_url'])
                browser.assert_not_called()
            browser.reset_mock()
            for code in (403, 429, 502):
                body = io.BytesIO()
                self.assertEqual(check(HTTPError('https://api.github.com',code,'',{},body)), 'unknown')
                self.assertTrue(body.closed)
            self.assertEqual(check(ConnectionError('offline')), 'offline')
            controller.handle(dict(action='settingsDownload'))
            browser.assert_not_called()
            for data in ({}, dict(release('99.1'), prerelease=True),dict(release('99.1'),assets=[]),
                         dict(release('99.1'),tag_name='v99.1beta'),dict(release('99.1'),draft=True)):
                self.assertEqual(check(data), 'unknown')
            invalid = release('99.1')
            for item in invalid['assets']:
                item['browser_download_url'] = 'https://other.invalid/file'
            self.assertEqual(check(invalid), 'unknown')
            controller.handle(dict(action='settingsDownload'))
            browser.assert_not_called()
            msg = 'Més àudio, si us plau! & ? # +\nUna altra línia.'
            with patch('app_settings.send_suggestion', return_value='sent') as deliver:
                controller.handle(dict(action='settingsSuggest', message=msg, diagnostic='ignored'))
                deadline = time.monotonic() + 2
                while controller.settings.sending and time.monotonic() < deadline:
                    time.sleep(.005)
                flush()
                self.assertEqual(events[-1]['notice'], 'sent')
                deliver.assert_called_once_with(msg)
                browser.assert_not_called()
            engine.assert_not_called()

    @unittest.skipUnless(sys.platform == 'darwin', 'Cocoa only')
    def test_mac(self):
        self.exercise('darwin')

    def test_windows(self):
        self.exercise('win32')

    def test_no_arbitrary_repository_or_long_message(self):
        with patch.object(updater, '_fetch_json') as fetch:
            with self.assertRaises(ValueError):
                updater.check_app_update('4.6','other/repo')
            fetch.assert_not_called()
        with patch('app_settings.build_opener') as opener:
            self.assertEqual(send_suggestion('x' * 1601), 'shorten')
            self.assertEqual(send_suggestion('😀' * 801), 'shorten')
            self.assertEqual(send_suggestion(' '), 'empty')
            opener.assert_not_called()

    def test_windows_suggestion_uses_native_transport_once(self):
        sys.path.append(str(ROOT/'windows/payload/network'))
        import WindowsNetwork as W
        with patch.object(W, '_API') as api, patch('app_settings.sys.platform','win32'), patch('app_settings.build_opener') as op:
            for status, data, expected in [(200,b'{"success":true}','sent'),(302,b'', 'unsent'),
                    (200,b'<body onload="window">','unsent'),(429,b'','limited'),(503,b'','unsent')]:
                api.open.reset_mock()
                stream = io.BytesIO(data)
                api.open.return_value = stream, {}, status
                self.assertEqual(send_suggestion('Missatge de prova'), expected)
                self.assertTrue(stream.closed)
                api.open.assert_called_once()
                url, method, headers, body, timeout = api.open.call_args.args
                normalized = {k.lower():v for k,v in headers.items()}
                self.assertEqual(normalized['accept-encoding'],'identity')
                self.assertEqual(normalized['x-el-baixador'],'1')
                self.assertEqual(normalized['content-type'],'application/json')
                self.assertEqual((url,method,timeout), (SUGGESTIONS,'POST',30))
                self.assertEqual(json.loads(body),{'missatge':'Missatge de prova'})
            op.assert_not_called()

    @patch('app_settings.sys.platform','darwin')
    def test_delivery_is_private(self):
        with patch('app_settings.build_opener') as op:
            send = op.return_value.open
            send.return_value.__enter__.return_value = addinfourl(io.BytesIO(b'{"success":true}'), {}, SUGGESTIONS, 200)
            self.assertEqual(send_suggestion('  Hola, és una prova. '), 'sent')
            req = send.call_args.args[0]
            self.assertEqual(req.full_url, SUGGESTIONS)
            self.assertEqual(req.get_method(), 'POST')
            self.assertEqual(json.loads(req.data), {'missatge':'Hola, és una prova.'})
            self.assertIsInstance(op.call_args.args[0], _NoRedirect)
            self.assertIsNone(_NoRedirect().redirect_request(None))
            send.return_value.__enter__.return_value = addinfourl(io.BytesIO(b'{"success":false}'), {}, SUGGESTIONS, 200)
            self.assertEqual(send_suggestion('text'), 'unsent')
            for code, notice in ((429,'limited'),(503,'unsent')):
                send.side_effect = HTTPError(SUGGESTIONS,code,'',{},io.BytesIO())
                self.assertEqual(send_suggestion('text'), notice)

    def test_only_one_message_at_a_time(self):
        gate = threading.Event()
        settings = Settings('4.8.0', Mock())
        def offline(_):
            gate.wait(2)
            raise OSError()
        with patch('app_settings.send_suggestion', side_effect=offline) as post:
            msg = dict(action='settingsSuggest',message='Hola')
            settings.handle(msg)
            settings.handle(msg)
            gate.set()
            self.assertEqual(settings.events.get(timeout=3)['notice'], 'unsent')
            post.assert_called_once()
            self.assertFalse(settings.sending)

    def test_confirm_only_a_complete_explicit_success(self):
        from app_settings import _delivery_result

        class Fragmented(io.BytesIO):
            def read(self, size):
                return super().read(min(4, size))

        for status, data, expected in (
                (200, b'{"success":true}', 'sent'),
                (200, b'{"success":1}', 'unsent'),
                (200, b'{"success":"true"}', 'unsent'),
                (200, b'["success"]', 'unsent'),
                (200, b'{"success":true}'.ljust(2048) + b'x', 'unsent'),
                (200, b'<body onload="window">', 'unsent'),
                (200, b'\xff', 'unsent'),
                (204, b'', 'unsent'),
                (307, b'{"success":true}', 'unsent'),
                (429, b'', 'limited')):
            with self.subTest(status=status, expected=expected):
                self.assertEqual(_delivery_result(Fragmented(data), status), expected)

    def test_thread_failure_releases_composer(self):
        settings = Settings('4.8.0', Mock())
        with patch('app_settings.threading.Thread.start', side_effect=RuntimeError()):
            settings.handle(dict(action='settingsSuggest', message='Hola'))
            self.assertFalse(settings.sending)
            self.assertEqual(settings.events.get_nowait()['notice'], 'unsent')
