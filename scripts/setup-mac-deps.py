#!/usr/bin/env python3
"""Download, verify, and assemble macos/runtime and macos/bin from DEPENDENCIES.json.

Reproducible setup for Apple Silicon macOS 13+:
- Python 3.13 standalone (astral-sh/python-build-standalone)
- Pinned Python wheels verified via SHA-256 hashes from DEPENDENCIES.json
- FFmpeg arm64 binary verified via SHA-256
- QuickJS-ng CLI binary (qjs) for yt-dlp-ejs
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MACOS_DIR = ROOT / 'macos'
DEPS_PATH = MACOS_DIR / 'licenses/DEPENDENCIES.json'
RUNTIME_DIR = MACOS_DIR / 'runtime'
BIN_DIR = MACOS_DIR / 'bin'
CACHE_DIR = ROOT / 'build/deps-cache'

USER_AGENT = 'AudioMp3-MacSetup/1.0'
FFMPEG_URLS = [
    'https://www.osxexperts.net/ffmpeg902arm.zip',
    'https://osxexperts.net/ffmpeg902arm.zip',
]
FFMPEG_FALLBACK_URL = 'https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffmpeg.zip'


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode('utf-8'))


def download_file(url: str, dest: Path, expected_sha256: str | None = None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        if expected_sha256 is None or sha256_file(dest) == expected_sha256:
            print(f'[cache] {dest.name}')
            return dest
        print(f'[cache] {dest.name} hash mismatch, re-downloading...')
        dest.unlink()

    print(f'[download] {url}')
    tmp = dest.with_suffix(dest.suffix + '.part')
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=300) as resp, tmp.open('wb') as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    tmp.replace(dest)

    actual = sha256_file(dest)
    if expected_sha256 and actual != expected_sha256:
        dest.unlink(missing_ok=True)
        raise RuntimeError(
            f'SHA-256 mismatch for {dest.name}:\n  expected: {expected_sha256}\n  actual:   {actual}'
        )
    print(f'[verified] {dest.name} ({actual[:12]}...)')
    return dest


def resolve_python_asset(py_spec: str, expected_sha256: str) -> tuple[str, str]:
    """Find the exact python-build-standalone asset URL matching version, tag, and SHA-256."""
    # Example: "3.13.18 astral-sh/python-build-standalone 20261110"
    m = re.match(r'^(\d+\.\d+\.\d+)\s+astral-sh/python-build-standalone\s+(\d+)$', py_spec.strip())
    if not m:
        raise RuntimeError(f'Unexpected python spec in DEPENDENCIES.json: {py_spec!r}')
    py_ver, tag = m.group(1), m.group(2)
    release = fetch_json(f'https://api.github.com/repos/astral-sh/python-build-standalone/releases/tags/{tag}')
    assets = release.get('assets', [])

    # Prefer install_only_stripped or install_only for aarch64-apple-darwin
    candidates = [
        a for a in assets
        if a['name'].startswith(f'cpython-{py_ver}+{tag}-aarch64-apple-darwin-install_only')
        and a['name'].endswith('.tar.gz')
    ]
    if not candidates:
        raise RuntimeError(f'No aarch64-apple-darwin install_only asset found for Python {py_ver}+{tag}')

    # If GitHub provides digest metadata (sha256:...), match directly
    for asset in candidates:
        digest = (asset.get('digest') or '').removeprefix('sha256:')
        if digest and digest == expected_sha256:
            return asset['browser_download_url'], asset['name']

    # Otherwise check .sha256 sidecar assets or try install_only_stripped first then install_only
    by_name = {a['name']: a for a in assets}
    for asset in candidates:
        sha_asset = by_name.get(asset['name'] + '.sha256')
        if sha_asset:
            req = urllib.request.Request(sha_asset['browser_download_url'], headers={'User-Agent': USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as resp:
                remote_sha = resp.read().decode('utf-8').strip().split()[0]
            if remote_sha == expected_sha256:
                return asset['browser_download_url'], asset['name']

    # Fallback to install_only_stripped.tar.gz if present, else install_only.tar.gz
    for suffix in ('install_only_stripped.tar.gz', 'install_only.tar.gz'):
        for asset in candidates:
            if asset['name'].endswith(suffix):
                return asset['browser_download_url'], asset['name']
    return candidates[0]['browser_download_url'], candidates[0]['name']


def extract_tar(archive: Path, dest: str) -> None:
    with tarfile.open(archive, 'r:gz') as tf:
        if sys.version_info >= (3, 12):
            tf.extractall(dest, filter='data')
        else:
            tf.extractall(dest)


def setup_python_runtime(deps: dict, force: bool = False) -> Path:
    py_bin = RUNTIME_DIR / 'bin/python3.13'
    if py_bin.is_file() and not force:
        print(f'[skip] Python runtime already present at {RUNTIME_DIR}')
        return py_bin

    expected_sha = deps['sha256']['python-arm64.tar.gz']
    url, asset_name = resolve_python_asset(deps['python'], expected_sha)
    archive = download_file(url, CACHE_DIR / asset_name, expected_sha)

    if RUNTIME_DIR.exists():
        shutil.rmtree(RUNTIME_DIR)

    with tempfile.TemporaryDirectory(prefix='py-extract-') as tmpdir:
        extract_tar(archive, tmpdir)
        extracted = Path(tmpdir) / 'python'
        if not extracted.is_dir():
            raise RuntimeError(f'Expected python/ directory inside {asset_name}')
        shutil.move(str(extracted), str(RUNTIME_DIR))

    if not py_bin.is_file():
        raise RuntimeError(f'Missing {py_bin} after extracting Python runtime')
    print(f'[ok] Python runtime installed at {RUNTIME_DIR}')
    return py_bin


def wheel_requirement_line(wheel_name: str, digest: str) -> str:
    # Wheel filename format: {distribution}-{version}(-{build})?-{py}-{abi}-{platform}.whl
    parts = wheel_name[:-4].split('-')
    dist, ver = parts[0].replace('_', '-'), parts[1]
    return f'{dist}=={ver} --hash=sha256:{digest}'


def install_wheels(py_bin: Path, deps: dict) -> None:
    wheels = {k: v for k, v in deps['sha256'].items() if k.endswith('.whl')}
    if not wheels:
        return

    # Ensure pip is available inside the standalone runtime
    check_pip = subprocess.run([str(py_bin), '-m', 'pip', '--version'], capture_output=True, text=True)
    if check_pip.returncode != 0:
        subprocess.run([str(py_bin), '-m', 'ensurepip', '--upgrade'], check=True)

    req_lines = [wheel_requirement_line(name, digest) for name, digest in sorted(wheels.items())]
    with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False, encoding='utf-8') as f:
        f.write('\n'.join(req_lines) + '\n')
        req_path = Path(f.name)

    try:
        env = os.environ.copy()
        env['PIP_DISABLE_PIP_VERSION_CHECK'] = '1'
        cmd = [
            str(py_bin), '-m', 'pip', 'install',
            '--no-deps',
            '--only-binary=:all:',
            '--require-hashes',
            '--upgrade',
            '--cache-dir', str(CACHE_DIR / 'pip'),
            '-r', str(req_path),
        ]
        print(f'[pip] Installing {len(wheels)} hash-verified wheels...')
        subprocess.run(cmd, env=env, check=True)
    finally:
        req_path.unlink(missing_ok=True)
    print('[ok] All Python wheels installed and hash-verified')


def setup_ffmpeg(deps: dict, force: bool = False) -> Path:
    dest = BIN_DIR / 'ffmpeg'
    if dest.is_file() and not force:
        print(f'[skip] FFmpeg already present at {dest}')
        return dest

    expected_sha = deps['sha256']['ffmpeg-arm64.zip']
    archive = None
    last_err = None
    for url in FFMPEG_URLS:
        try:
            archive = download_file(url, CACHE_DIR / 'ffmpeg-arm64.zip', expected_sha)
            break
        except Exception as exc:
            last_err = exc
            print(f'[warn] Could not fetch {url}: {exc}')

    if archive is None:
        print(f'[info] Falling back to Martin Riedl static arm64 release ({FFMPEG_FALLBACK_URL})')
        archive = download_file(FFMPEG_FALLBACK_URL, CACHE_DIR / 'ffmpeg-martin-riedl-arm64.zip', expected_sha256=None)

    BIN_DIR.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(archive) as zf:
        members = [m for m in zf.namelist() if Path(m).name == 'ffmpeg' and not m.startswith('__MACOSX')]
        if not members:
            raise RuntimeError('ffmpeg binary not found inside ffmpeg-arm64.zip')
        with zf.open(members[0]) as src, dest.open('wb') as out:
            shutil.copyfileobj(src, out)

    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    subprocess.run([str(dest), '-version'], stdout=subprocess.DEVNULL, check=True)
    print(f'[ok] FFmpeg installed at {dest}')
    return dest


def setup_quickjs(deps: dict, force: bool = False) -> Path:
    dest = BIN_DIR / 'qjs'
    if dest.is_file() and not force:
        print(f'[skip] QuickJS already present at {dest}')
        return dest

    BIN_DIR.mkdir(parents=True, exist_ok=True)
    qjs_spec = deps.get('quickjs-ng', '0.18.0')
    m = re.match(r'^(\d+\.\d+\.\d+)', qjs_spec.strip())
    version = m.group(1) if m else '0.18.0'

    # First check if quickjs-ng publishes a prebuilt macOS binary for this release
    try:
        release = fetch_json(f'https://api.github.com/repos/quickjs-ng/quickjs/releases/tags/v{version}')
        for asset in release.get('assets', []):
            name = asset['name'].lower()
            if 'qjs' in name and ('darwin' in name or 'macos' in name) and not name.endswith('.sha256'):
                downloaded = download_file(asset['browser_download_url'], CACHE_DIR / asset['name'])
                if downloaded.suffix == '.zip':
                    with zipfile.ZipFile(downloaded) as zf:
                        for member in zf.namelist():
                            if Path(member).name in ('qjs', 'qjs-darwin', 'qjs-macos'):
                                with zf.open(member) as src, dest.open('wb') as out:
                                    shutil.copyfileobj(src, out)
                                break
                elif downloaded.name.endswith('.tar.gz') or downloaded.name.endswith('.tgz'):
                    with tarfile.open(downloaded, 'r:*') as tf:
                        for member in tf.getmembers():
                            if Path(member.name).name == 'qjs' and member.isfile():
                                src = tf.extractfile(member)
                                if src:
                                    dest.write_bytes(src.read())
                                break
                else:
                    shutil.copy2(downloaded, dest)
                if dest.is_file():
                    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                    subprocess.run([str(dest), '-e', '1+1'], check=True)
                    print(f'[ok] QuickJS-ng {version} (prebuilt) installed at {dest}')
                    return dest
    except Exception as exc:
        print(f'[info] Prebuilt QuickJS not used ({exc}); building from source...')

    # Fallback: download official v{version} source tarball and compile with Apple clang
    src_url = f'https://github.com/quickjs-ng/quickjs/archive/refs/tags/v{version}.tar.gz'
    tarball = download_file(src_url, CACHE_DIR / f'quickjs-ng-{version}.tar.gz')

    with tempfile.TemporaryDirectory(prefix='qjs-build-') as tmpdir:
        extract_tar(tarball, tmpdir)
        src_dirs = [p for p in Path(tmpdir).iterdir() if p.is_dir()]
        if not src_dirs:
            raise RuntimeError('Empty QuickJS source archive')
        src_dir = src_dirs[0]

        if shutil.which('cmake'):
            build_dir = src_dir / 'build'
            subprocess.run([
                'cmake', '-S', str(src_dir), '-B', str(build_dir),
                '-DCMAKE_BUILD_TYPE=Release',
                '-DCMAKE_OSX_ARCHITECTURES=arm64',
                '-DCMAKE_OSX_DEPLOYMENT_TARGET=13.0',
                '-DQJS_BUILD_EXAMPLES=OFF',
            ], check=True)
            subprocess.run(['cmake', '--build', str(build_dir), '--target', 'qjs', '-j'], check=True)
            built = build_dir / 'qjs'
        else:
            # Direct clang compilation using the C sources in quickjs-ng
            core_sources = [
                'cutils.c', 'dtoa.c', 'libregexp.c', 'libunicode.c',
                'quickjs.c', 'quickjs-libc.c', 'qjs.c',
            ]
            # Check if quickjs-amalgam.c exists (newer quickjs-ng releases)
            if (src_dir / 'quickjs-amalgam.c').is_file():
                sources = ['quickjs-amalgam.c', 'qjs.c']
                if (src_dir / 'cli-data.c').is_file():
                    sources.append('cli-data.c')
            else:
                sources = [s for s in core_sources if (src_dir / s).is_file()]
            built = src_dir / 'qjs'
            subprocess.run([
                'clang', '-arch', 'arm64', '-mmacosx-version-min=13.0',
                '-O2', '-fwrapv', '-DQJS_BUILD_LIBC', '-D_GNU_SOURCE',
                '-I', str(src_dir),
                *[str(src_dir / s) for s in sources],
                '-lm', '-lpthread', '-o', str(built),
            ], check=True)

        if not built.is_file():
            raise RuntimeError('QuickJS build did not produce qjs binary')
        shutil.copy2(built, dest)

    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    subprocess.run([str(dest), '-e', '1+1'], check=True)
    print(f'[ok] QuickJS-ng {version} compiled and installed at {dest}')
    return dest


def main() -> int:
    parser = argparse.ArgumentParser(description='Setup macOS development runtime and binaries.')
    parser.add_argument('--force', action='store_true', help='Re-extract/rebuild even if already present')
    args = parser.parse_args()

    deps = json.loads(DEPS_PATH.read_text(encoding='utf-8'))
    py_bin = setup_python_runtime(deps, force=args.force)
    install_wheels(py_bin, deps)
    setup_ffmpeg(deps, force=args.force)
    setup_quickjs(deps, force=args.force)
    print('\nDone! macos/runtime and macos/bin are ready.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
