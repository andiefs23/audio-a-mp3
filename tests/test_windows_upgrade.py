"""Offline regression checks for the previous Windows client's upgrade rehearsal."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import windows_upgrade as upgrade


class UpgradeGuard(unittest.TestCase):
    def test_self_hosted_or_local_process_cannot_install_or_accept(self):
        for actions, environment in [('true', 'self-hosted'), ('false', 'github-hosted')]:
            env = dict(GITHUB_ACTIONS=actions, RUNNER_ENVIRONMENT=environment, RUNNER_OS='Windows')
            with (patch.object(upgrade, 'os', SimpleNamespace(name='nt', environ=env)),
                  patch.object(upgrade, 'sys', SimpleNamespace(platform='win32')),
                  patch.object(subprocess, 'Popen') as launch):
                for entry in (upgrade.run, upgrade.accept):
                    with self.assertRaisesRegex(RuntimeError, 'GitHub-hosted Windows'):
                        entry(Path('candidate.exe'), Path('installed.exe'))
                launch.assert_not_called()

    def test_only_the_expected_stable_paths_are_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(GITHUB_ACTIONS='true', RUNNER_ENVIRONMENT='github-hosted',
                       RUNNER_OS='Windows', LOCALAPPDATA=tmp)
            installed = root / 'Programs' / 'ElBaixador' / 'ElBaixador.exe'
            candidate = root / 'build' / 'release' / 'El-Baixador-4.9.0-x64-Setup.exe'
            candidate.parent.mkdir(parents=True)
            candidate.touch()
            (root / 'windows').mkdir()
            (root / 'windows' / 'VERSION').write_text('4.9.0')
            with (patch.object(upgrade, 'ROOT', root),
                  patch.object(upgrade, 'os', SimpleNamespace(name='nt', environ=env)),
                  patch.object(upgrade, 'sys', SimpleNamespace(platform='win32'))):
                self.assertEqual(upgrade.require_runner(candidate, installed), '4.9.0')
                with self.assertRaisesRegex(RuntimeError, 'Unexpected stable'):
                    upgrade.require_runner(candidate, installed.with_name('ElBaixadorTVBeta.exe'))
                with self.assertRaisesRegex(RuntimeError, 'Unexpected stable'):
                    upgrade.require_runner(candidate.with_name('Other.exe'), installed)
                (root / 'windows' / 'VERSION').write_text('4.8.0')
                with self.assertRaisesRegex(RuntimeError, 'newer'):
                    upgrade.require_runner(candidate, installed)


class PreviousClient(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        source = self.root / 'previous'
        try:
            upgrade.previous_source(source)
        except (FileNotFoundError, subprocess.CalledProcessError):
            if os.environ.get('GITHUB_ACTIONS') == 'true' or (upgrade.ROOT / '.upgrade-base').exists():
                raise
            self.skipTest('The public 4.8.0 commit is unavailable in this source-only checkout')
        self.source = source
        self.candidate = self.root / 'El-Baixador-4.9.0-x64-Setup.exe'
        self.candidate.write_bytes(b'Not executable. Local verification fixture only.')
        self.installed = self.root / 'ElBaixador.exe'
        self.enterContext(patch.dict(sys.modules))
        self.enterContext(patch.object(sys, 'path', [str(source / 'macos'), str(source / 'windows'), *sys.path]))
        for file in upgrade.PREVIOUS_FILES:
            sys.modules.pop(Path(file).stem, None)
        import auto_update
        import updater
        self.downloads = self.root / 'updates'
        self.enterContext(patch.object(auto_update, 'UPDATES', self.downloads))
        self.enterContext(patch.object(auto_update, '_check_installation'))
        self.enterContext(patch.object(auto_update.ctypes, 'windll', create=True))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('unexpected network')))
        self.enterContext(patch('urllib.request.getproxies', return_value={}))
        self.enterContext(patch.object(updater, 'sys', SimpleNamespace(platform='win32')))
        self.enterContext(patch.object(upgrade, 'require_runner', return_value='4.9.0'))
        self.launch = self.enterContext(patch.object(subprocess, 'Popen'))
        self.launch.return_value.wait.side_effect = subprocess.TimeoutExpired('fixture', 0.5)
        self.launch.return_value.poll.return_value = None
        self.launch.return_value.pid = 12345

    def test_48_startup_accepts_verified_49_when_engine_is_offline(self):
        pid = upgrade.check_and_accept(self.candidate, self.installed, self.source)
        self.assertEqual(pid, 12345)
        self.launch.assert_called_once()
        command = self.launch.call_args.args[0]
        self.assertEqual(command[1:], ['/S', f'/UPDATEPID={os.getpid()}'])
        staged = Path(command[0])
        self.assertTrue(staged.is_relative_to(self.downloads))
        self.assertEqual(staged.name, self.candidate.name)
        self.assertEqual(staged.read_bytes(), self.candidate.read_bytes())

    def test_48_never_launches_an_installer_with_a_mismatched_hash(self):
        with (patch.object(upgrade, 'sha256', return_value='0' * 64),
              self.assertRaisesRegex(RuntimeError, 'rejected the candidate')):
            upgrade.check_and_accept(self.candidate, self.installed, self.source)
        self.launch.assert_not_called()
        self.assertEqual(list(self.downloads.iterdir()), [])
