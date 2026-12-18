"""Offline tests for Windows release verification, consent and preserving work."""
from pathlib import Path
import hashlib
import io
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.response import addinfourl

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'macos'), str(ROOT / 'windows')]
import app_win
import release_asset
import auto_update as update
import updater

VERSION = '99.8.7'
DATA = b'MZ' + b'x' * 524288
FILE = f'El-Baixador-{VERSION}-x64-Setup.exe'
URL = f'https://github.com/{updater.OFFICIAL_REPO}/releases/download/v{VERSION}/{FILE}'
RELEASE = dict(version=VERSION, url=URL, size=len(DATA), available=True,
               digest='sha256:' + hashlib.sha256(DATA).hexdigest())


class Verification(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(update, 'UPDATES', self.root))
        self.network = self.enterContext(patch.object(release_asset, '_open'))

    def test_release_source_and_download(self):
        asset = dict(state='uploaded', name=FILE, size=len(DATA), digest=RELEASE['digest'], browser_download_url=URL)
        response = dict(tag_name='v'+VERSION, draft=False, prerelease=False, assets=[asset])
        with patch.object(updater.sys, 'platform', 'win32'), patch.object(updater, '_fetch_json', return_value=response):
            release = updater.check_app_update('4.8.0', updater.OFFICIAL_REPO)
            response['assets'].append(asset)
            with self.assertRaises(ValueError):
                updater.check_app_update('4.8.0', updater.OFFICIAL_REPO)
        self.network.return_value = addinfourl(io.BytesIO(DATA), {}, 'https://release-assets.githubusercontent.com/download', 200)
        progress = []
        path = update.download(release, '4.8.0', progress.append)
        self.network.assert_called_once_with(URL)
        self.assertEqual(path.name, FILE)
        self.assertEqual(path.read_bytes(), DATA)
        self.assertEqual(progress[-1], 100)

    def test_reject_metadata_before_download(self):
        for changed in [dict(url=URL+'?redirect'), dict(available=False), dict(size=0),
                        dict(size=release_asset.MAX_BYTES+1), dict(digest=None), dict(digest='sha1:abc'),
                        dict(url='http://github.com/x.exe'), dict(version='../bad')]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                update.download({**RELEASE, **changed}, '4.8.0', Mock())
        for version in [VERSION, VERSION+'.0', '100.0.0']:
            with self.assertRaises(ValueError):
                update.download(RELEASE, version, Mock())
        self.network.assert_not_called()

    def test_fail_closed_and_discard_partial_files(self):
        for body, headers, url, code in [
            (DATA[:-1], {}, URL, 200), (DATA+b'!', {}, URL, 200), (DATA[1:]+b'!', {}, URL, 200),
            (DATA, {'Content-Length': '2'}, URL, 200), (DATA, {}, URL, 206),
            (DATA, {}, 'https://github.com.invalid/installer', 200)]:
            self.network.return_value = addinfourl(io.BytesIO(body), headers, url, code)
            with patch.object(update, '_check_installation'), patch.object(update.subprocess, 'Popen') as start:
                with self.assertRaises(ValueError):
                    update.install(RELEASE, '4.8.0', Mock())
                start.assert_not_called()
            self.assertEqual(list(self.root.iterdir()), [])

    def test_redirect_is_checked_before_request(self):
        for url in ('http://github.com/setup', 'https://user@github.com/setup',
                    'https://other.invalid/', 'https://github.com.invalid/'):
            with self.assertRaises(ValueError):
                release_asset._GitHubRedirect().redirect_request(None, None, 302, '', {}, url)


class Consent(unittest.TestCase):
    def setUp(self):
        self.browser = self.enterContext(patch.object(app_win.webbrowser, 'open'))
        self.prompt = self.enterContext(patch.object(app_win, '_msgbox', return_value=6))
        self.install = self.enterContext(patch.object(update, 'install'))
        self.c = app_win.WindowsController()
        self.c.ready = True
        self.c.window = Mock()
        self.c.settings.release = RELEASE

    def test_native_prompt_installs_once_and_restarts(self):
        self.c._present_update_dialog(True, None, '', RELEASE, '')
        self.c.offer_update(RELEASE)
        self.prompt.assert_called_once()
        self.assertIn(VERSION, self.prompt.call_args.args[0])
        self.install.assert_called_once_with(RELEASE, app_win.APP_VERSION, self.c.update_status)
        self.browser.assert_not_called()
        self.c.window.destroy.assert_called_once()
        self.assertTrue(self.c.on_closing())

    def test_settings_offer_ignores_webview_metadata(self):
        self.c.handle(dict(action='settingsDownload', url='file:///x.exe', version='999.0', digest='bad'))
        self.install.assert_called_once_with(RELEASE, app_win.APP_VERSION, self.c.update_status)
        self.browser.assert_not_called()
        self.c.window.destroy.assert_called_once()

    def test_declined(self):
        self.prompt.return_value = 7
        self.c.offer_update(RELEASE)
        self.c.handle(dict(action='settingsDownload'))
        self.install.assert_not_called()
        self.c.window.destroy.assert_not_called()
        self.browser.assert_not_called()

    def test_failed_install_keeps_app_open_and_allows_retry(self):
        def fail(*args):
            self.assertFalse(self.c.on_closing())
            self.c.offer_update(RELEASE)
            raise OSError('network failure')
        self.install.side_effect = fail
        self.c.offer_update(RELEASE)
        self.install.assert_called_once()
        self.c.window.destroy.assert_not_called()
        self.assertFalse(self.c.updating)
        self.install.side_effect = None
        self.c.offer_update(RELEASE)
        self.c.window.destroy.assert_called_once()

    def test_wait_for_conversion_and_unsaved_output(self):
        self.c.files.running = True
        self.c.offer_update(RELEASE, silent=True)
        self.c.files.running = False
        self.c.rows[0].ready = 'prepared.mp3'
        self.c.poll_once()
        self.install.assert_not_called()
        self.prompt.assert_not_called()
        self.c.rows[0].saved = 'saved.mp3'
        done = threading.Event()
        self.c.window.destroy.side_effect = done.set
        self.c.poll_once()
        self.assertTrue(done.wait(3))
        self.install.assert_called_once()
        self.prompt.assert_called_once()
