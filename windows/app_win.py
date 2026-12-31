"""Windows x64 desktop shell for El Baixador using Edge WebView2 (pywebview).

Uses the shared UI from macos/ui and the portable job controller from macos/core.py.
Also serves as the --worker and --smoke-engine entry point when frozen with PyInstaller.
"""
from __future__ import annotations

import ctypes
import hashlib
from collections import deque
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import webbrowser


def _resolve_root() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(getattr(sys, '_MEIPASS', Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent / 'macos'


ROOT = _resolve_root()
APP_VERSION = (Path(__file__).resolve().parent / 'VERSION').read_text(encoding='ascii').strip()
GITHUB_REPO = 'andiefs23/audio-a-mp3'


@lru_cache(maxsize=1)
def build_label():
    if not getattr(sys, 'frozen', False):
        return f'El Baixador {APP_VERSION} (desenvolupament)'
    try:
        with open(sys.executable, 'rb') as exe:
            digest = hashlib.file_digest(exe, 'sha256').hexdigest()[:12].upper()
    except OSError:
        return f'El Baixador {APP_VERSION}'
    return f'El Baixador {APP_VERSION} (EXE {digest})'


def _ensure_paths() -> None:
    # The source tree stores WindowsNetwork and BrowserLogin separately.
    # Appending avoids selecting the old payload's Download.py.
    if not getattr(sys, 'frozen', False):
        payload = str(Path(__file__).resolve().parent / 'payload' / 'network')
        if payload not in sys.path:
            sys.path.append(payload)
    for p in (ROOT, ROOT / 'network'):
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)


def _run_smoke_engine(engine_dir: str) -> int:
    from updater import smoke_engine
    return smoke_engine(engine_dir)


def _run_worker(argv: list[str]) -> int:
    _ensure_paths()
    from bootstrap import configure_stdio
    configure_stdio()
    from updater import activate_engine_override
    activate_engine_override()
    import Download
    sys.argv = ['worker.py', *argv]
    return int(Download.main() or 0)


def _run_self_test(result_path: str | None = None) -> int:
    """Headless Windows verification of bundled binaries, UI assets, and local MP3 conversion."""
    _ensure_paths()
    import math
    import struct
    import wave
    from core import LocalFiles
    from platforms import platform_index
    from updater import installed_engine_versions
    import auto_update
    import update_transport
    assert callable(auto_update.install)
    assert callable(update_transport.open_installer) and callable(update_transport.read_data)

    ffmpeg = ROOT / 'bin' / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
    qjs = ROOT / 'bin' / ('qjs.exe' if os.name == 'nt' else 'qjs')
    ui_index = ROOT / 'ui' / 'index.html'
    assert ffmpeg.is_file(), f'Missing ffmpeg binary: {ffmpeg}'
    assert qjs.is_file(), f'Missing qjs binary: {qjs}'
    assert (ROOT / 'ui/settings.js').is_file()
    assert (ROOT / 'ui/settings.css').is_file()
    assert WindowsController().settings.version == APP_VERSION
    assert ui_index.is_file(), f'Missing UI index: {ui_index}'
    assert 'El Baixador' in ui_index.read_text(encoding='utf-8'), 'UI title mismatch'
    assert platform_index('https://www.youtube.com/watch?v=dQw4w9WgXcQ') == 0
    assert platform_index('https://x.com/user/status/123456') == 1
    assert platform_index('https://www.instagram.com/reel/abc/') == 2
    assert platform_index('https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT') == 3
    assert platform_index('https://www.tiktok.com/@user/video/123456') == 4

    eng = installed_engine_versions()
    assert eng.get('yt-dlp'), f'Missing yt-dlp version: {eng}'
    assert eng.get('yt-dlp-ejs'), f'Missing yt-dlp-ejs version: {eng}'

    # Verify qjs runs
    qjs_res = subprocess.run(
        [str(qjs), '--version'],
        capture_output=True, text=True, timeout=10,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    assert qjs_res.returncode == 0, f'qjs failed: {qjs_res.stderr}'

    # Verify Download.options() with a YouTube URL (offline, zero network requests) and WindowsNetwork loading
    import Download
    with tempfile.TemporaryDirectory(prefix='ElBaixador-opts-') as opts_tmp:
        yt_opts = Download.options(
            Path(opts_tmp),
            'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
            qjs=qjs,
            media_format='mp3',
        )
        assert isinstance(yt_opts, dict) and 'js_runtimes' in yt_opts, 'Download.options returned invalid dict'
        import youtube_formats as formats
        import youtube_check as check
        page = check.CLIP
        stage = Path(opts_tmp)
        track = dict(url='https://fixture.googlevideo.com/videoplayback', format_id='18',
                     protocol='https', ext='mp4', height=360, vcodec='h264', acodec='aac')
        formats.store(stage, page, dict(id=page[-11:], extractor='youtube', extractor_key='Youtube',
                                        duration=56, formats=[track]))
        raw = formats.from_worker(stage, page)
        assert not (stage / formats.NAME).exists()
        assert formats.read(raw, page)['formats'][0]['height'] == 360
        assert formats.read(raw, 'https://youtu.be/XXXXXXXXXXX') is None
    win_net = 'n/a'
    if os.name == 'nt':
        import BrowserLogin
        from session_state import windows_session_path
        assert BrowserLogin.session_path() == windows_session_path(), 'Wrong login module in Windows package'
        assert callable(Download.check_media_file), 'Incorrect legacy download module in Windows package'
        assert 'WindowsNetwork' in sys.modules, 'WindowsNetwork module was not loaded by Download.options()'
        assert Download.NETWORK_INFO, 'WindowsNetwork diagnostic was not populated'
        win_net = Download.NETWORK_INFO

    # End-to-end local WAV -> MP3 conversion via LocalFiles
    with tempfile.TemporaryDirectory(prefix='ElBaixador-selftest-') as tmp:
        wav_path = Path(tmp) / 'tone.wav'
        with wave.open(str(wav_path), 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(44100)
            frames = bytearray()
            for i in range(44100):
                val = int(12000 * math.sin(2.0 * math.pi * 440.0 * i / 44100.0))
                frames += struct.pack('<h', val)
            wf.writeframes(bytes(frames))
        lf = LocalFiles(ffmpeg)
        lf.add([str(wav_path)])
        lf.start()
        deadline = time.monotonic() + 30.0
        while lf.busy and time.monotonic() < deadline:
            lf.tick()
            time.sleep(0.05)
        assert not lf.busy, 'LocalFiles conversion timed out'
        assert not lf.error, f'LocalFiles error: {lf.error}'
        assert lf.output and Path(lf.output).is_file() and Path(lf.output).stat().st_size > 2000, f'Bad MP3 output: {lf.output}'

    payload = {
        'ok': True,
        'version': APP_VERSION,
        'yt_dlp': eng['yt-dlp'],
        'yt_dlp_ejs': eng['yt-dlp-ejs'],
        'windows_network_loaded': ('WindowsNetwork' in sys.modules) if os.name == 'nt' else False,
        'windows_network': win_net,
    }
    if result_path:
        out = Path(result_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    if sys.stdout is not None:
        print(f'SELF_TEST_OK version={APP_VERSION} yt-dlp={eng["yt-dlp"]} yt-dlp-ejs={eng["yt-dlp-ejs"]} windows_network={win_net}')
    return 0


def _msgbox(title: str, text: str, flags: int = 0x40) -> int:
    if os.name == 'nt':
        return ctypes.windll.user32.MessageBoxW(0, str(text), str(title), flags)
    return 1


class WindowsController:
    def __init__(self) -> None:
        _ensure_paths()
        from core import LocalFiles, QualityProbe, Row, SaveFolder
        self.ffmpeg = ROOT / 'bin' / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
        from app_settings import Settings
        self.settings = Settings(APP_VERSION, webbrowser.open, offer_update=self.offer_update)
        self.files = LocalFiles(self.ffmpeg)
        self.save_folder = SaveFolder()
        from youtube_check import Check
        self.youtube = Check(ROOT)
        self.youtube_prompt = False
        self.rows = [Row(ROOT, i) for i in range(5)]
        self.probe = QualityProbe(ROOT)
        self.window = None
        self.ready = False
        self.closing = False
        self.close_prompt = False
        self.opened_at = time.monotonic()
        self.last_state = ''
        self.pending_paths: list[str] = []
        self.pending_prepare = None
        self.update_checking = False
        self.next_update_check = self.opened_at + 8.0
        self.update_pending = None
        self.update_prompt = False
        self.updating = False
        self.restart_ready = False
        self.active_actions = 0
        self.lock = threading.RLock()
        self._render_lock = threading.Lock()
        self._dispatch_lock = threading.Lock()
        self._actions = deque()
        self._draining = False

    def js(self, script: str) -> None:
        win = self.window
        if win is None or not self.ready or self.closing:
            return
        try:
            win.evaluate_js(script)
        except Exception:
            pass

    def render(self, force: bool = False) -> None:
        from session_state import connected as session_connected
        # WinForms can synchronously ask on_closing() for the state while
        # WebView2 waits for that same UI thread. Serialize snapshots without
        # holding the state lock during an Invoke.
        with self._render_lock:
            with self.lock:
                if self.closing:
                    return
                try:
                    connected = session_connected() and not self.rows[2].auth_needed
                except OSError:
                    connected = False
                state = json.dumps(
                    dict(
                        files=self.files.state(),
                        rows=[row.state() for row in self.rows],
                        connected=connected,
                        probe=self.probe.state(),
                    ),
                    ensure_ascii=True,
                )
                if not force and state == self.last_state:
                    return
                self.last_state = state
            self.js('window.render(' + state + ')')

    def reveal(self, path: str) -> None:
        if not path or not Path(path).is_file():
            return
        if os.name == 'nt':
            subprocess.Popen(
                ['explorer.exe', f'/select,{str(Path(path).resolve())}'],
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )

    def show_about(self) -> None:
        from updater import installed_engine_versions
        eng = installed_engine_versions()
        _msgbox(
            'Quant a El Baixador',
            f'{build_label()}\nWindows x64\nMotor yt-dlp {eng.get("yt-dlp", "?")} ({eng.get("source", "integrat")})',
        )

    def _youtube_message(self, title, detail, flags=0x40):
        if os.name == 'nt' and self.window is not None:
            form = self.window.native
            if form is None or form.IsDisposed is True or not form.IsHandleCreated:
                return 0
            def show():
                if self.closing or form.IsDisposed is True or not form.IsHandleCreated:
                    return 0
                owner = ctypes.c_void_p(form.Handle.ToInt64())
                return ctypes.windll.user32.MessageBoxW(owner, str(detail), str(title), flags)
            try:
                return self._on_form(form, show)
            except Exception:
                # Windows can dispose of the native handle before Invoke runs.
                if self.closing or form.IsDisposed is True or not form.IsHandleCreated:
                    return 0
                raise
        return _msgbox(title, detail, flags)

    def _youtube_result(self, result):
        try:
            from youtube_check import report
            if not self.closing:
                self._youtube_message(*report(result, build_label()))
        finally:
            with self.lock:
                self.youtube_prompt = False

    def check_youtube(self):
        from youtube_check import PROMPT, MESSAGES
        with self.lock:
            if (self.youtube_prompt or self.closing or self.close_prompt or self.updating
                    or self.update_prompt or self.active_actions):
                return
            self.youtube_prompt = True
            previous = self.youtube.job
        try:
            if previous is not None:
                answer = self._youtube_message('Prova de YouTube', 'Vols aturar la prova en curs?', 0x124)
                with self.lock:
                    if answer == 6 and previous is self.youtube.job:
                        self.youtube.cancel()
            elif self._youtube_message('Vols provar YouTube?', PROMPT, 0x24) == 6:
                with self.lock:
                    if not self.closing and not self.updating:
                        self.youtube.start()
        except OSError:
            self._youtube_message('Prova de YouTube', MESSAGES['storage'])
        finally:
            with self.lock:
                self.youtube_prompt = False

    def check_updates(self, silent: bool = False) -> None:
        with self.lock:
            busy = self.update_checking or self.update_prompt or self.updating or self.closing or self.youtube_prompt or self.close_prompt
            if not busy:
                self.update_checking = True
        if busy:
            if not silent:
                _msgbox('Comprovant actualitzacions', 'Ja hi ha una comprovació d’actualitzacions en curs.')
            return

        def _worker() -> None:
            from updater import check_updates
            try:
                result = check_updates(APP_VERSION, GITHUB_REPO)
            finally:
                self.update_checking = False
            self._present_update_dialog(silent, *result)

        threading.Thread(target=_worker, daemon=True).start()

    def _work_in_progress(self):
        return (self.close_prompt or self.youtube.busy or self.youtube_prompt
                or self.active_actions or self.settings.sending or self.files.busy or self.pending_prepare is not None
                or any(r.busy or (r.ready and not r.saved) for r in self.rows))

    def update_status(self, percent):
        self.js('window.updateProgress(' + json.dumps(percent) + ')')

    def offer_update(self, release, silent=False):
        """One native consent path for startup, the menu and the settings gear."""
        with self.lock:
            if self.updating or self.update_prompt or self.closing:
                return
            wait = self._work_in_progress() or self.update_checking
            if wait:
                self.update_pending = release
            else:
                self.update_pending = None
                self.update_prompt = True
        if wait:
            if not silent:
                _msgbox('Actualització pendent', 'Acaba les operacions en curs i desa els fitxers preparats. T’avisarem quan puguis actualitzar.')
            return
        try:
            version = release['version']
            if _msgbox(
                f'Vols instal·lar El Baixador {version}?',
                f'Tens la versió {APP_VERSION}. Si acceptes, descarregarem i verificarem la versió {version}. '
                'El Baixador es tancarà, s’actualitzarà i es tornarà a obrir automàticament.',
                0x124,
            ) != 6:
                return
            with self.lock:
                if self.closing:
                    return
                self.updating = True
            import auto_update
            self.update_status(0)
            self.installer = auto_update.install(release, APP_VERSION, self.update_status)
            self.restart_ready = True
            self.window.destroy()
        except Exception:
            self.restart_ready = False
            self.update_status(None)
            _msgbox('No s’ha pogut actualitzar El Baixador',
                    'La versió actual continua instal·lada. Comprova la connexió i torna-ho a provar des de «Comprova actualitzacions».', 0x30)
        finally:
            with self.lock:
                self.update_prompt = False
                self.updating = self.restart_ready

    def _present_update_dialog(self, silent, eng_res, eng_err, app_res, app_err) -> None:
        if app_res and app_res.get('available'):
            self.offer_update(app_res, silent)
            return
        if silent:
            return
        if app_err:
            _msgbox('No s’ha pogut comprovar la versió de l’app.', 'Torna-ho a provar més tard.', 0x30)
            return
        if eng_res and eng_res.get('updated'):
            _msgbox(
                'Motor de descàrregues actualitzat',
                f'S’ha actualitzat a yt-dlp {eng_res.get("yt-dlp")} i yt-dlp-ejs {eng_res.get("yt-dlp-ejs")}. '
                f'L’app està al dia (versió {APP_VERSION}).',
            )
        elif eng_res is not None:
            _msgbox(
                'El Baixador està al dia',
                f'Tens l’última versió de l’app ({APP_VERSION}) i del motor de descàrregues (yt-dlp {eng_res.get("yt-dlp")}).',
            )
        else:
            detail = eng_err or app_err or 'Comprova la connexió a Internet i torna-ho a provar.'
            _msgbox('No s’han pogut comprovar les actualitzacions', detail, 0x30)

    def dispatch(self, raw: str) -> None:
        try:
            payload = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except Exception:
            return
        if not isinstance(payload,dict) or not isinstance(payload.get('action'),str):
            return
        # A format switch invalidates the previous result. The following
        # Prepare may not overtake it or the fresh clip can be discarded.
        # Do not hold the controller lock while talking to WebView2.
        with self._dispatch_lock:
            if self.closing:
                return
            if (self._actions and payload['action']=='urlChanged' and self._actions[-1]['action']=='urlChanged'
                    and not self._actions[-1].get('stop')):
                self._actions[-1] = payload
            else:
                self._actions.append(payload)
            if self._draining:
                return
            self._draining = True
        threading.Thread(target=self._drain_actions,daemon=True,name='ElBaixador-actions').start()

    def _drain_actions(self):
        while True:
            with self._dispatch_lock:
                if self.closing or not self._actions:
                    self._actions.clear()
                    self._draining = False
                    return
                payload = self._actions.popleft()
            self._handle_safe(payload)

    def _handle_safe(self, payload: dict) -> None:
        try:
            self.handle(payload)
        except Exception:
            traceback.print_exc()
            _msgbox('No s’ha pogut completar l’acció.', 'Torna-ho a provar. Si continua passant, tanca i torna a obrir l’app.', 0x10)

    def handle(self, payload: dict) -> None:
        with self.lock:
            if self.closing or self.close_prompt or self.updating or self.update_prompt:
                if payload.get('action') == 'settingsSuggest':
                    self.settings._emit(notice='unsent')
                return
            if payload.get('action') == 'settingsSuggest':
                # Record the pending submission before another thread can restart the app.
                self.settings.handle(payload)
                return
        if self.settings.handle(payload):
            return
        with self.lock:
            if self.closing or self.close_prompt or self.updating or self.update_prompt:
                return
            self.active_actions += 1
        try:
            self._handle_action(payload)
        finally:
            with self.lock:
                self.active_actions -= 1

    def _file_dialog(self, kind, **options):
        # Bridge callbacks run on background threads. WinForms owns the STA
        # and the dialog owner HWND, so marshal both pickers there.
        window = self.window
        form = window.native
        # SaveFolder has already checked a supplied directory with a timeout.
        if not options.get('directory'):
            options['directory'] = str(Path.home())
        return self._on_form(form, lambda: window.create_file_dialog(kind, **options))

    @staticmethod
    def _on_form(form, callback):
        # Never hold controller.lock while waiting for the UI thread.
        if not form.InvokeRequired:
            return callback()
        from System import Action
        result = []
        def show():
            result.append(callback())
        form.Invoke(Action(show))
        return result[0]

    def _handle_action(self, payload: dict) -> None:
        import webview
        from core import parse_row_index
        from platforms import platform_index
        from session_state import connected as session_connected

        action = payload.get('action')
        if action == 'ready':
            with self.lock:
                self.ready = True
                self.last_state = ''
                has_pending = bool(self.pending_paths)
                if has_pending:
                    self.files.add(self.pending_paths)
                    self.pending_paths = []
            if has_pending:
                self.js('window.nativeDrop && window.nativeDrop()')
            self.render(force=True)
            return

        if action == 'add':
            with self.lock:
                if self.files.busy:
                    return
            if self.window is not None:
                selected = self._file_dialog(
                    webview.FileDialog.OPEN,
                    allow_multiple=True,
                )
                if selected:
                    with self.lock:
                        self.files.add(list(selected))
            self.render()
            return

        if action == 'clear':
            with self.lock:
                self.files.clear()
            self.render()
            return

        if action == 'convertFiles':
            with self.lock:
                if self.files.busy != (payload.get('stop') is True):
                    return
                if self.files.busy:
                    self.files.cancel()
                else:
                    self.files.start()
            self.render()
            return

        if action == 'fileDetails':
            with self.lock:
                err = self.files.error
            if err:
                _msgbox('Detall de l’operació', err)
            return

        if action == 'reveal':
            with self.lock:
                out = self.files.output
            self.reveal(out)
            return

        if action == 'auth':
            with self.lock:
                row = self.rows[2]
                if row.busy:
                    return
                if session_connected() and not row.auth_needed:
                    row.start('logout')
                else:
                    row.start('login')
            self.render()
            return

        if action == 'probe':
            with self.lock:
                if any(r.busy for r in self.rows):
                    return
                url = str(payload.get('url', '')).strip()
                if not url:
                    self.probe.reset()
                else:
                    try:
                        if platform_index(url) == 0:
                            from Download import validate_url
                            validate_url(url)
                            self.probe.start(url)
                        else:
                            self.probe.reset()
                    except ValueError:
                        self.probe.reset()
            self.render()
            return

        if action == 'urlChanged':
            with self.lock:
                url = str(payload.get('url', '')).strip()
                if url != self.probe.url:
                    self.probe.reset()
                for row in self.rows:
                    row.invalidate(payload)
            self.render()
            return

        if action in ('prepare', 'download', 'details'):
            index = parse_row_index(payload.get('row'), len(self.rows))
            if index is None:
                return
            if action == 'details':
                with self.lock:
                    row = self.rows[index]
                    err = row.error if row.matches_choice(payload) else ''
                if err:
                    _msgbox('Detall de l’operació', f'{err}\n\n{build_label()}')
                return

            if action == 'download':
                with self.lock:
                    row = self.rows[index]
                    if not row.ready or row.busy or not row.matches_choice(payload):
                        return
                    ready_path = Path(row.ready)
                is_video = ready_path.suffix.lower() == '.mp4'
                ftypes = ('Vídeo MP4 (*.mp4)',) if is_video else ('Àudio MP3 (*.mp3)',)
                if self.window is not None:
                    chosen = self._file_dialog(
                        webview.FileDialog.SAVE,
                        directory=str(self.save_folder.current()),
                        save_filename=ready_path.name,
                        file_types=ftypes,
                    )
                    if isinstance(chosen, (list, tuple)):
                        chosen = chosen[0] if chosen else ''
                    if chosen:
                        with self.lock:
                            row = self.rows[index]
                            if (not self.closing and row.ready == str(ready_path) and not row.busy
                                    and row.matches_choice(payload)):
                                row.start('save', row.ready, str(chosen))
                self.render()
                return

            if action == 'prepare':
                with self.lock:
                    row = self.rows[index]
                    if any(other.busy for other in self.rows if other is not row):
                        return
                    if not row.begin_action(payload):
                        return
                    if row.busy:
                        if self.pending_prepare and self.pending_prepare[0] == index:
                            self.pending_prepare = None
                            self.probe.cancel()
                            row.native_pending = False
                            row.progress = None
                            row.message = 'Operació aturada.'
                        else:
                            row.cancel()
                    else:
                        url = str(payload.get('url', '')).strip()
                        try:
                            self.probe.validate_request(index, url, retry_probe=payload.get('retryProbe') is True)
                        except ValueError as error:
                            row.message = str(error)
                            row.error = str(error)
                        else:
                            media_format = 'mp4' if payload.get('format') == 'mp4' and index != 3 else 'mp3'
                            quality = str(payload.get('quality') or 'best')
                            row.auth_needed = False
                            row.retry_url = url
                            row.media_format = media_format
                            row.quality = quality
                            if self.probe.loading and self.probe.url == url:
                                self.pending_prepare = (index, url, media_format, quality)
                                row.native_pending = True
                                row.message = 'Connectant…'
                                row.progress = dict(percent=8, stage='Connectant…', detail='', indeterminate=True)
                            else:
                                if self.probe.loading:
                                    self.probe.cancel()
                                self.probe.start_media(row, url, media_format, quality)
                self.render()

    def on_files_dropped(self, event) -> None:
        files = []
        if isinstance(event, dict):
            dt = event.get('dataTransfer') or {}
            for item in dt.get('files') or []:
                p = item.get('pywebviewFullPath') if isinstance(item, dict) else None
                if p:
                    files.append(p)
        if files:
            with self.lock:
                if self.updating or self.update_prompt or self.closing:
                    return
                self.files.add(files)
            self.js('window.dragHighlight && window.dragHighlight(false); window.nativeDrop && window.nativeDrop()')
            self.render()

    def poll_loop(self) -> None:
        while not self.closing:
            time.sleep(0.15)
            try:
                self.poll_once()
            except Exception:
                traceback.print_exc()

    def poll_once(self) -> None:
        with self.lock:
            if self.close_prompt or self.closing:
                return
            result = (self.youtube.poll() if not
                      (self.youtube_prompt or self.active_actions or self.update_prompt) else None)
            if result is not None:
                self.youtube_prompt = True
        if result is not None:
            threading.Thread(target=self._youtube_result, args=(result,), daemon=True).start()
        with self.lock:
            if self.updating or self.closing:
                return
            if (self.update_pending and not self.update_prompt and not self.update_checking
                    and not self._work_in_progress()):
                offer, self.update_pending = self.update_pending, None
                threading.Thread(target=self.offer_update, args=(offer, True), daemon=True).start()
        if self.ready:
            self.settings.flush(self.js)
        if self.ready and time.monotonic() >= self.next_update_check:
            self.next_update_check = time.monotonic() + 3600
            from updater import should_auto_check
            if should_auto_check():
                self.check_updates(silent=True)

        reveal_paths: list[str] = []
        changed = False
        with self.lock:
            if self.closing:
                return
            active = (
                self.files.busy
                or self.probe.loading
                or self.pending_prepare is not None
                or any(row.busy for row in self.rows)
            )
            if not active:
                return
            changed = True
            self.probe.tick()
            if self.pending_prepare and not self.probe.loading:
                p_index, p_url, p_fmt, p_qual = self.pending_prepare
                self.pending_prepare = None
                if self.probe.finish_wait(self.rows[p_index], p_url):
                    self.probe.start_media(self.rows[p_index], p_url, p_fmt, p_qual)
            if self.files.tick() and self.files.output:
                reveal_paths.append(self.files.output)
            for row in self.rows:
                event = self.probe.tick_row(row)
                if event and event[0] == 'saved':
                    self.save_folder.remember(event[1])
                    reveal_paths.append(event[1])
                elif event and event[0] == 'auth' and event[1]:
                    row.start('prepare', event[1], media_format=row.media_format, quality=row.quality)
        if changed:
            self.render()
        for p in reveal_paths:
            self.reveal(p)

    def on_closing(self) -> bool:
        with self.lock:
            if self.closing:
                return True
            if (self.close_prompt or self.youtube_prompt or self.active_actions
                    or ((self.updating or self.update_prompt) and not self.restart_ready)):
                return False
            self.close_prompt = True
            busy = self.pending_prepare is not None or self.files.busy or any(
                row.busy and row.stopping is None for row in self.rows)
        try:
            return self._finish_closing(busy)
        finally:
            with self.lock:
                self.close_prompt = False

    def _finish_closing(self, busy: bool) -> bool:
        if busy:
            # MB_YESNO | MB_ICONQUESTION = 0x24
            choice = _msgbox('Hi ha operacions en curs.', 'Vols aturar-les i sortir?', 0x24)
            if choice != 6:
                return False
        with self.lock:
            if (self.youtube_prompt or self.active_actions
                    or ((self.updating or self.update_prompt) and not self.restart_ready)):
                return False
            self.closing = True
            self.pending_prepare = None
            self.youtube.cancel()
            self.probe.cancel()
            self.files.cancel()
            for row in self.rows:
                if row.busy:
                    row.cancel()
                row.clean()
        return True


class JsApi:
    def __init__(self, controller: WindowsController) -> None:
        self._controller = controller

    def dispatch(self, raw: str) -> None:
        self._controller.dispatch(raw)


def _acquire_single_instance_mutex():
    if os.name != 'nt':
        return None
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, 'Local\\ElBaixadorAppRunning')
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return False
    return mutex


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == '--smoke-engine':
        return _run_smoke_engine(sys.argv[2])
    if len(sys.argv) >= 2 and sys.argv[1] == '--worker':
        return _run_worker(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == '--self-test':
        result_path = None
        if len(sys.argv) >= 4 and sys.argv[2] == '--self-test-result':
            result_path = sys.argv[3]
        return _run_self_test(result_path)

    mutex = _acquire_single_instance_mutex()
    if mutex is False:
        _msgbox('El Baixador', 'El Baixador ja està obert.')
        return 0

    import webview
    from webview.dom import DOMEventHandler
    from webview.menu import Menu, MenuAction, MenuSeparator

    import auto_update
    auto_update.cleanup()
    controller = WindowsController()
    # Any file paths passed as CLI arguments ("Open with...")
    cli_files = [arg for arg in sys.argv[1:] if not arg.startswith('-') and Path(arg).is_file()]
    if cli_files:
        controller.pending_paths.extend(cli_files)

    ui_index = ROOT / 'ui' / 'index.html'
    api = JsApi(controller)

    window = webview.create_window(
        'El Baixador',
        url=ui_index.resolve().as_uri(),
        js_api=api,
        width=760,
        height=680,
        min_size=(700, 640),
        resizable=True,
        background_color='#be2649',
    )
    controller.window = window
    window.events.closing += controller.on_closing

    def _on_loaded() -> None:
        try:
            window.dom.document.events.dragenter += DOMEventHandler(
                lambda e: controller.js('window.dragHighlight && window.dragHighlight(true)'), False, False
            )
            window.dom.document.events.dragleave += DOMEventHandler(
                lambda e: controller.js('window.dragHighlight && window.dragHighlight(false)'), False, False
            )
            window.dom.document.events.drop += DOMEventHandler(controller.on_files_dropped, True, True)
        except Exception:
            pass

    window.events.loaded += _on_loaded

    menu_items = [
        Menu(
            'El Baixador',
            [
                MenuAction('Quant a El Baixador', controller.show_about),
                MenuAction('Prova YouTube…', controller.check_youtube),
                MenuAction('Comprova actualitzacions…', lambda: controller.check_updates(silent=False)),
                MenuSeparator(),
                MenuAction('Surt d’El Baixador', window.destroy),
            ],
        )
    ]

    threading.Thread(target=controller.poll_loop, daemon=True).start()
    icon_path = ROOT / 'App.ico'
    webview.start(
        gui='edgechromium',
        menu=menu_items,
        icon=str(icon_path) if icon_path.is_file() else None,
        debug=False,
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
