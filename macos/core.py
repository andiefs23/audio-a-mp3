"""Portable job controller. All network/FFmpeg work runs in child processes."""
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
import errno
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
import unicodedata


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


class SaveFolder:
    """Keep the last confirmed manual export in the native host for this session."""
    def __init__(self):
        self._lock = threading.Lock()
        self._last = None

    def remember(self, saved):
        # Row.tick has already checked the worker result and the output file.
        path = Path(saved)
        if path.is_absolute() and path.name:
            with self._lock:
                self._last = path.parent

    @staticmethod
    def _available(folder):
        # A disconnected share can block a stat for minutes. Bound the wait
        # on AppKit's main thread and never hold the controller lock here.
        found = threading.Event()
        def check():
            try:
                if folder.is_dir():
                    found.set()
            except OSError:
                pass
        worker = threading.Thread(target=check, daemon=True)
        worker.start()
        worker.join(.3)
        return found.is_set()

    def current(self):
        home = Path.home()
        downloads = home / 'Downloads'
        with self._lock:
            last = self._last
        if last is not None:
            if self._available(last):
                return last
            with self._lock:
                if self._last is last:  # Never discard a newer completed save.
                    self._last = None
        return downloads if last != downloads and self._available(downloads) else home


def _popen_kwargs():
    if os.name == 'nt':
        return {'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {'start_new_session': True}


def storage_error(error, *, saving=False):
    """Keep local paths and operating-system text out of user-facing messages."""
    code = getattr(error, 'winerror', None)
    if error.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', -1)) or code in (39, 112, 1295):
        return 'No hi ha prou espai al disc. Allibera espai i torna-ho a provar.'
    if not saving:
        return 'No es pot escriure a la carpeta temporal. Revisa els permisos i l’espai lliure.'
    if code in (32, 33):
        return 'L’arxiu està en ús. Tanca’l o tria un altre nom.'
    if isinstance(error, PermissionError) or error.errno == errno.EROFS or code == 5:
        return 'No tens permís per desar aquí. Tria una altra carpeta.'
    if error.errno == errno.ENAMETOOLONG or code == 206:
        return 'El nom o la ruta són massa llargs. Escurça el nom o tria una altra carpeta.'
    return 'No s’ha pogut desar l’arxiu. Tria una altra carpeta.'


def _worker_cmd(root: Path, *args: str) -> list[str]:
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--worker', *args]
    return [sys.executable, '-I', '-B', str(root / 'worker.py'), *args]


def _discard_job(work, *, save=False, keep=False, retry=False):
    """Only the cancelled job owns these paths. A later request can have a new folder."""
    if not work:
        return
    for delay in ((0, .05, .15, .35) if retry else (0,)):
        if delay:
            time.sleep(delay)
        try:
            if save:
                marker = work / 'partial.txt'
                path = Path(text(marker))
                if path.is_absolute() and path.name.startswith('.audio-mp3-') and path.suffix == '.partial':
                    path.unlink(missing_ok=True)
                marker.unlink(missing_ok=True)
            if not keep and work.exists():
                shutil.rmtree(work)
            return
        except OSError:
            # Windows may still be releasing a file handle in a child.
            continue


def stop_process(process, work=None, *, save=False, keep=False, wait_for=None):
    """Reap children before deleting files, without blocking either UI thread."""
    windows = os.name == 'nt'
    if process is not None and process.poll() is not None:
        process = None
    if process is None and not (wait_for and wait_for.is_alive()):
        _discard_job(work, save=save, keep=keep)
        return None

    def signal_group(sig):
        # macOS can return EPERM when the group has no live members left.
        # Popen checks the child again before signalling it. Only reap()
        # may discard its files, even if neither signal can be delivered.
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            try:
                process.send_signal(sig)
            except (ProcessLookupError, PermissionError):
                pass

    if process is not None and not windows:
        signal_group(signal.SIGTERM)

    def reap():
        if process is not None:
            if windows and process.poll() is None:
                try:
                    subprocess.run(
                        ['taskkill', '/F', '/T', '/PID', str(process.pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=5,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
            try:
                process.wait(timeout=1 if windows else .5)
            except subprocess.TimeoutExpired:
                try:
                    if windows:
                        process.kill()
                    else:
                        signal_group(signal.SIGKILL)
                    process.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    if process.poll() is None:
                        return
        if wait_for:
            wait_for.join()
        _discard_job(work, save=save, keep=keep, retry=True)

    # An immediate application quit must not abandon the cleanup.
    thread = threading.Thread(target=reap, name='ElBaixador-cleanup', daemon=False)
    thread.start()
    return thread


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
    stopping: threading.Thread | None = None
    choice: int | None = None
    local_failure: bool = False

    @property
    def busy(self):
        return self.process is not None or self.native_pending or self.stopping is not None

    def state(self):
        ready_fmt = Path(self.ready).suffix.lstrip('.').lower() if self.ready else ''
        return dict(
            busy=self.busy,
            choice=self.choice,
            ready=bool(self.ready),
            readyFormat=ready_fmt,
            format=self.media_format,
            quality=self.quality,
            message=self.message,
            error=bool(self.error),
            progress=self.progress if self.busy else None,
        )

    def matches_choice(self, payload):
        return payload.get('choice') == self.choice

    def begin_action(self, payload):
        """A delayed click must not reverse the action shown to the user."""
        if self.busy:
            return payload.get('stop') is True and self.matches_choice(payload)
        if payload.get('stop'):
            return False
        self.choice = payload.get('choice')
        return True

    def invalidate(self, payload):
        if not self.busy:
            self.clean()
            self.choice = payload.get('choice')
            self.message = self.error = self.retry_url = ''
            self.auth_needed = False

    def clean(self):
        if self.work:
            stop_process(None, self.work, save=self.mode == 'save', wait_for=self.stopping)
        self.work = None
        self.ready = self.saved = ''

    def start(self, mode, source='', output=None, media_format=None, quality=None, *, youtube=None):
        if self.busy:
            return
        if media_format in ('mp3', 'mp4'):
            self.media_format = media_format
        if quality is not None:
            self.quality = str(quality)
        if mode == 'prepare':
            self.clean()
        self.mode, self.error, self.local_failure = mode, '', False
        try:
            if not self.work:
                self.work = Path(tempfile.mkdtemp(prefix='AudioMp3-'))
                self.work.chmod(0o700)
            for name in ('result.txt', 'save-receipt.txt', 'status.txt', 'progress.json'):
                (self.work / name).unlink(missing_ok=True)
            if mode == 'prepare' and self.number == 0 and youtube:
                from youtube_formats import NAME
                with (self.work / NAME).open('xb') as handle:
                    handle.write(youtube)
            self.log = (self.work / 'worker.log').open('wb')
        except OSError as error:
            locked = mode == 'save' and getattr(error, 'winerror', None) in (32,33)
            self.message = self.error = storage_error(error, saving=locked)
            self.local_failure = True
            self.progress = None
            return
        self.progress = dict(percent=4, stage='Connectant…', detail='', indeterminate=True) if mode in ('prepare', 'native-media') else None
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
        if self.stopping is not None:
            return
        self.native_pending = False
        if self.log:
            self.log.close()
            self.log = None
        save = self.mode == 'save'
        self.stopping = stop_process(self.process, self.work, save=save, keep=save)
        self.process = None
        if not save:
            self.work = None
            self.ready = self.saved = ''
        self.message = 'Operació aturada.'
        self.error = ''
        self.progress = None

    def tick(self):
        if self.stopping is not None:
            if not self.stopping.is_alive():
                self.stopping = None
            return None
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
        code = self.process.poll()
        if code is None:
            return None
        self.process = None
        self.progress = None
        if self.log:
            self.log.close()
            self.log = None
        result = text(self.work / 'result.txt', 65536)
        if self.mode == 'save' and not result:
            if code == 0:
                result = text(self.work / 'save-receipt.txt', 65536)
            if not result:
                result = 'ERROR\nNo s’ha pogut completar el desament. Revisa l’espai lliure i torna-ho a provar.'
        kind, _, body = result.partition('\n')
        if kind == 'OK' and Path(body).is_file():
            is_video = Path(body).suffix.lower() == '.mp4'
            if self.mode == 'save':
                self.saved = body
                self.message = 'Operació completada. Vídeo desat.' if is_video else 'Operació completada. Àudio desat.'
                return ('saved', body)
            self.ready = body
            self.message = 'Vídeo preparat. Ja el pots descarregar.' if is_video else 'Àudio preparat. Ja el pots descarregar.'
            if not is_video and (self.work / 'silent-mp3').is_file():
                self.message = 'Aquest MP3 només conté silenci.'
        elif kind == 'AUTH':
            self.auth_needed = False
            self.message = 'Instagram connectat.'
            return ('auth', self.retry_url)
        elif kind == 'LOGOUT':
            self.auth_needed = False
            self.message = 'Instagram desconnectat d’aquesta app.'
        else:
            self.message, _, detail = body.partition('\n')
            self.local_failure = kind == 'STORAGE'
            if self.mode == 'save' and self.ready:
                try:
                    if not Path(self.ready).stat().st_size:
                        self.ready = self.saved = ''
                except OSError:
                    self.ready = self.saved = ''
            self.message = self.message or 'No s’ha pogut completar l’operació. Torna-ho a provar.'
            self.error = detail or (self.message if self.mode == 'save' else
                                    text(self.work / 'worker.log', 131072)[-3000:] or self.message)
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

    notice: str = ''
    youtube: bytes | None = field(default=None,repr=False)

    def state(self):
        return dict(url=self.url, loading=self.loading, qualities=self.qualities, notice=self.notice,
                    qualityDetails=self.quality_details)

    def reset(self):
        self.cancel()
        self.url = ''
        self.notice = ''
        self.youtube = None
        self.qualities = []
        self.quality_details = []

    def cancel(self):
        if self.log:
            self.log.close()
            self.log = None
        stop_process(self.process, self.work)
        self.process = self.work = None
        self.loading = False

    def start(self, url):
        if url == self.url and (self.loading or self.notice or self.qualities):
            return
        self.reset()
        self.url = url
        try:
            self.work = Path(tempfile.mkdtemp(prefix='AudioMp3-probe-'))
            self.work.chmod(0o700)
            self.log = (self.work / 'probe.log').open('wb')
            cmd = _worker_cmd(self.root,'probe',url,str(self.work / 'probe.json'),str(self.work))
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
            data = json.loads((self.work / 'probe.json').read_text(encoding='utf-8'))
            if data.get('url') == self.url and isinstance(data.get('qualities'), list):
                self.qualities = [int(q) for q in data['qualities'] if isinstance(q, int)]
                if isinstance(data.get('qualityDetails'), list):
                    self.quality_details = data['qualityDetails']
                if self.qualities:
                    from youtube_formats import from_worker
                    self.youtube = from_worker(self.work, self.url)
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        if not self.qualities:
            from platforms import platform_index
            if platform_index(self.url) == 0:
                from youtube_check import STOP_MESSAGES
                lines = text(self.work / 'result.txt', 65536).splitlines()
                if len(lines) >= 2 and lines[0] == 'ERROR' and lines[1] in STOP_MESSAGES:
                    self.notice = lines[1]
        self.cancel()

    def finish_wait(self, row, url):
        """Only continue the action waiting for this exact quality lookup."""
        row.native_pending = False
        row.progress = None
        if self.url != url:
            row.message = row.error = ''
            return False
        if self.notice:
            row.message = row.error = self.notice
            return False
        return True

    def tick_row(self, row):
        """A click can be denied too, even if the earlier format lookup worked."""
        preparing = row.number == 0 and row.mode == 'prepare' and row.process is not None
        event = row.tick()
        if not (preparing and not row.busy and row.retry_url
                and self.url in ('', row.retry_url)):
            return event
        if row.error:
            from youtube_check import STOP_MESSAGES
            if row.message in STOP_MESSAGES:
                self.youtube = None
                self.url, self.notice = row.retry_url, row.message
                self.qualities = []
                self.quality_details = []
            elif self.youtube and not row.local_failure:
                self.youtube = None
        elif row.ready and row.work:
            # MP3 starts without a background lookup. If the user now chooses
            # video, reuse the formats already returned with the audio.
            import youtube_formats
            raw = youtube_formats.from_worker(row.work,row.retry_url)
            info = youtube_formats.read(raw,row.retry_url)
            if info:
                from Download import extract_quality_details
                self.url, self.youtube = row.retry_url, raw
                self.quality_details = extract_quality_details(info)
                self.qualities = [d['height'] for d in self.quality_details]
        return event

    def start_media(self, row, url, media_format, quality):
        if row.number == 0 and url == self.url and self.youtube:
            from youtube_formats import read
            if not read(self.youtube,url):
                self.youtube = None
            else:
                row.start('prepare',url,media_format=media_format,quality=quality,youtube=self.youtube)
                return
        row.start('prepare',url,media_format=media_format,quality=quality)

    def validate_request(self, index, url, *, retry_probe=False):
        from platforms import platform_index
        if platform_index(url) != index:
            raise ValueError('No s’ha reconegut la plataforma de l’enllaç.')
        from Download import validate_url
        validate_url(url)
        if url == self.url and self.notice:
            if not retry_probe:
                raise ValueError(self.notice)
            self.notice = ''


FILE_DONE = ('Completat', 'Sense so')


def register_file(paths, path):
    """Finder may spell a single path with combined or decomposed accents."""
    key = unicodedata.normalize('NFC', str(path)).casefold()
    group = paths.setdefault(key, [])
    for existing in group:
        if str(path) == str(existing):
            return False
        try:
            if path.samefile(existing):
                return False
        except OSError:
            pass
    group.append(path)
    return True


def local_read_error(log):
    """Keep FFmpeg metadata, full paths and raw logs out of the dialog."""
    from Download import incomplete_input
    detail = log.lower()
    if incomplete_input(log):
        return 'L’arxiu està incomplet.'
    if 'matches no streams' in detail or 'does not contain any stream' in detail:
        return 'No té cap pista d’àudio.'
    if 'empty output stream' in detail or 'output file is empty' in detail:
        return 'La pista d’àudio és buida.'
    if 'no such file or directory' in detail:
        return 'No es troba l’original.'
    if 'no space left' in detail:
        return 'No hi ha prou espai al disc.'
    if 'permission denied' in detail or 'access is denied' in detail:
        return 'No hi ha permís per llegir l’arxiu.'
    return 'No s’ha pogut llegir l’àudio.'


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
    skipped: int = 0

    @property
    def busy(self):
        return self.running

    def state(self):
        total = len(self.items) - self.skipped
        progress = None
        if self.busy and total > 0:
            done_count = sum(item['status'] in (*FILE_DONE, 'Error') for item in self.items) - self.skipped
            overall = (done_count + self.current_ratio) / total
            indet = self.current_duration <= 0 and done_count == 0
            pct = max(2, min(99, int(round(overall * 100))))
            current_name = self.items[self.index]['name'] if self.index < len(self.items) else ''
            progress = dict(
                percent=pct,
                stage=f'Convertint {min(done_count + 1, total)} de {total}',
                detail=current_name,
                indeterminate=indet,
            )
        pending = [item['status'] for item in self.items if item['status'] not in FILE_DONE]
        return dict(items=self.items, busy=self.busy, message=self.message, error=bool(self.error),
                    output=self.output, progress=progress, canConvert=bool(pending),
                    retry=bool(pending) and all(code == 'Error' for code in pending))

    def add(self, paths):
        if self.busy:
            return
        seen = {}
        for item in self.items:
            register_file(seen, Path(item['path']))
        previous = len(self.items)
        for raw in paths:
            path = Path(raw).expanduser().absolute()
            if path.is_file() and register_file(seen, path):
                name = unicodedata.normalize('NFC', path.name)
                self.items.append(dict(path=str(path), name=name, status='Preparat'))
        if len(self.items) > previous:
            n = sum(item['status'] not in FILE_DONE for item in self.items)
            if n == 1:
                self.message = '1 arxiu preparat. L’MP3 es desa al costat de l’original.'
            else:
                self.message = f'{n} arxius preparats. Els MP3 es desen al costat dels originals.'

    def clear(self):
        if not self.busy:
            self.items.clear()
            self.skipped = 0
            self.message = self.error = self.output = ''

    def failed(self, item, reason):
        item.update(status='Error', reason=reason)
        name = ' '.join(item.get('name', 'Arxiu').split())
        if len(name) > 85:
            name = name[:58]+'…'+name[-25:]
        # A long batch must fit in the native dialog. Every row still
        # carries its own explanation, even after this short summary.
        if self.error.count('\n') < 7:
            self.error = (self.error + '\n' + name + '\n' + reason).lstrip()
        elif not self.error.endswith('\n…'):
            self.error += '\n…'

    def start(self):
        if self.busy or not self.items:
            return
        self.skipped = sum(item['status'] in FILE_DONE for item in self.items)
        if self.skipped == len(self.items):
            return
        self.index = 0
        self.error = self.output = ''
        for item in self.items:
            if item['status'] not in FILE_DONE:
                item['status'] = 'Preparat'
                item.pop('reason', None)
        try:
            self.work = Path(tempfile.mkdtemp(prefix='AudioMp3-files-'))
        except OSError as error:
            self.message = storage_error(error)
            for item in self.items:
                if item['status'] not in FILE_DONE:
                    self.failed(item, self.message)
            return
        self.running = True
        self.next()

    def next(self):
        from Download import MP3_METER, REQUIRE_MEDIA
        while self.index < len(self.items):
            item = self.items[self.index]
            if item['status'] in FILE_DONE:
                self.index += 1
                continue
            item['status'] = 'Convertint…'
            self.message = 'Convertint ' + item['name']
            self.current_duration = 0.0
            self.current_ratio = 0.0
            target = self.work / 'converted.mp3'
            prog_file = self.work / 'ffmpeg-progress.txt'
            try:
                target.unlink(missing_ok=True)
                prog_file.unlink(missing_ok=True)
                self.log = (self.work / 'ffmpeg.log').open('wb')
                # Non-blocking: parse Duration from ffmpeg's own stderr info log in tick() instead of blocking main thread.
                cmd = [
                    str(self.ffmpeg), '-hide_banner', '-loglevel', 'level+info', '-nostdin', '-n',
                    *REQUIRE_MEDIA, '-protocol_whitelist', 'file',
                    '-i', item['path'], '-map', '0:a:0', '-vn', '-ac', '2',
                    '-af', MP3_METER, '-c:a', 'libmp3lame', '-b:a', '320k',
                    '-progress', str(prog_file), '-nostats', str(target),
                ]
                self.process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=self.log, **_popen_kwargs())
                return
            except OSError as error:
                if self.log:
                    self.log.close()
                    self.log = None
                    self.failed(item, 'No s’ha pogut iniciar el convertidor.')
                else:
                    self.failed(item, storage_error(error))
                self.index += 1
        self.running = False
        self.current_duration = 0.0
        self.current_ratio = 0.0
        done = sum(item['status'] in FILE_DONE for item in self.items) - self.skipped
        errors = sum(item['status'] == 'Error' for item in self.items)
        done_txt = '1 convertit' if done == 1 else f'{done} convertits'
        if errors:
            err_txt = '1 error' if errors == 1 else f'{errors} errors'
            self.message = f'{done_txt} i {err_txt}'
        else:
            self.message = '1 arxiu convertit.' if done == 1 else f'{done} arxius convertits.'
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
                from Download import digital_silence
                self.output = str(val)
                quiet = digital_silence(read_tail(self.work / 'ffmpeg.log', 16384))
                item['status'] = 'Sense so' if quiet else 'Completat'
            else:
                self.failed(item, val)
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
        from Download import incomplete_input
        log = read_tail(self.work / 'ffmpeg.log', 16384)
        if code or incomplete_input(log):
            self.failed(item, local_read_error(log))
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
            except OSError as err:
                result_box.append((False, storage_error(err, saving=True)))
            except ValueError as err:
                result_box.append((False, str(err)))

        self.publish_thread = threading.Thread(target=_do_publish, name='ElBaixador-save', daemon=False)
        self.publish_thread.start()
        return False

    def cancel(self):
        self.running = False
        if self.publish_cancel is not None:
            self.publish_cancel.set()
        publisher = self.publish_thread
        self.publish_thread = None
        self.publish_result = None
        self.publish_cancel = None
        if self.log:
            self.log.close()
            self.log = None
        for item in self.items:
            if item['status'] == 'Convertint…':
                item['status'] = 'Aturat'
        stop_process(self.process, self.work, wait_for=publisher)
        self.process = self.work = None
        self.message = 'Operació aturada.'


COPY_INCOMPLETE = 'La còpia ha quedat incompleta. Torna a desar l’arxiu.'


def copy_media(source, partial, *, clone=True):
    """Validate a private copy before committing it to the selected filename."""
    before = source.stat()
    if not before.st_size:
        raise ValueError('L’arxiu preparat és buit. Torna’l a preparar.')
    cloned = False
    if clone and sys.platform == 'darwin':
        cloned = subprocess.run(['/bin/cp', '-c', str(source), str(partial)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    if not cloned:
        if not partial.exists():
            partial.touch(exist_ok=False)
        shutil.copyfile(source, partial)
    if clone:
        # The final destination may be on removable storage. Surface a
        # delayed write failure while only our temporary copy is at risk.
        with partial.open('r+b') as handle:
            os.fsync(handle.fileno())
    after = source.stat()
    if (not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns
            or before.st_size != after.st_size or partial.stat().st_size != before.st_size):
        raise ValueError(COPY_INCOMPLETE)


def place_new_file(partial, target, cancel_event=None):
    """Keep the original recording and never replace an existing export."""
    if os.name == 'nt':
        os.rename(partial, target)
        return True
    try:
        os.link(partial, target)
        return True
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM, errno.EXDEV):
            raise
    # exFAT on macOS supports neither hard links nor exclusive rename.
    # Open a new file exclusively. A competing name is handled by the
    # caller. On cancellation only remove the file we actually created.
    created, complete = None, False
    try:
        with partial.open('rb') as src, target.open('xb') as dest:
            created = os.fstat(dest.fileno())
            expected = os.fstat(src.fileno()).st_size
            while chunk := src.read(1024 * 1024):
                if cancel_event is not None and cancel_event.is_set():
                    return False
                dest.write(chunk)
            dest.flush()
            os.fsync(dest.fileno())
            if not expected or os.fstat(dest.fileno()).st_size != expected:
                raise ValueError(COPY_INCOMPLETE)
        if cancel_event is not None and cancel_event.is_set():
            return False
        complete = True
        return True
    finally:
        if created and not complete:
            try:
                if os.path.samestat(created, target.lstat()):
                    target.unlink()
            except FileNotFoundError:
                pass


def publish_local(converted, original, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        return None
    stem = original.stem.encode('utf-8')[:210].decode('utf-8', errors='ignore')
    fd, raw = tempfile.mkstemp(prefix='.audio-mp3-', suffix='.partial', dir=original.parent)
    os.close(fd)
    partial = Path(raw)
    try:
        copy_media(converted, partial)
        if cancel_event is not None and cancel_event.is_set():
            return None
        for number in range(1, 10001):
            if cancel_event is not None and cancel_event.is_set():
                return None
            target = original.parent / (stem + (f' ({number})' if number > 1 else '') + '.mp3')
            try:
                return target if place_new_file(partial, target, cancel_event) else None
            except FileExistsError:
                continue
        raise ValueError('Hi ha massa arxius amb el mateix nom.')
    finally:
        partial.unlink(missing_ok=True)
