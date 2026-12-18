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
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'macos'), str(ROOT / 'windows')]
import app_win
import updater
import release_asset
from app_settings import Settings, suggestion_url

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
            controller.handle(dict(action='settingsSuggest', message='  '))
            browser.assert_not_called()
            msg = 'Més àudio, si us plau! & ? # +\nUna altra línia.'
            controller.handle(dict(action='settingsSuggest', message=msg, diagnostic='ignored'))
            flush()
            self.assertEqual(events[-1]['notice'], 'draft')
            url = urlsplit(browser.call_args.args[0])
            self.assertEqual((url.scheme, url.netloc, url.path), ('https','github.com','/andiefs23/audio-a-mp3/issues/new'))
            self.assertEqual(parse_qs(url.query), {'title':['Suggeriment per a El Baixador'], 'body':[msg]})
            browser.return_value = False
            controller.handle(dict(action='settingsSuggest', message=msg))
            flush()
            self.assertEqual(events[-1]['notice'],'failed')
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
        with self.assertRaises(ValueError):
            suggestion_url('x' * 401)
