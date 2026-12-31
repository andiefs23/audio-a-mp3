"""Opt-in YouTube smoke test. Use the same worker as a normal conversion.

Only a public NASA speech recording is allowed here. The test never opens
a browser, reads a browser profile or submits a report.
"""
from pathlib import Path
import array
import json
import os
import re
import subprocess
import sys
import tempfile
import time

CLIP = 'https://www.youtube.com/watch?v=xSdHina-fTk'
PROMPT = ('Es provarà una gravació de la NASA de 56 segons en MP3 i MP4. '
          'Els fitxers de prova s’esborraran en acabar.\n\n'
          'Pots continuar treballant. Torna a aquest menú per aturar la prova.')
MESSAGES = {
    'verification': 'YouTube demana una verificació humana.',
    'private': 'Aquest vídeo de YouTube és privat.',
    'restricted': 'Aquest vídeo de YouTube té accés restringit.',
    'account': 'YouTube demana iniciar sessió per veure aquest vídeo.',
    'location': 'YouTube no ofereix aquest vídeo a la teva ubicació.',
    'access': 'YouTube ha denegat l’accés a aquest vídeo.',
    'temporary': 'YouTube no pot atendre la petició. Torna-ho a provar més tard.',
    'network': 'No s’ha pogut connectar amb YouTube. Comprova la connexió.',
    'tls': 'No s’ha pogut verificar la connexió segura amb YouTube.',
    'proxy': 'La xarxa demana autenticació per connectar-se a Internet.',
    'engine': 'Comprova el motor de descàrregues al menú El Baixador.',
    'storage': 'No s’ha pogut escriure la còpia temporal. Revisa l’espai i els permisos.',
    'timeout': 'S’ha esgotat el temps de la prova de YouTube.',
    'decode': 'No s’ha pogut reproduir el fitxer complet.',
    'save': 'No s’ha pogut desar la còpia temporal.',
    'failure': 'No s’ha pogut completar la prova de YouTube.',
}

# A format lookup may fail without preventing a conversion. A refusal from
# YouTube or the local network is different. Never replay it in the background.
STOP_REASONS = frozenset(('verification', 'private', 'restricted', 'account',
                          'location', 'access', 'temporary', 'tls', 'proxy', 'engine'))
STOP_MESSAGES = frozenset(MESSAGES[key] for key in STOP_REASONS)


def access_reason(detail):
    """Match the actual denial, before generic sign-in or format messages."""
    s = re.sub(r'https?://\S+', '', str(detail).casefold()).replace('’', "'")
    for code, patterns in (
        ('verification', ('not a bot', 'verify you are human', 'verify that you are human',
                          'confirm you are human', 'unusual traffic from your computer network')),
        ('private', ('private video', 'video is private')),
        ('restricted', ('confirm your age', 'age-restricted', 'age restricted', 'members-only',
                        'only available to members', 'join this channel to get access')),
        ('location', ('not available in your country', 'not available from your location')),
        ('account', ('login required', 'login_required', 'log in', 'sign in', 'requires login')),
        ('engine', ('no supported javascript runtime', 'no javascript runtime', 'challenge solving failed')),
    ):
        if any(t in s for t in patterns):
            return code
    return ''


def failure(error):
    from Download import http_status
    if isinstance(error, subprocess.TimeoutExpired):
        return 'timeout'
    detail = re.sub(r'https?://\S+', '', str(error).casefold())
    code = http_status(detail)
    if code == 407:
        return 'proxy'
    if any(t in detail for t in ('certificate', 'ssl:', 'tls handshake', 'cert_verify', '12175')):
        return 'tls'
    if code == 429 or (code and code >= 500):
        return 'temporary'
    if category := access_reason(detail):
        return category
    if code == 401:
        return 'account'
    if code in (403, 451):
        return 'access'
    if any(t in detail for t in ('connection', 'timed out', 'socket', '10054', 'getaddrinfo', 'winhttp')):
        return 'network'
    return 'storage' if isinstance(error, OSError) else 'failure'


def engine(root):
    import yt_dlp_ejs
    from yt_dlp.extractor.youtube.jsc._builtin import vendor
    from yt_dlp_ejs.yt import solver
    if vendor.VERSION.split('.')[:2] != yt_dlp_ejs.version.split('.')[:2]:
        return False
    if not all(read().strip() for read in (solver.core, solver.lib)):
        return False
    qjs = root/'bin'/('qjs.exe' if os.name == 'nt' else 'qjs')
    return subprocess.check_output(
        [qjs, '-e', 'console.log(21*2)'], stderr=subprocess.DEVNULL, timeout=8,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).strip() == b'42'


def decode(ffmpeg, path):
    """Decode both tracks through EOF, cap output and reject silence or truncation."""
    def read(*args):
        return subprocess.check_output(
            [ffmpeg, '-nostdin', '-v', 'error', '-xerror', '-i', path, *args, 'pipe:1'],
            stderr=subprocess.DEVNULL, timeout=35, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    pcm = array.array('h')
    pcm.frombytes(read('-map','0:a:0','-vn','-t','59','-ar','8000','-ac','1','-f','s16le'))
    if sys.byteorder != 'little':
        pcm.byteswap()
    if not (55*8000 < len(pcm) < 57*8000 and max(pcm)>5 and min(pcm)<-5):
        return False
    if path.suffix == '.mp4':
        images = read('-map','0:v:0','-an','-vf','fps=1,scale=16:10,format=gray',
                      '-frames:v','59','-f','rawvideo')
        if not (55*160 <= len(images) <= 57*160 and max(images)-min(images)>5):
            return False
    return True


class _Speech:
    """One public lookup for one menu action. Nothing persists between runs."""
    def __init__(self):
        self.entry = None

    def extract(self, ydl, url, *, download):
        if url != CLIP:
            raise ValueError('Unexpected video')
        if self.entry is None:
            data = ydl.extract_info(CLIP, download=False, process=False)
            if (not isinstance(data, dict) or data.get('_type', 'video') != 'video'
                    or data.get('id') != CLIP.split('=')[-1] or data.get('extractor') != 'youtube'
                    or data.get('entries') is not None or data.get('has_drm')
                    or data.get('is_live') or data.get('live_status') in ('is_live', 'is_upcoming')
                    or not data.get('formats')):
                raise ValueError('Unexpected recording')
            if data.get('availability') not in (None, 'public'):
                raise ValueError('Private video' if data.get('availability') == 'private' else 'HTTP 403')
            # Keep the extractor's formats and transport settings. Do not copy
            # its comments callback, thumbnail list or unrelated playlist data.
            self.entry = {key:data[key] for key in (
                'id', 'title', 'duration', 'extractor', 'extractor_key', 'webpage_url',
                'original_url', 'availability', 'age_limit', 'live_status', 'is_live',
                'http_headers', 'formats', '_format_sort_fields') if key in data}
        # yt-dlp augments formats in place. Each selector receives fresh rows
        # so MP4 can never inherit MP3's URL, selected tracks or output path.
        info = dict(self.entry)
        info['formats'] = [dict(f) for f in self.entry['formats'] if not f.get('has_drm')]
        if not info['formats']:
            raise ValueError('HTTP 403')
        return ydl.process_ie_result(info, download=download)


def run(root, work):
    """Only invoked by the opt-in worker. Never trust a caller-supplied media URL."""
    import Download as D
    from yt_dlp.version import __version__
    ffmpeg = root/'bin'/('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
    stage, result = 'motor', 'engine'
    try:
        if not engine(root):
            raise RuntimeError('engine')
        with tempfile.TemporaryDirectory(dir=work, prefix='media-') as tmp:
            speech = _Speech()
            for fmt in ('mp3', 'mp4'):
                stage, result = fmt, 'failure'
                dest = Path(tmp)/fmt
                dest.mkdir()
                try:
                    media = D.download(CLIP, dest/'ready', dest, ffmpeg=ffmpeg, media_format=fmt,
                                       quality='720', use_probe_cache=False, speech=speech)
                except Exception as error:
                    result = failure(error)
                    break
                result = 'save'
                saved = dest/('Apollo 11.'+fmt)
                D.save_prepared(Path(media), saved, dest)
                result = 'decode'
                if not decode(ffmpeg, saved):
                    break
            else:
                result = 'ok'
    except subprocess.TimeoutExpired:
        result = 'timeout'
    except Exception:
        if result == 'ok':
            result = 'storage'
    payload = {'stage':stage, 'result':result, 'version':__version__}
    D.atomic_text(work/'youtube.json', json.dumps(payload))
    return 0 if result == 'ok' else 1


def report(record, build):
    result = record.get('result')
    version = record.get('version')
    label = str(version) if re.fullmatch(r'[0-9]{4}\.[0-9]{1,2}\.[0-9]{1,2}(?:\.[0-9]+)?', str(version)) else '—'
    state = record.get('stage')
    if result == 'ok' and state == 'mp4':
        title = 'YouTube funciona en MP3 i MP4'
        message = 'Apollo 11 (56 s)'
    else:
        title = 'Prova de YouTube'
        step = {'mp3':'MP3', 'mp4':'MP3 correcte. Ha fallat l’MP4.', 'motor':'Motor'}.get(state,'')
        message = (step+'\n' if step else '') + MESSAGES.get(result, MESSAGES['failure'])
    return title, f'{message}\n\n{build}\nMotor {label}'


class Check:
    """A single disposable worker per app, polled by the existing UI loop."""
    def __init__(self, root):
        self.root = root
        self.job = self.work = None
        self.deadline = 0

    @property
    def busy(self):
        return self.job is not None

    def start(self):
        import core
        if self.busy:
            return False
        self.work = Path(tempfile.mkdtemp(prefix='ElBaixador-YouTube-'))
        try:
            self.job = subprocess.Popen(
                core._worker_cmd(self.root,'youtube-check','nasa',str(self.work),str(self.work)),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **core._popen_kwargs())
        except OSError:
            self.cancel()
            raise
        self.deadline = time.monotonic()+180
        return True

    def cancel(self):
        import core
        core.stop_process(self.job, self.work)
        self.job = self.work = None

    def poll(self):
        if not self.busy:
            return None
        code = self.job.poll()
        if code is None and time.monotonic() < self.deadline:
            return None
        try:
            if code is None:
                return {'result':'timeout'}
            path = self.work/'youtube.json'
            if path.stat().st_size <= 1024:
                data = json.loads(path.read_text(encoding='utf-8'))
                if (isinstance(data, dict) and all(isinstance(v,str) for v in data.values())
                        and (code == 0) == (data.get('result') == 'ok')):
                    return data
        except (OSError, ValueError):
            pass
        finally:
            self.cancel()
        return {'result':'failure'}
