"""Windows x64 desktop shell for El Baixador using Edge WebView2 (pywebview).

Reuses the exact 4.7 UI from macos/ui and the portable job controller from macos/core.py.
Also serves as the --worker and --smoke-engine entry point when frozen with PyInstaller.
"""
from __future__ import annotations

import ctypes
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


def _ensure_paths() -> None:
    for p in (ROOT, ROOT / 'network'):
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)


def _run_smoke_engine(engine_dir: str) -> int:
    sys.path.insert(0, engine_dir)
    import yt_dlp
    import yt_dlp_ejs
    print(yt_dlp.version.__version__)
    return 0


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
    assert callable(auto_update.install)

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
    win_net = 'n/a'
    if os.name == 'nt':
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
        from core import LocalFiles, QualityProbe, Row
        self.ffmpeg = ROOT / 'bin' / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
        from app_settings import Settings
        self.settings = Settings(APP_VERSION, webbrowser.open, offer_update=self.offer_update)
        self.files = LocalFiles(self.ffmpeg)
        self.rows = [Row(ROOT, i) for i in range(5)]
        self.probe = QualityProbe(ROOT)
        self.window = None
        self.ready = False
        self.closing = False
        self.opened_at = time.monotonic()
        self.last_state = ''
        self.pending_paths: list[str] = []
        self.pending_prepare = None
        self.update_checking = False
        self.auto_update_started = False
        self.update_pending = None
        self.update_prompt = False
        self.updating = False
        self.restart_ready = False
        self.active_actions = 0
        self.lock = threading.RLock()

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
        with self.lock:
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
            if force or state != self.last_state:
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
            f'El Baixador (Windows x64)\n'
            f'Versió {APP_VERSION} (motor yt-dlp {eng.get("yt-dlp", "?")}, {eng.get("source", "integrat")}).\n\n'
            f'Àudios a MP3 i vídeos a MP4 per a YouTube, X, Instagram, TikTok i Spotify.',
        )

    def check_updates(self, silent: bool = False) -> None:
        with self.lock:
            busy = self.update_checking or self.update_prompt or self.updating or self.closing
            if not busy:
                self.update_checking = True
        if busy:
            if not silent:
                _msgbox('Comprovant actualitzacions', 'Ja hi ha una comprovació d’actualitzacions en curs.')
            return

        def _worker() -> None:
            from updater import check_app_update, mark_auto_checked, update_engine
            eng_res = None
            eng_err = ''
            app_res = None
            app_err = ''
            try:
                eng_res = update_engine()
            except Exception as exc:
                eng_err = str(exc)
            try:
                app_res = check_app_update(APP_VERSION, GITHUB_REPO)
            except Exception as exc:
                app_err = str(exc)
            if not app_err:
                mark_auto_checked()
            self.update_checking = False
            self._present_update_dialog(silent, eng_res, eng_err, app_res, app_err)

        threading.Thread(target=_worker, daemon=True).start()

    def _work_in_progress(self):
        return (self.active_actions or self.files.busy or self.pending_prepare is not None
                or any(r.busy or (r.ready and not r.saved) for r in self.rows))

    def update_status(self, percent):
        if percent is None:
            self.js("document.getElementById('win-update')?.remove()")
            return
        label = ('Verificant l’actualització…' if percent == 100
                 else f'Descarregant l’actualització… {percent} %')
        self.js("""(() => {
            let d = document.getElementById('win-update');
            if (!d) {
                d = document.createElement('dialog');
                d.id = 'win-update';
                d.style.cssText = 'background:white;color:var(--ink);border:0;border-radius:20px;padding:26px;box-shadow:0 12px 48px #42001755';
                d.addEventListener('cancel', e => e.preventDefault());
                d.innerHTML = '<strong role="status"></strong><p>El Baixador es tornarà a obrir automàticament.</p><progress max="100" style="width:100%%;accent-color:var(--magenta)"></progress>';
                document.body.appendChild(d);
                d.showModal();
            }
            d.querySelector('strong').textContent = %s;
            d.querySelector('progress').value = %d;
        })()""" % (json.dumps(label), percent))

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
        threading.Thread(target=self._handle_safe, args=(payload,), daemon=True).start()

    def _handle_safe(self, payload: dict) -> None:
        try:
            self.handle(payload)
        except Exception:
            traceback.print_exc()
            _msgbox('No s’ha pogut completar l’acció.', 'Torna-ho a provar. Si continua passant, tanca i torna a obrir l’app.', 0x10)

    def handle(self, payload: dict) -> None:
        with self.lock:
            if self.closing or self.updating or self.update_prompt:
                return
        if self.settings.handle(payload):
            return
        with self.lock:
            if self.closing or self.updating or self.update_prompt:
                return
            self.active_actions += 1
        try:
            self._handle_action(payload)
        finally:
            with self.lock:
                self.active_actions -= 1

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
                selected = self.window.create_file_dialog(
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
                    if not row.busy:
                        row.clean()
                        row.message = row.error = row.retry_url = ''
                        row.auth_needed = False
            self.render()
            return

        if action in ('prepare', 'download', 'details'):
            index = parse_row_index(payload.get('row'), len(self.rows))
            if index is None:
                return
            if action == 'details':
                with self.lock:
                    err = self.rows[index].error
                if err:
                    _msgbox('Detall de l’operació', err)
                return

            if action == 'download':
                with self.lock:
                    row = self.rows[index]
                    if not row.ready or row.busy:
                        return
                    ready_path = Path(row.ready)
                is_video = ready_path.suffix.lower() == '.mp4'
                downloads_dir = str(Path.home() / 'Downloads')
                ftypes = ('Vídeo MP4 (*.mp4)',) if is_video else ('Àudio MP3 (*.mp3)',)
                if self.window is not None:
                    chosen = self.window.create_file_dialog(
                        webview.FileDialog.SAVE,
                        directory=downloads_dir,
                        save_filename=ready_path.name,
                        file_types=ftypes,
                    )
                    if isinstance(chosen, (list, tuple)):
                        chosen = chosen[0] if chosen else ''
                    if chosen:
                        with self.lock:
                            row = self.rows[index]
                            if row.ready and not row.busy:
                                row.start('save', row.ready, str(chosen))
                self.render()
                return

            if action == 'prepare':
                with self.lock:
                    row = self.rows[index]
                    if any(other.busy for other in self.rows if other is not row):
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
                            if platform_index(url) != index:
                                raise ValueError('No s’ha reconegut la plataforma de l’enllaç.')
                            from Download import validate_url
                            validate_url(url)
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
                                row.start('prepare', url, media_format=media_format, quality=quality)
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
            if self.updating or self.closing:
                return
            if (self.update_pending and not self.update_prompt and not self.update_checking
                    and not self._work_in_progress()):
                offer, self.update_pending = self.update_pending, None
                threading.Thread(target=self.offer_update, args=(offer, True), daemon=True).start()
        if self.ready:
            self.settings.flush(self.js)
        if self.ready and not self.auto_update_started and time.monotonic() - self.opened_at > 8.0:
            self.auto_update_started = True
            from updater import should_auto_check
            if should_auto_check():
                self.check_updates(silent=True)

        reveal_paths: list[str] = []
        changed = False
        with self.lock:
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
                self.rows[p_index].native_pending = False
                self.rows[p_index].start('prepare', p_url, media_format=p_fmt, quality=p_qual)
            if self.files.tick() and self.files.output:
                reveal_paths.append(self.files.output)
            for row in self.rows:
                event = row.tick()
                if event and event[0] == 'saved':
                    reveal_paths.append(event[1])
                elif event and event[0] == 'auth' and event[1]:
                    row.start('prepare', event[1], media_format=row.media_format, quality=row.quality)
        if changed:
            self.render()
        for p in reveal_paths:
            self.reveal(p)

    def on_closing(self) -> bool:
        with self.lock:
            if self.updating and not self.restart_ready:
                return False
            busy = self.files.busy or any(row.busy for row in self.rows)
        if busy:
            # MB_YESNO | MB_ICONQUESTION = 0x24
            choice = _msgbox('Hi ha operacions en curs.', 'Vols aturar-les i sortir?', 0x24)
            if choice != 6:
                return False
        self.closing = True
        with self.lock:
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
