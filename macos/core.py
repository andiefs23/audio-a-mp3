"""Portable job controller. All network/FFmpeg work runs in child processes."""
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time


def parse_row_index(value, count=5):
    """WKScriptMessage numbers can arrive as NSNumber/double (0.0, 1.0, 2.0)."""
    if value is None or isinstance(value, (bool, str, bytes)):
        return None
    try:
        number = float(value)
        index = int(number)
    except (TypeError, ValueError, OverflowError):
        return None
    return index if number == index and 0 <= index < count else None


def _popen_kwargs():
    if os.name == 'nt':
        return {'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {'start_new_session': True}


def _worker_cmd(root: Path, *args: str) -> list[str]:
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--worker', *args]
    return [sys.executable, '-I', str(root / 'worker.py'), *args]


def stop_process(process):
    if not process:
        return
    if os.name == 'nt':
        pid = process.pid

        def _reap_win(proc, proc_pid):
            try:
                subprocess.run(
                    ['taskkill', '/F', '/T', '/PID', str(proc_pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                    timeout=5,
                )
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass

        threading.Thread(target=_reap_win, args=(process, pid), daemon=True).start()
        return
    # Send SIGTERM immediately without blocking the AppKit main thread; escalate to SIGKILL on a short daemon thread.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return

    def _reap(proc):
        try:
            proc.wait(timeout=.5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=.5)
            except subprocess.TimeoutExpired:
                pass

    threading.Thread(target=_reap, args=(process,), daemon=True).start()


def text(path, limit=32768):
    try:
        if path.stat().st_size > limit:
            return ''
        return path.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError):
        return ''


def read_head(path, limit=16384):
    try:
        with path.open('rb') as f:
            return f.read(limit).decode('utf-8', errors='replace')
    except OSError:
        return ''


def read_tail(path, limit=4096):
    try:
        size = path.stat().st_size
        with path.open('rb') as f:
            if size > limit:
                f.seek(size - limit)
            return f.read(limit).decode('utf-8', errors='replace')
    except OSError:
        return ''


@dataclass
class Row:
    root: Path
    number: int
    process: object = None
    work: Path | None = None
    mode: str = ''
    ready: str = ''
    saved: str = ''
    message: str = ''
    error: str = ''
    auth_needed: bool = False
    retry_url: str = ''
    log: object = None
    native_pending: bool = False
    media_format: str = 'mp3'
    quality: str = 'best'
    progress: dict | None = None

    @property
    def busy(self):
        return self.process is not None or self.native_pending

    def state(self):
        ready_fmt = Path(self.ready).suffix.lstrip('.').lower() if self.ready else ''
        return dict(
            busy=self.busy,
            ready=bool(self.ready),
            readyFormat=ready_fmt,
            format=self.media_format,
            quality=self.quality,
            message=self.message,
            error=bool(self.error),
            progress=self.progress if self.busy else None,
        )

    def clean(self):
        if self.work:
            self.clean_partial()
            shutil.rmtree(self.work, ignore_errors=True)
        self.work = None
        self.ready = self.saved = ''

    def clean_partial(self):
        if not self.work:
            return
        partial = text(self.work / 'partial.txt')
        if partial:
            path = Path(partial)
            if path.name.startswith('.audio-mp3-') and path.suffix == '.partial':
                path.unlink(missing_ok=True)

    def start(self, mode, source='', output=None, media_format=None, quality=None):
        if self.busy:
            return
        if media_format in ('mp3', 'mp4'):
            self.media_format = media_format
        if quality is not None:
            self.quality = str(quality)
        if mode == 'prepare':
            self.clean()
        if not self.work:
            self.work = Path(tempfile.mkdtemp(prefix='AudioMp3-'))
            self.work.chmod(0o700)
        for name in ('result.txt', 'status.txt', 'progress.json'):
            (self.work / name).unlink(missing_ok=True)
        self.mode, self.error = mode, ''
        self.progress = dict(percent=4, stage='Connectant…', detail='', indeterminate=True) if mode in ('prepare', 'native-media') else None
        self.log = (self.work / 'worker.log').open('wb')
        is_video = (Path(str(source)).suffix.lower() == '.mp4') if mode == 'save' else (self.media_format == 'mp4')
        try:
            cmd = _worker_cmd(
                self.root,
                mode, str(source), str(output or self.work / 'ready'), str(self.work),
                '--format', self.media_format, '--quality', self.quality,
            )
            self.process = subprocess.Popen(cmd, stdout=self.log, stderr=self.log, **_popen_kwargs())
            if mode == 'save':
                self.message = 'Desant el vídeo…' if is_video else 'Desant l’àudio…'
            elif mode.startswith('login'):
                self.message = 'Obrint Instagram…'
            elif mode == 'logout':
                self.message = 'Desconnectant Instagram…'
            else:
                self.message = 'Preparant el vídeo…' if is_video else 'Preparant l’àudio…'
        except OSError as error:
            self.error, self.message = str(error), 'No s’ha pogut iniciar l’operació.'
            self.log.close()
            self.log = None

    def cancel(self):
        self.native_pending = False
        stop_process(self.process)
        self.process = None
        if self.log:
            self.log.close()
            self.log = None
        self.clean_partial()
        if self.mode != 'save':
            self.clean()
        self.message = 'Operació aturada.'
        self.error = ''
        self.progress = None

    def tick(self):
        if self.process is None:
            return None
        prog_raw = text(self.work / 'progress.json', 4096)
        if prog_raw:
            try:
                self.progress = json.loads(prog_raw)
            except ValueError:
                pass
        update = text(self.work / 'status.txt')
        if update:
            self.message = update
        if self.process.poll() is None:
            return None
        self.process = None
        self.progress = None
        if self.log:
            self.log.close()
            self.log = None
        result = text(self.work / 'result.txt', 65536)
        kind, _, body = result.partition('\n')
        if kind == 'OK' and Path(body).is_file():
            is_video = Path(body).suffix.lower() == '.mp4'
            if self.mode == 'save':
                self.saved = body
                self.message = 'Operació completada. Vídeo desat.' if is_video else 'Operació completada. Àudio desat.'
                return ('saved', body)
            self.ready = body
            self.message = 'Vídeo preparat. Ja el pots descarregar.' if is_video else 'Àudio preparat. Ja el pots descarregar.'
        elif kind == 'AUTH':
            self.auth_needed = False
            self.message = 'Instagram connectat.'
            return ('auth', self.retry_url)
        elif kind == 'LOGOUT':
            self.auth_needed = False
            self.message = 'Instagram desconnectat d’aquesta app.'
        else:
            self.message, _, detail = body.partition('\n')
            self.message = self.message or 'No s’ha pogut completar l’operació. Torna-ho a provar.'
            self.error = detail or text(self.work / 'worker.log', 131072)[-3000:] or self.message
            self.auth_needed = kind == 'SIGNIN' or self.mode == 'save-session'
        return None


@dataclass
class QualityProbe:
    """Lightweight background metadata probe for detecting available video resolutions."""
    root: Path
    process: object = None
    work: Path | None = None
    url: str = ''
    qualities: list = field(default_factory=list)
    quality_details: list = field(default_factory=list)
    loading: bool = False
    log: object = None

    def state(self):
        return dict(url=self.url, loading=self.loading, qualities=self.qualities, qualityDetails=self.quality_details)

    def reset(self):
        self.cancel()
        self.url = ''
        self.qualities = []
        self.quality_details = []

    def cancel(self):
        stop_process(self.process)
        self.process = None
        self.loading = False
        if self.log:
            self.log.close()
            self.log = None
        if self.work:
            shutil.rmtree(self.work, ignore_errors=True)
            self.work = None

    def start(self, url: str):
        if url == self.url and (self.loading or self.qualities):
            return
        self.cancel()
        self.url = url
        self.qualities = []
        self.quality_details = []
        self.work = Path(tempfile.mkdtemp(prefix='AudioMp3-probe-'))
        self.work.chmod(0o700)
        self.log = (self.work / 'probe.log').open('wb')
        try:
            cmd = _worker_cmd(
                self.root,
                'probe', url, str(self.work / 'probe.json'), str(self.work),
            )
            self.process = subprocess.Popen(cmd, stdout=self.log, stderr=self.log, **_popen_kwargs())
            self.loading = True
        except OSError:
            self.cancel()

    def tick(self):
        if self.process is None or self.process.poll() is None:
            return
        self.process = None
        self.loading = False
        if self.log:
            self.log.close()
            self.log = None
        try:
            probe_file = self.work / 'probe.json' if self.work else None
            if probe_file and probe_file.is_file():
                data = json.loads(probe_file.read_text(encoding='utf-8'))
                if data.get('url') == self.url and isinstance(data.get('qualities'), list):
                    self.qualities = [int(q) for q in data['qualities'] if isinstance(q, int)]
                    if isinstance(data.get('qualityDetails'), list):
                        self.quality_details = data['qualityDetails']
        except (OSError, ValueError, TypeError):
            pass
        if self.work:
            shutil.rmtree(self.work, ignore_errors=True)
            self.work = None


@dataclass
class LocalFiles:
    ffmpeg: Path
    items: list = field(default_factory=list)
    process: object = None
    work: Path | None = None
    index: int = 0
    message: str = ''
    error: str = ''
    output: str = ''
    log: object = None
    running: bool = False
    current_duration: float = 0.0
    current_ratio: float = 0.0
    publish_thread: object = None
    publish_result: list | None = None
    publish_cancel: object = None

    @property
    def busy(self):
        return self.running

    def state(self):
        total = len(self.items)
        progress = None
        if self.busy and total > 0:
            done_count = sum(item['status'] in ('Completat', 'Error') for item in self.items)
            overall = (done_count + self.current_ratio) / total
            indet = self.current_duration <= 0 and done_count == 0
            pct = max(2, min(99, int(round(overall * 100))))
            current_name = self.items[self.index]['name'] if self.index < total else ''
            progress = dict(
                percent=pct,
                stage=f'Convertint {min(self.index + 1, total)} de {total}',
                detail=current_name,
                indeterminate=indet,
            )
        return dict(items=self.items, busy=self.busy, message=self.message, error=bool(self.error), output=self.output, progress=progress)

    def add(self, paths):
        if self.busy:
            return
        seen = {item['path'] for item in self.items}
        for raw in paths:
            path = Path(raw).expanduser().absolute()
            if path.is_file() and str(path) not in seen:
                self.items.append(dict(path=str(path), name=path.name, status='Preparat'))
                seen.add(str(path))
        if self.items:
            n = len(self.items)
            if n == 1:
                self.message = '1 arxiu preparat. L’MP3 es desa al costat de l’original.'
            else:
                self.message = f'{n} arxius preparats. Els MP3 es desen al costat dels originals.'

    def clear(self):
        if not self.busy:
            self.items.clear()
            self.message = self.error = self.output = ''

    def start(self):
        if self.busy or not self.items:
            return
        self.index = 0
        self.error = self.output = ''
        for item in self.items:
            item['status'] = 'Preparat'
        self.work = Path(tempfile.mkdtemp(prefix='AudioMp3-files-'))
        self.running = True
        self.next()

    def next(self):
        while self.index < len(self.items):
            item = self.items[self.index]
            item['status'] = 'Convertint…'
            self.message = f'Convertint {self.index + 1} de {len(self.items)}: {item["name"]}'
            self.current_duration = 0.0
            self.current_ratio = 0.0
            target = self.work / 'converted.mp3'
            prog_file = self.work / 'ffmpeg-progress.txt'
            target.unlink(missing_ok=True)
            prog_file.unlink(missing_ok=True)
            self.log = (self.work / 'ffmpeg.log').open('wb')
            try:
                # Non-blocking: parse Duration from ffmpeg's own stderr info log in tick() instead of blocking main thread.
                cmd = [
                    str(self.ffmpeg), '-hide_banner', '-loglevel', 'info', '-nostdin', '-n',
                    '-i', item['path'], '-map', '0:a:0', '-vn', '-ac', '2',
                    '-c:a', 'libmp3lame', '-b:a', '320k',
                    '-progress', str(prog_file), '-nostats', str(target),
                ]
                self.process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=self.log, **_popen_kwargs())
                return
            except OSError as error:
                self.log.close()
                self.log = None
                item['status'] = 'Error'
                self.error = f'{item["name"]}: {error}'
                self.index += 1
        self.running = False
        self.current_duration = 0.0
        self.current_ratio = 0.0
        done = sum(item['status'] == 'Completat' for item in self.items)
        errors = sum(item['status'] == 'Error' for item in self.items)
        done_txt = '1 convertit' if done == 1 else f'{done} convertits'
        if errors:
            err_txt = '1 error' if errors == 1 else f'{errors} errors'
            self.message = f'Operació completada: {done_txt}, {err_txt}.'
        else:
            self.message = f'Operació completada: {done_txt}.'
        shutil.rmtree(self.work, ignore_errors=True)
        self.work = None

    def tick(self):
        if not self.running:
            return False
        if self.publish_thread is not None:
            if self.publish_thread.is_alive():
                return False
            self.publish_thread = None
            box = self.publish_result or []
            self.publish_result = None
            self.publish_cancel = None
            item = self.items[self.index]
            ok, val = box[0] if box else (False, 'No s’ha pogut desar l’arxiu.')
            if ok:
                self.output = str(val)
                item['status'] = 'Completat'
            else:
                item['status'] = 'Error'
                self.error = f'{item["name"]}: {val}'
            self.index += 1
            self.next()
            return not self.running
        if not self.process:
            return False
        if self.process.poll() is None:
            if self.work:
                if self.current_duration <= 0:
                    log_raw = read_head(self.work / 'ffmpeg.log', 16384)
                    m = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', log_raw)
                    if m:
                        self.current_duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                if self.current_duration > 0:
                    raw = read_tail(self.work / 'ffmpeg-progress.txt', 4096)
                    if raw:
                        matches = re.findall(r'out_time_us=(\d+)', raw)
                        if matches:
                            us = int(matches[-1])
                            self.current_ratio = min(0.99, max(0.0, (us / 1_000_000.0) / self.current_duration))
            return False
        code = self.process.returncode
        self.process = None
        self.log.close()
        self.log = None
        item = self.items[self.index]
        if code:
            item['status'] = 'Error'
            self.error = f'{item["name"]}: {read_tail(self.work / "ffmpeg.log", 4096).strip() or "Aquest arxiu no conté una pista d’àudio compatible."}'
            self.index += 1
            self.next()
            return not self.running
        # Publish on a background thread with per-job cancel_event & result_box so cancel() never races.
        work_dir = self.work
        converted = work_dir / 'converted.mp3'
        original = Path(item['path'])
        cancel_ev = threading.Event()
        result_box = []
        self.publish_cancel = cancel_ev
        self.publish_result = result_box

        def _do_publish():
            try:
                published = publish_local(converted, original, cancel_event=cancel_ev)
                if published is not None:
                    result_box.append((True, published))
            except (OSError, ValueError) as err:
                result_box.append((False, str(err)))
            finally:
                if cancel_ev.is_set():
                    shutil.rmtree(work_dir, ignore_errors=True)

        self.publish_thread = threading.Thread(target=_do_publish, daemon=True)
        self.publish_thread.start()
        return False

    def cancel(self):
        stop_process(self.process)
        self.process = None
        self.running = False
        if self.publish_cancel is not None:
            self.publish_cancel.set()
        pub_alive = self.publish_thread is not None and self.publish_thread.is_alive()
        self.publish_thread = None
        self.publish_result = None
        self.publish_cancel = None
        if self.log:
            self.log.close()
            self.log = None
        for item in self.items:
            if item['status'] == 'Convertint…':
                item['status'] = 'Aturat'
        if self.work:
            if not pub_alive:
                shutil.rmtree(self.work, ignore_errors=True)
            self.work = None
        self.message = 'Operació aturada.'


def publish_local(converted, original, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        return None
    stem = original.stem.encode('utf-8')[:210].decode('utf-8', errors='ignore')
    fd, raw = tempfile.mkstemp(prefix='.audio-mp3-', suffix='.partial', dir=original.parent)
    os.close(fd)
    partial = Path(raw)
    try:
        cloned = False
        if sys.platform == 'darwin':
            partial.unlink(missing_ok=True)
            cloned = subprocess.run(['/bin/cp', '-c', str(converted), str(partial)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        if not cloned:
            shutil.copyfile(converted, partial)
        if cancel_event is not None and cancel_event.is_set():
            return None
        for number in range(1, 10001):
            target = original.parent / (stem + (f' ({number})' if number > 1 else '') + '.mp3')
            try:
                os.link(partial, target)
                return target
            except FileExistsError:
                continue
        raise ValueError('Hi ha massa arxius amb el mateix nom.')
    finally:
        partial.unlink(missing_ok=True)
