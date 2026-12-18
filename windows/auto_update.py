"""Download an accepted Windows release, then hand off to its own NSIS setup."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import subprocess
import sys

import release_asset
from updater import APP_SUPPORT

UPDATES = APP_SUPPORT / 'Updates'


def download(release, current, progress):
    return release_asset.download(release, current, progress, platform='win32', directory=UPDATES)


def cleanup():
    release_asset.cleanup(UPDATES)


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
