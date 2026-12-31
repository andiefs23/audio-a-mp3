"""The Windows dependency is checked before caching, execution and packaging."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'build-windows.py'
spec = importlib.util.spec_from_file_location('win_build', SCRIPT)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class StableDistribution(unittest.TestCase):
    def test_staged_code_has_one_downloader_and_no_private_modules(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            build.stage_network(path)
            expected = {'Download', 'SpotifyMatch', 'BrowserMedia', 'BrowserLogin', 'WindowsNetwork'}
            self.assertEqual({f.stem for f in path.iterdir()}, expected)
            for name in expected:
                root = (build.WIN_NETWORK if name in ('BrowserLogin','WindowsNetwork')
                        else build.MACOS_DIR / 'network')
                self.assertEqual((root/(name+'.py')).read_bytes(),(path/(name+'.py')).read_bytes())
            self.assertIn('import youtube_formats', (path/'Download.py').read_text(encoding='utf-8'))
            self.assertNotIn('TVStream', (path/'SpotifyMatch.py').read_text(encoding='utf-8'))

    def test_versions_and_channel_match(self):
        import plistlib
        meta = plistlib.loads((build.MACOS_DIR/'Info.plist').read_bytes())
        version = build.read_version()
        self.assertEqual(meta['CFBundleIdentifier'],'cat.audiomp3.desktop')
        self.assertEqual(meta['CFBundleShortVersionString'],version)
        self.assertNotIn('Beta',meta['CFBundleName'])
        for module in ('App.py','Launcher.c','Entry.py','ui/app.js','ui/index.html'):
            code = (build.MACOS_DIR/module).read_text(encoding='utf-8')
            self.assertNotIn('ElBaixadorTVBeta',code)
            self.assertNotIn('Àudio de YouTube',code)
            self.assertNotIn(' \u00b7 ',code)
            if not module.startswith('ui/'):
                self.assertIn(version,code)


class RuntimePin(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.target = self.root / 'qjs.exe'
        self.signal = b'fixture, never executed'
        self.enterContext(patch.object(build, 'WIN_BIN', self.root))
        self.enterContext(patch.object(build, 'QJS_SIZE', len(self.signal)))
        self.enterContext(patch.object(build, 'QJS_SHA256', hashlib.sha256(self.signal).hexdigest()))
        self.run_tool = self.enterContext(patch.object(build.subprocess, 'run'))
        self.run_tool.return_value.stdout = build.QJS_VERSION + '\n'
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('unexpected network')))
        self.fetch = self.enterContext(patch.object(build, 'download_file'))

    def test_exact_release_verified_and_reused_without_api(self):
        def supply(url, path):
            self.assertEqual(url, 'https://github.com/quickjs-ng/quickjs/releases/download/'
                             f'v{build.QJS_VERSION}/qjs-windows-x86_64.exe')
            self.assertFalse(self.target.exists())
            path.write_bytes(self.signal)
        self.fetch.side_effect = supply
        for _ in range(2):
            self.assertEqual(build.ensure_qjs(), self.target)
            self.assertEqual(self.target.read_bytes(), self.signal)
        self.fetch.assert_called_once()
        self.assertEqual(self.run_tool.call_count, 2)
        self.assertEqual(self.run_tool.call_args.args[0], [str(self.target), '--version'])
        self.assertEqual(list(self.root.iterdir()), [self.target])

    def test_short_or_wrong_content_never_cached_or_started(self):
        for payload in (self.signal[:-1], b'X' * len(self.signal)):
            self.fetch.side_effect = lambda url, path: path.write_bytes(payload)
            with self.assertRaisesRegex(RuntimeError, 'pinned release'):
                build.ensure_qjs()
            self.assertEqual(list(self.root.iterdir()), [])
        self.run_tool.assert_not_called()

    def test_stale_cache_is_never_run_or_overwritten(self):
        old = b'X' * len(self.signal)
        self.target.write_bytes(old)
        with self.assertRaisesRegex(RuntimeError, 'pinned release'):
            build.ensure_qjs()
        self.fetch.assert_not_called()
        self.run_tool.assert_not_called()
        self.assertEqual(self.target.read_bytes(), old)

    def test_interrupted_download_does_not_poison_next_build(self):
        def interrupted(url, path):
            path.write_bytes(self.signal[:3])
            raise TimeoutError()
        self.fetch.side_effect = interrupted
        with self.assertRaises(TimeoutError):
            build.ensure_qjs()
        self.assertEqual(list(self.root.iterdir()), [])
        self.run_tool.assert_not_called()

    def test_unexpected_reported_version_stops_packaging(self):
        self.target.write_bytes(self.signal)
        for version in ('', '0.0.0'):
            self.run_tool.return_value.stdout = version
            self.run_tool.return_value.stderr = ''
            with self.assertRaisesRegex(RuntimeError, 'Unexpected QuickJS'):
                build.ensure_qjs()
