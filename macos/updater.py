"""Self-updating pure-Python download engine (yt-dlp + yt-dlp-ejs) and GitHub app update checker.

- The engine lives in the current user's application data folder, separate
  from the signed app and from the other edition.
- Every downloaded wheel is SHA-256 verified against PyPI metadata and smoke-tested
  in an isolated subprocess before atomically swapping into place.
- If an override ever fails to import, worker.py automatically rolls back to the
  bundled versions inside the .app.
"""
from __future__ import annotations

import errno
import hashlib
import importlib.metadata
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

APP_SUPPORT = (
    Path(os.environ.get('LOCALAPPDATA') or (Path.home() / 'AppData/Local')) / 'ElBaixador'
    if sys.platform == 'win32'
    else Path.home() / 'Library/Application Support/ElBaixador'
)
ENGINE_DIR = APP_SUPPORT / 'engine'
STATE_PATH = APP_SUPPORT / 'update_state.json'
ENGINE_PACKAGES = ('yt-dlp', 'yt-dlp-ejs')
USER_AGENT = 'ElBaixador-Updater/1.0'
ENGINE_INVALID = 'El motor nou no ha superat la comprovació. Es conserva el motor anterior.'


def engine_message(error: Exception) -> str:
    """Keep local paths, request details and child-process stderr out of alerts."""
    if isinstance(error, HTTPError):
        if error.code == 407:
            return 'La xarxa demana autenticació per connectar-se a Internet.'
        if error.code in (401, 403, 451):
            return 'El servidor ha denegat la petició d’actualització.'
        return 'El servidor d’actualitzacions no està disponible. Torna-ho a provar més tard.'
    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, ssl.SSLError):
        return 'No s’ha pogut validar la connexió segura. Comprova la data i la xarxa.'
    if isinstance(reason, TimeoutError):
        return 'S’ha esgotat el temps d’espera. Torna-ho a provar més tard.'
    if isinstance(error, (URLError, ConnectionError)):
        return 'No s’ha pogut connectar amb el servidor d’actualitzacions. Comprova la connexió.'
    if isinstance(error, PermissionError):
        return 'No s’ha pogut desar el motor. Revisa els permisos de la carpeta de l’aplicació.'
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return 'No hi ha prou espai per actualitzar el motor. Allibera espai i torna-ho a provar.'
    if isinstance(error, (zipfile.BadZipFile, subprocess.TimeoutExpired)) or (
            isinstance(error, RuntimeError) and (str(error) == ENGINE_INVALID or 'SHA-256' in str(error))):
        return ENGINE_INVALID
    return 'No s’ha pogut actualitzar el motor. Torna-ho a provar més tard.'


def parse_version(raw: str | None) -> tuple[int, ...]:
    """Parse version strings like 'v4.5.1' or '2026.12.6' into comparable integer tuples."""
    text = str(raw or '').strip().lstrip('vV')
    nums = [int(n) for n in re.findall(r'\d+', text)]
    return tuple(nums) if nums else (0,)


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    tmp.write_text(content, encoding='utf-8')
    os.replace(tmp, path)


def _inject_tls() -> None:
    if sys.platform == 'darwin':
        try:
            import truststore
            truststore.inject_into_ssl()
        except Exception:
            pass


def _engine_open(req, timeout, *, wheel=False):
    if sys.platform == 'win32':
        from update_transport import read_data
        return io.BytesIO(read_data(req, timeout, wheel=wheel))
    return urllib.request.urlopen(req, timeout=timeout)


def _fetch_json(url: str, timeout: int = 15) -> dict | list:
    _inject_tls()
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Accept': 'application/json'})
    with _engine_open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def _engine_version(raw) -> bool:
    return isinstance(raw, str) and bool(re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}', raw))


def _engine_manifest(target: Path) -> dict | None:
    manifest = target / 'manifest.json'
    try:
        if (target.is_symlink() or manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 8192
                or not all((target / name.replace('-', '_') / '__init__.py').is_file()
                           for name in ENGINE_PACKAGES)):
            return None
        data = json.loads(manifest.read_text(encoding='utf-8'))
        if isinstance(data, dict) and all(_engine_version(data.get(pkg)) for pkg in ENGINE_PACKAGES):
            return {pkg: data[pkg] for pkg in ENGINE_PACKAGES}
    except (OSError, ValueError, RecursionError):
        pass
    return None


def _import_checked(target: Path) -> None:
    # A missing wheel must not be masked by a successful import from the app.
    expected = _engine_manifest(target)
    if not expected:
        raise RuntimeError(ENGINE_INVALID)
    for package in ENGINE_PACKAGES:
        name = package.replace('-', '_')
        entry = target / name / '__init__.py'
        if entry.resolve() != entry:
            raise RuntimeError(ENGINE_INVALID)
        module = importlib.import_module(name)
        if Path(module.__file__).resolve() != entry:
            raise RuntimeError(ENGINE_INVALID)
        if name == 'yt_dlp' and not callable(getattr(module, 'YoutubeDL', None)):
            raise RuntimeError(ENGINE_INVALID)
        version = module.version.__version__ if name == 'yt_dlp' else module.version
        if not _engine_version(version) or parse_version(version) != parse_version(expected[package]):
            raise RuntimeError(ENGINE_INVALID)

    # Importing just the top-level packages doesn't read the EJS data. Match
    # yt-dlp's major/minor requirement and use its package's own resource API.
    vendor = importlib.import_module('yt_dlp.extractor.youtube.jsc._builtin.vendor')
    solver = importlib.import_module('yt_dlp_ejs.yt.solver')
    if (not Path(vendor.__file__).resolve().is_relative_to(target / 'yt_dlp')
            or not Path(solver.__file__).resolve().is_relative_to(target / 'yt_dlp_ejs')
            or not _engine_version(vendor.VERSION)
            or parse_version(vendor.VERSION)[:2] != parse_version(expected['yt-dlp-ejs'])[:2]):
        raise RuntimeError(ENGINE_INVALID)
    for read in (solver.core, solver.lib):
        source = read()
        if not isinstance(source, str) or not source.strip():
            raise RuntimeError(ENGINE_INVALID)


def smoke_engine(directory) -> int:
    """Called from a fresh isolated interpreter or the frozen Windows entry point."""
    target = Path(directory).resolve()
    sys.path.insert(0, str(target))
    try:
        _import_checked(target)
        if sys.platform == 'win32' and getattr(sys, 'frozen', False):
            # Register the same transport used on the first real download.
            # Incompatible engine APIs must fail before replacing the old pair.
            import WindowsNetwork  # noqa: F401
    except Exception:
        return 1
    return 0


def _working_pair(directory: Path) -> bool:
    if not _engine_manifest(directory):
        return False
    command = (
        [sys.executable, '--smoke-engine', str(directory)]
        if getattr(sys, 'frozen', False)
        else [
            sys.executable, '-I', '-B', '-c',
            'import sys; sys.path.insert(0, sys.argv[1]); from updater import smoke_engine; '
            'sys.exit(smoke_engine(sys.argv[2]))',
            str(Path(__file__).resolve().parent), str(directory),
        ]
    )
    result = subprocess.run(
        command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    return result.returncode == 0


def activate_engine_override(engine_dir: Path | None = None) -> bool:
    """Prepend updated pure-Python engine to sys.path, with automatic rollback if broken."""
    target = engine_dir or ENGINE_DIR
    if target.is_symlink() or not (target / 'yt_dlp').is_dir():
        return False
    try:
        target = target.resolve()
        original = target.stat()
    except OSError:
        return False
    entry = str(target)
    inserted = entry not in sys.path
    if inserted:
        sys.path.insert(0, entry)
    loaded = set(sys.modules)
    try:
        _import_checked(target)
        return True
    except Exception:
        if inserted and entry in sys.path:
            sys.path.remove(entry)
        for mod in set(sys.modules) - loaded:
            if mod.partition('.')[0] in ('yt_dlp', 'yt_dlp_ejs'):
                sys.modules.pop(mod, None)
        if ('yt_dlp' in loaded or 'yt_dlp_ejs' in loaded) and _engine_manifest(target):
            # A process with a preloaded engine cannot verify the other copy.
            return False
        try:
            if not os.path.samestat(target.stat(), original):
                # Another process has already installed a new pair.
                return False
            broken = target.with_name('engine.broken')
            shutil.rmtree(broken, ignore_errors=True)
            target.rename(broken)
        except OSError:
            pass
        return False


def installed_engine_versions(engine_dir: Path | None = None) -> dict:
    """Return currently active yt-dlp / yt-dlp-ejs versions and whether an override is active."""
    target = engine_dir or ENGINE_DIR
    versions = _engine_manifest(target)
    if versions:
        return dict(versions, source='actualitzat')
    versions = {'source': 'integrat'}
    for pkg in ENGINE_PACKAGES:
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            versions[pkg] = '0'
    return versions


def _latest_pypi_wheel(package: str) -> tuple[str, str, str]:
    """Return (version, wheel_url, sha256) for the latest pure-Python wheel on PyPI."""
    if package not in ENGINE_PACKAGES:
        raise ValueError('Unknown engine package')
    data = _fetch_json(f'https://pypi.org/pypi/{package}/json', timeout=15)
    version = str((data.get('info') or {}).get('version') or '')
    if not _engine_version(version):
        raise RuntimeError(ENGINE_INVALID)
    filename = package.replace('-', '_') + '-' + version + '-py3-none-any.whl'
    for item in data.get('urls') or ():
        if (item.get('packagetype') == 'bdist_wheel' and item.get('filename') == filename
                and not item.get('yanked')):
            sha = str((item.get('digests') or {}).get('sha256') or '')
            url = str(item.get('url') or '')
            parts = urlsplit(url)
            if (parts.scheme == 'https' and parts.netloc == 'files.pythonhosted.org'
                    and parts.path.endswith('/' + filename) and re.fullmatch('[a-f0-9]{64}', sha)):
                return version, url, sha
    raise RuntimeError(f'No s’ha trobat un paquet compatible per a {package}.')


def _download_verified(url: str, dest: Path, expected_sha256: str) -> None:
    _inject_tls()
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    h = hashlib.sha256()
    with _engine_open(req, timeout=60, wheel=True) as resp, dest.open('wb') as out:
        while chunk := resp.read(256 * 1024):
            h.update(chunk)
            out.write(chunk)
    if h.hexdigest() != expected_sha256:
        dest.unlink(missing_ok=True)
        raise RuntimeError('La verificació de seguretat SHA-256 ha fallat.')


def update_engine(engine_dir: Path | None = None) -> dict:
    """Check PyPI for newer yt-dlp / yt-dlp-ejs wheels, verify SHA-256, smoke-test, and swap atomically."""
    target = engine_dir or ENGINE_DIR
    if target.is_symlink():
        raise RuntimeError(ENGINE_INVALID)
    current = installed_engine_versions(target)
    latest_meta = {}
    needs_update = False
    for pkg in ENGINE_PACKAGES:
        ver, url, sha = _latest_pypi_wheel(pkg)
        latest_meta[pkg] = (ver, url, sha)
        if parse_version(ver) > parse_version(current.get(pkg)):
            needs_update = True

    if not needs_update and current['source'] == 'actualitzat':
        # A manifest can survive a failed disk write. Test the actual pair
        # before claiming it is current, even on an equal-version check.
        needs_update = not _working_pair(target)
    if not needs_update:
        return {
            'updated': False,
            'yt-dlp': current.get('yt-dlp', ''),
            'yt-dlp-ejs': current.get('yt-dlp-ejs', ''),
        }

    if any(parse_version(meta[0]) < parse_version(current.get(pkg)) for pkg, meta in latest_meta.items()):
        raise RuntimeError(ENGINE_INVALID)

    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='engine-staging-', dir=target.parent))
    try:
        with tempfile.TemporaryDirectory(prefix='engine-wheels-') as wheel_dir:
            for pkg, (ver, url, sha) in latest_meta.items():
                whl = Path(wheel_dir) / f'{pkg}-{ver}.whl'
                _download_verified(url, whl, sha)
                with zipfile.ZipFile(whl) as zf:
                    for member in zf.infolist():
                        # Prevent path traversal outside staging
                        dest = (staging / member.filename).resolve()
                        if not str(dest).startswith(str(staging.resolve()) + os.sep):
                            continue
                        zf.extract(member, staging)

        manifest = {
            'yt-dlp': latest_meta['yt-dlp'][0],
            'yt-dlp-ejs': latest_meta['yt-dlp-ejs'][0],
            'updated_at': time.time(),
        }
        _atomic_write(staging / 'manifest.json', json.dumps(manifest, ensure_ascii=False))
        if not _working_pair(staging):
            raise RuntimeError(ENGINE_INVALID)

        backup = target.with_name('engine.prev')
        shutil.rmtree(backup, ignore_errors=True)
        if target.exists():
            target.rename(backup)
        try:
            staging.rename(target)
        except OSError:
            if backup.exists() and not target.exists():
                backup.rename(target)
            raise
        shutil.rmtree(backup, ignore_errors=True)
        return {
            'updated': True,
            'yt-dlp': manifest['yt-dlp'],
            'yt-dlp-ejs': manifest['yt-dlp-ejs'],
        }
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


OFFICIAL_REPO = 'andiefs23/audio-a-mp3'


def _stable(data):
    return (isinstance(data, dict) and not data.get('draft') and not data.get('prerelease') and
            re.fullmatch(r'v[0-9]+(?:[.][0-9]+){1,3}', str(data.get('tag_name', ''))))


def _asset(data, suffix):
    tag = data['tag_name']
    name = f'El-Baixador-{tag[1:]}-{suffix}'
    url = f'https://github.com/{OFFICIAL_REPO}/releases/download/{tag}/{name}'
    assets = [a for a in data.get('assets', []) if a.get('name') == name]
    if not assets:
        return None
    if (len(assets) != 1 or assets[0].get('state') != 'uploaded' or
            assets[0].get('size', 0) <= 0 or assets[0].get('browser_download_url') != url):
        raise ValueError('Invalid official installer')
    return assets[0]


def check_app_update(current_version: str, repo: str) -> dict:
    """Only offer the matching stable installer from the project's release."""
    if repo != OFFICIAL_REPO or not re.fullmatch(r'[0-9]+(?:[.][0-9]+){1,3}', current_version):
        raise ValueError('Invalid project or installed version')
    data = _fetch_json(f'https://api.github.com/repos/{repo}/releases/latest', timeout=12)
    if not _stable(data):
        raise ValueError('Invalid stable release')
    windows = sys.platform == 'win32'
    suffix = 'x64-Setup.exe' if windows else 'arm64.dmg'
    other = 'arm64.dmg' if windows else 'x64-Setup.exe'
    asset = _asset(data, suffix)
    if asset is None and _asset(data, other):
        # A platform-specific hotfix must not break checks on the other OS.
        history = _fetch_json(f'https://api.github.com/repos/{repo}/releases?per_page=30', timeout=12)
        if not isinstance(history, list):
            raise ValueError('Invalid release list')
        for candidate in sorted((r for r in history if _stable(r)),
                                key=lambda r: parse_version(r['tag_name']), reverse=True):
            asset = _asset(candidate, suffix)
            if asset is not None:
                data = candidate
                break
    latest = data['tag_name'][1:]
    def normalized(version):
        return (parse_version(version) + (0, 0, 0))[:4]

    available = normalized(latest) > normalized(current_version)
    url = ''
    installer = {}
    if available:
        if asset is None:
            raise ValueError('No matching official installer')
        url = asset['browser_download_url']
        installer = dict(size=asset['size'], digest=asset.get('digest'))
    return dict(available=available, version=latest, url=url, notes=str(data.get('body') or '')[:400], **installer)


def check_updates(current_version: str, repo: str):
    """Keep the two checks independent and only suppress successful daily checks."""
    engine, release = None, None
    engine_error, app_error = '', ''
    try:
        engine = update_engine()
    except Exception as exc:
        engine_error = engine_message(exc)
    try:
        release = check_app_update(current_version, repo)
    except Exception:
        app_error = 'No s’ha pogut comprovar la versió de l’app.'
    # When an app upgrade was offered, don't nag the user on every launch
    # just because the engine server was temporarily unavailable.
    if release is not None and (engine is not None or release.get('available')):
        mark_auto_checked()
    return engine, engine_error, release, app_error


def _load_state(state_path: Path | None = None) -> dict:
    path = state_path or STATE_PATH
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def should_auto_check(interval_hours: float = 24.0, state_path: Path | None = None) -> bool:
    state = _load_state(state_path)
    try:
        last = float(state.get('last_auto_check') or 0.0)
    except (ValueError, TypeError, OverflowError):
        return True
    now = time.time()
    return not math.isfinite(last) or not 0 < last <= now or now - last >= interval_hours * 3600.0


def mark_auto_checked(state_path: Path | None = None) -> None:
    path = state_path or STATE_PATH
    state = _load_state(path)
    state['last_auto_check'] = time.time()
    try:
        _atomic_write(path, json.dumps(state, ensure_ascii=False))
    except OSError:
        pass
