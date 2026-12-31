"""Prepare media in a private work folder, then save only on explicit user action."""
from __future__ import annotations
import argparse
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
from weakref import WeakSet

from platforms import MediaLinkError, instagram_item, instagram_share, media_url, platform_index, probe_key

ROOT = Path(__file__).resolve().parent
LAST_PROGRESS = 0.0
NETWORK_INFO = "Transport estàndard"


def _windows_sharing_error(error):
    return getattr(error, 'winerror', None) in (5, 32, 33)


def _replace_control(temp, path):
    # A concurrent Windows reader can briefly deny deletion/rename.
    for delay in (.006, .012, .025, .05, .1, .2, None):
        try:
            os.replace(temp, path)
            return
        except OSError as exc:
            if delay is None or not _windows_sharing_error(exc):
                raise
            time.sleep(delay)


def atomic_text(path: Path, text: str) -> None:
    temp = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.writing')
    try:
        temp.write_text(text, encoding='utf-8', newline='\n')
        _replace_control(temp, path)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _display_text(file, content):
    # Missing a status tick must not kill FFmpeg or turn a completed save
    # into an error. The result, media and source files stay mandatory.
    try:
        atomic_text(file, content)
    except OSError as exc:
        if not _windows_sharing_error(exc):
            raise


def clean_line(text: str) -> str:
    return ' '.join(str(text).replace('\x00', '').split())


def status(work: Path, text: str) -> None:
    _display_text(work / 'status.txt', clean_line(text)[:500])


def set_progress(work: Path | None, percent: float, stage: str, detail: str = '', indeterminate: bool = False) -> None:
    if not work:
        return
    pct = max(0, min(100, int(round(percent))))
    payload = {
        'percent': pct,
        'stage': clean_line(stage)[:120],
        'detail': clean_line(detail)[:80],
        'indeterminate': bool(indeterminate),
    }
    _display_text(work / 'progress.json', json.dumps(payload, ensure_ascii=False))
    status(work, f'{payload["stage"]} {pct}%' if not indeterminate else payload['stage'])


VIDEO_QUALITIES = ('best', '4320', '2160', '1440', '1080', '720', '480', '360')
STANDARD_HEIGHTS = (4320, 2160, 1440, 1080, 720, 480, 360)


def normalize_media_format(fmt: str | None) -> str:
    return 'mp4' if str(fmt or '').lower() == 'mp4' else 'mp3'


def normalize_quality(quality: str | None) -> str:
    q = str(quality or 'best').lower().removesuffix('p')
    return q if q in VIDEO_QUALITIES else 'best'


def mp4_format_selector(quality: str, social: bool = False) -> str:
    q = normalize_quality(quality)
    # Rank combined and separate video tracks together. yt-dlp only adds
    # bestaudio if the chosen video has no audio of its own. Also accept
    # standalone video when the source genuinely has no sound.
    caps = [] if q == 'best' else [f'[height<={q}][aspect_ratio>=1]',
                                   f'[width<={q}][aspect_ratio<1]', f'[height<={q}]']
    return '/'.join(f'{kind}{cap}{pair}' for cap in (*caps, '')
                    for kind, pair in (('bestvideo*','+bestaudio'), ('best',''), ('bestvideo','')))


def mp4_format_sort(quality: str) -> list[str]:
    """Prioritize requested resolution first, then direct HTTPS streams for 16-thread parallel download."""
    q = normalize_quality(quality)
    if q == 'best':
        return ['res', 'proto:https', 'ext:mp4:m4a', 'vcodec:avc', 'vcodec:vp9']
    height = int(q)
    if height > 1080:
        return [f'res:{height}', 'proto:https', 'ext:mp4:m4a', 'vcodec:vp9', 'acodec:mp4a']
    return [f'res:{height}', 'proto:https', 'ext:mp4:m4a', 'vcodec:avc', 'acodec:mp4a']


def extract_available_qualities(formats: list[dict] | None) -> list[int]:
    """Return sorted descending standard video resolutions available in yt-dlp formats."""
    found: set[int] = set()
    for fmt in formats or ():
        if not isinstance(fmt, dict):
            continue
        if fmt.get('vcodec') in (None, 'none'):
            continue
        tier = None
        note = str(fmt.get('format_note') or '')
        m = re.match(r'^(\d{3,4})p', note)
        if m:
            raw = int(m.group(1))
        else:
            h = fmt.get('height')
            w = fmt.get('width')
            if not isinstance(h, int) or h < 144:
                continue
            raw = min(w, h) if isinstance(w, int) and h > w else h
        for std in STANDARD_HEIGHTS:
            if abs(raw - std) <= max(40, int(std * 0.12)):
                tier = std
                break
        if tier is not None:
            found.add(tier)
    return sorted(found, reverse=True)


def ytdlp_cache_dir() -> str:
    if __import__('sys').platform == 'darwin':
        base = Path.home() / 'Library/Caches/AudioMp3/yt-dlp'
    else:
        base = Path(tempfile.gettempdir()) / 'AudioMp3-ytdlp-cache'
    try:
        base.mkdir(parents=True, exist_ok=True)
        return str(base)
    except OSError:
        return str(Path(tempfile.gettempdir()) / 'AudioMp3-ytdlp-cache')


# Public URLs are scoped to one active link. No shared temporary cache.
PROBE_CACHE_PATH: Path | None = None
PROBE_CACHE_TTL = 600.0


def save_probe_cache(url: str, info: dict | None) -> None:
    if not PROBE_CACHE_PATH or not info or not isinstance(info.get('formats'), list):
        return
    try:
        url = probe_key(url)
    except MediaLinkError:
        return
    slim_formats = []
    for f in info['formats']:
        if not isinstance(f, dict) or not f.get('url') or f.get('has_drm'):
            continue
        headers = f.get('http_headers') or {}
        if any(name.lower() in ('authorization','proxy-authorization','cookie') for name in headers):
            continue
        slim_formats.append({
            'format_id': f.get('format_id'),
            'url': f.get('url'),
            'ext': f.get('ext'),
            'vcodec': f.get('vcodec'),
            'acodec': f.get('acodec'),
            'width': f.get('width'),
            'height': f.get('height'),
            'fps': f.get('fps'),
            'tbr': f.get('tbr'),
            'abr': f.get('abr'),
            'filesize': f.get('filesize'),
            'protocol': f.get('protocol'),
            'http_headers': {k:v for k,v in headers.items()
                             if k.lower() in ('user-agent','accept','referer','origin','accept-language')},
            'format_note': f.get('format_note'),
        })
    now = time.time()
    entries = {}
    try:
        if PROBE_CACHE_PATH.is_file():
            old = json.loads(PROBE_CACHE_PATH.read_text(encoding='utf-8'))
            if isinstance(old, dict) and isinstance(old.get('entries'), dict):
                entries = {
                    k: v for k, v in old['entries'].items()
                    if isinstance(v, dict) and now - float(v.get('ts') or 0) <= PROBE_CACHE_TTL
                }
    except (OSError, ValueError, TypeError):
        entries = {}
    entries[url] = {
        'ts': now,
        'url': url,
        'title': clean_line(info.get('title') or ''),
        'duration': info.get('duration') or 0,
        'formats': slim_formats,
    }
    # Keep LRU of last 10 URLs
    if len(entries) > 10:
        ordered = sorted(entries.items(), key=lambda kv: float(kv[1].get('ts') or 0), reverse=True)[:10]
        entries = dict(ordered)
    try:
        atomic_text(PROBE_CACHE_PATH, json.dumps({'entries': entries}, ensure_ascii=False))
        PROBE_CACHE_PATH.chmod(0o600)
    except OSError:
        pass


def forget_failed_probe(url, failed=None):
    """Drop a denied URL, or just a broken selection if it has not been refreshed."""
    if not PROBE_CACHE_PATH:
        return
    try:
        url = probe_key(url)
        stored = json.loads(PROBE_CACHE_PATH.read_text(encoding='utf-8'))
        entries = stored.get('entries', {})
        if not entries and stored.get('url') == url:
            entries = {url:stored}
        entry = entries.get(url)
        if not isinstance(entry, dict) or (failed is not None and not any(
                isinstance(f, dict) and f.get('url') in failed for f in entry.get('formats', ()))):
            return
        del entries[url]
        atomic_text(PROBE_CACHE_PATH, json.dumps({'entries':entries}, ensure_ascii=False))
        PROBE_CACHE_PATH.chmod(0o600)
    except (OSError, ValueError, AttributeError, TypeError):
        pass  # The cache is optional. Still exclude the failed streams in memory.


def load_probe_cache(url: str, quality: str = 'best', media_format: str = 'mp4', *, entry=None) -> dict | None:
    """Choose from the current worker's verified public formats or an explicit library cache."""
    try:
        data = entry
        if data is None:
            if not PROBE_CACHE_PATH or not PROBE_CACHE_PATH.is_file():
                return None
            url = probe_key(url)
            raw = json.loads(PROBE_CACHE_PATH.read_text(encoding='utf-8'))
            data = (raw.get('entries') or {}).get(url) if isinstance(raw.get('entries'), dict) else (raw if raw.get('url') == url else None)
            if not isinstance(data, dict) or time.time() - float(data.get('ts') or 0) > PROBE_CACHE_TTL:
                return None
        formats = data.get('formats') or []
    except (OSError, ValueError, TypeError):
        return None

    def is_direct(f: dict) -> bool:
        return (
            f.get('protocol') in ('http', 'https')
            and str(f.get('url') or '').startswith('https://')
            and int(f.get('filesize') or 0) > 0
        )

    audios = [
        f for f in formats
        if is_direct(f) and f.get('vcodec') in (None, 'none') and f.get('acodec') not in (None, 'none')
    ]
    if not audios:
        return None

    def audio_rank(f: dict) -> tuple:
        ac = str(f.get('acodec') or '').lower()
        is_m4a = 1 if f.get('ext') == 'm4a' or ac.startswith('mp4a') else 0
        return (is_m4a, float(f.get('abr') or f.get('tbr') or 0))

    best_a = max(audios, key=audio_rank)
    if normalize_media_format(media_format) == 'mp3':
        return {
            'title': data.get('title') or 'Àudio',
            'duration': data.get('duration') or 0,
            'audio_format': best_a,
        }

    q = normalize_quality(quality)
    max_h = None if q == 'best' else int(q)

    def height_of(f: dict) -> int:
        h = f.get('height') or 0
        w = f.get('width') or 0
        return min(w, h) if (w and h > w) else h

    videos = [
        f for f in formats
        if is_direct(f) and f.get('vcodec') not in (None, 'none')
        and (max_h is None or height_of(f) <= max_h)
    ]
    if not videos:
        return None

    def video_rank(f: dict) -> tuple:
        vc = str(f.get('vcodec') or '').lower()
        h = height_of(f)
        is_avc = 1 if vc.startswith(('avc', 'h264')) else 0
        is_vp9 = 1 if vc.startswith('vp') else 0
        is_mp4 = 1 if f.get('ext') == 'mp4' else 0
        codec_pref = (is_avc, is_mp4, is_vp9) if h <= 1080 else (is_avc, is_vp9, is_mp4)
        return (h, *codec_pref, float(f.get('fps') or 0), float(f.get('tbr') or 0))

    best_v = max(videos, key=video_rank)
    return {
        'title': data.get('title') or 'Vídeo',
        'duration': data.get('duration') or 0,
        'requested_formats': [best_v, best_a],
    }


def estimate_quality_seconds(height: int, duration: float, size_bytes: int, fps: float, vcodec: str | None) -> tuple[int, bool]:
    """Estimate total seconds (download + mux/convert) for a given YouTube quality tier."""
    dur = max(0.0, float(duration or 0.0))
    size_mb = max(0.5, (size_bytes or 0) / (1024 * 1024))
    # Conservative average home broadband (~18 MB/s) + connection/mux overhead
    dl_sec = max(2.0, size_mb / 18.0)
    needs_convert = not is_quicktime_video_codec(vcodec)
    if not needs_convert:
        conv_sec = max(1.0, size_mb / 250.0)
    else:
        hi_fps = float(fps or 30) >= 48
        if height >= 4320:
            factor = 1.4 if hi_fps else 0.9
        elif height >= 2160:
            factor = 0.55 if hi_fps else 0.30
        elif height >= 1440:
            factor = 0.30 if hi_fps else 0.18
        else:
            factor = 0.16 if hi_fps else 0.10
        conv_sec = max(3.0, dur * factor)
    return max(2, int(round(dl_sec + conv_sec))), needs_convert


def extract_quality_details(info: dict | None) -> list[dict]:
    """Return sorted descending quality tiers with realistic time and size estimates."""
    formats = (info or {}).get('formats') or []
    duration = float((info or {}).get('duration') or 0.0)
    audio_bytes = 0
    for f in formats:
        if isinstance(f, dict) and f.get('vcodec') in (None, 'none') and f.get('acodec') not in (None, 'none'):
            ab = int(f.get('filesize') or f.get('filesize_approx') or 0)
            if ab > audio_bytes:
                audio_bytes = ab
    if not audio_bytes and duration > 0:
        audio_bytes = int(duration * 16_000)

    by_tier: dict[int, list[dict]] = {}
    for fmt in formats:
        if not isinstance(fmt, dict) or fmt.get('vcodec') in (None, 'none'):
            continue
        note = str(fmt.get('format_note') or '')
        m = re.match(r'^(\d{3,4})p', note)
        if m:
            raw = int(m.group(1))
        else:
            h = fmt.get('height')
            w = fmt.get('width')
            if not isinstance(h, int) or h < 144:
                continue
            raw = min(w, h) if isinstance(w, int) and h > w else h
        tier = None
        for std in STANDARD_HEIGHTS:
            if abs(raw - std) <= max(40, int(std * 0.12)):
                tier = std
                break
        if tier is not None:
            by_tier.setdefault(tier, []).append(fmt)

    details: list[dict] = []
    for tier in sorted(by_tier.keys(), reverse=True):
        candidates = by_tier[tier]
        def pref(f: dict) -> tuple:
            vc = str(f.get('vcodec') or '').lower()
            is_avc = 1 if vc.startswith(('avc', 'h264')) else 0
            is_vp9 = 1 if vc.startswith('vp') else 0
            is_https = 1 if f.get('protocol') in ('http', 'https') else 0
            codec_rank = (is_avc, is_https, is_vp9) if tier <= 1080 else (is_avc, is_vp9, is_https)
            return (*codec_rank, float(f.get('fps') or 0), float(f.get('tbr') or 0))
        chosen = max(candidates, key=pref)
        vbytes = int(chosen.get('filesize') or chosen.get('filesize_approx') or 0)
        if not vbytes and duration > 0 and chosen.get('tbr'):
            vbytes = int(float(chosen['tbr']) * 125.0 * duration)
        total_bytes = vbytes + audio_bytes
        seconds, needs_convert = estimate_quality_seconds(
            tier, duration, total_bytes, float(chosen.get('fps') or 30), chosen.get('vcodec')
        )
        details.append({
            'height': tier,
            'seconds': seconds,
            'sizeMb': round(total_bytes / (1024 * 1024), 1) if total_bytes > 0 else 0,
            'needsConvert': needs_convert,
        })
    return details


def probe_qualities(url: str, work: Path, qjs: Path | None = None) -> Path:
    """Fast metadata-only probe to detect available video qualities and estimated download times."""
    from yt_dlp import YoutubeDL
    source_url = url
    url = media_url(url)
    opts = options(work, url, qjs, media_format='mp4')
    opts['skip_download'] = True
    opts['socket_timeout'] = 12
    opts['retries'] = 1
    opts['extractor_retries'] = 1
    opts.pop('progress_hooks', None)
    opts.pop('match_filter', None)
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if info and 'entries' in info:
            info = next((e for e in info['entries'] if e), None)
    if platform_index(url) == 0:
        import youtube_formats
        youtube_formats.store(work, url, info)
        if os.name != 'nt':
            save_probe_cache(url, info)
    details = extract_quality_details(info)
    qualities = [d['height'] for d in details]
    payload = {
        'url': source_url,
        'title': clean_line((info or {}).get('title') or ''),
        'qualities': qualities,
        'qualityDetails': details,
    }
    out = work / 'probe.json'
    atomic_text(out, json.dumps(payload, ensure_ascii=False))
    atomic_text(work / 'result.txt', 'OK\n' + str(out))
    return out


def _share_response(url):
    """Read only the public page headers. No browser session or automatic redirects."""
    headers = {'Accept': 'text/html', 'Accept-Encoding': 'identity', 'User-Agent': 'ElBaixador/4.9'}
    if os.name == 'nt':
        from WindowsNetwork import get_api
        stream, response, code = get_api().open(url, 'GET', headers, b'', 10)
        stream.close()
        return code, response
    from urllib.error import HTTPError
    from urllib.request import build_opener, HTTPRedirectHandler, Request

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    try:
        response = build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=10)
    except HTTPError as error:
        response = error
    with response:
        return response.code, response.headers


def _download_url(url):
    """Resolve on the worker only. Accept an explicit same-site post, never infer an ID from a token."""
    page = instagram_share(url)
    if not page:
        return media_url(url)
    configure_windows_network()
    seen = set()
    limit = 'Obre la publicació d’Instagram i copia l’enllaç amb /p/ o /reel/.'
    login = 'Obre l’enllaç amb un compte que pugui veure la publicació i copia’n l’adreça directa d’Instagram.'
    for _ in range(3):
        if page in seen:
            break
        seen.add(page)
        code, response = _share_response(page)
        if code == 401:
            # A public share link cannot be resolved with a saved account.
            # Do not loop through sign-in, which is only used on verified direct pages.
            raise MediaLinkError(login)
        if code >= 400:
            raise MediaLinkError(friendly_error(f'HTTP {code}'))
        locations = response.get_all('Location', [])
        if code not in (301, 302, 303, 307, 308) or len(locations) != 1:
            break
        target = locations[0]
        if not target or len(target) > 4096 or re.search(r'[\\\x00-\x20\x7f]', target):
            break
        try:
            target = urllib.parse.urljoin(page, target)
            if platform_index(target) != 2:
                break
            page = instagram_share(target)
            if page:
                continue
            parsed = urllib.parse.urlsplit(target)
            if parsed.path.startswith(('/accounts/login', '/challenge/', '/checkpoint/')):
                raise MediaLinkError(login)
            if parsed.path.startswith('/stories/'):
                break
            return media_url(target)
        except MediaLinkError:
            raise
        except ValueError:
            break
    raise MediaLinkError(limit)


def validate_url(url: str) -> str:
    index = platform_index(url)
    if index is None:
        raise ValueError('Enganxa un enllaç HTTPS d’una plataforma compatible.')
    if index == 3:
        import SpotifyMatch
        SpotifyMatch.track_id(url)
        return 'spotify'
    if index == 2 and instagram_share(url):
        return 'share'
    media_url(url)
    return 'media'


def configure_windows_network() -> None:
    global NETWORK_INFO
    if __import__('sys').platform == 'darwin':
        import truststore
        truststore.inject_into_ssl()
        NETWORK_INFO = 'Connexió del Mac'
        return
    if os.name != 'nt':
        return
    import sys
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import WindowsNetwork  # Registers the transport before YoutubeDL builds its director.
    NETWORK_INFO = WindowsNetwork.diagnostic()


class SignInRequired(ValueError):
    pass


def instagram_session(work: Path, url: str) -> tuple[str, str] | None:
    host = (urllib.parse.urlsplit(url).hostname or '').lower()
    if host != 'instagram.com' and not host.endswith('.instagram.com'):
        return None
    session = None
    if os.name == 'nt' or __import__('sys').platform == 'darwin':
        import sys
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import BrowserLogin
        from session_state import connected
        if connected():
            set_progress(work, 4, 'Llegint la sessió d’Instagram…', indeterminate=True)
            try:
                session = BrowserLogin.session_cookiefile(work)
            finally:
                set_progress(work, 4, 'Connectant…', indeterminate=True)
    if urllib.parse.urlsplit(url).path.startswith('/stories/') and (not session or not BrowserLogin.has_browser_session()):
        raise SignInRequired('Per obtenir aquesta història, inicia sessió a Instagram amb un compte que la pugui veure.')
    return session


def options(work: Path, url: str, qjs: Path | None = None, media_format: str = 'mp3') -> dict:
    configure_windows_network()
    session = instagram_session(work, url)
    is_video = normalize_media_format(media_format) == 'mp4'
    from yt_dlp import YoutubeDL
    class Logger:
        def debug(self, message):
            pass
        def warning(self, message):
            if 'login' in message.lower() or 'sign in' in message.lower():
                status(work, 'El servei requereix accés al contingut.')
        def error(self, message):
            pass
    def progress(data):
        global LAST_PROGRESS
        now = time.monotonic()
        if now - LAST_PROGRESS < .3 and data['status'] != 'finished':
            return
        LAST_PROGRESS = now
        if data['status'] == 'finished':
            set_progress(work, 82 if not is_video else 88, 'Finalitzant…')
        elif data['status'] == 'downloading':
            total = data.get('total_bytes') or data.get('total_bytes_estimate')
            speed = data.get('speed')
            speed_txt = f'{speed / (1024 * 1024):.1f} MB/s' if speed and speed > 0 else ''
            if total:
                ratio = min(1.0, max(0.0, data.get('downloaded_bytes', 0) / total))
                pct = 6 + ratio * (76 if not is_video else 82)
                set_progress(work, pct, 'Descarregant…', speed_txt)
            else:
                set_progress(work, 15, 'Descarregant…', speed_txt, indeterminate=True)
    opts = {
        'quiet': True, 'no_warnings': True, 'logger': Logger(),
        'allowed_extractors': ['default', '-generic'],
        'noplaylist': True, 'playlist_items': '1', 'skip_download': False,
        'format': 'bestaudio/best', 'windowsfilenames': True,
        'outtmpl': str(work / 'media' / 'source.%(ext)s'),
        'socket_timeout': 20, 'retries': 3, 'fragment_retries': 3, 'extractor_retries': 3,
        'concurrent_fragment_downloads': 16,
        'cachedir': ytdlp_cache_dir(), 'progress_hooks': [progress], 'compat_opts': set(),
        'js_runtimes': {'quickjs': {'path': str(qjs or ROOT.parent / 'bin' / ('qjs.exe' if os.name == 'nt' else 'qjs'))}},
        'overwrites': False, 'geo_bypass': False,
        'match_filter': lambda info, incomplete=False: 'Aquest directe encara no s’ha acabat. Torna-ho a provar quan el vídeo estigui publicat.' if info.get('is_live') or info.get('live_status') in ('is_live', 'is_upcoming') else None,
    }
    if is_video:
        opts['merge_output_format'] = 'mp4'
    if session:
        cookie, agent = session
        opts['cookiefile'] = cookie
        if agent:
            opts['http_headers'] = {'User-Agent': agent}
    return opts


def publish(source: Path, output: Path, title: str, work: Path, ext: str = '.mp3') -> Path:
    if not source.stat().st_size:
        raise ValueError('L’arxiu preparat és buit. Torna’l a preparar.')
    output.mkdir(parents=True, exist_ok=True)
    default_name = 'Vídeo' if ext == '.mp4' else 'Àudio'
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', title).strip(' .') or default_name
    directory_units = len(str(output.absolute()).encode('utf-16-le')) // 2
    name_budget = min(120, 235 - directory_units - 16)
    if name_budget < 8:
        raise ValueError('La carpeta temporal és massa llarga per al convertidor. Tria una ubicació més curta.')
    stem = stem.encode('utf-16-le')[:name_budget * 2].decode('utf-16-le', errors='ignore').rstrip(' .') or default_name
    if stem.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:
        stem = '_' + stem
    fd, part = tempfile.mkstemp(prefix='.audio-mp3-', suffix='.partial', dir=output)
    os.close(fd)
    partial = Path(part)
    try:
        atomic_text(work / 'partial.txt', str(partial))
        for number in range(1, 10001):
            target = output / (stem + (f' ({number})' if number > 1 else '') + ext)
            if os.name != 'nt':
                try:
                    os.link(source, target)
                    return target
                except FileExistsError:
                    continue
                except OSError:
                    break
            break
        from core import copy_media, place_new_file
        copy_media(source, partial, clone=False)
        for number in range(1, 10001):
            target = output / (stem + (f' ({number})' if number > 1 else '') + ext)
            try:
                place_new_file(partial, target)
                return target
            except FileExistsError:
                continue
        raise ValueError('Hi ha massa arxius amb el mateix nom a la carpeta de destinació.')
    finally:
        partial.unlink(missing_ok=True)
        (work / 'partial.txt').unlink(missing_ok=True)


class MediaConversionError(ValueError):
    def __init__(self, user_message: str, detail: str, kind: str = 'conversion', *, track=None):
        super().__init__(detail)
        self.user_message = user_message
        self.kind = kind
        self.track = track or {'no_audio': 'audio', 'no_video': 'video'}.get(kind)


class UnexpectedMediaResponse(ValueError):
    """Stop before conversion. Never include the page, its URL or raw headers."""
    def __init__(self, kind, context='', size=None):
        label = f'{context} ' if context else ''
        amount = f' ({size} bytes)' if size is not None else ''
        super().__init__(f'{label}Resposta {kind}{amount}. Conversió aturada abans de processar el fitxer.')
        if kind == 'HTML':
            reason = 'ha retornat una pàgina web.'
        elif kind == 'buida':
            reason = 'no ha enviat cap dada.'
        else:
            reason = 'no ha enviat cap arxiu d’àudio o vídeo.'
        self.user_message = f'{label or "El servei "}{reason} Revisa l’enllaç.'


def check_media_file(media: Path, context=''):
    with media.open('rb') as source:
        check_media_prefix(source.read(4096), context, media.stat().st_size)


def response_kind(headers):
    mime = headers.get('Content-Type', '').partition(';')[0].strip().lower()
    return {'text/html': 'HTML', 'application/xhtml+xml': 'HTML', 'application/json': 'JSON',
            'application/problem+json': 'JSON', 'application/xml': 'XML', 'text/xml': 'XML'}.get(mime)


def body_kind(prefix: bytes):
    if prefix.startswith((b'\xff\xfe', b'\xfe\xff')):
        prefix = prefix.decode('utf-16', 'ignore').encode()
    prefix = prefix.strip().removeprefix(b'\xef\xbb\xbf').lstrip().lower()
    if not prefix:
        return 'buida'
    if prefix.startswith((b'<?xml', b'<error', b'<errors')):
        return 'XML'
    if re.match(rb'<(?:[a-z]|!|\?)', prefix):
        return 'HTML'
    if re.match(rb'(?:\{\s*["}]|\[\s*["{\]])', prefix):
        return 'JSON'
    return None


def check_media_prefix(prefix: bytes, context, size):
    kind = body_kind(prefix)
    if kind:
        raise UnexpectedMediaResponse(kind, context, size)


@contextmanager
def protect_media_download(ydl, context, remember=None):
    # Check every downloaded track before yt-dlp invokes its own merger.
    # Restrict early MIME checks to known media endpoints. Extractors also
    # legitimately read HTML/JSON pages and API responses via this client.
    original = ydl.urlopen
    responses = WeakSet()

    def open_media(request, *args, **kwargs):
        response = original(request, *args, **kwargs)
        url = request if isinstance(request, str) else request.url
        endpoints = [urllib.parse.urlsplit(value) for value in (url, response.url) if isinstance(value, str)]
        def is_media(p):
            host, path = p.hostname or '', p.path.lower()
            return (host.endswith('.twimg.com')
                    or (host.endswith(('.cdninstagram.com', '.fbcdn.net', '.tiktokcdn.com',
                                       '.tiktokcdn-eu.com', '.tiktokcdn-us.com', '.googlevideo.com'))
                        and (path.endswith(('.m3u8', '.mp4', '.m4a', '.webm', '.ts'))
                             or path.startswith(('/video/', '/videoplayback')))))
        if not any(is_media(p) for p in endpoints):
            return response
        responses.add(response)
        mime = response.headers.get('Content-Type', '').partition(';')[0].strip().lower()
        kind = response_kind(response.headers)
        length = response.headers.get('Content-Length', '')
        size = length if re.fullmatch(r'[0-9]{1,18}', length) else None
        if kind:
            response.close()
            raise UnexpectedMediaResponse(kind, context, size)
        if any(p.path.lower().endswith('.m3u8') for p in endpoints) or 'mpegurl' in mime:
            # HLS manifests do not reach the download-complete hook. Inspect
            # their first bytes without consuming them or changing read sizes.
            read = response.read
            prefix = bytearray()

            def read_playlist(*args, **kwargs):
                block = read(*args, **kwargs)
                if block and len(prefix) < 4096:
                    prefix.extend(block[:4096-len(prefix)])
                    if prefix.strip():
                        check_media_prefix(bytes(prefix), context, size)
                amount = args[0] if args else kwargs.get('amt')
                if not prefix.strip() and (amount in (None, -1) or not block and amount != 0):
                    raise UnexpectedMediaResponse('buida', context, size)
                return block

            response.read = read_playlist
        return response

    rejected = {}

    def before_merge(data):
        if data.get('status') == 'finished' and data.get('filename'):
            try:
                validate_mp4(Path(data['filename']), context)
                if remember:
                    remember(data.get('info_dict') or {}, Path(data['filename']))
            except MediaConversionError as error:
                # The hook runs before extract_info returns. Keep the failed
                # selection local to the job so the normal retry can exclude it.
                if error.kind == 'incomplete':
                    rejected['info'] = data.get('info_dict')
                raise

    ydl.urlopen = open_media
    ydl.add_progress_hook(before_merge)
    try:
        yield rejected
    finally:
        ydl.urlopen = original
        # A progress hook can abort yt-dlp before the last HTTP stream is released.
        for response in list(responses):
            response.close()


def validate_mp4(media: Path, context='') -> None:
    check_media_file(media, context)
    size = media.stat().st_size
    with media.open('rb') as source:
        first = source.read(8)
        if len(first) < 8 or first[4:8] not in (b'ftyp', b'styp', b'moof'):
            return  # Other valid containers are inspected by FFmpeg.
        offset, has_moov = 0, False
        while offset + 8 <= size:
            source.seek(offset)
            header = source.read(8)
            length, kind = int.from_bytes(header[:4], 'big'), header[4:8]
            minimum = 8
            if length == 1:
                extended = source.read(8)
                if len(extended) != 8:
                    break
                length, minimum = int.from_bytes(extended, 'big'), 16
            elif length == 0:
                length = size - offset
            if length < minimum or offset + length > size:
                raise MediaConversionError('El vídeo ha arribat incomplet. Torna-ho a provar.', f'MP4 incomplet: {size} bytes; bloc {kind.decode("ascii", "replace")} fora del fitxer.', 'incomplete')
            if kind == b'moov':
                has_moov = True
            offset += length
        if not has_moov:
            raise MediaConversionError('El vídeo ha arribat incomplet. Torna-ho a provar.', f'MP4 sense informació de lectura (moov): {size} bytes.', 'incomplete')


# A post may have a valid AAC track containing nothing but zeros. Measure
# every channel in the existing encode, including very quiet speech and
# the last frame. Do not remove silence or normalize the recording.
MP3_METER = 'astats=measure_perchannel=none:measure_overall=Peak_level+Number_of_samples'
# FFmpeg may otherwise return success for a header-only file or a stream
# that ended partway through decoding. Digital silence still has samples.
REQUIRE_MEDIA = ('-xerror', '-abort_on', 'empty_output_stream')


def incomplete_input(log: str) -> bool:
    # The MOV demuxer can report a partial file and still return exit code
    # zero when only audio is mapped. Ignore descriptive tags and titles.
    return bool(re.search(r'^(?:\[[^\]\r\n]+\] )?\[(?:error|fatal|panic)\] '
                          r'[^\r\n]*\b(?:partial file|corrupt input packet)\b', log, re.I | re.M))


def require_complete_input(log):
    if incomplete_input(log):
        raise MediaConversionError('L’arxiu ha arribat incomplet. Torna-ho a provar.',
                                   'FFmpeg ha detectat dades incompletes.', 'incomplete')


def digital_silence(log: str) -> bool:
    # A format change may reset the filter. Every measured section must
    # contain samples and have a peak of exactly zero.
    prefix = r'^\[Parsed_astats_\d+ @ [^\]]+\] (?:\[info\] )?'
    peaks = re.findall(prefix + r'Peak level dB: (\S+)', log, re.M)
    counts = re.findall(prefix + r'Number of samples: (\d+)(?:\.\d+)?\s*$', log, re.M)
    return bool(peaks) and len(peaks) == len(counts) and all(v == '-inf' for v in peaks) and all(int(v) > 0 for v in counts)


def note_mp3_level(work, log):
    if work is not None:
        flag = work / 'silent-mp3'
        try:
            if digital_silence(log):
                flag.touch()
            else:
                flag.unlink(missing_ok=True)
        except OSError:
            pass  # The hint is optional. Do not lose an otherwise valid export.


@contextmanager
def _new_output(path):
    """Discard a partial worker output. Never remove an existing file on failure."""
    try:
        # Reserve the path first, so an existing output or symlink is never used.
        with path.open('xb'):
            pass
    except FileExistsError:
        raise MediaConversionError('El fitxer de sortida ja existeix.',
                                   'No s’ha sobreescrit el fitxer.', 'output') from None
    try:
        yield
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def convert_media(media: Path, converted: Path, ffmpeg: Path, metadata: dict | None = None, *, work: Path | None = None, duration: float = 0.0, pct_start: float = 65.0, pct_end: float = 98.0) -> None:
    command = [str(ffmpeg), '-hide_banner', '-loglevel', 'level+info', '-nostats', '-nostdin', '-y',
               *REQUIRE_MEDIA, '-protocol_whitelist', 'file', '-i', str(media), '-map', '0:a:0', '-vn',
               '-ac', '2', '-af', MP3_METER, '-c:a', 'libmp3lame', '-b:a', '320k']
    if metadata:
        for key in ('title', 'artist', 'comment'):
            if metadata.get(key):
                command += ['-metadata', key + '=' + clean_line(metadata[key])]
        command += ['-id3v2_version', '3']
    command.append(str(converted))
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    with _new_output(converted):
        returncode, detail = run_ffmpeg_with_progress(command, work, duration, 'Convertint a MP3…', flags,
                                                     pct_start=pct_start, pct_end=pct_end)
        require_complete_input(detail)
        if not returncode:
            note_mp3_level(work, detail)
            return
        converted.unlink(missing_ok=True)
    # FFmpeg info lines can contain private metadata. Keep only errors.
    detail = '\n'.join(line for line in detail.splitlines()
                       if re.match(r'^(?:\[[^\]]+\] )?\[(?:error|fatal|panic)\] ', line))
    detail = detail.replace(str(media), '[vídeo temporal]').replace(str(converted), '[àudio temporal]')[-1500:]
    lower = detail.lower()
    if 'matches no streams' in lower or 'does not contain any stream' in lower:
        message, kind = 'L’arxiu de vídeo descarregat no conté cap pista d’àudio.', 'no_audio'
    elif any(word in lower for word in ('permission denied', 'no space left', 'access is denied', 'error opening output')):
        message, kind = 'No s’ha pogut escriure l’àudio convertit.', 'output'
    elif any(word in lower for word in ('no such file', 'error opening input', 'could not open')):
        message, kind = 'No s’ha pogut obrir o llegir l’arxiu.', 'input'
    else:
        # "Nothing was written" also follows a decoder failure at the first
        # packet. Only a missing input mapping proves a video has no audio.
        message, kind = 'No s’ha pogut llegir la pista d’àudio.', 'conversion'
    raise MediaConversionError(message, f'FFmpeg (codi {returncode}): {detail or "sense detall addicional"}', kind)


def is_quicktime_video_codec(vcodec: str | None) -> bool:
    if not vcodec:
        return False
    v = vcodec.lower()
    return v.startswith(('avc', 'h264', 'hvc1', 'hev1', 'hevc', 'h265'))


def detect_codecs(media: Path, ffmpeg: Path) -> tuple[str | None, str | None]:
    """Inspect real (video_codec, audio_codec) of a local file in a single ffmpeg -i call."""
    try:
        res = subprocess.run(
            [str(ffmpeg), '-hide_banner', '-protocol_whitelist', 'file', '-i', str(media)],
            capture_output=True, text=True, errors='replace', timeout=10,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        stderr = res.stderr or ''
        vm = re.search(r'Stream\s+#\d+:\d+[^:]*:\s*Video:\s*([A-Za-z0-9_]+)', stderr)
        am = re.search(r'Stream\s+#\d+:\d+[^:]*:\s*Audio:\s*([A-Za-z0-9_]+)', stderr)
        return (vm.group(1).lower() if vm else None, am.group(1).lower() if am else 'none')
    except (OSError, subprocess.SubprocessError):
        return (None, None)


def is_quicktime_audio_codec(acodec: str | None) -> bool:
    if not acodec:
        return False
    a = acodec.lower()
    if a == 'none':
        return True
    return a.startswith(('mp4a', 'aac', 'alac', 'mp3'))


def run_ffmpeg_with_progress(
    cmd: list[str],
    work: Path | None,
    duration: float,
    label: str,
    flags: int,
    pct_start: float = 38.0,
    pct_end: float = 98.0,
    *,
    stall_timeout: float = 120.0,
) -> tuple[int, str]:
    """Run FFmpeg and report live percentage progress mapped onto [pct_start, pct_end] without stderr pipe deadlock."""
    if not work or not duration or duration <= 0:
        res = subprocess.run(cmd, capture_output=True, timeout=3600, creationflags=flags)
        return res.returncode, res.stderr.decode('utf-8', errors='replace').strip()
    err_path = work / 'ffmpeg.err'
    full_cmd = cmd[:-1] + ['-progress', 'pipe:1', '-nostats', cmd[-1]]
    with err_path.open('wb') as err_file:
        proc = subprocess.Popen(full_cmd, stdout=subprocess.PIPE, stderr=err_file, text=True, errors='replace', creationflags=flags)
        last_update = 0.0
        # A blocked encoder can keep writing the same progress line forever.
        # The wait() timeout only starts after the pipe closes. Watch actual
        # progress as well, including when the pipe is completely silent.
        last_us = -1
        last_move = time.monotonic()
        done = threading.Event()
        stalled = threading.Event()

        def watch():
            while not done.is_set():
                remaining = stall_timeout - (time.monotonic() - last_move)
                if remaining > 0:
                    done.wait(remaining)
                else:
                    if proc.poll() is None and not done.is_set():
                        stalled.set()
                        proc.kill()
                    return

        guard = threading.Thread(target=watch, daemon=True)
        guard.start()
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                if line.startswith('out_time_us='):
                    try:
                        us = int(line.split('=', 1)[1].strip())
                        now = time.monotonic()
                        if us > last_us:
                            last_us, last_move = us, now
                        if now - last_update >= 0.2:
                            last_update = now
                            ratio = min(0.99, max(0.0, (us / 1_000_000.0) / duration))
                            pct = pct_start + ratio * (pct_end - pct_start)
                            set_progress(work, pct, label)
                    except ValueError:
                        pass
            proc.wait(timeout=3600)
        except Exception:
            proc.kill()
            proc.wait()
            raise
        finally:
            done.set()
            guard.join()
            if proc.stdout:
                proc.stdout.close()
    try:
        err_txt = err_path.read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        err_txt = ''
    finally:
        try:
            err_path.unlink(missing_ok=True)
        except OSError as exc:
            if not _windows_sharing_error(exc):
                raise
    if stalled.is_set():
        raise MediaConversionError('La conversió s’ha aturat. Torna-ho a provar amb un altre tall o una altra qualitat.',
                                   'FFmpeg no ha avançat durant la conversió.', 'stalled')
    return proc.returncode, err_txt


def encode_aac(bitrate='192k'):
    # Both NMR and twoloop can stall on quiet mono audio followed by a
    # short transient in FFmpeg 9.1, even when encoding PCM by itself.
    return ['-c:a', 'aac', '-aac_coder', 'fast', '-b:a', bitrate]


# H.264 with 4:2:0 requires even dimensions. Avoid cropping the last row
# or stretching the picture in odd-sized captures and vertical videos.
EVEN_FRAME = 'pad=ceil(iw/2)*2:ceil(ih/2)*2:0:0'


def check_copied_tracks(path, ffmpeg, work, duration, pct_end, *, require_audio=False):
    """Stream copy never decodes packets. Read the resulting tracks before offering Save."""
    # Bound the picture decoding cost of long recordings. Check every
    # audio packet and each keyframe, including the end of the file.
    skip = [] if 0 < duration <= 30 else ['-skip_frame:v', 'nokey']
    cmd = [str(ffmpeg), '-hide_banner', '-nostdin', '-loglevel', 'level+error',
           *REQUIRE_MEDIA, '-protocol_whitelist', 'file', '-threads:v', '2',
           *skip, '-i', str(path), '-map', '0:v:0', '-map', '0:a:0' if require_audio else '0:a:0?',
           '-fps_mode:v', 'passthrough', '-f', 'null', '-']
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    try:
        code, log = run_ffmpeg_with_progress(
            cmd, work, duration, 'Comprovant el vídeo…', flags,
            pct_start=max(0, pct_end - 2), pct_end=pct_end)
        require_complete_input(log)
        if code:
            if require_audio and 'matches no streams' in log.lower() and '0:a:0' in log:
                raise MediaConversionError('Falta la pista d’àudio anunciada per al vídeo.',
                                           'Falta la pista d’àudio de l’MP4.', 'no_audio')
            # Keep useful context without storing metadata, URLs or temporary paths.
            broken = None
            if re.search(r'^\[(?:aac|mp3|alac|opus|vorbis|aist#\S+|aost#\S+) @ ', log, re.M | re.I):
                message, track, broken = 'No s’ha pogut llegir la pista d’àudio del vídeo.', 'Àudio', 'audio'
            elif re.search(r'^\[(?:h264|hevc|vp9|av1|vist#\S+|vost#\S+) @ ', log, re.M | re.I):
                message, track, broken = 'No s’ha pogut llegir la imatge del vídeo.', 'Vídeo', 'video'
            else:
                message, track = 'No s’ha pogut reproduir el vídeo o l’àudio del fitxer.', 'Vídeo o àudio'
            raise MediaConversionError(message, f'No s’ha pogut descodificar {track} de l’MP4 (codi {code}).',
                                       'decode', track=broken)
    except Exception:
        path.unlink(missing_ok=True)
        raise


def mux_video_audio_mp4(
    video: Path,
    audio: Path | None,
    converted: Path,
    ffmpeg: Path,
    *,
    vcodec_hint: str | None = None,
    acodec_hint: str | None = None,
    work: Path | None = None,
    duration: float = 0.0,
    pct_start: float = 38.0,
    pct_end: float = 98.0,
) -> None:
    with _new_output(converted):
        _mux_video_audio_mp4(video, audio, converted, ffmpeg, vcodec_hint=vcodec_hint,
                             acodec_hint=acodec_hint, work=work, duration=duration,
                             pct_start=pct_start, pct_end=pct_end)


def _mux_video_audio_mp4(video, audio, converted, ffmpeg, *, vcodec_hint, acodec_hint,
                         work, duration, pct_start, pct_end):
    """Fast stream-copy mux when QuickTime-compatible; hardware VideoToolbox H.264 encode for AV1/VP9."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    inputs = [*REQUIRE_MEDIA, '-protocol_whitelist', 'file', '-i', str(video)]
    if audio:
        inputs += ['-protocol_whitelist', 'file', '-i', str(audio)]
    maps = ['-map', '0:v:0', '-map', '1:a:0'] if audio else ['-map', '0:v:0', '-map', '0:a:0?']

    effective_vcodec = vcodec_hint
    effective_acodec = acodec_hint
    if not effective_vcodec or (audio is None and not effective_acodec):
        det_v, det_a = detect_codecs(video, ffmpeg)
        effective_vcodec = effective_vcodec or det_v
        if audio is None:
            effective_acodec = effective_acodec or det_a
    if audio is not None and not effective_acodec:
        _, det_a = detect_codecs(audio, ffmpeg)
        effective_acodec = effective_acodec or det_a
    qt_video = is_quicktime_video_codec(effective_vcodec)
    qt_audio = is_quicktime_audio_codec(effective_acodec)
    def checked():
        required = audio is not None or (acodec_hint or '').lower() not in ('', 'none', 'unknown')
        check_copied_tracks(converted, ffmpeg, work, duration, pct_end, require_audio=required)

    hevc_tag = ['-tag:v', 'hvc1'] if (effective_vcodec or '').lower().startswith(('hevc', 'h265', 'hev1', 'hvc1')) else []

    # Instant stream copy when video & audio are already QuickTime-compatible (1080p/TikTok/IG/X).
    if qt_video and qt_audio:
        copy_cmd = [
            str(ffmpeg), '-hide_banner', '-loglevel', 'level+error', '-nostdin', '-y',
            *inputs, *maps, '-c', 'copy', *hevc_tag, '-movflags', '+faststart', str(converted),
        ]
        result = subprocess.run(copy_cmd, capture_output=True, timeout=3600, creationflags=flags)
        require_complete_input(result.stderr.decode('utf-8', 'replace'))
        if not result.returncode and converted.is_file() and converted.stat().st_size > 0:
            checked()
            return
        converted.unlink(missing_ok=True)

    # If video is already QuickTime-compatible (H.264/HEVC) and only audio needs AAC, copy video without re-encoding!
    if qt_video and not qt_audio:
        audio_only_cmd = [
            str(ffmpeg), '-hide_banner', '-loglevel', 'level+error', '-nostdin', '-y',
            *inputs, *maps, '-c:v', 'copy', *hevc_tag, *encode_aac(),
            '-movflags', '+faststart', str(converted),
        ]
        acode, audio_log = run_ffmpeg_with_progress(
            audio_only_cmd, work, duration, 'Preparant el vídeo…', flags, pct_start=pct_start, pct_end=pct_end-2
        )
        require_complete_input(audio_log)
        if not acode and converted.is_file() and converted.stat().st_size > 0:
            checked()
            return
        converted.unlink(missing_ok=True)

    # Convert 4K/2K VP9/AV1 to QuickTime-native H.264 using Apple Silicon hardware VideoToolbox (-prio_speed 1).
    audio_args = ['-c:a', 'copy'] if qt_audio else encode_aac()
    encoders = []
    if __import__('sys').platform == 'darwin':
        encoders.append(['-c:v', 'h264_videotoolbox', '-q:v', '68', '-prio_speed', '1', '-allow_sw', '1'])
    encoders.append(['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20'])

    last_code, last_err = 1, ''
    for vcodec in encoders:
        converted.unlink(missing_ok=True)
        transcode_cmd = [
            str(ffmpeg), '-hide_banner', '-loglevel', 'level+error', '-nostdin', '-y',
            *inputs, *maps, *vcodec, '-vf', EVEN_FRAME, '-pix_fmt', 'yuv420p', *audio_args,
            '-movflags', '+faststart', str(converted),
        ]
        last_code, last_err = run_ffmpeg_with_progress(
            transcode_cmd, work, duration, 'Preparant el vídeo…', flags, pct_start=pct_start,
            pct_end=pct_end-2 if qt_audio else pct_end
        )
        require_complete_input(last_err)
        if not last_code and converted.is_file() and converted.stat().st_size > 0:
            if qt_audio:
                checked()
            return
    detail = last_err.replace(str(video), '[vídeo temporal]').replace(str(converted), '[mp4 temporal]')[-1500:]
    if audio:
        detail = detail.replace(str(audio), '[àudio temporal]')
    lower = detail.lower()
    if 'matches no streams' in lower or 'does not contain any stream' in lower:
        message, kind = 'L’arxiu descarregat no conté cap pista de vídeo.', 'no_video'
    elif any(word in lower for word in ('no such file', 'error opening input', 'could not open')):
        message, kind = 'No s’ha pogut obrir o llegir l’arxiu de vídeo.', 'input'
    elif any(word in lower for word in ('permission denied', 'no space left', 'access is denied', 'error opening output')):
        message, kind = 'No s’ha pogut escriure el vídeo MP4.', 'output'
    else:
        message, kind = 'No s’ha pogut preparar aquest vídeo en format MP4.', 'conversion'
    raise MediaConversionError(message, f'FFmpeg (codi {last_code}): {detail or "sense detall addicional"}', kind)


def convert_video_mp4(media: Path, converted: Path, ffmpeg: Path, *, vcodec_hint: str | None = None, acodec_hint: str | None = None, work: Path | None = None, duration: float = 0.0, pct_start: float = 88.0, pct_end: float = 98.0) -> None:
    mux_video_audio_mp4(media, None, converted, ffmpeg, vcodec_hint=vcodec_hint, acodec_hint=acodec_hint, work=work, duration=duration, pct_start=pct_start, pct_end=pct_end)


def fast_download_stream(
    stream_url: str,
    headers: dict | None,
    dest: Path,
    total_size: int,
    work: Path,
    *,
    label: str = 'Descarregant…',
    workers: int = 16,
    chunk_size: int = 2 * 1024 * 1024,
    on_progress=None,
    cancel_event=None,
    context: str = '',
) -> bool:
    """Write only verified, non-overlapping ranges of a single media file."""
    from concurrent.futures import ThreadPoolExecutor
    import requests
    from requests.adapters import HTTPAdapter

    dest.parent.mkdir(parents=True, exist_ok=True)
    req_headers = {str(k): str(v) for k, v in (headers or {}).items() if k.lower() not in ('range','accept-encoding')}
    req_headers['Accept-Encoding'] = 'identity'
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=workers * 2, pool_maxsize=workers * 2)
    session.mount('https://', adapter)
    session.mount('http://', adapter)

    ranges = [(start, min(start + chunk_size - 1, total_size - 1)) for start in range(0, total_size, chunk_size)]
    open_flags = os.O_CREAT | os.O_TRUNC | os.O_RDWR | getattr(os, 'O_BINARY', 0)
    fd = os.open(str(dest), open_flags, 0o600)
    has_pwrite = hasattr(os, 'pwrite')
    write_lock = threading.Lock()
    failed = False
    try:
        os.ftruncate(fd, total_size)
        done_bytes = 0
        started = time.monotonic()
        last_update = 0.0
        lock = threading.Lock()
        if cancel_event is None:
            cancel_event = threading.Event()

        def fetch_chunk(bounds: tuple[int, int]) -> None:
            nonlocal done_bytes, last_update
            start, end = bounds
            expected = end - start + 1
            for retry in range(3):
                if cancel_event.is_set():
                    return
                written = 0
                try:
                    with session.get(
                        stream_url,
                        headers={**req_headers, 'Range': f'bytes={start}-{end}'},
                        stream=True,
                        timeout=(15, 45),
                    ) as resp:
                        if resp.status_code in (401, 403, 407, 429, 451):
                            raise requests.HTTPError(f'HTTP {resp.status_code}')
                        if 400 <= resp.status_code < 500:
                            cancel_event.set()
                            return
                        if resp.status_code not in (200, 206):
                            raise RuntimeError(f'HTTP {resp.status_code}')
                        if kind := response_kind(resp.headers):
                            raise UnexpectedMediaResponse(kind, context)
                        length = resp.headers.get('Content-Length')
                        if (resp.status_code == 200 and len(ranges) > 1
                                or resp.status_code == 206 and resp.headers.get('Content-Range','').lower().strip() != f'bytes {start}-{end}/{total_size}'
                                or length is not None and length.strip() != str(expected)
                                or resp.headers.get('Content-Encoding','identity').lower() not in ('','identity')):
                            cancel_event.set()
                            return
                        offset = start
                        for piece in resp.iter_content(chunk_size=256 * 1024):
                            if cancel_event.is_set():
                                return
                            if not piece:
                                continue
                            n = len(piece)
                            if written + n > expected:
                                cancel_event.set()
                                return
                            if has_pwrite:
                                count = os.pwrite(fd, piece, offset)
                            else:
                                with write_lock:
                                    os.lseek(fd, offset, os.SEEK_SET)
                                    count = os.write(fd, piece)
                            if count != n:
                                raise OSError('No s’ha pogut escriure tot el fragment al disc.')
                            offset += n
                            written += n
                            with lock:
                                done_bytes += n
                                now = time.monotonic()
                                if now - last_update >= 0.18:
                                    last_update = now
                                    elapsed = max(now - started, 0.05)
                                    speed = done_bytes / (1024 * 1024) / elapsed
                                    if on_progress is not None:
                                        on_progress(done_bytes, speed)
                                    else:
                                        pct = 5 + min(1.0, done_bytes / total_size) * 89
                                        set_progress(work, pct, label, f'{speed:.1f} MB/s')
                    if written == expected:
                        return
                    raise RuntimeError(f'Short range read: {written}/{expected}')
                except (requests.HTTPError, requests.exceptions.SSLError, UnexpectedMediaResponse):
                    cancel_event.set()
                    raise
                except Exception:
                    if written:
                        with lock:
                            done_bytes = max(0, done_bytes - written)
                    if retry == 2:
                        cancel_event.set()
                        raise
                    time.sleep(0.4 * (retry + 1))

        with ThreadPoolExecutor(max_workers=min(workers, len(ranges))) as pool:
            futures = [pool.submit(fetch_chunk, r) for r in ranges]
            for fut in futures:
                fut.result()
        if cancel_event.is_set():
            failed = True
            return False
        return True
    except (requests.HTTPError, requests.exceptions.SSLError, UnexpectedMediaResponse):
        failed = True
        raise
    except Exception:
        failed = True
        return False
    finally:
        os.close(fd)
        session.close()
        if failed:
            dest.unlink(missing_ok=True)


def try_fast_mp4_download(info: dict, work: Path, ffmpeg_bin: Path, *, has_cookies: bool = False,
                          context: str = '', remember=None) -> Path | None:
    """Download direct HTTPS video + audio streams concurrently with one unified 0-100% progress bar."""
    if has_cookies:
        return None
    req_formats = info.get('requested_formats')
    if req_formats and len(req_formats) == 2:
        streams = list(req_formats)
    elif info.get('url') and info.get('protocol') in ('http', 'https') and not info.get('requested_downloads'):
        streams = [info]
    else:
        return None

    for s in streams:
        surl = s.get('url') or ''
        size = s.get('filesize') or 0
        if not surl.startswith('https://') or s.get('protocol') not in ('http', 'https') or size <= 0:
            return None

    import threading
    from concurrent.futures import ThreadPoolExecutor

    media_dir = work / 'media'
    media_dir.mkdir(parents=True, exist_ok=True)
    vfmt = streams[0]
    vsize = int(vfmt['filesize'])
    asize = int(streams[1]['filesize']) if len(streams) == 2 else 0
    combined_total = max(1, vsize + asize)

    vcodec_hint = vfmt.get('vcodec')
    acodec_hint = streams[1].get('acodec') if len(streams) == 2 else vfmt.get('acodec')
    needs_convert = not (is_quicktime_video_codec(vcodec_hint) and is_quicktime_audio_codec(acodec_hint))
    dl_start = 4.0
    dl_end = 38.0 if needs_convert else 94.0

    dl_lock = threading.Lock()
    progress_state = {'v': 0, 'a': 0, 'v_spd': 0.0, 'a_spd': 0.0, 'last': 0.0}

    def report_stream(slot: str, bytes_done: int, speed_mbps: float) -> None:
        with dl_lock:
            progress_state[slot] = bytes_done
            progress_state[slot + '_spd'] = speed_mbps
            now = time.monotonic()
            if now - progress_state['last'] < 0.15:
                return
            progress_state['last'] = now
            total_done = progress_state['v'] + progress_state['a']
            total_spd = progress_state['v_spd'] + progress_state['a_spd']
            ratio = min(1.0, max(0.0, total_done / combined_total))
            pct = dl_start + ratio * (dl_end - dl_start)
            set_progress(work, pct, 'Descarregant…', f'{total_spd:.1f} MB/s')

    vext = re.sub(r'[^a-z0-9]', '', (vfmt.get('ext') or 'mp4').lower()) or 'mp4'
    video_path = media_dir / f'fast_video.{vext}'
    v_workers = 16 if vsize >= 8 * 1024 * 1024 else 8 if vsize >= 2 * 1024 * 1024 else 1

    audio_path = None
    if len(streams) == 2:
        afmt = streams[1]
        aext = re.sub(r'[^a-z0-9]', '', (afmt.get('ext') or 'm4a').lower()) or 'm4a'
        audio_path = media_dir / f'fast_audio.{aext}'
        a_workers = 4 if asize >= 4 * 1024 * 1024 else 1
        shared_cancel = threading.Event()

        def run_slot(slot, url_s, hdrs_s, dest_s, size_s, workers_s):
            ok = fast_download_stream(
                url_s, hdrs_s, dest_s, size_s, work,
                workers=workers_s, on_progress=lambda done, spd: report_stream(slot, done, spd),
                cancel_event=shared_cancel, context=context,
            )
            with dl_lock:
                progress_state[slot + '_spd'] = 0.0
            if not ok:
                shared_cancel.set()
            return ok

        with ThreadPoolExecutor(max_workers=2) as pair:
            fv = pair.submit(run_slot, 'v', vfmt['url'], vfmt.get('http_headers'), video_path, vsize, v_workers)
            fa = pair.submit(run_slot, 'a', afmt['url'], afmt.get('http_headers'), audio_path, asize, a_workers)
            # The picture can be cancelled by a failed audio request.
            # Observe both futures or a denial on the second one disappears.
            video_ok, audio_ok = fv.result(), fa.result()
            if not video_ok or not audio_ok:
                return None
    else:
        if not fast_download_stream(
            vfmt['url'], vfmt.get('http_headers'), video_path, vsize, work,
            workers=v_workers, on_progress=lambda done, spd: report_stream('v', done, spd), context=context,
        ):
            return None

    # Both transfers have finished. Even when the first one is truncated,
    # check the second for a denial page and remember it if it is valid.
    damaged = []
    for kind, stream, path in zip(('video', 'audio'), streams, (video_path, audio_path)):
        try:
            validate_mp4(path, context)
        except MediaConversionError as error:
            error.track = kind
            damaged.append(error)
        else:
            if remember:
                remember(stream, path)
    if damaged:
        if len(damaged) > 1:
            damaged[0].track = None
        raise damaged[0]
    if needs_convert:
        set_progress(work, 38, 'Preparant el vídeo…')
    else:
        set_progress(work, 96, 'Finalitzant…')
    converted = work / 'converted.mp4'
    duration = float(info.get('duration') or 0)
    mux_video_audio_mp4(
        video_path, audio_path, converted, ffmpeg_bin,
        vcodec_hint=vcodec_hint, acodec_hint=acodec_hint, work=work, duration=duration,
    )
    set_progress(work, 100, 'A punt')
    return converted


def try_fast_mp3_download(cached: dict, work: Path, ffmpeg_bin: Path, *, context: str = '') -> Path | None:
    """Fast-path MP3 download from probe cache using parallel range download + live FFmpeg progress."""
    afmt = cached.get('audio_format')
    if not isinstance(afmt, dict):
        return None
    asize = int(afmt.get('filesize') or 0)
    aurl = str(afmt.get('url') or '')
    if asize <= 0 or not aurl.startswith('https://'):
        return None
    media_dir = work / 'media'
    media_dir.mkdir(parents=True, exist_ok=True)
    aext = re.sub(r'[^a-z0-9]', '', (afmt.get('ext') or 'm4a').lower()) or 'm4a'
    audio_path = media_dir / f'fast_audio.{aext}'
    workers = 8 if asize >= 4 * 1024 * 1024 else 4 if asize >= 1024 * 1024 else 1

    def report_audio(done: int, spd: float) -> None:
        pct = 5.0 + min(1.0, done / asize) * 60.0
        set_progress(work, pct, 'Descarregant…', f'{spd:.1f} MB/s')

    if not fast_download_stream(aurl, afmt.get('http_headers'), audio_path, asize, work, workers=workers,
                                on_progress=report_audio, context=context):
        return None
    validate_mp4(audio_path, context)
    set_progress(work, 65, 'Convertint a MP3…')
    converted = work / 'converted.mp3'
    convert_media(audio_path, converted, ffmpeg_bin, work=work, duration=float(cached.get('duration') or 0))
    set_progress(work, 100, 'A punt')
    return converted


def failed_urls(info, error):
    # A progress hook identifies a single item. A merger reports the pair.
    # Only discard both halves when the decoder could not identify a track.
    requested = info.get('requested_downloads') or []
    pair = info.get('requested_formats') or (requested and requested[0].get('requested_formats'))
    tracks = pair or [info.get('audio_format') or info]
    if pair and error.track:
        codec = 'acodec' if error.track == 'audio' else 'vcodec'
        tracks = [f for f in pair if f.get(codec) != 'none'] or pair
    return {f['url'] for f in tracks if f.get('url')}


class SplitTracks:
    # Private to one conversion. Reuse an unmodified track only when the
    # extractor selects the exact same HTTPS resource for the second pair.
    def __init__(self, work):
        self.directory = (work / 'media').resolve()
        self.files = {}
        self.pair = None

    def remember(self, fmt, path):
        url = fmt.get('url') or ''
        if (url.startswith('https://') and not fmt.get('has_drm')
                and (fmt.get('vcodec') == 'none') != (fmt.get('acodec') == 'none')
                and path.parent.resolve() == self.directory and not path.is_symlink() and path.is_file()):
            self.files[url] = path

    def remaining(self, selection):
        self.pair = None
        tracks = selection[0].get('requested_formats') if len(selection) == 1 else None
        if not tracks or len(tracks) != 2:
            return selection
        video, audio = tracks
        if video.get('acodec') != 'none' or audio.get('vcodec') != 'none':
            return selection
        for saved, new in ((video, audio), (audio, video)):
            path = self.files.get(saved.get('url'))
            if path and path.is_file() and not path.is_symlink():
                self.pair = (path, saved is video, video.get('vcodec'), audio.get('acodec'))
                return [new]
        return selection

    def merge(self, media, converted, ffmpeg, work, duration):
        saved, is_picture, video_codec, audio_codec = self.pair
        video, audio = (saved, media) if is_picture else (media, saved)
        mux_video_audio_mp4(video, audio, converted, ffmpeg, vcodec_hint=video_codec,
                            acodec_hint=audio_codec, work=work, duration=duration,
                            pct_start=88.0, pct_end=98.0)


def download(
    url: str,
    output: Path,
    work: Path,
    ffmpeg: Path | None = None,
    qjs: Path | None = None,
    *,
    spotify_track=None,
    media_format: str = 'mp3',
    quality: str = 'best',
    use_probe_cache: bool = True,
    speech=None,
) -> Path:
    if platform_index(url) != 3:
        url = _download_url(url)
    fmt = normalize_media_format(media_format)
    qual = normalize_quality(quality)
    set_progress(work, 4, 'Connectant…', indeterminate=True)
    host = (urllib.parse.urlsplit(url).hostname or '').lower()
    ffmpeg_bin = ffmpeg or ROOT.parent / 'bin' / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
    is_video = fmt == 'mp4'
    ext = '.mp4' if is_video else '.mp3'

    # Windows always downloads through yt-dlp with its configured WinHTTP
    # transport. Both systems can reuse the public format lookup for this link.
    youtube = platform_index(url) == 0 and spotify_track is None
    fast_allowed = os.name != 'nt' and youtube
    reusable = youtube and use_probe_cache and speech is None
    entry = None
    if reusable:
        import youtube_formats
        entry = youtube_formats.read(youtube_formats.from_worker(work,url),url)
        if entry and any(f['protocol']!='https' for f in entry['formats']):
            # A native HLS variant can be the best match for the requested
            # resolution. Rank it with the direct streams, never below them.
            fast_allowed = False
    unusable = set()
    failed_media = None
    silent_post = False
    split = SplitTracks(work)

    def extract(ydl, *, download):
        if speech is not None:
            return speech.extract(ydl, url, download=download)
        if entry and not unusable:
            # Run the normal selector and match filter. No fallback to a
            # second extraction after a provider or transport refusal.
            return ydl.process_ie_result(dict(entry,formats=[dict(f) for f in entry['formats']]),
                                         download=download)
        return ydl.extract_info(url, download=download)

    def reject_fast(info, failure):
        nonlocal fast_allowed, failed_media
        # A cache hit skips extraction. Give the extractor one fresh look at
        # the same public video, never at an access denial or HTML response.
        if failure.kind not in ('incomplete','conversion','decode','no_audio','no_video'):
            raise failure
        failed_media = failure
        unusable.update(failed_urls(info, failure))
        if not unusable:
            raise failure
        forget_failed_probe(url, unusable)
        fast_allowed = False
        status(work, 'Comprovant si hi ha una altra còpia…')

    if fast_allowed and use_probe_cache:
        cached = load_probe_cache(url, qual, media_format=fmt, entry=entry)
        if cached:
            configure_windows_network()
            try:
                if is_video:
                    prepared = try_fast_mp4_download(cached, work, ffmpeg_bin, context='YouTube (MP4)',
                                                     remember=split.remember)
                else:
                    prepared = try_fast_mp3_download(cached, work, ffmpeg_bin, context='YouTube (MP3)')
            except MediaConversionError as failure:
                reject_fast(cached, failure)
            else:
                if prepared is not None:
                    title = clean_line(cached.get('title') or ('Vídeo' if is_video else 'Àudio'))
                    destination = publish(prepared, output, title, work, ext=ext)
                    atomic_text(work / 'result.txt', 'OK\n' + str(destination))
                    status(work, 'Vídeo preparat. Ja el pots descarregar.' if is_video else 'Àudio preparat. Ja el pots descarregar.')
                    return destination

    from yt_dlp import YoutubeDL
    if host == 'open.spotify.com':
        if is_video:
            raise ValueError('Spotify només permet cercar una coincidència d’àudio. Tria MP3.')
        import SpotifyMatch
        search_options = options(work, url, qjs)
        search_options.pop('playlist_items', None)
        search_options['extract_flat'] = 'in_playlist'
        search_options['skip_download'] = True
        search_options.update(socket_timeout=12, retries=0, extractor_retries=0, check_formats=False)
        with YoutubeDL(search_options) as ydl:
            track, chosen = SpotifyMatch.resolve(url, ydl, lambda message: status(work, message))
        target = SpotifyMatch.youtube_url(chosen)
        try:
            return download(target, output, work, ffmpeg, qjs, spotify_track=track, media_format='mp3')
        except Exception as error:
            if getattr(error, 'user_message', None):
                raise
            if problem := SpotifyMatch.request_failure(error, 'Descàrrega de YouTube'):
                raise problem from None
            raise
    if host.endswith('instagram.com') and urllib.parse.urlsplit(url).path.startswith('/stories/'):
        instagram_session(work, url)
        import BrowserMedia
        media, title = BrowserMedia.instagram_story(url, work, lambda message: status(work, message))
        converted = work / ('converted' + ext)
        validate_mp4(media)
        if is_video:
            status(work, 'Preparant el vídeo MP4…')
            convert_video_mp4(media, converted, ffmpeg_bin)
        else:
            convert_media(media, converted, ffmpeg_bin, work=work)
        destination = publish(converted, output, title, work, ext=ext)
        atomic_text(work / 'result.txt', 'OK\n' + str(destination))
        status(work, 'Vídeo preparat. Ja el pots descarregar.' if is_video else 'Àudio preparat. Ja el pots descarregar.')
        return destination
    social = host.endswith(('x.com', 'twitter.com', 'instagram.com', 'tiktok.com'))
    is_x = host.endswith(('x.com', 'twitter.com'))
    label = ('X/Twitter' if is_x else 'Instagram' if host.endswith('instagram.com')
             else 'TikTok' if host.endswith('tiktok.com') else 'YouTube')
    media_context = f'{label} ({fmt.upper()})'
    item = instagram_item(urllib.parse.urlsplit(url)) if host.endswith('instagram.com') else '1'
    if is_video:
        primary = mp4_format_selector(qual, social=social)
        fallback = primary
    else:
        fallback = 'bestaudio/best'
        if host.endswith(('instagram.com', 'tiktok.com')):
            primary = 'bestaudio[ext=m4a]/bestaudio/best[protocol=https][ext=mp4]/best'
        elif is_x:
            primary = 'best[protocol=https][ext=mp4]/best[protocol=http][ext=mp4]/bestaudio/best'
        else:
            primary = fallback
    selectors = (primary, fallback)

    def another_copy(info, error, attempt):
        nonlocal failed_media, silent_post, fast_allowed
        if (failed_media is not None or attempt + 1 >= len(selectors)
                or error.kind not in ('incomplete', 'conversion', 'decode', 'no_audio', 'no_video')):
            return False
        unusable.update(failed_urls(info, error))
        if not unusable:
            return False
        fast_allowed = False
        failed_media = error
        forget_failed_probe(url, unusable)
        # A per-track progress hook may lack the list of formats. Refresh
        # metadata once. The selector still rejects all broken or DRM tracks.
        formats = info.get('formats')
        if not formats:
            return True
        alternatives = [f for f in formats if f.get('url') and f['url'] not in unusable and not f.get('has_drm')]
        silent_post = is_video and info.get('acodec') == 'none' and all(
            f.get('acodec') == 'none' for f in formats)
        return ((silent_post or any(f.get('acodec') != 'none' for f in alternatives))
                and (not is_video or any(f.get('vcodec') != 'none' for f in alternatives)))

    attempt_errors = []
    for attempt, selector in enumerate(selectors):
        if attempt:
            status(work, 'Provant un altre format de vídeo…' if is_video else 'Provant un altre format d’àudio…')
            (work / 'session.txt').unlink(missing_ok=True)
        opts = options(work, url, qjs, media_format=fmt)
        if item != '1':
            opts['playlist_items'] = item
        opts['format'] = selector
        if attempt:
            opts['outtmpl'] = str(work / 'media' / 'retry' / 'source.%(ext)s')
        if is_video and not attempt:
            opts['keepvideo'] = True
        if is_video:
            opts['format_sort'] = mp4_format_sort(qual)
        if social or is_video:
            original_filter = opts.get('match_filter')
            def track_filter(info, *, incomplete=False):
                nonlocal silent_post
                if item != '1' and not incomplete and str(info.get('playlist_index')) != item:
                    raise MediaLinkError('No s’ha pogut identificar aquest vídeo dins de la publicació d’Instagram.')
                reason = original_filter(info, incomplete=incomplete) if original_filter else None
                formats = info.get('formats')
                if reason or incomplete or not formats:
                    return reason
                if is_video and not attempt and not unusable:
                    # Individual download hooks can omit the list of formats.
                    # Remember whether the full, initial entry promised sound.
                    silent_post = all(f.get('acodec') == 'none' for f in formats)
                if not is_video and all(f.get('acodec') == 'none' for f in formats):
                    raise ValueError('Aquest vídeo no té pista d’àudio. El pots desar en MP4.')
                if is_video and all(f.get('vcodec') == 'none' for f in formats):
                    raise ValueError('Aquesta publicació només té àudio. Tria MP3.')
                return None
            opts['match_filter'] = track_filter
        elif spotify_track is not None:
            import SpotifyMatch
            # yt-dlp extracts this watch URL again. Do not fetch a format
            # sample before its complete entry passes the identity check.
            opts['check_formats'] = False
            original_filter = opts.get('match_filter')

            def verify_track(info, *, incomplete=False):
                if not incomplete:
                    SpotifyMatch.verify_selection(spotify_track, url, info)
                return original_filter(info, incomplete=incomplete) if original_filter else None

            opts['match_filter'] = verify_track
        if is_x:
            # Let yt-dlp make a regular GET. Do not force Range on a fresh transfer.
            opts['hls_prefer_native'] = True
        opts['ffmpeg_location'] = str(ffmpeg_bin)
        fast_converted = None
        pre_extracted = None
        has_cookies = bool(opts.get('cookiefile'))
        if fast_allowed and is_video and not has_cookies:
            with YoutubeDL({**opts, 'skip_download': True}) as ydl:
                probe_info = extract(ydl, download=False)
                if probe_info and 'entries' in probe_info:
                    probe_info = next((e for e in probe_info['entries'] if e), None)
            if probe_info:
                if use_probe_cache:
                    save_probe_cache(url, probe_info)
                try:
                    fast_converted = try_fast_mp4_download(probe_info, work, ffmpeg_bin,
                                                           context=media_context, remember=split.remember)
                except MediaConversionError as failure:
                    reject_fast(probe_info, failure)
                else:
                    if fast_converted is None and not probe_info.get('requested_downloads'):
                        pre_extracted = probe_info
            if fast_converted is not None:
                if reusable and not entry and not unusable:
                    youtube_formats.store(work, url, probe_info)
                destination = publish(fast_converted, output, clean_line(probe_info.get('title') or 'Vídeo'), work, ext='.mp4')
                atomic_text(work / 'result.txt', 'OK\n' + str(destination))
                status(work, 'Vídeo preparat. Ja el pots descarregar.')
                return destination
        if unusable:
            def alternative(context):
                choices = [f for f in context['formats'] if f.get('url') and
                           f['url'] not in unusable and not f.get('has_drm')]
                # Only a post already known to be silent may use a video-only
                # fallback. Losing the voice does not count as a successful retry.
                chosen = list(ydl.build_format_selector(selector)({**context, 'formats':choices}))
                if (not chosen or (is_video and all(f.get('vcodec') == 'none' for f in chosen))
                        or (not silent_post and all(f.get('acodec') == 'none' for f in chosen))):
                    raise failed_media
                return split.remaining(chosen) if is_video else chosen
            opts['format'] = alternative
            opts['check_formats'] = False
        with YoutubeDL(opts) as ydl, protect_media_download(ydl, media_context, split.remember) as rejected:
            try:
                if pre_extracted is not None:
                    info = ydl.process_ie_result(pre_extracted, download=True)
                else:
                    info = extract(ydl, download=True)
            except MediaConversionError as error:
                failed = rejected.get('info')
                if failed and another_copy(failed, error, attempt):
                    continue
                raise
            if info and 'entries' in info:
                info = next((e for e in info['entries'] if e), None)
            if item != '1' and (not info or str(info.get('playlist_index')) != item):
                raise MediaLinkError('No s’ha trobat aquest vídeo dins de la publicació d’Instagram.')
            if not info:
                raise ValueError('No s’ha trobat cap vídeo o àudio descarregable.')
            if spotify_track is not None:
                SpotifyMatch.verify_selection(spotify_track, url, info)
                atomic_text(work / 'match.json', json.dumps({
                    'spotify_url': spotify_track.url, 'youtube_url': url, 'title': spotify_track.title,
                    'artists': spotify_track.artists, 'spotify_duration': spotify_track.duration,
                    'youtube_duration': info.get('duration'),
                    'channel': info.get('channel') or info.get('uploader'),
                }, ensure_ascii=False))
                atomic_text(work / 'match.txt', clean_line('YouTube - ' + spotify_track.name)[:300])
            requested = info.get('requested_downloads') or []
            media = Path(requested[0].get('filepath') or ydl.prepare_filename(info)) if requested else Path(ydl.prepare_filename(info))
        if not media.is_file():
            raise ValueError('No s’ha pogut localitzar el contingut descarregat.')
        set_progress(work, 88 if is_video else 82, 'Preparant el vídeo…' if is_video else 'Convertint a MP3…', indeterminate=not is_video and not (info.get('duration') or 0))
        converted = work / ('converted' + ext)
        try:
            validate_mp4(media, media_context)
            if is_video and split.pair:
                split.merge(media, converted, ffmpeg_bin, work, float(info.get('duration') or 0))
            elif is_video:
                req_fmts = info.get('requested_formats') or []
                vcodec_hint = req_fmts[0].get('vcodec') if req_fmts else info.get('vcodec')
                acodec_hint = req_fmts[1].get('acodec') if len(req_fmts) > 1 else info.get('acodec')
                if failed_media is not None and not silent_post and acodec_hint in (None, '', 'unknown'):
                    # An unlabelled backup must not silently lose the voice.
                    _, acodec_hint = detect_codecs(media, ffmpeg_bin)
                    if not acodec_hint or acodec_hint == 'none':
                        raise MediaConversionError('Falta la pista d’àudio del vídeo.',
                                                   'Falta la pista d’àudio de l’MP4.', 'no_audio')
                convert_video_mp4(
                    media, converted, ffmpeg_bin,
                    vcodec_hint=vcodec_hint, acodec_hint=acodec_hint,
                    work=work, duration=float(info.get('duration') or 0),
                    pct_start=88.0, pct_end=98.0,
                )
            else:
                metadata = None if spotify_track is None else {
                    'title': spotify_track.title, 'artist': ', '.join(spotify_track.artists),
                    'comment': spotify_track.url + '\n' + url,
                }
                convert_media(media, converted, ffmpeg_bin, metadata, work=work, duration=float(info.get('duration') or 0), pct_start=82.0, pct_end=98.0)
        except MediaConversionError as error:
            attempt_errors.append(f'{error}; fitxer rebut: {media.stat().st_size} bytes'[:780])
            if another_copy(info, error, attempt):
                continue
            if is_x and not is_video and error.kind == 'no_audio':
                raise MediaConversionError('Aquest vídeo d’X no té so. Tria Vídeo.', 'El vídeo d’X no té so.', 'no_audio') from error
            raise MediaConversionError(error.user_message, ' | '.join(attempt_errors), error.kind) from error
        if reusable and not entry and not unusable:
            youtube_formats.store(work, url, info)
        destination = publish(converted, output, clean_line(spotify_track.name if spotify_track is not None else info.get('title', media.stem)), work, ext=ext)
        atomic_text(work / 'result.txt', 'OK\n' + str(destination))
        status(work, 'Vídeo preparat. Ja el pots descarregar.' if is_video else 'Àudio preparat. Ja el pots descarregar.')
        return destination
    raise ValueError('No s’ha pogut obtenir un vídeo vàlid.' if is_video else 'No s’ha pogut obtenir una pista d’àudio vàlida.')


def save_prepared(source: Path, target: Path, work: Path) -> Path:
    from core import copy_media
    is_video = source.suffix.lower() == '.mp4'
    if not source.is_file():
        raise ValueError('El vídeo preparat ja no està disponible. Torna’l a preparar.' if is_video else 'L’àudio preparat ja no està disponible. Torna’l a convertir.')
    if source.resolve() == target.resolve():
        raise ValueError('Tria una carpeta fora dels arxius temporals de l’app.')
    status(work, 'Desant el vídeo…' if is_video else 'Desant l’àudio…')
    fd, name = tempfile.mkstemp(prefix='.audio-mp3-', suffix='.partial', dir=target.parent)
    os.close(fd)
    partial = Path(name)
    receipt = work / 'save-receipt.txt'
    try:
        atomic_text(work / 'partial.txt', str(partial))
        copy_media(source, partial)
        # Reserve the result before changing an existing user file. Only a
        # successful worker exit makes this private fallback receipt valid.
        atomic_text(receipt, 'OK\n' + str(target))
        os.replace(partial, target)  # The Windows Save dialog confirms any overwrite first.
    except Exception:
        with suppress(OSError):
            receipt.unlink(missing_ok=True)
        raise
    finally:
        with suppress(OSError):
            partial.unlink(missing_ok=True)
            (work / 'partial.txt').unlink(missing_ok=True)
    # If a Windows file lock prevents the final rename, the host can read
    # the reserved copy. The chosen destination already contains the export.
    with suppress(OSError):
        _replace_control(receipt, work / 'result.txt')
    return target


def http_status(detail):
    """Avoid confusing IDs, filenames and signed query parameters with status codes."""
    text = re.sub(r'https?://\S+', '', str(detail), flags=re.I)
    match = re.search(r'\b(?:http(?:/\d(?:\.\d)?| error| status)?|server returned|status code)\s*[:= ]\s*([45]\d\d)\b', text, re.I)
    return int(match[1]) if match else None


def _disk_full(detail):
    return bool(re.search(r'\[(?:errno (?:28|122)|winerror (?:39|112|1295))\]|no space left on device|disk full|disk quota exceeded',
                          detail, flags=re.I))


def friendly_error(detail: str) -> str:
    lower = re.sub(r'https?://\S+', '', detail.lower())
    if _disk_full(lower):
        return 'No hi ha prou espai al disc. Allibera espai i torna-ho a provar.'
    code = http_status(lower)
    winerror = re.search(r'\b(?:winerror|errno|wsaerror|winhttp(?: error)?)\s*[: ]\s*(\d{5})\b', lower)
    native = int(winerror[1]) if winerror else None
    if native in (10053, 10054) or any(t in lower for t in ('connectionreset', 'connection aborted', 'connection reset')):
        return 'La connexió s’ha tallat abans de rebre el contingut.'
    if code == 407:
        return 'La xarxa demana autenticació per connectar-se a Internet.'
    if native in (12175, 12037, 12038, 12045) or any(t in lower for t in ('certificate', 'ssl:', 'tls handshake', 'cert_verify')):
        return 'No s’ha pogut validar la connexió segura amb aquest servei.'
    if native in (12029, 12152, 12030):
        return 'La connexió amb el servei s’ha interromput.'
    if native in (12002, 10060):
        return 'La connexió amb el servei ha superat el temps d’espera.'
    if code == 429 or (code and code >= 500):
        return 'El servei no pot atendre la petició. Torna-ho a provar més tard.'
    if code == 401 or any(t in lower for t in ('login required', 'login_required', 'log in', 'sign in', 'private video',
                                              'video is private', 'private account', 'not a bot', 'requires login')):
        return 'Aquest contingut demana accés amb un compte i no es pot obtenir amb l’enllaç públic.'
    if code in (403, 451):
        return 'El servei ha denegat la petició. Comprova si l’enllaç s’obre al navegador.'
    if 'domain not found' in lower or 'getaddrinfo failed' in lower:
        return 'No s’ha pogut trobar el servidor. Comprova la connexió.'
    if code in (404, 410) or any(t in lower for t in ('unavailable', 'not available', 'removed', 'deleted')):
        return 'Aquest contingut ja no està disponible o no és accessible.'
    if any(t in lower for t in ('timed out', 'timeout', 'name resolution', 'connectionerror')):
        return 'No s’ha pogut connectar amb el servei. Torna-ho a provar.'
    if any(t in lower for t in ('bloqueig', 'ip address is blocked', 'blocked from accessing')):
        return 'El servei o la xarxa bloqueja l’accés a aquest contingut.'
    if any(t in lower for t in ('permission', 'access is denied', 'denied')):
        return 'No s’ha pogut desar l’arxiu. Tria una altra carpeta.'
    if 'there is no video in this post' in lower:
        return 'Aquesta publicació d’Instagram no conté cap vídeo.'
    if 'no conté cap pista d’àudio' in lower:
        return 'Aquest vídeo no té pista d’àudio. El pots desar en MP4.'
    if 'no conté cap pista de vídeo' in lower:
        return 'Aquesta publicació només té àudio. Tria MP3.'
    if len(detail) < 180 and 'ERROR:' not in detail and detail.lower() == lower:
        return detail
    return 'No s’ha pogut completar l’operació. Pots tornar-ho a provar.'


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['prepare', 'save', 'probe', 'login', 'login-edge', 'login-chrome', 'logout', 'save-session', 'native-media', 'youtube-check'])
    parser.add_argument('source')
    parser.add_argument('output', type=Path)
    parser.add_argument('work', type=Path)
    parser.add_argument('--format', dest='media_format', choices=['mp3', 'mp4'], default='mp3')
    parser.add_argument('--quality', default='best')
    args = parser.parse_args()
    work = args.work
    work.mkdir(parents=True, exist_ok=True)
    if args.mode == 'youtube-check':
        import youtube_check
        if args.source != 'nasa' or args.output != work:
            return 2
        return youtube_check.run(ROOT.parent, work)
    try:
        if args.mode == 'save-session':
            import json
            import BrowserLogin
            if Path(args.source).stat().st_size > 1024 * 1024:
                raise ValueError('No s’ha pogut recordar la sessió.')
            saved = json.loads(Path(args.source).read_text(encoding='utf-8'))
            BrowserLogin.save_session(saved['cookies'], saved.get('user_agent', ''), browser='webkit')
            BrowserLogin.remember_browser('webkit')
            atomic_text(work / 'result.txt', 'AUTH\nInstagram connectat.')
        elif args.mode == 'native-media':
            from native_media import prepare
            prepare(Path(args.source), args.output, work, media_format=args.media_format)
        elif args.mode == 'logout':
            import sys
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            import BrowserLogin
            BrowserLogin.disconnect()
            atomic_text(work / 'result.txt', 'LOGOUT\nInstagram desconnectat.')
        elif args.mode.startswith('login'):
            import sys
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            import BrowserLogin
            BrowserLogin.run(work, lambda message: status(work, message), args.mode.removeprefix('login-') if '-' in args.mode else 'auto')
            atomic_text(work / 'result.txt', 'AUTH\nInstagram connectat.')
        elif args.mode == 'save':
            save_prepared(Path(args.source), args.output, work)
        elif args.mode == 'probe':
            validate_url(args.source.strip())
            probe_qualities(args.source.strip(), work)
        else:
            validate_url(args.source.strip())
            download(args.source.strip(), args.output, work, media_format=args.media_format, quality=args.quality)
        return 0
    except Exception as error:
        if args.mode == 'save':
            from core import storage_error
            message = (storage_error(error, saving=True) if isinstance(error, OSError)
                       else str(error) if isinstance(error, ValueError)
                       else 'No s’ha pogut desar l’arxiu. Torna-ho a provar.')
            # A file operation has no network diagnosis. Keep user paths private.
            hint = message
            with suppress(OSError):
                if Path(args.source).stat().st_size:
                    hint = 'Pots tornar a desar l’arxiu sense repetir la conversió.'
            with suppress(OSError):
                atomic_text(work / 'result.txt', 'ERROR\n' + message + '\n' + hint)
            return 1
        detail = re.sub(r'\x1b\[[0-9;]*m', '', clean_line(str(error)))[:1800]
        detail = re.sub(r'https?://\S+', '[enllaç]', detail)
        auth_error = (platform_index(args.source) == 2 and not getattr(error, 'auth_denied', False)
                      and (isinstance(error, SignInRequired) or any(word in detail.lower() for word in
                          ('log in', 'login_required', 'authentication', 'login required'))))
        if auth_error:
            user_message = str(error) if isinstance(error, SignInRequired) else 'Instagram demana iniciar sessió per veure aquest contingut. Prem «Inicia sessió a Instagram».'
            atomic_text(work / 'result.txt', 'SIGNIN\n' + user_message + '\nInstagram requereix un compte amb accés a aquest contingut.')
        else:
            message = getattr(error, 'user_message', friendly_error(detail))
            if (args.mode == 'prepare' and platform_index(args.source) == 0
                    and (getattr(error, 'kind', '') == 'output' or _disk_full(detail)
                         or isinstance(error, PermissionError))):
                if isinstance(error, OSError):
                    from core import storage_error
                    message = storage_error(error)
                with suppress(OSError):
                    atomic_text(work / 'result.txt', 'STORAGE\n' + message + '\n' + message)
                return 1
            if platform_index(args.source) == 0 and not getattr(error, 'user_message', None):
                from youtube_check import failure, MESSAGES, STOP_REASONS
                reason = failure(error)
                if reason in STOP_REASONS:
                    if os.name != 'nt':
                        forget_failed_probe(args.source)
                    message = MESSAGES[reason]
                    # Extractor messages can include private links and browser advice.
                    detail = message
            atomic_text(work / 'result.txt', 'ERROR\n' + message + '\n' + detail + '\nConnexió: ' + NETWORK_INFO)
        return 1
    finally:
        if args.mode in ('save-session', 'native-media') and Path(args.source).parent.resolve() == work.resolve():
            Path(args.source).unlink(missing_ok=True)
        (work / 'session.txt').unlink(missing_ok=True)
        shutil.rmtree(work / 'media', ignore_errors=True)
        (work / 'converted.mp3').unlink(missing_ok=True)
        (work / 'converted.mp4').unlink(missing_ok=True)


if __name__ == '__main__':
    raise SystemExit(main())
