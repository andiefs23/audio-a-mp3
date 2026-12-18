"""Download an accepted Windows release, then hand off to its own NSIS setup."""
from __future__ import annotations

import ctypes
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

from updater import APP_SUPPORT, OFFICIAL_REPO, parse_version

UPDATES = APP_SUPPORT / 'Updates'
MAX_BYTES = 256 * 1024 * 1024
HOSTS = {'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com',
         'github-releases.githubusercontent.com'}


def _trusted(url):
    parsed = urllib.parse.urlsplit(url)
    return parsed.scheme == 'https' and parsed.netloc in HOSTS


class _GitHubRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _trusted(newurl):
            raise ValueError('Unexpected installer redirect')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'ElBaixador-Windows-Updater/1.0'})
    return urllib.request.build_opener(_GitHubRedirect()).open(req, timeout=30)


def download(release, current, progress):
    """Only native API metadata may enter here. The web view never supplies a URL or digest."""
    version = release.get('version') or ''
    name = f'El-Baixador-{version}-x64-Setup.exe'
    url = f'https://github.com/{OFFICIAL_REPO}/releases/download/v{version}/{name}'
    size = release.get('size')
    digest = release.get('digest') or ''
    if (release.get('available') is not True or not re.fullmatch(r'\d+(?:\.\d+){1,3}', version, re.ASCII)
            or (parse_version(version)+(0,)*4)[:4] <= (parse_version(current)+(0,)*4)[:4]
            or release.get('url') != url or type(size) is not int or not 0 < size <= MAX_BYTES
            or not re.fullmatch('sha256:[0-9a-f]{64}', digest)):
        raise ValueError('Invalid release metadata')
    UPDATES.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='release-', dir=UPDATES))
    part = folder / 'download.part'
    final = folder / name
    try:
        h = hashlib.sha256()
        total, previous = 0, -1
        with _open(url) as response, part.open('xb') as f:
            if response.status != 200 or not _trusted(response.geturl()):
                raise ValueError('Unexpected installer response')
            length = response.headers.get('Content-Length')
            if length is not None and int(length) != size:
                raise ValueError('Unexpected installer length')
            while chunk := response.read(256 * 1024):
                total += len(chunk)
                if total > size:
                    raise ValueError('Oversized installer')
                h.update(chunk)
                f.write(chunk)
                pct = total * 100 // size
                if pct != previous:
                    progress(pct)
                    previous = pct
        if total != size or 'sha256:' + h.hexdigest() != digest:
            raise ValueError('Installer verification failed')
        part.rename(final)
        return final
    except Exception:
        part.unlink(missing_ok=True)
        folder.rmdir()
        raise


def _check_installation():
    if os.name != 'nt' or not getattr(sys, 'frozen', False):
        raise RuntimeError('Automatic updates require an installed Windows build')
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\ElBaixador') as key:
        root = Path(winreg.QueryValueEx(key, 'InstallDir')[0])
    if not root.is_absolute() or not (root / 'ElBaixador.exe').samefile(sys.executable):
        raise ValueError('This is not the registered installation')


def install(release, current, progress):
    _check_installation()
    setup = download(release, current, progress)
    # The installer runs independently of the frozen app and waits for our process
    # to exit. Do not pass PyInstaller's private DLL search directory to it.
    kernel = ctypes.windll.kernel32
    try:
        kernel.SetDllDirectoryW(None)
        try:
            child = subprocess.Popen(
                [str(setup), '/S', f'/UPDATEPID={os.getpid()}'],
                cwd=str(setup.parent), close_fds=True,
                env={**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'},
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        finally:
            kernel.SetDllDirectoryW(str(sys._MEIPASS))
        # Catch setup/OS failures before asking the app to close.
        try:
            child.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            return child
        raise RuntimeError('Installer stopped before the app was closed')
    except Exception:
        setup.unlink(missing_ok=True)
        setup.parent.rmdir()
        raise


def cleanup():
    """Only remove old downloads that belong to this updater."""
    if not UPDATES.is_dir():
        return
    for folder in UPDATES.glob('release-*'):
        try:
            if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
                continue
            for file in folder.iterdir():
                if ((file.name == 'download.part' or
                     re.fullmatch(r'El-Baixador-\d+(?:\.\d+){1,3}-x64-Setup\.exe', file.name))
                        and time.time() - file.stat().st_mtime > 3600):
                    file.unlink()
            folder.rmdir()
        except OSError:
            pass
