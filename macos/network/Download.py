"""Prepare media in a private work folder, then save only on explicit user action."""
from __future__ import annotations
import argparse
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

ROOT = Path(__file__).resolve().parent
LAST_PROGRESS = 0.0
NETWORK_INFO = "Transport estàndard"


def atomic_text(path: Path, text: str) -> None:
    temp = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.writing')
    temp.write_text(text, encoding='utf-8', newline='\n')
    os.replace(temp, path)


def clean_line(text: str) -> str:
    return ' '.join(str(text).replace('\x00', '').split())


def status(work: Path, text: str) -> None:
    atomic_text(work / 'status.txt', clean_line(text)[:500])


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
    atomic_text(work / 'progress.json', json.dumps(payload, ensure_ascii=False))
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
    if q == 'best':
        if social:
            return 'best[protocol=https][ext=mp4]/best[protocol=http][ext=mp4]/bestvideo+bestaudio/best'
        return 'bestvideo+bestaudio/best'
    # Orientation-aware cap: landscape uses height<=q (aspect_ratio>=1), vertical 9:16 uses width<=q (aspect_ratio<1)
    # so a 1080x1920 Short/Reel/TikTok is never degraded to 480x854.
    if social:
        return (
            f'best[protocol=https][ext=mp4][height<={q}][aspect_ratio>=1]/'
            f'best[protocol=https][ext=mp4][width<={q}][aspect_ratio<1]/'
            f'best[protocol=http][ext=mp4][height<={q}][aspect_ratio>=1]/'
            f'best[protocol=http][ext=mp4][width<={q}][aspect_ratio<1]/'
            f'bestvideo[height<={q}][aspect_ratio>=1]+bestaudio/'
            f'bestvideo[width<={q}][aspect_ratio<1]+bestaudio/'
            f'bestvideo[height<={q}]+bestaudio/best[height<={q}]/best'
        )
    return (
        f'bestvideo[height<={q}][aspect_ratio>=1]+bestaudio/'
        f'bestvideo[width<={q}][aspect_ratio<1]+bestaudio/'
        f'bestvideo[height<={q}]+bestaudio/best[height<={q}]/best'
    )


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


PROBE_CACHE_PATH = Path(tempfile.gettempdir()) / f'AudioMp3-probe-cache-{os.getuid() if hasattr(os, "getuid") else 0}.json'
PROBE_CACHE_TTL = 600.0


def save_probe_cache(url: str, info: dict | None) -> None:
    if not info or not isinstance(info.get('formats'), list):
        return
    slim_formats = []
    for f in info['formats']:
        if not isinstance(f, dict) or not f.get('url'):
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
            'http_headers': f.get('http_headers'),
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


def load_probe_cache(url: str, quality: str = 'best', media_format: str = 'mp4') -> dict | None:
    """Resolve best streams instantly from multi-URL LRU probe cache (< 1 ms connect!)."""
    try:
        if not PROBE_CACHE_PATH.is_file():
            return None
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
    save_probe_cache(url, info)
    details = extract_quality_details(info)
    qualities = [d['height'] for d in details]
    payload = {
        'url': url,
        'title': clean_line((info or {}).get('title') or ''),
        'qualities': qualities,
        'qualityDetails': details,
    }
    out = work / 'probe.json'
    atomic_text(out, json.dumps(payload, ensure_ascii=False))
    atomic_text(work / 'result.txt', 'OK\n' + str(out))
    return out


def validate_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or '').lower().removeprefix('www.')
    if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError('Enganxa un enllaç HTTPS de YouTube, X, Instagram, TikTok o Spotify.')
    path = parsed.path
    if host == 'open.spotify.com':
        import SpotifyMatch
        SpotifyMatch.track_id(url)
        return 'spotify'
    if host in ('youtube.com', 'm.youtube.com', 'music.youtube.com'):
        if path == '/watch' and urllib.parse.parse_qs(parsed.query).get('v'):
            return 'media'
        if re.match(r'^/(shorts|live)/[A-Za-z0-9_-]+', path):
            return 'media'
    if host == 'youtu.be' and re.match(r'^/[A-Za-z0-9_-]+/?$', path):
        return 'media'
    if host in ('x.com', 'twitter.com', 'mobile.twitter.com', 'm.twitter.com') and re.search(r'/status/\d+', path):
        return 'media'
    if host in ('instagram.com', 'm.instagram.com') and re.match(r'^/(p|reel|reels|stories)/[^/]+', path):
        return 'media'
    if host in ('tiktok.com', 'm.tiktok.com'):
        if re.match(r'^/@[^/]+/(video|photo)/\d+', path) or re.match(r'^/(t|v|video)/[A-Za-z0-9_-]+', path):
            return 'media'
    if host in ('vm.tiktok.com', 'vt.tiktok.com') and re.match(r'^/[A-Za-z0-9_-]+/?$', path):
        return 'media'
    raise ValueError('Fes servir l’enllaç directe d’un vídeo de YouTube, X, Instagram, TikTok o Spotify.')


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


def instagram_session(work: Path, url: str) -> str | None:
    if not (urllib.parse.urlsplit(url).hostname or '').lower().endswith('instagram.com'):
        return None
    cookie = None
    if os.name == 'nt' or __import__('sys').platform == 'darwin':
        import sys
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import BrowserLogin
        cookie = BrowserLogin.session_cookiefile(work)
    if urllib.parse.urlsplit(url).path.startswith('/stories/') and (not cookie or not BrowserLogin.has_browser_session()):
        raise SignInRequired('Per obtenir aquesta història, inicia sessió a Instagram amb un compte que la pugui veure.')
    return cookie


def options(work: Path, url: str, qjs: Path | None = None, media_format: str = 'mp3') -> dict:
    configure_windows_network()
    cookie = instagram_session(work, url)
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
        'noplaylist': True, 'playlist_items': '1', 'skip_download': False,
        'format': 'bestaudio/best', 'windowsfilenames': True,
        'outtmpl': str(work / 'media' / 'source.%(ext)s'),
        'socket_timeout': 20, 'retries': 3, 'fragment_retries': 3, 'extractor_retries': 3,
        'concurrent_fragment_downloads': 16,
        'cachedir': ytdlp_cache_dir(), 'progress_hooks': [progress], 'compat_opts': set(),
        'js_runtimes': {'quickjs': {'path': str(qjs or ROOT.parent / 'bin' / ('qjs.exe' if os.name == 'nt' else 'qjs'))}},
        'overwrites': False,
        'match_filter': lambda info, incomplete=False: 'Aquest directe encara no s’ha acabat. Torna-ho a provar quan el vídeo estigui publicat.' if info.get('is_live') or info.get('live_status') in ('is_live', 'is_upcoming') else None,
    }
    if is_video:
        opts['merge_output_format'] = 'mp4'
    if cookie:
        opts['cookiefile'] = cookie
        import BrowserLogin
        agent = BrowserLogin.saved_user_agent()
        if agent:
            opts['http_headers'] = {'User-Agent': agent}
    return opts


def publish(source: Path, output: Path, title: str, work: Path, ext: str = '.mp3') -> Path:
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
    atomic_text(work / 'partial.txt', str(partial))
    try:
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
        shutil.copyfile(source, partial)
        for number in range(1, 10001):
            target = output / (stem + (f' ({number})' if number > 1 else '') + ext)
            try:
                if os.name == 'nt':
                    os.rename(partial, target)  # On Windows this never replaces an existing file.
                else:
                    os.link(partial, target)
                    partial.unlink()
                return target
            except FileExistsError:
                continue
        raise ValueError('Hi ha massa arxius amb el mateix nom a la carpeta de destinació.')
    finally:
        partial.unlink(missing_ok=True)
        (work / 'partial.txt').unlink(missing_ok=True)


class MediaConversionError(ValueError):
    def __init__(self, user_message: str, detail: str, kind: str = 'conversion'):
        super().__init__(detail)
        self.user_message = user_message
        self.kind = kind


def validate_mp4(media: Path) -> None:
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


def convert_media(media: Path, converted: Path, ffmpeg: Path, metadata: dict | None = None, *, work: Path | None = None, duration: float = 0.0, pct_start: float = 65.0, pct_end: float = 98.0) -> None:
    command = [str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin', '-n', '-i', str(media), '-map', '0:a:0', '-vn', '-ac', '2', '-c:a', 'libmp3lame', '-b:a', '320k']
    if metadata:
        for key in ('title', 'artist', 'comment'):
            if metadata.get(key):
                command += ['-metadata', key + '=' + clean_line(metadata[key])]
        command += ['-id3v2_version', '3']
    command.append(str(converted))
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    returncode, detail = run_ffmpeg_with_progress(command, work, duration, 'Convertint a MP3…', flags, pct_start=pct_start, pct_end=pct_end)
    if not returncode:
        return
    detail = detail.replace(str(media), '[vídeo temporal]').replace(str(converted), '[àudio temporal]')[-1500:]
    lower = detail.lower()
    if 'matches no streams' in lower or 'does not contain any stream' in lower:
        message, kind = 'L’arxiu de vídeo descarregat no conté cap pista d’àudio.', 'no_audio'
    elif any(word in lower for word in ('no such file', 'error opening input', 'could not open')):
        message, kind = 'No s’ha pogut obrir o llegir l’arxiu de vídeo.', 'input'
    elif any(word in lower for word in ('permission denied', 'no space left', 'access is denied', 'error opening output')):
        message, kind = 'No s’ha pogut escriure l’àudio convertit.', 'output'
    else:
        message, kind = 'No s’ha pogut convertir aquest format de vídeo.', 'conversion'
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
            [str(ffmpeg), '-hide_banner', '-i', str(media)],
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
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                if line.startswith('out_time_us='):
                    try:
                        us = int(line.split('=', 1)[1].strip())
                        now = time.monotonic()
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
            if proc.stdout:
                proc.stdout.close()
    try:
        err_txt = err_path.read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        err_txt = ''
    finally:
        err_path.unlink(missing_ok=True)
    return proc.returncode, err_txt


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
    """Fast stream-copy mux when QuickTime-compatible; hardware VideoToolbox H.264 encode for AV1/VP9."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    inputs = ['-i', str(video)] + (['-i', str(audio)] if audio else [])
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
    hevc_tag = ['-tag:v', 'hvc1'] if (effective_vcodec or '').lower().startswith(('hevc', 'h265', 'hev1', 'hvc1')) else []

    # Instant stream copy when video & audio are already QuickTime-compatible (1080p/TikTok/IG/X).
    if qt_video and qt_audio:
        copy_cmd = [
            str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
            *inputs, *maps, '-c', 'copy', *hevc_tag, '-movflags', '+faststart', str(converted),
        ]
        result = subprocess.run(copy_cmd, capture_output=True, timeout=3600, creationflags=flags)
        if not result.returncode and converted.is_file() and converted.stat().st_size > 0:
            return
        converted.unlink(missing_ok=True)

    # If video is already QuickTime-compatible (H.264/HEVC) and only audio needs AAC, copy video without re-encoding!
    if qt_video and not qt_audio:
        audio_only_cmd = [
            str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
            *inputs, *maps, '-c:v', 'copy', *hevc_tag, '-c:a', 'aac', '-b:a', '192k',
            '-movflags', '+faststart', str(converted),
        ]
        acode, _ = run_ffmpeg_with_progress(
            audio_only_cmd, work, duration, 'Preparant el vídeo…', flags, pct_start=pct_start, pct_end=pct_end
        )
        if not acode and converted.is_file() and converted.stat().st_size > 0:
            return
        converted.unlink(missing_ok=True)

    # Convert 4K/2K VP9/AV1 to QuickTime-native H.264 using Apple Silicon hardware VideoToolbox (-prio_speed 1).
    audio_args = ['-c:a', 'copy'] if qt_audio else ['-c:a', 'aac', '-b:a', '192k']
    encoders = []
    if __import__('sys').platform == 'darwin':
        encoders.append(['-c:v', 'h264_videotoolbox', '-q:v', '68', '-prio_speed', '1', '-allow_sw', '1'])
    encoders.append(['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20'])

    last_code, last_err = 1, ''
    for vcodec in encoders:
        converted.unlink(missing_ok=True)
        transcode_cmd = [
            str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
            *inputs, *maps, *vcodec, '-pix_fmt', 'yuv420p', *audio_args,
            '-movflags', '+faststart', str(converted),
        ]
        last_code, last_err = run_ffmpeg_with_progress(
            transcode_cmd, work, duration, 'Preparant el vídeo…', flags, pct_start=pct_start, pct_end=pct_end
        )
        if not last_code and converted.is_file() and converted.stat().st_size > 0:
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
) -> bool:
    """Multi-connection HTTP Range downloader (~8-10x faster on YouTube single-stream DASH)."""
    from concurrent.futures import ThreadPoolExecutor
    import requests
    from requests.adapters import HTTPAdapter

    dest.parent.mkdir(parents=True, exist_ok=True)
    req_headers = {str(k): str(v) for k, v in (headers or {}).items() if k.lower() != 'range'}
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
                        if 400 <= resp.status_code < 500:
                            cancel_event.set()
                            return
                        if resp.status_code not in (200, 206):
                            raise RuntimeError(f'HTTP {resp.status_code}')
                        if resp.status_code == 200 and len(ranges) > 1:
                            cancel_event.set()
                            return
                        offset = start
                        for piece in resp.iter_content(chunk_size=256 * 1024):
                            if cancel_event.is_set():
                                return
                            if not piece:
                                continue
                            if has_pwrite:
                                os.pwrite(fd, piece, offset)
                            else:
                                with write_lock:
                                    os.lseek(fd, offset, os.SEEK_SET)
                                    os.write(fd, piece)
                            n = len(piece)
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
    except Exception:
        failed = True
        return False
    finally:
        os.close(fd)
        session.close()
        if failed:
            dest.unlink(missing_ok=True)


def try_fast_mp4_download(info: dict, work: Path, ffmpeg_bin: Path, *, has_cookies: bool = False) -> Path | None:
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
                cancel_event=shared_cancel,
            )
            with dl_lock:
                progress_state[slot + '_spd'] = 0.0
            if not ok:
                shared_cancel.set()
            return ok

        with ThreadPoolExecutor(max_workers=2) as pair:
            fv = pair.submit(run_slot, 'v', vfmt['url'], vfmt.get('http_headers'), video_path, vsize, v_workers)
            fa = pair.submit(run_slot, 'a', afmt['url'], afmt.get('http_headers'), audio_path, asize, a_workers)
            if not (fv.result() and fa.result()):
                return None
    else:
        if not fast_download_stream(
            vfmt['url'], vfmt.get('http_headers'), video_path, vsize, work,
            workers=v_workers, on_progress=lambda done, spd: report_stream('v', done, spd),
        ):
            return None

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


def try_fast_mp3_download(cached: dict, work: Path, ffmpeg_bin: Path) -> Path | None:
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

    if not fast_download_stream(aurl, afmt.get('http_headers'), audio_path, asize, work, workers=workers, on_progress=report_audio):
        return None
    set_progress(work, 65, 'Convertint a MP3…')
    converted = work / 'converted.mp3'
    convert_media(audio_path, converted, ffmpeg_bin, work=work, duration=float(cached.get('duration') or 0))
    set_progress(work, 100, 'A punt')
    return converted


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
) -> Path:
    fmt = normalize_media_format(media_format)
    qual = normalize_quality(quality)
    set_progress(work, 4, 'Connectant…', indeterminate=True)
    host = (urllib.parse.urlsplit(url).hostname or '').lower()
    ffmpeg_bin = ffmpeg or ROOT.parent / 'bin' / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
    is_video = fmt == 'mp4'
    ext = '.mp4' if is_video else '.mp3'

    # Fast cache-hit path BEFORE importing yt_dlp (saves import overhead on warm probe cache).
    if host != 'open.spotify.com' and spotify_track is None and not host.endswith(('x.com', 'twitter.com', 'instagram.com')):
        if not is_video:
            cached_mp3 = load_probe_cache(url, media_format='mp3')
            if cached_mp3:
                configure_windows_network()
                fast_mp3 = try_fast_mp3_download(cached_mp3, work, ffmpeg_bin)
                if fast_mp3 is not None:
                    destination = publish(fast_mp3, output, clean_line(cached_mp3.get('title') or 'Àudio'), work, ext='.mp3')
                    atomic_text(work / 'result.txt', 'OK\n' + str(destination))
                    status(work, 'Àudio preparat. Ja el pots descarregar.')
                    return destination
        else:
            cached_mp4 = load_probe_cache(url, qual, media_format='mp4')
            if cached_mp4:
                configure_windows_network()
                fast_mp4 = try_fast_mp4_download(cached_mp4, work, ffmpeg_bin)
                if fast_mp4 is not None:
                    destination = publish(fast_mp4, output, clean_line(cached_mp4.get('title') or 'Vídeo'), work, ext='.mp4')
                    atomic_text(work / 'result.txt', 'OK\n' + str(destination))
                    status(work, 'Vídeo preparat. Ja el pots descarregar.')
                    return destination

    from yt_dlp import YoutubeDL
    if host == 'open.spotify.com':
        import SpotifyMatch
        search_options = options(work, url, qjs)
        search_options.pop('playlist_items', None)
        search_options['extract_flat'] = 'in_playlist'
        search_options['skip_download'] = True
        search_options.update(socket_timeout=12, retries=1, extractor_retries=1)
        with YoutubeDL(search_options) as ydl:
            track, chosen = SpotifyMatch.resolve(url, ydl, lambda message: status(work, message))
        target = SpotifyMatch.youtube_url(chosen)
        atomic_text(work / 'match.json', json.dumps({
            'spotify_url': track.url, 'youtube_url': target, 'title': track.title,
            'artists': track.artists, 'spotify_duration': track.duration,
            'youtube_duration': chosen.get('duration'),
            'channel': chosen.get('channel') or chosen.get('uploader'),
        }, ensure_ascii=False))
        atomic_text(work / 'match.txt', clean_line('YouTube - ' + track.name)[:300])
        return download(target, output, work, ffmpeg, qjs, spotify_track=track, media_format='mp3')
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
            convert_media(media, converted, ffmpeg_bin)
        destination = publish(converted, output, title, work, ext=ext)
        atomic_text(work / 'result.txt', 'OK\n' + str(destination))
        status(work, 'Vídeo preparat. Ja el pots descarregar.' if is_video else 'Àudio preparat. Ja el pots descarregar.')
        return destination
    social = host.endswith(('x.com', 'twitter.com', 'instagram.com', 'tiktok.com'))
    if is_video:
        primary = mp4_format_selector(qual, social=social)
        selectors = [primary, 'best[ext=mp4]/bestvideo+bestaudio/best']
    else:
        selectors = ['best[protocol=https][ext=mp4]/best[protocol=http][ext=mp4]/bestaudio/best', 'bestaudio/best'] if social else ['bestaudio/best']
    attempt_errors = []
    for attempt, selector in enumerate(selectors):
        if attempt:
            status(work, 'Provant un altre format de vídeo…' if is_video else 'Provant un altre format d’àudio…')
            (work / 'session.txt').unlink(missing_ok=True)
            shutil.rmtree(work / 'media', ignore_errors=True)
            (work / 'converted.mp3').unlink(missing_ok=True)
            (work / 'converted.mp4').unlink(missing_ok=True)
        opts = options(work, url, qjs, media_format=fmt)
        opts['format'] = selector
        if is_video:
            opts['format_sort'] = mp4_format_sort(qual)
        if host.endswith(('x.com', 'twitter.com')):
            opts['http_chunk_size'] = 1024 * 1024
        opts['ffmpeg_location'] = str(ffmpeg_bin)
        fast_converted = None
        pre_extracted = None
        has_cookies = bool(opts.get('cookiefile'))
        if is_video and not host.endswith(('x.com', 'twitter.com')) and not has_cookies:
            with YoutubeDL({**opts, 'skip_download': True}) as ydl:
                probe_info = ydl.extract_info(url, download=False)
                if probe_info and 'entries' in probe_info:
                    probe_info = next((e for e in probe_info['entries'] if e), None)
            if probe_info:
                save_probe_cache(url, probe_info)
                fast_converted = try_fast_mp4_download(probe_info, work, ffmpeg_bin, has_cookies=has_cookies)
                if fast_converted is None and not probe_info.get('requested_downloads'):
                    pre_extracted = probe_info
            if fast_converted is not None:
                destination = publish(fast_converted, output, clean_line(probe_info.get('title') or 'Vídeo'), work, ext='.mp4')
                atomic_text(work / 'result.txt', 'OK\n' + str(destination))
                status(work, 'Vídeo preparat. Ja el pots descarregar.')
                return destination
        with YoutubeDL(opts) as ydl:
            if pre_extracted is not None:
                info = ydl.process_ie_result(pre_extracted, download=True)
            else:
                info = ydl.extract_info(url, download=True)
            if info and 'entries' in info:
                info = next((e for e in info['entries'] if e), None)
            if not info:
                raise ValueError('No s’ha trobat cap vídeo o àudio descarregable.')
            if spotify_track is not None:
                import SpotifyMatch
                if SpotifyMatch.match_score(spotify_track, info) is None:
                    raise SpotifyMatch.SpotifyError('La coincidència de YouTube ha canviat i no s’ha pogut verificar. Torna-ho a provar.')
            requested = info.get('requested_downloads') or []
            media = Path(requested[0].get('filepath') or ydl.prepare_filename(info)) if requested else Path(ydl.prepare_filename(info))
        if not media.is_file():
            raise ValueError('No s’ha pogut localitzar el contingut descarregat.')
        with media.open('rb') as response_file:
            header = response_file.read(512).lstrip(b'\xef\xbb\xbf \t\r\n').lower()
        if not header or header.startswith((b'<html', b'<!doctype html')):
            raise ValueError('El servei o la xarxa ha retornat una pàgina de bloqueig en lloc del vídeo.')
        set_progress(work, 88 if is_video else 82, 'Preparant el vídeo…' if is_video else 'Convertint a MP3…', indeterminate=not is_video and not (info.get('duration') or 0))
        converted = work / ('converted' + ext)
        try:
            validate_mp4(media)
            if is_video:
                req_fmts = info.get('requested_formats') or []
                vcodec_hint = req_fmts[0].get('vcodec') if req_fmts else info.get('vcodec')
                acodec_hint = req_fmts[1].get('acodec') if len(req_fmts) > 1 else info.get('acodec')
                convert_video_mp4(
                    media, converted, ffmpeg_bin,
                    vcodec_hint=vcodec_hint, acodec_hint=acodec_hint,
                    work=work, duration=float(info.get('duration') or 0),
                    pct_start=88.0, pct_end=98.0,
                )
            else:
                metadata = None if spotify_track is None else {
                    'title': spotify_track.title, 'artist': ', '.join(spotify_track.artists),
                    'comment': 'Àudio de YouTube. Referència Spotify: ' + spotify_track.url + ' | Font: ' + url,
                }
                convert_media(media, converted, ffmpeg_bin, metadata, work=work, duration=float(info.get('duration') or 0), pct_start=82.0, pct_end=98.0)
        except MediaConversionError as error:
            recovered = False
            if error.kind != 'output' and host.endswith(('x.com', 'twitter.com')) and attempt == 0 and info.get('url', '').startswith('https://') and info.get('protocol') in ('http', 'https'):
                try:
                    import BrowserMedia
                    converted.unlink(missing_ok=True)
                    BrowserMedia.public_media(info['url'], media, work, lambda message: status(work, message))
                    validate_mp4(media)
                    if is_video:
                        convert_video_mp4(media, converted, ffmpeg_bin)
                    else:
                        convert_media(media, converted, ffmpeg_bin)
                    recovered = True
                except Exception as browser_error:
                    error = MediaConversionError(error.user_message, f'{error}; alternativa de navegador: {clean_line(str(browser_error))[:400]}', error.kind)
            if not recovered:
                with media.open('rb') as diagnostic_source:
                    header_signature = diagnostic_source.read(16).hex()
                detail = f'{error}; fitxer rebut: {media.stat().st_size} bytes' + (f'; capçalera {header_signature}' if header_signature else '')
                attempt_errors.append(detail[:780])
                if attempt + 1 < len(selectors) and error.kind != 'output':
                    continue
                raise MediaConversionError(error.user_message, ' | '.join(attempt_errors), error.kind) from error
        destination = publish(converted, output, clean_line(spotify_track.name if spotify_track is not None else info.get('title', media.stem)), work, ext=ext)
        atomic_text(work / 'result.txt', 'OK\n' + str(destination))
        status(work, 'Vídeo preparat. Ja el pots descarregar.' if is_video else 'Àudio preparat. Ja el pots descarregar.')
        return destination
    raise ValueError('No s’ha pogut obtenir un vídeo vàlid.' if is_video else 'No s’ha pogut obtenir una pista d’àudio vàlida.')


def save_prepared(source: Path, target: Path, work: Path) -> Path:
    is_video = source.suffix.lower() == '.mp4'
    if not source.is_file():
        raise ValueError('El vídeo preparat ja no està disponible. Torna’l a preparar.' if is_video else 'L’àudio preparat ja no està disponible. Torna’l a convertir.')
    if source.resolve() == target.resolve():
        raise ValueError('Tria una carpeta fora dels arxius temporals de l’app.')
    status(work, 'Desant el vídeo…' if is_video else 'Desant l’àudio…')
    fd, name = tempfile.mkstemp(prefix='.audio-mp3-', suffix='.partial', dir=target.parent)
    os.close(fd)
    partial = Path(name)
    atomic_text(work / 'partial.txt', str(partial))
    try:
        cloned = False
        if __import__('sys').platform == 'darwin':
            partial.unlink(missing_ok=True)
            cloned = subprocess.run(['/bin/cp', '-c', str(source), str(partial)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        if not cloned:
            shutil.copyfile(source, partial)
        os.replace(partial, target)  # The Windows Save dialog confirms any overwrite first.
    finally:
        partial.unlink(missing_ok=True)
        (work / 'partial.txt').unlink(missing_ok=True)
    atomic_text(work / 'result.txt', 'OK\n' + str(target))
    status(work, 'Operació completada.')
    return target


def friendly_error(detail: str) -> str:
    lower = detail.lower()
    if any(t in lower for t in ('connectionreset', '10054', 'connection aborted', 'connection reset')):
        return 'La connexió s’ha tallat abans de rebre el contingut.'
    if '407' in lower:
        return 'La xarxa demana autenticació per connectar-se a Internet.'
    if '12175' in lower:
        return 'No s’ha pogut validar la connexió segura amb aquest servei.'
    if any(t in lower for t in ('12029', '12152', '12030')):
        return 'La connexió amb el servei s’ha interromput.'
    if '12002' in lower:
        return 'La connexió amb el servei ha superat el temps d’espera.'
    if any(t in lower for t in ('login', 'log in', 'sign in', 'cookies', 'private', 'not a bot')):
        return 'Aquest contingut demana accés amb un compte i no es pot obtenir amb l’enllaç públic.'
    if any(t in lower for t in ('unavailable', 'not available', 'removed', '404', 'deleted')):
        return 'Aquest contingut ja no està disponible o no és accessible.'
    if any(t in lower for t in ('timed out', 'timeout', 'name resolution', 'connectionerror')):
        return 'No s’ha pogut connectar amb el servei. Torna-ho a provar.'
    if 'bloqueig' in lower:
        return 'El servei o la xarxa bloqueja l’accés a aquest contingut.'
    if any(t in lower for t in ('permission', 'access is denied', 'denied', 'disk full')):
        return 'No s’ha pogut desar l’arxiu. Tria una altra carpeta.'
    if len(detail) < 180 and 'ERROR:' not in detail:
        return detail
    return 'No s’ha pogut completar l’operació. Pots tornar-ho a provar.'


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['prepare', 'save', 'probe', 'login', 'login-edge', 'login-chrome', 'logout', 'save-session', 'native-media'])
    parser.add_argument('source')
    parser.add_argument('output', type=Path)
    parser.add_argument('work', type=Path)
    parser.add_argument('--format', dest='media_format', choices=['mp3', 'mp4'], default='mp3')
    parser.add_argument('--quality', default='best')
    args = parser.parse_args()
    work = args.work
    work.mkdir(parents=True, exist_ok=True)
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
        detail = re.sub(r'\x1b\[[0-9;]*m', '', clean_line(str(error)))[:1800]
        auth_error = not getattr(error, 'auth_denied', False) and (isinstance(error, SignInRequired) or ('instagram.com' in args.source and any(word in detail.lower() for word in ('log in', 'login_required', 'authentication', 'login required'))))
        if auth_error:
            user_message = str(error) if isinstance(error, SignInRequired) else 'Instagram demana iniciar sessió per veure aquest contingut. Prem «Inicia sessió a Instagram».'
            atomic_text(work / 'result.txt', 'SIGNIN\n' + user_message + '\nInstagram requereix un compte amb accés a aquest contingut.')
        else:
            atomic_text(work / 'result.txt', 'ERROR\n' + getattr(error, 'user_message', friendly_error(detail)) + '\n' + detail + '\nConnexió: ' + NETWORK_INFO)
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
