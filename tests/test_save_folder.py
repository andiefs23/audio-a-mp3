"""Independent link/file sessions. No network, UI or media services required."""
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/p) for p in ('macos','macos/network','windows','windows/payload/network')]
import core
import app_win


class SaveFolderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules,webview=Mock()))
        self.host = app_win.WindowsController()
        self.host.render = Mock()
        self.host.window = Mock()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sample = Path(self.tmp.name)/'original.mp4'
        self.sample.write_bytes(b'local sample')
        self.host._file_dialog = Mock(return_value=[str(self.sample)])

    def test_only_confirmed_saves_change_the_next_dialog(self):
        host, base = self.host, self.sample.parent
        host.reveal = Mock()
        downloads = base/'Downloads'
        exports = base/'Programa avui'
        downloads.mkdir()
        exports.mkdir()
        row = host.rows[1]
        row.ready = str(self.sample)
        row.choice = 42
        action = dict(action='download', row=1, choice=42)
        def cancel(expected):
            host._file_dialog.return_value = None
            host.handle(action)
            self.assertEqual(host._file_dialog.call_args.kwargs['directory'], str(expected))
            self.assertEqual(host._file_dialog.call_args.kwargs['save_filename'], self.sample.name)
            self.assertFalse(row.busy)
        def finish(message):
            row.mode = 'save'
            row.work = base / 'worker'
            row.work.mkdir(exist_ok=True)
            (row.work / 'result.txt').write_text(message, encoding='utf-8')
            row.process = Mock()
            row.process.poll.return_value = 0
            host.poll_once()
        with patch.object(Path, 'home', return_value=base):
            cancel(downloads)
            target = exports/'Tall.mp4'
            target.write_bytes(self.sample.read_bytes())
            finish('OK\n'+str(target))
            host.reveal.assert_called_once_with(str(target))
            cancel(exports)
            finish('ERROR\nSave failed')
            cancel(exports)
            host.save_folder.remember('other/relative.mp3')
            cancel(exports)
            self.assertEqual(core.SaveFolder().current(), downloads)
            target.unlink()
            exports.rmdir()
            cancel(downloads)
            downloads.rmdir()
            cancel(base)

    def test_save_folder_handles_disconnected_volume(self):
        folder = core.SaveFolder()
        folder.remember(self.sample)
        with patch.object(Path, 'is_dir', side_effect=[OSError('gone'), True, True]):
            self.assertEqual(folder.current(), Path.home()/'Downloads')
            self.assertEqual(folder.current(), Path.home()/'Downloads')

    def test_slow_volume_cannot_block_or_clear_a_more_recent_save(self):
        folder = core.SaveFolder()
        folder.remember(self.sample)
        latest = self.sample.parent/'Next'/'clip.mp3'
        latest.parent.mkdir()
        release = threading.Event()
        started = threading.Event()
        finished = threading.Event()
        def slow_check(path):
            if path == self.sample.parent:
                folder.remember(latest)
                started.set()
                release.wait(5)
                finished.set()
                return False
            return True
        try:
            with patch.object(Path, 'is_dir', slow_check):
                self.assertEqual(folder.current(), Path.home()/'Downloads')
                self.assertTrue(started.is_set())
                self.assertFalse(finished.is_set())
                self.assertEqual(folder.current(), latest.parent)
        finally:
            release.set()
            finished.wait(1)
