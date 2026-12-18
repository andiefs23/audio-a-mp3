"""Self-updating pure-Python download engine (yt-dlp + yt-dlp-ejs) and GitHub app update checker.

- Engine updates are stored in ~/Library/Application Support/ElBaixador/engine/
  so the signed El Baixador.app bundle is never modified.
- Every downloaded wheel is SHA-256 verified against PyPI metadata and smoke-tested
  in an isolated subprocess before atomically swapping into place.
- If an override ever fails to import, worker.py automatically rolls back to the
  bundled versions inside the .app.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

APP_SUPPORT = (
    Path(os.environ.get('LOCALAPPDATA') or (Path.home() / 'AppData/Local')) / 'ElBaixador'
    if sys.platform == 'win32'
    else Path.home() / 'Library/Application Support/ElBaixador'
)
ENGINE_DIR = APP_SUPPORT / 'engine'
STATE_PATH = APP_SUPPORT / 'update_state.json'
ENGINE_PACKAGES = ('yt-dlp', 'yt-dlp-ejs')
USER_AGENT = 'ElBaixador-Updater/1.0'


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


def _fetch_json(url: str, timeout: int = 15) -> dict | list:
    _inject_tls()
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def activate_engine_override(engine_dir: Path | None = None) -> bool:
    """Prepend updated pure-Python engine to sys.path, with automatic rollback if broken."""
    target = engine_dir or ENGINE_DIR
    if not (target / 'yt_dlp').is_dir():
        return False
    entry = str(target)
    if entry not in sys.path:
        sys.path.insert(0, entry)
    try:
        import yt_dlp  # noqa: F401
        return True
    except Exception:
        if entry in sys.path:
            sys.path.remove(entry)
        for mod in [k for k in list(sys.modules) if k == 'yt_dlp' or k.startswith('yt_dlp.') or k == 'yt_dlp_ejs' or k.startswith('yt_dlp_ejs.')]:
            sys.modules.pop(mod, None)
        try:
            broken = target.with_name('engine.broken')
            shutil.rmtree(broken, ignore_errors=True)
            target.rename(broken)
        except OSError:
            pass
        return False


def installed_engine_versions(engine_dir: Path | None = None) -> dict:
    """Return currently active yt-dlp / yt-dlp-ejs versions and whether an override is active."""
    target = engine_dir or ENGINE_DIR
    manifest = target / 'manifest.json'
    if (target / 'yt_dlp').is_dir() and manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding='utf-8'))
            if data.get('yt-dlp') and data.get('yt-dlp-ejs'):
                return {
                    'yt-dlp': str(data['yt-dlp']),
                    'yt-dlp-ejs': str(data['yt-dlp-ejs']),
                    'source': 'actualitzat',
                }
        except (OSError, ValueError, TypeError):
            pass
    versions = {'source': 'integrat'}
    for pkg in ENGINE_PACKAGES:
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            versions[pkg] = '0'
    return versions


def _latest_pypi_wheel(package: str) -> tuple[str, str, str]:
    """Return (version, wheel_url, sha256) for the latest pure-Python wheel on PyPI."""
    data = _fetch_json(f'https://pypi.org/pypi/{package}/json', timeout=15)
    version = str((data.get('info') or {}).get('version') or '')
    for item in data.get('urls') or ():
        if item.get('packagetype') == 'bdist_wheel' and str(item.get('filename', '')).endswith('-py3-none-any.whl'):
            sha = str((item.get('digests') or {}).get('sha256') or '')
            url = str(item.get('url') or '')
            if url.startswith('https://') and len(sha) == 64:
                return version, url, sha
    raise RuntimeError(f'No s’ha trobat un paquet compatible per a {package}.')


def _download_verified(url: str, dest: Path, expected_sha256: str) -> None:
    _inject_tls()
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=60) as resp, dest.open('wb') as out:
        while chunk := resp.read(256 * 1024):
            h.update(chunk)
            out.write(chunk)
    if h.hexdigest() != expected_sha256:
        dest.unlink(missing_ok=True)
        raise RuntimeError('La verificació de seguretat SHA-256 ha fallat.')


def update_engine(engine_dir: Path | None = None) -> dict:
    """Check PyPI for newer yt-dlp / yt-dlp-ejs wheels, verify SHA-256, smoke-test, and swap atomically."""
    target = engine_dir or ENGINE_DIR
    current = installed_engine_versions(target)
    latest_meta = {}
    needs_update = False
    for pkg in ENGINE_PACKAGES:
        ver, url, sha = _latest_pypi_wheel(pkg)
        latest_meta[pkg] = (ver, url, sha)
        if parse_version(ver) > parse_version(current.get(pkg)):
            needs_update = True

    if not needs_update:
        return {
            'updated': False,
            'yt-dlp': current.get('yt-dlp', ''),
            'yt-dlp-ejs': current.get('yt-dlp-ejs', ''),
        }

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

        # Smoke-test importing yt_dlp and yt_dlp_ejs from staging before swapping
        smoke_cmd = (
            [sys.executable, '--smoke-engine', str(staging)]
            if getattr(sys, 'frozen', False)
            else [
                sys.executable, '-I', '-c',
                'import sys; sys.path.insert(0, sys.argv[1]); import yt_dlp, yt_dlp_ejs; print(yt_dlp.version.__version__)',
                str(staging),
            ]
        )
        smoke = subprocess.run(
            smoke_cmd,
            capture_output=True, text=True, timeout=20,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if smoke.returncode != 0:
            raise RuntimeError(f'El motor nou no ha superat la comprovació: {smoke.stderr.strip()[:200]}')

        manifest = {
            'yt-dlp': latest_meta['yt-dlp'][0],
            'yt-dlp-ejs': latest_meta['yt-dlp-ejs'][0],
            'updated_at': time.time(),
        }
        _atomic_write(staging / 'manifest.json', json.dumps(manifest, ensure_ascii=False))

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


def _load_state(state_path: Path | None = None) -> dict:
    path = state_path or STATE_PATH
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def should_auto_check(interval_hours: float = 24.0, state_path: Path | None = None) -> bool:
    state = _load_state(state_path)
    last = float(state.get('last_auto_check') or 0.0)
    return (time.time() - last) >= interval_hours * 3600.0


def mark_auto_checked(state_path: Path | None = None) -> None:
    path = state_path or STATE_PATH
    state = _load_state(path)
    state['last_auto_check'] = time.time()
    try:
        _atomic_write(path, json.dumps(state, ensure_ascii=False))
    except OSError:
        pass
