#!/usr/bin/env python3
"""Download, verify, and assemble macos/runtime and macos/bin from DEPENDENCIES.json.

Reproducible setup for Apple Silicon macOS 13+:
- Python 3.13 standalone (astral-sh/python-build-standalone)
- Pinned Python wheels verified via SHA-256 hashes from DEPENDENCIES.json
- FFmpeg arm64 binary verified via SHA-256
- QuickJS-ng CLI (qjs) compiled from a pinned Git object for yt-dlp-ejs
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import runpy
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
CHECKS = runpy.run_path(str(Path(__file__).with_name('mac_release_checks.py')))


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


def cached_tool(dest: Path, expected: str, force: bool) -> bool:
    if dest.parent.is_symlink() or dest.is_symlink():
        raise ValueError(f'Refusing to overwrite a dependency link: {dest}')
    if force or not dest.is_file():
        return False
    if sha256_file(dest) == expected and os.access(dest, os.X_OK):
        print(f'[verified] {dest.name} matches the pinned Mac binary')
        return True
    print(f'[rebuild] {dest.name} differs from the verified release')


def install_verified(candidate: Path, dest: Path, digest: str) -> Path:
    CHECKS['verify_download'](candidate, digest)
    candidate.chmod(0o755)
    candidate.replace(dest)
    print(f'[ok] Verified {dest.name}')
    return dest


def setup_ffmpeg(deps: dict, force: bool = False) -> Path:
    dest = BIN_DIR / 'ffmpeg'
    pin = deps['sha256']['ffmpeg-arm64-before-codesign']
    if cached_tool(dest, pin, force):
        return dest
    archive = download_file(deps['ffmpeg_url'], CACHE_DIR / 'ffmpeg-arm64.zip', deps['sha256']['ffmpeg-arm64.zip'])
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BIN_DIR) as tmp, zipfile.ZipFile(archive) as zf:
        candidate = Path(tmp) / 'ffmpeg'
        with zf.open('ffmpeg') as src, candidate.open('wb') as out:
            shutil.copyfileobj(src, out)
        return install_verified(candidate, dest, pin)


def setup_quickjs(deps: dict, force: bool = False, source: Path | None = None) -> Path:
    """Compile the pinned Git object in isolation. Never run a cached or prebuilt CLI before verification."""
    dest = BIN_DIR / 'qjs'
    pin = deps['sha256']['qjs-arm64-macos13-before-codesign']
    if cached_tool(dest, pin, force):
        return dest
    spec = json.loads((DEPS_PATH.parent / 'QuickJS-ng-build.json').read_text(encoding='utf-8'))
    if spec['sha256'] != pin or spec['minimum_system'] != '13.0':
        raise ValueError('QuickJS metadata mismatch')
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BIN_DIR) as tmp:
        work = Path(tmp)
        git = ['/usr/bin/git', '-c', 'core.hooksPath=/dev/null', '--no-replace-objects']
        if source is None:
            source = work / 'official'
            subprocess.run([*git, 'clone', '--no-checkout', '--depth=1', '--branch', 'v' + spec['version'],
                            '--', spec['repository'] + '.git', source], check=True, timeout=180)
        revision = spec['revision']
        git.extend(['-C', str(source.resolve(strict=True))])
        actual = subprocess.check_output([*git, 'rev-parse', '--verify', 'HEAD^{commit}'], text=True).strip()
        if actual != revision:
            raise ValueError(f'QuickJS source does not match {revision}')
        # A Git archive excludes changes to the working tree and untracked files.
        subprocess.run([*git, 'fsck', '--strict', '--no-dangling'], check=True, timeout=60)
        archive = work / 'source.zip'
        subprocess.run([*git, 'archive', '--format=zip', '-o', archive, revision], check=True, timeout=30)
        src = work / 'source'
        with zipfile.ZipFile(archive) as zf:
            if zf.comment != revision.encode('ascii'):
                raise ValueError('Unexpected QuickJS source revision')
            zf.extractall(src)
        CHECKS['verify_download'](src / 'LICENSE', deps['sha256']['quickjs-license'])
        env = dict(PATH='/usr/bin:/bin:/usr/sbin:/sbin', HOME=tmp, TMPDIR=tmp, LANG='en_US.UTF-8',
                   CLANG_MODULE_CACHE_PATH=tmp)
        candidate = work / 'qjs'
        subprocess.run(['/usr/bin/clang', *spec['options'], *spec['source_files'], '-lm', '-o', candidate],
                       cwd=src, env=env, check=True, timeout=180)
        CHECKS['verify_download'](candidate, pin)
        version = subprocess.check_output([candidate, '--version'], text=True, timeout=10).strip()
        if version != spec['version']:
            raise ValueError('QuickJS version mismatch')
        return install_verified(candidate, dest, pin)


def main() -> int:
    parser = argparse.ArgumentParser(description='Setup macOS development runtime and binaries.')
    parser.add_argument('--force', action='store_true', help='Re-extract/rebuild even if already present')
    parser.add_argument('--quickjs-source', type=Path, help='Use the pinned QuickJS Git revision from an offline checkout')
    args = parser.parse_args()
    if RUNTIME_DIR.is_symlink() or BIN_DIR.is_symlink():
        raise ValueError('Run dependency setup in a clean checkout, not a linked directory')

    deps = json.loads(DEPS_PATH.read_text(encoding='utf-8'))
    py_bin = setup_python_runtime(deps, force=args.force)
    install_wheels(py_bin, deps)
    setup_ffmpeg(deps, force=args.force)
    setup_quickjs(deps, force=args.force, source=args.quickjs_source)
    CHECKS['require_inputs'](MACOS_DIR)
    print('\nDone! macos/runtime and macos/bin are ready.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
