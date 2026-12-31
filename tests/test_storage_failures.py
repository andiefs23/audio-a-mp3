"""Temporary folders and exports, with isolated files and simulated OS failures."""
import errno
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'macos'), str(ROOT/'macos/network')]
import core
import Download as D


class StorageFailures(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.job = self.root/'job'
        self.job.mkdir()
        self.ready = self.job/'ready.mp4'
        self.ready.write_bytes(b'complete test sample')
        self.target = self.root/'PRIVATE.mp4'
        self.target.write_bytes(b'previous result')
        self.full = OSError(errno.ENOSPC, 'system detail PRIVATE', str(self.target))

    def test_start_failures_return_feedback_without_paths(self):
        row = core.Row(ROOT/'macos',1)
        link = 'https://x.com/fixture/status/54321'
        with patch.object(tempfile,'mkdtemp',side_effect=self.full):
            row.start('prepare',link)
            probe=core.QualityProbe(ROOT/'macos')
            probe.start('https://youtu.be/XXXXXXXXXXX')
        self.assertIn('espai',row.message)
        self.assertNotIn('PRIVATE',row.message)
        self.assertFalse(row.busy or probe.loading)
        self.assertTrue(row.local_failure)

    def test_retry_ignores_finished_files_after_disk_full(self):
        queue = core.LocalFiles(ROOT/'macos/bin/ffmpeg')
        queue.add([self.ready, self.target])
        queue.items[0]['status'] = 'Completat'
        with patch.object(tempfile,'mkdtemp',side_effect=self.full):
            queue.start()
        self.assertFalse(queue.busy)
        self.assertTrue(queue.state()['retry'])
        self.assertIn('espai',queue.message)
        self.assertEqual([item['status'] for item in queue.items],['Completat','Error'])
        with patch.object(queue,'next') as advance:
            queue.start()
            self.assertEqual([item['status'] for item in queue.items],['Completat','Preparat'])
            advance.assert_called_once()
            queue.cancel()
        self.assertEqual(self.target.read_bytes(),b'previous result')

    def test_cannot_create_log_keeps_ready_copy_and_queue_retry(self):
        row = core.Row(ROOT/'macos',1,work=self.job,ready=str(self.ready))
        queue = core.LocalFiles(ROOT/'macos/bin/ffmpeg')
        queue.add([self.target])
        denied = PermissionError(errno.EACCES,'PRIVATE',str(self.target))
        with patch.object(Path,'open',side_effect=denied), patch.object(core.subprocess,'Popen') as spawn:
            row.start('save',row.ready,str(self.target))
            queue.start()
            spawn.assert_not_called()
        self.assertEqual(row.ready,str(self.ready))
        self.assertFalse(row.busy or queue.busy)
        self.assertTrue(queue.state()['retry'])
        self.assertIn('permisos',row.message)
        self.assertIn('permisos',queue.error)
        self.assertNotIn('PRIVATE',row.message)
        self.assertEqual(self.target.read_bytes(),b'previous result')

    def test_partial_marker_failure_leaves_no_orphan(self):
        write = D.atomic_text
        def fail_marker(path,message):
            if path.name == 'partial.txt':
                raise self.full
            write(path,message)
        with patch.object(D,'atomic_text',side_effect=fail_marker):
            with self.assertRaises(OSError):
                D.save_prepared(self.ready,self.target,self.job)
            with self.assertRaises(OSError):
                D.publish(self.ready,self.root,'prepared',self.job,ext='.mp4')
        self.assertEqual(self.target.read_bytes(),b'previous result')
        self.assertEqual(list(self.root.rglob('*.partial')),[])
        self.assertFalse((self.job/'result.txt').exists())

    def test_no_room_for_receipt_before_commit_and_retry_after_failed_reporting(self):
        write = D.atomic_text
        def reserve_failed(path,message):
            if path.name in ('save-receipt.txt','result.txt'):
                raise self.full
            write(path,message)
        row = core.Row(ROOT/'macos',1,work=self.job,mode='save',ready=str(self.ready))
        args = ['worker','save',str(self.ready),str(self.target),str(self.job)]
        with patch.object(sys,'argv',args),patch.object(D,'atomic_text',side_effect=reserve_failed):
            row.process = Mock()
            row.process.poll.return_value = D.main()
            self.assertEqual(row.process.poll(),1)
            self.assertIsNone(row.tick())
        self.assertIn('espai',row.message)
        self.assertEqual(row.ready,str(self.ready))
        self.assertEqual(self.target.read_bytes(),b'previous result')
        self.assertFalse(list(self.root.rglob('*.partial')))
        self.assertFalse((self.job/'save-receipt.txt').exists())

    def test_confirmed_export_survives_a_busy_result_file_but_failed_worker_does_not(self):
        move = D._replace_control
        def locked(src,dest):
            if dest.name == 'result.txt':
                raise PermissionError('synthetic busy receipt')
            move(src,dest)
        args = ['worker','save',str(self.ready),str(self.target),str(self.job)]
        with patch.object(sys,'argv',args),patch.object(D,'_replace_control',side_effect=locked):
            self.assertEqual(D.main(),0)
        self.assertEqual(self.target.read_bytes(),self.ready.read_bytes())
        self.assertFalse((self.job/'result.txt').exists())
        self.assertTrue((self.job/'save-receipt.txt').is_file())
        row = core.Row(ROOT/'macos',1,work=self.job,mode='save',ready=str(self.ready))
        row.process = Mock()
        row.process.poll.return_value = 1
        self.assertIsNone(row.tick())
        self.assertFalse(row.saved)
        row.process = Mock()
        row.process.poll.return_value = 0
        self.assertEqual(row.tick(),('saved',str(self.target)))

    def test_delayed_write_failure_and_target_lock_leave_existing_file_alone(self):
        with patch.object(core.os,'fsync',side_effect=self.full):
            with self.assertRaises(OSError):
                D.save_prepared(self.ready,self.target,self.job)
        replace = core.os.replace
        def locked(src,dest):
            if dest == self.target:
                raise PermissionError('PRIVATE')
            return replace(src,dest)
        with patch.object(core.os,'replace',side_effect=locked):
            with self.assertRaises(OSError):
                D.save_prepared(self.ready,self.target,self.job)
        self.assertFalse((self.job/'save-receipt.txt').exists())
        self.assertEqual(self.target.read_bytes(),b'previous result')
        self.assertFalse(list(self.root.rglob('*.partial')))

    def test_short_copy_or_full_disk_never_replaces_a_previous_export(self):
        def short_copy(src,dest):
            Path(dest).write_bytes(b'short')
        def interrupted(src,dest):
            short_copy(src,dest)
            raise self.full
        args = ['worker','save',str(self.ready),str(self.target),str(self.job)]
        for copy, text in ((short_copy,'incompleta'),(interrupted,'espai')):
            with self.subTest(case=copy.__name__), patch.object(sys,'argv',args), \
                    patch.object(core.shutil,'copyfile',side_effect=copy), \
                    patch.object(core.subprocess,'run',return_value=Mock(returncode=1)):
                self.assertEqual(D.main(),1)
                result = (self.job/'result.txt').read_text(encoding='utf-8')
                self.assertTrue(result.startswith('ERROR\n'))
                self.assertIn(text,result)
                self.assertNotRegex(result,'Connexió|PRIVATE|Instagram|https?://')
                self.assertEqual(list(self.root.rglob('*.partial')),[])
                self.assertEqual(self.target.read_bytes(),b'previous result')
                self.assertEqual(self.ready.read_bytes(),b'complete test sample')
        # A retry may commit the complete file without re-running the conversion.
        self.assertEqual(D.save_prepared(self.ready,self.target,self.job),self.target)
        self.assertEqual(self.target.read_bytes(),self.ready.read_bytes())
        self.assertTrue((self.job/'result.txt').read_text(encoding='utf-8').startswith('OK\n'))

    def test_failed_clone_and_short_fallback_cannot_publish_in_batch(self):
        def short_copy(src,dest):
            Path(dest).write_bytes(b'short')
        with patch.object(core.shutil,'copyfile',side_effect=short_copy), \
                patch.object(core.subprocess,'run',return_value=Mock(returncode=1)):
            with self.assertRaisesRegex(ValueError,'incompleta'):
                core.publish_local(self.ready,self.target)
        self.assertFalse(self.target.with_suffix('.mp3').exists())
        self.assertFalse(list(self.root.rglob('*.partial')))

    def test_file_replaced_or_changed_during_copy_is_not_committed(self):
        def race(src,dest):
            Path(dest).write_bytes(Path(src).read_bytes())
            another = self.job/'second'
            another.write_bytes(b'-' * len(Path(dest).read_bytes()))
            another.replace(src)
        with patch.object(core.shutil,'copyfile',side_effect=race), \
                patch.object(core.subprocess,'run',return_value=Mock(returncode=1)):
            with self.assertRaisesRegex(ValueError,'incompleta'):
                D.save_prepared(self.ready,self.target,self.job)
        self.assertEqual(self.target.read_bytes(),b'previous result')
        self.assertFalse(list(self.root.rglob('*.partial')))

    def test_native_error_codes_have_context_without_file_paths(self):
        for number, word in ((5,'permís'),(32,'en ús'),(33,'en ús'),(39,'espai'),(112,'espai'),(206,'llargs')):
            error = OSError('PRIVATE')
            error.winerror = number
            message = core.storage_error(error,saving=True)
            self.assertIn(word,message)
            self.assertNotIn('PRIVATE',message)
        self.assertIn('espai',D.friendly_error('[Errno 28] No space left on device'))
        self.assertIn('espai',D.friendly_error('[WinError 112] PRIVATE'))
        self.assertIn('connexió',D.friendly_error('[WinError 10054] PRIVATE'))


if __name__ == '__main__':
    unittest.main()
