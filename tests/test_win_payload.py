"""Regression checks for the Windows setup. No executable, network or installer is needed."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'build-windows.py'
spec = importlib.util.spec_from_file_location('build_windows_payload', SCRIPT)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


def digest(data):
    return hashlib.sha256(data).hexdigest()


class WindowsPayload(unittest.TestCase):
    def setUp(self):
        self.dest = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.here = self.dest / '_internal'
        self.bin = self.here / 'bin'
        self.bin.mkdir(parents=True)
        self.ffmpeg = b'ffmpeg fixture'
        self.qjs = b'qjs fixture'
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as archive:
            archive.writestr(build.FFMPEG_ARCHIVE, self.ffmpeg)
        self.archive = buf.getvalue()
        self.enterContext(patch.multiple(build, WIN_BIN=self.bin, FFMPEG_SIZE=len(self.ffmpeg),
                                         FFMPEG_ZIP_SHA256=digest(self.archive),
                                         FFMPEG_EXE_SHA256=digest(self.ffmpeg),
                                         QJS_SHA256=digest(self.qjs), QJS_SIZE=len(self.qjs)))
        self.enterContext(patch('importlib.metadata.version', side_effect={
            'yt-dlp': '2026.12.12', 'yt-dlp-ejs': '0.9.0', 'pywebview': '6.2.1'}.__getitem__))
        self.download = self.enterContext(patch.object(build, 'download_file'))
        self.download.side_effect = lambda _url, dest: dest.write_bytes(self.archive)
        self.run = self.enterContext(patch.object(build.subprocess, 'run'))
        self.run.return_value.stdout = 'ffmpeg version ' + build.FFMPEG_VERSION + ' copyright'

    def test_exact_ffmpeg_release_is_verified_once_and_reused(self):
        first = build.ensure_ffmpeg()
        self.assertEqual(self.ffmpeg, first.read_bytes())
        self.assertEqual(first, build.ensure_ffmpeg())
        self.assertEqual(self.download.call_count, 1)
        self.assertEqual(self.download.call_args.args[0], build.FFMPEG_URL)
        self.assertNotIn('latest', build.FFMPEG_URL)

    def test_corrupt_zip_or_wrong_binary_is_not_started_or_cached(self):
        for zip_hash, exe_hash in [('0' * 64, digest(self.ffmpeg)), (digest(self.archive), '1' * 64)]:
            with patch.multiple(build, FFMPEG_ZIP_SHA256=zip_hash, FFMPEG_EXE_SHA256=exe_hash):
                with self.assertRaisesRegex(RuntimeError, 'FFmpeg'):
                    build.ensure_ffmpeg()
            self.assertEqual([], list(self.bin.iterdir()))
        self.run.assert_not_called()

    def test_old_cache_is_not_started_or_overwritten(self):
        file = self.bin / 'ffmpeg.exe'
        file.write_bytes(b'old exe')
        with self.assertRaisesRegex(RuntimeError, 'FFmpeg'):
            build.ensure_ffmpeg()
        self.assertEqual(file.read_bytes(), b'old exe')
        self.download.assert_not_called()
        self.run.assert_not_called()

    def test_bad_version_string_is_rejected(self):
        self.run.return_value.stdout = 'unrecognized'
        with self.assertRaisesRegex(RuntimeError, 'Unexpected FFmpeg'):
            build.ensure_ffmpeg()

    def test_interruption_never_leaves_a_partial_executable(self):
        def interrupted(url, dest):
            dest.write_bytes(b'incomplete')
            raise OSError('interrupted')
        self.download.side_effect = interrupted
        with self.assertRaises(OSError):
            build.ensure_ffmpeg()
        self.assertEqual([], list(self.bin.iterdir()))
        self.run.assert_not_called()

    def _installed_fixture(self):
        (self.bin / 'ffmpeg.exe').write_bytes(self.ffmpeg)
        (self.bin / 'qjs.exe').write_bytes(self.qjs)
        network = self.here / 'network'
        network.mkdir()
        (network / 'WindowsNetwork.py').write_bytes((build.WIN_NETWORK / 'WindowsNetwork.py').read_bytes())
        notices = self.here / 'licenses'
        build.stage_licenses(notices)
        exe = self.dest / 'ElBaixador.exe'
        build.verify_payload(exe)
        return exe, notices, network

    def test_removed_notices_are_not_allowed_to_survive_an_upgrade(self):
        exe, notices, _ = self._installed_fixture()
        for target in ('retired.txt', 'old'):
            stale = notices / target
            if target == 'old':
                stale.mkdir()
            else:
                stale.write_bytes(b'old')
            with self.subTest(target=target), self.assertRaisesRegex(RuntimeError, 'notice'):
                build.verify_payload(exe)
            self.assertTrue(stale.exists())
            stale.rmdir() if stale.is_dir() else stale.unlink()
        (notices / 'THIRD-PARTY.txt').unlink()
        with self.assertRaisesRegex(RuntimeError, 'notice'):
            build.verify_payload(exe)

    def test_notice_checker_does_not_follow_links(self):
        exe, notices, _ = self._installed_fixture()
        original = notices / 'THIRD-PARTY.txt'
        copy = self.dest / 'elsewhere.txt'
        original.rename(copy)
        try:
            original.symlink_to(copy)
        except OSError:
            self.skipTest('Creating symlinks requires a Windows privilege')
        with self.assertRaisesRegex(RuntimeError, 'notice'):
            build.verify_payload(exe)
        self.assertTrue(copy.is_file())
        original.unlink()
        copy.rename(original)
        alternate = notices.with_name('outside')
        notices.rename(alternate)
        notices.symlink_to(alternate, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, 'notice'):
            build.verify_payload(exe)

    def test_platform_licenses_and_network_adapter_are_checked(self):
        exe, notices, network = self._installed_fixture()
        data = json.loads((notices / 'DEPENDENCIES.json').read_bytes())
        self.assertEqual('Windows x64', data['platform'])
        self.assertEqual(build.read_version(), data['bundle_version'])
        self.assertEqual(build.QJS_VERSION, data['quickjs-ng'])
        self.assertEqual('2026.12.12', data['packages']['yt-dlp'])
        self.assertNotIn('macOS', (notices / 'THIRD-PARTY.txt').read_text(encoding='utf-8'))
        for target in [notices / 'QuickJS-LICENSE.txt', notices / 'FFmpeg-GPLv3.txt',
                       notices / 'DEPENDENCIES.json', network / 'WindowsNetwork.py']:
            original = target.read_bytes()
            target.write_bytes(b'invalid')
            with self.assertRaises(RuntimeError):
                build.verify_payload(exe)
            target.write_bytes(original)

    def test_silent_setup_must_not_wait_for_a_dialog(self):
        lines = (build.WIN_DIR / 'Installer.nsi').read_text(encoding='utf-8').splitlines()
        for index, line in enumerate(lines):
            if line.strip().startswith('MessageBox '):
                with self.subTest(line=line):
                    self.assertTrue('/SD IDOK' in line or lines[index - 1].strip().startswith('IfSilent '))

    def test_manual_install_and_upgrade_share_one_checked_extraction(self):
        setup = (build.WIN_DIR / 'Installer.nsi').read_text(encoding='utf-8')
        self.assertIn(r'IfFileExists "$INSTDIR\_internal\VERSION" identified', setup)
        self.assertIn(r'StrCmp $2 "4.6" identified', setup)
        self.assertIn(r'StrCmp $2 "4.7" 0 conflict', setup)
        self.assertIn(r'IfFileExists "$INSTDIR\_internal\Info.plist" 0 conflict', setup)
        self.assertLess(setup.index(' "InstallLocation"'), setup.index(' "DisplayVersion"'))
        self.assertLess(setup.index(' "DisplayVersion"'), setup.index(' identified:'))
        self.assertEqual(1, setup.count('File /r '))
        self.assertLess(setup.index('ReadRegStr '), setup.index('GetTempFileName '))
        self.assertLess(setup.index(r'SetOutPath "$Stage\new"'), setup.index('File /r '))
        self.assertLess(setup.index('File /r '), setup.index(' --self-test '))
        self.assertLess(setup.index(' --self-test '), setup.index(' Rename '))
        self.assertNotIn('RMDir /r "$INSTDIR"', setup)
        self.assertNotIn('RMDir', setup.split(' recovery:')[1].split(' register:')[0])
        self.assertIn(' StrCmp $Updating 1 0 finish\n ClearErrors\n Exec ', setup)

    def test_setup_reserves_the_application_during_the_swap_and_releases_it_before_restart(self):
        setup = (build.WIN_DIR / 'Installer.nsi').read_text(encoding='utf-8')
        self.assertIn('Function un.onInit\n !insertmacro SingleSetup\nFunctionEnd', setup)
        self.assertIn(' !insertmacro HoldApp un_busy', setup)
        self.assertLess(setup.index(' --self-test '), setup.index(' !insertmacro HoldApp discard'))
        self.assertLess(setup.index(' !insertmacro HoldApp discard'), setup.index(' Rename '))
        for branch in ('failed', 'recovery', 'register'):
            body = setup.split(' ' + branch + ':\n', 1)[1]
            end = ' Exec ' if branch == 'register' else ' Abort'
            self.assertLess(body.index(' Call ReleaseAppGate'), body.index(end))
        self.assertIn(r'GetFullPathName $1 "$INSTDIR', setup)

    def test_reinstall_exercise_refuses_developer_machines(self):
        path = SCRIPT.parents[1] / 'tests' / 'windows_reinstall.py'
        spec = importlib.util.spec_from_file_location('install_fixture', path)
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        with patch.dict(fixture.os.environ, {'GITHUB_ACTIONS': 'false'}), self.assertRaises(RuntimeError):
            fixture.exercise_reinstall(self.dest / 'setup.exe', self.dest / 'app.exe')
        self.run.assert_not_called()

    def test_incomplete_license_input_prevents_staging(self):
        with patch.dict(build.LICENSE_SOURCES, {'QuickJS-LICENSE.txt': (SCRIPT, '0' * 64)}):
            with self.assertRaisesRegex(RuntimeError, 'license'):
                build.stage_licenses(self.dest / 'licenses')
            self.assertFalse((self.dest / 'licenses').exists())


if __name__ == '__main__':
    unittest.main()
