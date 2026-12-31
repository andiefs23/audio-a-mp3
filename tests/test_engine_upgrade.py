"""Offline engine lifecycle, including replacement and recovery on Windows and macOS."""
import errno
import hashlib
import io
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / sub) for sub in ('macos', 'windows', 'tests')]
import updater as U
from verify_engine_upgrade import exercise_engine, exercise_installed_engine, package_files


class EngineUpgrade(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.engine = self.root / 'motor à' / 'engine'
        self.state = self.root / 'state.json'
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('unexpected network')))
        self.enterContext(patch.object(U, '_inject_tls'))
        self.new = {'yt-dlp': '2098.10.2', 'yt-dlp-ejs': '0.8.1'}
        self.old = {'yt-dlp': '2098.9.1', 'yt-dlp-ejs': '0.8.0'}
        self.payload = {}
        self.reads = []
        self.enterContext(patch.object(U, '_engine_open', side_effect=self.local))
        self.seed()
        self.publish(package_files())

    def seed(self):
        for files in package_files(self.old['yt-dlp'], self.old['yt-dlp-ejs']).values():
            for name, body in files.items():
                dest = self.engine / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(body, encoding='utf-8')
        (self.engine / 'manifest.json').write_text(json.dumps(self.old), encoding='utf-8')
        (self.engine / 'sentinel').write_text('kept', encoding='utf-8')

    def publish(self, files):
        for pkg in U.ENGINE_PACKAGES:
            name = pkg.replace('-', '_') + '-' + self.new[pkg] + '-py3-none-any.whl'
            url = 'https://files.pythonhosted.org/packages/synthetic/' + name
            binary = io.BytesIO()
            with zipfile.ZipFile(binary, 'w') as archive:
                for path, body in files.get(pkg, {}).items():
                    archive.writestr(path, body)
            content = binary.getvalue()
            meta = {'info': {'version': self.new[pkg]}, 'urls': [
                {'packagetype': 'bdist_wheel', 'filename': name, 'url': url,
                 'digests': {'sha256': hashlib.sha256(content).hexdigest()}}]}
            self.payload['https://pypi.org/pypi/' + pkg + '/json'] = json.dumps(meta).encode()
            self.payload[url] = content

    def local(self, request, timeout, *, wheel=False):
        self.assertEqual(wheel, request.full_url.endswith('.whl'))
        self.reads.append(request.full_url)
        return io.BytesIO(self.payload[request.full_url])

    def kept(self):
        self.assertEqual((self.engine / 'sentinel').read_text(encoding='utf-8'), 'kept')
        self.assertEqual(U.installed_engine_versions(self.engine), dict(self.old, source='actualitzat'))
        self.assertEqual(list(self.engine.parent.iterdir()), [self.engine])

    def test_auto_check_retries_partial_failures_without_repeating_an_offer(self):
        error = ConnectionResetError('PRIVATE')
        current = {'available': False}
        offer = {'available': True, 'version': '5.0'}
        up_to_date = {'updated': False}
        for eng, app, done in ((error, current, False), (up_to_date, error, False),
                               (error, error, False), (error, offer, True),
                               (up_to_date, current, True), (up_to_date, offer, True)):
            with (self.subTest(engine=eng, app=app),
                    patch.object(U, 'update_engine', side_effect=[eng]) as fetch_engine,
                    patch.object(U, 'check_app_update', side_effect=[app]) as fetch_app,
                    patch.object(U, 'mark_auto_checked') as mark):
                result, engine_error, release, app_error = U.check_updates('4.8.0', U.OFFICIAL_REPO)
                self.assertEqual(mark.call_count, int(done))
                fetch_engine.assert_called_once_with()
                fetch_app.assert_called_once_with('4.8.0', U.OFFICIAL_REPO)
                self.assertEqual(result, None if eng is error else eng)
                self.assertEqual(release, None if app is error else app)
                self.assertEqual(bool(engine_error), eng is error)
                self.assertEqual(bool(app_error), app is error)
                self.assertNotIn('PRIVATE', engine_error + app_error)

    def test_isolated_imports_require_both_expected_versions(self):
        code = ('import sys; sys.path.insert(0,sys.argv[1]); '
                'from updater import smoke_engine; sys.exit(smoke_engine(sys.argv[2]))')
        exercise_engine([sys.executable, '-I', '-B', '-c', code, str(ROOT / 'macos')])
        exercise_installed_engine([sys.executable, '-I', '-B', '-c', code, str(ROOT / 'macos')])

    def test_packaged_windows_entry(self):
        code = ('import sys; sys.path.insert(0,sys.argv[1]); import app_win; '
                'app_win._ensure_paths(); sys.exit(app_win._run_smoke_engine(sys.argv[2]))')
        exercise_engine([sys.executable, '-I', '-B', '-c', code, str(ROOT / 'windows')])

    def test_verified_pair_installed_and_active_without_repeat_download(self):
        self.assertEqual(U.update_engine(self.engine), dict(self.new, updated=True))
        self.assertEqual(len(self.reads), 4)
        self.assertEqual(U.installed_engine_versions(self.engine), dict(self.new, source='actualitzat'))
        self.assertEqual(list(self.engine.parent.iterdir()), [self.engine])
        self.assertFalse((self.engine / 'sentinel').exists())
        self.assertEqual(U.update_engine(self.engine), dict(self.new, updated=False))
        self.assertEqual(len(self.reads), 6)
        self.assertTrue(all(u.endswith('/json') for u in self.reads[-2:]))
        self.worker(True)

    def worker(self, expected):
        code = ('import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); '
                'from updater import activate_engine_override; target=Path(sys.argv[2]); '
                'ok=activate_engine_override(target); assert ok == (sys.argv[3]=="True"); '
                'import yt_dlp,yt_dlp_ejs; '
                'assert all(Path(m.__file__).resolve().is_relative_to(target)==ok for m in (yt_dlp,yt_dlp_ejs))')
        res = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(ROOT/'macos'),
                              str(self.engine), str(expected)], capture_output=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr[-400:])

    def test_missing_ejs_falls_back_to_bundled_pair(self):
        (self.engine / 'yt_dlp_ejs/__init__.py').unlink()
        self.assertEqual(U.installed_engine_versions(self.engine)['source'], 'integrat')
        self.worker(False)
        self.assertTrue((self.engine.parent / 'engine.broken/sentinel').is_file())

    def test_wrong_version_falls_back_to_both_bundled_modules(self):
        (self.engine / 'yt_dlp_ejs/__init__.py').write_text("version = '0.1.1'\n", encoding='utf-8')
        self.worker(False)
        self.assertTrue((self.engine.parent / 'engine.broken/sentinel').is_file())

    def test_bad_manifest_or_date_cannot_suppress_future_checks(self):
        for value in ('not a date', [], {'x': 1}, 'NaN', 'Infinity', -1, 20000000000):
            self.state.write_text(json.dumps({'last_auto_check': value}), encoding='utf-8')
            self.assertTrue(U.should_auto_check(state_path=self.state))
        for value in (None, [], 'oops', {'yt-dlp': [], 'yt-dlp-ejs': '0.9.0'},
                      {'yt-dlp': '1.2.3', 'yt-dlp-ejs': 'untrusted text'}):
            (self.engine / 'manifest.json').write_text(json.dumps(value), encoding='utf-8')
            self.assertEqual(U.installed_engine_versions(self.engine)['source'], 'integrat')
        self.state.write_text('{not JSON', encoding='utf-8')
        with patch.object(U.time, 'time', return_value=200000):
            self.assertTrue(U.should_auto_check(state_path=self.state))
            U.mark_auto_checked(state_path=self.state)
        for seconds, due in ((-10,True),(1,False),(86399,False),(86400,True),(90000,True)):
            with patch.object(U.time,'time',return_value=200000+seconds):
                self.assertEqual(U.should_auto_check(state_path=self.state), due)

    def test_incomplete_or_wrong_version_never_replaces_working_copy(self):
        missing_api = package_files()
        missing_api['yt-dlp']['yt_dlp/__init__.py'] = 'from . import version\n'
        choices = [{}, missing_api, {'yt-dlp': package_files()['yt-dlp']}, package_files('2098.1.1'),
                   package_files(ejs='0.8.0'), {'yt-dlp': package_files()['yt-dlp'],
                   'yt-dlp-ejs': {'yt_dlp_ejs/__init__.py': "raise Exception('PRIVATE')"}}]
        for pair in choices:
            self.publish(pair)
            with self.assertRaises(RuntimeError) as error:
                U.update_engine(self.engine)
            self.assertEqual(str(error.exception), U.ENGINE_INVALID)
            self.kept()

    def test_cache_error_cannot_downgrade_the_second_component(self):
        self.new['yt-dlp-ejs'] = '0.7.9'
        self.publish(package_files(ejs='0.7.9'))
        with self.assertRaises(RuntimeError):
            U.update_engine(self.engine)
        self.assertEqual(len(self.reads), 2)
        self.kept()

    def test_incomplete_or_incompatible_ejs_never_replaces_engine(self):
        cases = [package_files(required='0.9.0')]
        for name in ('core.min.js', 'lib.min.js'):
            key = 'yt_dlp_ejs/yt/solver/' + name
            missing = package_files()
            del missing['yt-dlp-ejs'][key]
            empty = package_files()
            empty['yt-dlp-ejs'][key] = '   '
            cases.extend([missing, empty])
        for pair in cases:
            self.publish(pair)
            with self.assertRaisesRegex(RuntimeError, 'motor anterior'):
                U.update_engine(self.engine)
            self.kept()

    def test_worker_reverts_to_bundle_when_ejs_resource_is_lost(self):
        (self.engine / 'yt_dlp_ejs/yt/solver/lib.min.js').unlink()
        self.worker(False)
        self.assertTrue((self.engine.parent / 'engine.broken/sentinel').is_file())

    def test_equal_versions_do_not_hide_a_damaged_installation(self):
        self.assertTrue(U.update_engine(self.engine)['updated'])
        for module in ('yt_dlp','yt_dlp_ejs'):
            entry = self.engine / module / '__init__.py'
            saved = entry.read_bytes()
            entry.write_text("raise RuntimeError('interrupted')",encoding='utf-8')
            self.reads.clear()
            self.assertTrue(U.update_engine(self.engine)['updated'])
            self.assertEqual(len(self.reads),4)
            self.assertEqual(entry.read_bytes(),saved)
            self.assertFalse(U.update_engine(self.engine)['updated'])
            self.worker(True)

    def test_local_failures_do_not_recommend_network_diagnostics(self):
        for what, notice in ((PermissionError('PRIVATE'), 'permisos'),
                             (OSError(errno.ENOSPC, 'PRIVATE'), 'espai'),
                             (zipfile.BadZipFile('PRIVATE'), 'motor anterior'),
                             (subprocess.TimeoutExpired('PRIVATE', 2), 'motor anterior')):
            message = U.engine_message(what)
            self.assertIn(notice, message)
            self.assertNotIn('PRIVATE', message)

    def test_manifest_validation_before_downloading_any_file(self):
        key = 'https://pypi.org/pypi/yt-dlp/json'
        original = json.loads(self.payload[key])
        for bad in [dict(yanked=True),dict(url='https://invalid.invalid/unknown.whl'),
                    dict(filename='other-2098.10.2-py3-none-any.whl'),
                    dict(digests={'sha256':'z'*64}),dict(packagetype='sdist')]:
            self.payload[key] = json.dumps(dict(original,urls=[dict(original['urls'][0],**bad)])).encode()
            with self.assertRaises(RuntimeError):
                U.update_engine(self.engine)
        self.payload[key] = json.dumps(dict(original,info={'version':'unknown'})).encode()
        with self.assertRaises(RuntimeError):
            U.update_engine(self.engine)
        self.assertTrue(all(u.endswith('/json') for u in self.reads))
        self.kept()

    def test_invalid_digest_or_timeout_preserves_previous_engine(self):
        key = next(k for k in self.payload if k.endswith('.whl'))
        self.payload[key] += b'broken'
        with self.assertRaisesRegex(RuntimeError,'SHA-256'):
            U.update_engine(self.engine)
        self.kept()
        self.publish(package_files())
        with patch.object(U.subprocess,'run',side_effect=subprocess.TimeoutExpired('PRIVATE',1)):
            with self.assertRaises(subprocess.TimeoutExpired):
                U.update_engine(self.engine)
        self.kept()

    def test_failed_rename_restores_previous_engine(self):
        previous = Path.rename
        def fail(path,dest):
            if path.name.startswith('engine-staging-'):
                raise OSError('busy')
            return previous(path,dest)
        with patch.object(Path,'rename',fail),self.assertRaises(OSError):
            U.update_engine(self.engine)
        self.kept()

    def test_error_copy_never_leaks_tracebacks_urls_or_paths(self):
        for exc in (URLError(ssl.SSLCertVerificationError('PRIVATE')),URLError('PRIVATE'),
                    ConnectionResetError('PRIVATE'),PermissionError('PRIVATE'),
                    subprocess.TimeoutExpired('PRIVATE',20),RuntimeError('PRIVATE'),
                    RuntimeError('SHA-256 PRIVATE'),HTTPError('https://PRIVATE', 403, 'PRIVATE', {}, None)):
            detail = U.engine_message(exc)
            self.assertNotIn('PRIVATE',detail)
            self.assertNotIn('https://',detail)
            self.assertTrue(10<len(detail)<150)
        self.assertIn('segura', U.engine_message(URLError(ssl.SSLCertVerificationError('PRIVATE'))))
