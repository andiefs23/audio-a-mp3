"""Verify the packaged interpreter, native bridge and local build paths."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

PYTHON_TOOLS = {'python', 'python3', 'python3.13'}
BRIDGE_ID = '@rpath/NavigationBridge.dylib'


def interpreter_only(folder: Path) -> None:
    if folder.is_symlink() or not folder.is_dir() or {p.name for p in folder.iterdir()} != PYTHON_TOOLS:
        raise ValueError('Unexpected command in bundled Python bin directory')
    main = folder / 'python3.13'
    if main.is_symlink() or not main.is_file() or not os.access(main, os.X_OK):
        raise ValueError('Missing Python interpreter')
    for name in ('python', 'python3'):
        alias = folder / name
        if not alias.is_symlink() or alias.readlink() != Path(main.name):
            raise ValueError('Unexpected Python alias')


def scan(contents: Path, forbidden) -> int:
    tokens = {os.fsencode(str(x).rstrip('/') + '/') for x in forbidden if x and str(x) != '/'}
    if not tokens:
        raise ValueError('No paths specified for release audit')
    count = 0
    for f in contents.rglob('*'):
        if f.is_symlink():
            if f.readlink().is_absolute() or not f.resolve(strict=True).is_relative_to(contents.resolve()):
                raise ValueError('External link in bundle')
            continue
        if f.is_file():
            data = f.read_bytes()
            if any(token in data for token in tokens):
                raise ValueError('Bundle contains a local build path in ' + f.name)
            count += 1
    return count


def verify(app: Path, *staging: Path) -> int:
    import pwd
    contents = app / 'Contents'
    interpreter_only(contents / 'Resources/runtime/bin')
    bridge = contents / 'Resources/bin/NavigationBridge.dylib'
    identity = subprocess.check_output(['/usr/bin/otool', '-arch', 'arm64', '-D', bridge],
                                       text=True, timeout=30).splitlines()
    if len(identity) != 2 or identity[-1].strip() != BRIDGE_ID:
        raise ValueError('Unexpected native bridge install name')
    user_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    return scan(contents, (user_home, *staging))
