"""WinForms closes synchronously. A WebView2 callback must not hold controller.lock."""
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/p) for p in ('macos','macos/network','windows','windows/payload/network')]
import app_win


class WindowExit(unittest.TestCase):
    def setUp(self):
        self.host=app_win.WindowsController()
        self.host.ready=True
        self.host.window=Mock()
        self.host.next_update_check=float('inf')
        self.enterContext(patch('session_state.connected',return_value=False))
        self.enterContext(patch.dict(sys.modules,webview=Mock()))

    def close_during_call(self, callback, *, should_close):
        requested=threading.Event()
        completed=threading.Event()
        timed_out=[]
        result=[]
        def winforms():
            if requested.wait(2):
                result.append(self.host.on_closing())
                completed.set()
        def bridge(_):
            requested.set()
            # Simulate the synchronous Invoke from a worker waiting for
            # WinForms to finish the close event. Always unwind on failure.
            if not completed.wait(.65):
                timed_out.append(True)
        self.host.window.evaluate_js.side_effect=bridge
        thread=threading.Thread(target=winforms)
        thread.start()
        callback()
        thread.join(3)
        self.assertTrue(requested.is_set())
        self.assertEqual(result,[should_close])
        self.assertEqual(timed_out,[], 'WebView2 and native close waited on each other')

    def test_exit_during_final_view_refresh(self):
        self.close_during_call(self.host.render,should_close=True)

    def test_no_late_updates_after_close(self):
        self.assertTrue(self.host.on_closing())
        self.host.render(force=True)
        self.host.poll_once()
        self.host.window.evaluate_js.assert_not_called()

    def test_only_the_installer_can_close_during_update_consent(self):
        host = self.host
        host.update_prompt = True
        self.assertFalse(host.on_closing())
        self.assertFalse(host._finish_closing(False))
        host.updating = True
        self.assertFalse(host.on_closing())
        host.restart_ready = True
        self.assertTrue(host.on_closing())
        self.assertTrue(host.closing)

    def test_disposed_owner_does_not_leave_youtube_prompt_active(self):
        host = self.host
        host.youtube_prompt = True
        host.window.native.InvokeRequired = True
        host.window.native.IsHandleCreated = True
        host.window.native.IsDisposed = False
        def dispose(action):
            host.window.native.IsDisposed = True
            raise RuntimeError('The handle was released')
        host.window.native.Invoke.side_effect = dispose
        with patch.object(app_win,'os') as system, patch.dict(sys.modules,System=Mock(Action=lambda x:x)), \
                patch.object(app_win,'_msgbox') as box:
            system.name='nt'
            host._youtube_result({'result':'verification'})
            self.assertFalse(host.youtube_prompt)
            box.assert_not_called()
            host.window.native.Invoke.assert_called_once()

    def test_youtube_box_uses_native_thread_and_correct_caption(self):
        form=self.host.window.native
        form.Handle.ToInt64.return_value=1024
        api=Mock()
        api.MessageBoxW.return_value=7
        marshalled=[]
        def dispatch(show):
            marshalled.append(True)
            show()
        form.Invoke.side_effect=dispatch
        with patch.object(app_win,'os',name='nt') as env, \
             patch.dict(sys.modules,System=Mock(Action=lambda fn:fn)), \
             patch.object(app_win.ctypes,'windll',Mock(user32=api),create=True):
            env.name='nt'
            for worker in (True,False):
                form.InvokeRequired=worker
                self.assertEqual(self.host._youtube_message('Títol','Detall',36),7)
                self.assertEqual(api.MessageBoxW.call_args.args[0].value,1024)
                self.assertEqual(api.MessageBoxW.call_args.args[1:],('Detall','Títol',36))
                self.assertEqual(marshalled,[True])
            self.assertEqual(api.MessageBoxW.call_count,2)

    def test_confirmed_exit_wins_over_pending_youtube_result(self):
        host=self.host
        host.pending_prepare=(0,'',None,None)
        def question(*args):
            host.poll_once()
            host.check_youtube()
            return 6
        with patch.object(app_win,'_msgbox',side_effect=question), \
             patch.object(host.youtube,'poll',return_value={'result':'verification'}) as poll, \
             patch.object(host,'_youtube_message') as dialog, \
             patch.object(host.youtube,'cancel') as stop, \
             patch.object(host.rows[0],'start'):
            self.assertTrue(host.on_closing())
            stop.assert_called_once()
            poll.assert_not_called()
            dialog.assert_not_called()

    def test_cancelling_exit_restores_pending_youtube_result(self):
        self.host.pending_prepare=(0,'',None,None)
        with patch.object(app_win,'_msgbox',return_value=7), \
             patch.object(self.host.youtube,'poll',return_value=None) as poll, \
             patch.object(self.host.youtube,'cancel') as stop:
            self.assertFalse(self.host.on_closing())
            self.host.pending_prepare=None
            self.host.poll_once()
            poll.assert_called_once()
            stop.assert_not_called()
            self.assertTrue(self.host.on_closing())
            stop.assert_called_once()
