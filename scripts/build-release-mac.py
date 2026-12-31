#!/usr/bin/env python3
"""Build a self-contained, installable macOS .app bundle and .dmg installer.

Produces:
- build/release/El Baixador.app  (standalone bundle, no symlinks to source tree)
- build/release/El-Baixador-<version>-arm64.dmg  (drag-to-Applications DMG)

Requires macos/runtime and macos/bin (run scripts/setup-mac-deps.py first).
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import plistlib
import runpy
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHECKS = runpy.run_path(str(Path(__file__).with_name('mac_release_checks.py')))
PORTABLE = runpy.run_path(str(Path(__file__).with_name('portable_macos.py')))
SOURCE = ROOT / 'macos'
RELEASE_DIR = ROOT / 'build/release'
APP_NAME = 'El Baixador.app'

# Directories inside macos/runtime that are only needed at build time or unused by the app
RUNTIME_PRUNE_PATHS = [
    'include',
    'share',
    'lib/python3.13/ensurepip',
    'lib/python3.13/idlelib',
    'lib/python3.13/tkinter',
    'lib/python3.13/turtledemo',
    'lib/python3.13/test',
]


def ignore_source_files(_directory: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    for name in names:
        if name in ('__pycache__', '.DS_Store', 'Info.plist', 'runtime', 'bin'):
            ignored.add(name)
        elif name.endswith(('.c', '.h', '.pyc', '.pyo')):
            ignored.add(name)
    return ignored


def ignore_runtime_files(_directory: str, names: list[str]) -> set[str]:
    return {n for n in names if n in ('__pycache__', '.DS_Store') or n.endswith(('.pyc', '.pyo'))}


def is_macho(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open('rb') as f:
            magic = f.read(4)
        return magic in (
            b'\xfe\xed\xfa\xce', b'\xce\xfa\xed\xfe',
            b'\xfe\xed\xfa\xcf', b'\xcf\xfa\xed\xfe',
            b'\xca\xfe\xba\xbe', b'\xbe\xba\xfe\xca',
        )
    except OSError:
        return False


def codesign_bundle(app_path: Path, identity: str) -> None:
    """Sign all embedded Mach-O binaries bottom-up, then sign the .app bundle."""
    print(f'[sign] Signing embedded binaries with identity {identity!r}...')
    macho_files: list[Path] = []
    for root_dir, _dirs, files in os.walk(app_path / 'Contents'):
        for name in files:
            p = Path(root_dir) / name
            if p == app_path / 'Contents/MacOS/AudioMp3':
                continue
            if is_macho(p):
                macho_files.append(p)

    # Sign deepest paths first
    macho_files.sort(key=lambda p: len(p.parts), reverse=True)
    for binary in macho_files:
        subprocess.run(['codesign', '--force', '--sign', identity, str(binary)], check=True)

    # Finally sign the main app bundle
    subprocess.run(['codesign', '--force', '--sign', identity, str(app_path)], check=True)
    subprocess.run(['codesign', '--verify', '--deep', '--strict', str(app_path)], check=True)
    print(f'[ok] Verified signature for {app_path.name}')


def build_app(identity: str) -> tuple[Path, str]:
    runtime_src = SOURCE / 'runtime'
    bin_src = SOURCE / 'bin'
    for required in (runtime_src / 'bin/python3.13', runtime_src / 'include/python3.13', bin_src / 'ffmpeg', bin_src / 'qjs'):
        if not required.exists():
            raise SystemExit(
                f'Missing dependency: {required}\nRun: python3 scripts/setup-mac-deps.py'
            )

    CHECKS['require_inputs'](SOURCE)
    info_bytes = (SOURCE / 'Info.plist').read_bytes()
    info = plistlib.loads(info_bytes)
    version = str(info.get('CFBundleShortVersionString', '0.0'))

    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    app_path = RELEASE_DIR / APP_NAME
    if app_path.exists():
        shutil.rmtree(app_path)

    contents = app_path / 'Contents'
    macos_dir = contents / 'MacOS'
    resources = contents / 'Resources'
    macos_dir.mkdir(parents=True, exist_ok=True)

    # 0. Syntax-check all editable Python sources before packaging
    print('[check] Syntax-checking Python sources...')
    py_sources = [p for p in SOURCE.rglob('*.py') if 'runtime' not in p.parts]
    subprocess.run([str(runtime_src / 'bin/python3.13'), '-m', 'py_compile', *[str(p) for p in py_sources]], check=True)

    # 1. Copy Info.plist
    (contents / 'Info.plist').write_bytes(info_bytes)

    # 2. Copy Python sources, UI assets, icons, and licenses into Resources/
    print('[copy] Copying application resources...')
    shutil.copytree(SOURCE, resources, ignore=ignore_source_files)

    # 3. Copy runtime/ preserving internal symlinks and pruning unused dev directories
    print('[copy] Copying embedded Python runtime...')
    runtime_dst = resources / 'runtime'
    # Import the Python packages in process. Installed command-line entry
    # points refer to the builder's interpreter, which does not ship with the app.
    def packaged_runtime(directory, names):
        if Path(directory) == runtime_src / 'bin':
            return set(names) - {'python', 'python3', 'python3.13'}
        return ignore_runtime_files(directory, names)

    shutil.copytree(runtime_src, runtime_dst, symlinks=True, ignore=packaged_runtime)
    for rel in RUNTIME_PRUNE_PATHS:
        target = runtime_dst / rel
        if target.exists():
            shutil.rmtree(target)
    for pip_entry in (runtime_dst / 'lib/python3.13/site-packages').glob('pip*'):
        if pip_entry.is_dir():
            shutil.rmtree(pip_entry)
        else:
            pip_entry.unlink(missing_ok=True)

    # 4. Copy required binaries (ffmpeg, qjs) and compile native Launcher & NavigationBridge
    bin_dst = resources / 'bin'
    bin_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(bin_src / 'ffmpeg', bin_dst / 'ffmpeg')
    shutil.copy2(bin_src / 'qjs', bin_dst / 'qjs')

    print('[build] Compiling native arm64 launcher and WebKit bridge...')
    subprocess.run([
        'clang', '-arch', 'arm64', '-mmacosx-version-min=13.0', '-O2',
        '-I' + str(runtime_src / 'include/python3.13'),
        str(SOURCE / 'Launcher.c'),
        '-o', str(macos_dir / 'AudioMp3'),
    ], check=True)
    subprocess.run([
        'clang', '-dynamiclib', '-arch', 'arm64', '-mmacosx-version-min=13.0', '-O2',
        '-install_name', '@rpath/NavigationBridge.dylib',
        '-framework', 'Foundation', '-framework', 'WebKit',
        str(SOURCE / 'NavigationBridge.c'),
        '-o', str(bin_dst / 'NavigationBridge.dylib'),
    ], check=True)

    if not (resources / 'BUILD.txt').is_file():
        revision = subprocess.check_output(['git', 'rev-parse', '--verify', 'HEAD'], cwd=ROOT, text=True).strip()
        (resources / 'BUILD.txt').write_text(revision + '\n', encoding='ascii')

    # 5. Codesign for Apple Silicon execution
    codesign_bundle(app_path, identity)
    CHECKS["verify_bundle"](app_path)
    PORTABLE["verify"](app_path, ROOT)
    return app_path, version


def build_dmg(app_path: Path, version: str) -> Path:
    dmg_path = RELEASE_DIR / f'El-Baixador-{version}-arm64.dmg'
    if dmg_path.exists():
        dmg_path.unlink()

    print(f'[dmg] Creating {dmg_path.name}...')
    with tempfile.TemporaryDirectory(prefix='elbaixador-dmg-') as stage:
        stage_dir = Path(stage)
        shutil.copytree(app_path, stage_dir / app_path.name, symlinks=True)
        (stage_dir / 'Applications').symlink_to('/Applications')

        subprocess.run([
            'hdiutil', 'create',
            '-volname', f'El Baixador {version}',
            '-srcfolder', str(stage_dir),
            '-ov',
            '-format', 'UDZO',
            str(dmg_path),
        ], check=True)

    print(f'[ok] Created {dmg_path}')
    return dmg_path


def main() -> int:
    parser = argparse.ArgumentParser(description='Build installable macOS .app and .dmg.')
    parser.add_argument('--sign', default='-', help='Codesign identity (default: ad-hoc "-")')
    parser.add_argument('--no-dmg', action='store_true', help='Skip creating the .dmg disk image')
    parser.add_argument('--dmg-only', action='store_true', help='Only create the .dmg from an existing build/release/El Baixador.app')
    args = parser.parse_args()

    if args.dmg_only:
        app_path = RELEASE_DIR / APP_NAME
        if not app_path.is_dir():
            raise SystemExit(f'Missing {app_path}; run without --dmg-only first.')
        info = plistlib.loads((app_path / 'Contents/Info.plist').read_bytes())
        version = str(info.get('CFBundleShortVersionString', '0.0'))
        CHECKS['verify_bundle'](app_path)
        PORTABLE['verify'](app_path, ROOT)
        subprocess.run(['codesign', '--verify', '--strict', '--deep', app_path], check=True)
        build_dmg(app_path, version)
        return 0

    app_path, version = build_app(args.sign)
    if not args.no_dmg:
        build_dmg(app_path, version)
    print(f'\nReady: {app_path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
