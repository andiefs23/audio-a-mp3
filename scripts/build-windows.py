"""Build, package (NSIS), and verify El Baixador for Windows x64."""
from __future__ import annotations

import hashlib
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

ROOT = Path(__file__).resolve().parent.parent
MACOS_DIR = ROOT / 'macos'
WIN_DIR = ROOT / 'windows'
WIN_NETWORK = WIN_DIR / 'payload' / 'network'
WIN_BIN = WIN_DIR / 'bin'
BUILD_DIR = ROOT / 'build' / 'windows'
DIST_DIR = BUILD_DIR / 'dist' / 'ElBaixador'
RELEASE_DIR = ROOT / 'build' / 'release'

USER_AGENT = 'ElBaixador-WinBuild/1.0'


def read_version() -> str:
    version = (WIN_DIR / 'VERSION').read_text(encoding='ascii').strip()
    if not re.fullmatch(r'[0-9]+[.][0-9]+[.][0-9]+', version):
        raise ValueError('Windows VERSION must contain major.minor.patch')
    return version


def download_file(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=180) as resp, dest.open('wb') as out:
        shutil.copyfileobj(resp, out)


FFMPEG_VERSION = '9.1-essentials_build-www.gyan.dev'
FFMPEG_URL = 'https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.1-essentials_build.zip'
FFMPEG_ARCHIVE = 'ffmpeg-9.1-essentials_build/bin/ffmpeg.exe'
FFMPEG_ZIP_SHA256 = 'b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd'
FFMPEG_EXE_SHA256 = 'ed8f66cb877087a96f5bbb40a2944f0e764f2ad8870d5cb647360d912e62bc07'
FFMPEG_SIZE = 110_590_976


def verify_ffmpeg(path: Path) -> None:
    if (path.is_symlink() or not path.is_file() or path.stat().st_size != FFMPEG_SIZE
            or sha256_file(path) != FFMPEG_EXE_SHA256):
        raise RuntimeError(f'FFmpeg {FFMPEG_VERSION} for Windows x64 does not match the pinned release')


def prepare_ffmpeg(archive: Path, dest: Path) -> None:
    if archive.is_symlink() or sha256_file(archive) != FFMPEG_ZIP_SHA256:
        raise RuntimeError('FFmpeg ZIP does not match the pinned release')
    with zipfile.ZipFile(archive) as zf:
        if zf.getinfo(FFMPEG_ARCHIVE).file_size != FFMPEG_SIZE:
            raise RuntimeError('Unexpected FFmpeg executable size')
        with zf.open(FFMPEG_ARCHIVE) as src, dest.open('xb') as dst:
            shutil.copyfileobj(src, dst)
    verify_ffmpeg(dest)


def ensure_ffmpeg() -> Path:
    target = WIN_BIN / 'ffmpeg.exe'
    WIN_BIN.mkdir(parents=True, exist_ok=True)
    if not target.exists() and not target.is_symlink():
        with tempfile.TemporaryDirectory(dir=WIN_BIN, prefix='ffmpeg-win-') as tmp:
            archive = Path(tmp) / 'ffmpeg.zip'
            candidate = Path(tmp) / 'ffmpeg.exe'
            print(f'[deps] Downloading FFmpeg x64 from {FFMPEG_URL}...')
            download_file(FFMPEG_URL, archive)
            prepare_ffmpeg(archive, candidate)
            candidate.replace(target)
    verify_ffmpeg(target)
    res = subprocess.run([str(target), '-version'], capture_output=True, text=True, check=True, timeout=20)
    lines = res.stdout.splitlines()
    if not lines or not lines[0].startswith(f'ffmpeg version {FFMPEG_VERSION} '):
        raise RuntimeError('Unexpected FFmpeg version')
    print('[deps] FFmpeg:', lines[0])
    return target


# Keep the verified Windows runtime reproducible even when the shared
# runner's anonymous GitHub release API allowance is exhausted.
QJS_VERSION = '0.19.0'
QJS_URL = f'https://github.com/quickjs-ng/quickjs/releases/download/v{QJS_VERSION}/qjs-windows-x86_64.exe'
QJS_SIZE = 1_979_896
QJS_SHA256 = 'b1315b129faab4fd7fa466946289f33446917476e86cbb5ad523124318e6628c'


def verify_qjs(path: Path) -> None:
    if (path.is_symlink() or not path.is_file() or path.stat().st_size != QJS_SIZE
            or sha256_file(path) != QJS_SHA256):
        raise RuntimeError(f'QuickJS {QJS_VERSION} for Windows x64 does not match the pinned release')


def ensure_qjs() -> Path:
    target = WIN_BIN / 'qjs.exe'
    WIN_BIN.mkdir(parents=True, exist_ok=True)
    if not target.exists() and not target.is_symlink():
        # Never leave a partial or unverified executable in the cache.
        print(f'[deps] Downloading QuickJS x64 from {QJS_URL}...')
        with tempfile.TemporaryDirectory(dir=WIN_BIN, prefix='qjs-win-') as tmp:
            candidate = Path(tmp) / 'qjs.download'
            download_file(QJS_URL, candidate)
            verify_qjs(candidate)
            candidate.replace(target)
    verify_qjs(target)
    print(f'[deps] Verified QuickJS Windows x64 SHA-256: {QJS_SHA256}')
    res = subprocess.run([str(target), '--version'], capture_output=True, text=True, check=True)
    reported = (res.stdout or res.stderr).strip().splitlines()
    if not reported or reported[0] != QJS_VERSION:
        raise RuntimeError('Unexpected QuickJS version')
    print('[deps] QuickJS:', reported[0])
    return target


LICENSE_SOURCES = {
    'QuickJS-LICENSE.txt': (WIN_NETWORK / 'licenses/QuickJS-LICENSE.txt',
                            '96f73f9d2a16c21a36b418f06073be26e7d6d5e7c1bc99756b21a4f2c74ef171'),
    'FFmpeg-GPLv3.txt': (MACOS_DIR / 'licenses/FFmpeg-GPLv3.txt',
                         '8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903'),
}


def windows_notices(*, python_version=None, packages=None) -> dict[str, bytes]:
    """Describe the Windows binaries and embedded engine, independent of the Mac toolchain."""
    from importlib.metadata import version
    if packages is None:
        packages = {name: version(name) for name in ('yt-dlp', 'yt-dlp-ejs', 'pywebview')}
    if python_version is None:
        python_version = '.'.join(map(str, sys.version_info[:3]))
    installed = {
        'platform': 'Windows x64', 'bundle_version': read_version(),
        'python': python_version, 'packages': packages,
        'ffmpeg': FFMPEG_VERSION, 'quickjs-ng': QJS_VERSION,
        'sha256': {'ffmpeg.exe': FFMPEG_EXE_SHA256, 'qjs.exe': QJS_SHA256},
        'downloads': {'ffmpeg.exe': FFMPEG_URL, 'qjs.exe': QJS_URL},
    }
    text = (
        f"El Baixador {read_version()} per a Windows x64\n\n"
        f"FFmpeg {FFMPEG_VERSION}\nLlicència GNU GPL v3. Vegeu FFmpeg-GPLv3.txt.\n"
        "https://www.gyan.dev/ffmpeg/builds/\nhttps://ffmpeg.org/releases/ffmpeg-9.1.tar.xz\n\n"
        f"QuickJS-ng {QJS_VERSION}\nLlicència MIT. Vegeu QuickJS-LICENSE.txt.\n"
        f"https://github.com/quickjs-ng/quickjs/tree/v{QJS_VERSION}\n\n"
        f"Python {installed['python']}\nhttps://docs.python.org/3/license.html\n\n"
        f"yt-dlp {packages['yt-dlp']}\nhttps://github.com/yt-dlp/yt-dlp\n"
        f"yt-dlp-ejs {packages['yt-dlp-ejs']}\nhttps://github.com/yt-dlp/ejs\n"
        f"pywebview {packages['pywebview']}\nhttps://github.com/r0x0r/pywebview\n\n"
        "DEPENDENCIES.json recull les versions i les empremtes de les eines incloses.\n"
    )
    files = {'DEPENDENCIES.json': (json.dumps(installed, indent=2) + '\n').encode('utf-8'),
             'THIRD-PARTY.txt': text.encode('utf-8')}
    for name, (path, expected) in LICENSE_SOURCES.items():
        data = path.read_bytes().replace(b'\r\n', b'\n')
        if hashlib.sha256(data).hexdigest() != expected:
            raise RuntimeError(f'Unexpected license file: {name}')
        files[name] = data
    return files


def stage_licenses(dest: Path) -> None:
    files = windows_notices()
    dest.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        (dest / name).write_bytes(data)


def verify_payload(exe: Path, *, python_version=None, packages=None) -> None:
    root = exe.parent / '_internal'
    verify_ffmpeg(root / 'bin/ffmpeg.exe')
    verify_qjs(root / 'bin/qjs.exe')
    notices = windows_notices(python_version=python_version, packages=packages)
    directory = root / 'licenses'
    if (directory.is_symlink() or directory.is_junction() or not directory.is_dir()
            or {item.name for item in directory.iterdir()} != set(notices)):
        raise RuntimeError('Unexpected Windows package notice inventory')
    for name, expected in notices.items():
        item = directory / name
        if item.is_symlink() or not item.is_file() or item.read_bytes() != expected:
            raise RuntimeError(f'Invalid Windows package notice: {name}')
    adapter = (root / 'network/WindowsNetwork.py').read_text(encoding='utf-8')
    if adapter != (WIN_NETWORK / 'WindowsNetwork.py').read_text(encoding='utf-8'):
        raise RuntimeError('Unexpected Windows network adapter')
    print('[verified] Windows runtime digests, notices and network adapter')


def syntax_check() -> None:
    print('[check] Syntax-checking Python sources...')
    files = [
        WIN_DIR / 'app_win.py',
        WIN_DIR / 'auto_update.py',
        WIN_DIR / 'update_transport.py',
        MACOS_DIR / 'app_settings.py',
        MACOS_DIR / 'core.py',
        MACOS_DIR / 'youtube_check.py',
        MACOS_DIR / 'youtube_formats.py',
        MACOS_DIR / 'worker.py',
        MACOS_DIR / 'platforms.py',
        MACOS_DIR / 'updater.py',
        MACOS_DIR / 'release_asset.py',
        MACOS_DIR / 'session_state.py',
        MACOS_DIR / 'bootstrap.py',
        MACOS_DIR / 'network' / 'Download.py',
        MACOS_DIR / 'network' / 'SpotifyMatch.py',
        WIN_NETWORK / 'BrowserLogin.py',
        MACOS_DIR / 'network' / 'BrowserMedia.py',
        WIN_NETWORK / 'WindowsNetwork.py',
    ]
    subprocess.run([sys.executable, '-m', 'py_compile', *[str(f) for f in files]], check=True)


def stage_network(target: Path) -> None:
    # The legacy payload also contains an older Download.py. Pick one source
    # per module, identical for PyInstaller imports and runtime data files.
    target.mkdir(parents=True, exist_ok=True)
    for name in ('Download', 'SpotifyMatch', 'BrowserMedia', 'BrowserLogin', 'WindowsNetwork'):
        source = WIN_NETWORK if name in ('BrowserLogin', 'WindowsNetwork') else MACOS_DIR / 'network'
        shutil.copyfile(source / f'{name}.py', target / f'{name}.py')


def run_pyinstaller(ffmpeg: Path, qjs: Path) -> Path:
    verify_ffmpeg(ffmpeg)
    verify_qjs(qjs)
    print('[build] Running PyInstaller...')
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    licenses = BUILD_DIR / 'licenses'
    stage_licenses(licenses)
    network = BUILD_DIR / 'network'
    stage_network(network)
    sep = ';' if os.name == 'nt' else ':'
    cmd = [
        sys.executable, '-m', 'PyInstaller',
        '--onedir',
        '--windowed',
        '--noconfirm',
        '--clean',
        '--name', 'ElBaixador',
        '--icon', str(WIN_DIR / 'payload' / 'App.ico'),
        '--distpath', str(BUILD_DIR / 'dist'),
        '--workpath', str(BUILD_DIR / 'work'),
        '--specpath', str(BUILD_DIR),
        '--paths', str(MACOS_DIR),
        '--paths', str(network),
        '--paths', str(WIN_DIR),
        '--add-data', f'{WIN_DIR / "VERSION"}{sep}.',
        '--add-data', f'{MACOS_DIR / "ui"}{sep}ui',
        '--add-data', f'{network}{sep}network',
        '--add-data', f'{licenses}{sep}licenses',
        '--add-data', f'{WIN_DIR / "payload" / "App.ico"}{sep}.',
        '--add-data', f'{ffmpeg}{sep}bin',
        '--add-data', f'{qjs}{sep}bin',
        '--collect-all', 'yt_dlp',
        '--collect-all', 'yt_dlp_ejs',
        '--collect-all', 'webview',
        '--collect-all', 'certifi',
        '--hidden-import', 'core',
        '--hidden-import', 'youtube_check',
        '--hidden-import', 'youtube_formats',
        '--hidden-import', 'platforms',
        '--hidden-import', 'app_settings',
        '--hidden-import', 'updater',
        '--hidden-import', 'release_asset',
        '--hidden-import', 'auto_update',
        '--hidden-import', 'update_transport',
        '--hidden-import', 'session_state',
        '--hidden-import', 'bootstrap',
        '--hidden-import', 'Download',
        '--hidden-import', 'SpotifyMatch',
        '--hidden-import', 'BrowserLogin',
        '--hidden-import', 'BrowserMedia',
        '--hidden-import', 'WindowsNetwork',
        '--hidden-import', 'mutagen',
        '--hidden-import', 'Cryptodome',
        '--hidden-import', 'cryptography',
        '--hidden-import', 'brotli',
        '--hidden-import', 'websockets',
        str(WIN_DIR / 'app_win.py'),
    ]
    subprocess.run(cmd, check=True)
    exe = DIST_DIR / 'ElBaixador.exe'
    if not exe.is_file():
        raise RuntimeError(f'PyInstaller did not produce {exe}')
    verify_payload(exe)
    print(f'[ok] Built {exe}')
    return exe


def find_makensis() -> str:
    found = shutil.which('makensis')
    if found:
        return found
    for candidate in (
        r'C:\Program Files (x86)\NSIS\makensis.exe',
        r'C:\Program Files\NSIS\makensis.exe',
    ):
        if Path(candidate).is_file():
            return candidate
    raise RuntimeError('makensis.exe not found on PATH or standard NSIS locations')


def build_nsis(version: str) -> Path:
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    out_exe = RELEASE_DIR / f'El-Baixador-{version}-x64-Setup.exe'
    if out_exe.exists():
        out_exe.unlink()
    makensis = find_makensis()
    print(f'[nsis] Building {out_exe.name}...')
    subprocess.run(
        [
            makensis,
            '/V3',
            f'/DVERSION={version}',
            f'/DOUTPUT_FILE={out_exe}',
            f'/DDIST_DIR={DIST_DIR}',
            str(WIN_DIR / 'Installer.nsi'),
        ],
        check=True,
    )
    if not out_exe.is_file():
        raise RuntimeError(f'NSIS did not produce {out_exe}')
    return out_exe


def _verify_self_test(exe: Path, label: str) -> dict:
    with tempfile.TemporaryDirectory(prefix='win-selftest-') as tmp:
        res_file = Path(tmp) / 'selftest.json'
        subprocess.run(
            [str(exe), '--self-test', '--self-test-result', str(res_file)],
            capture_output=True, text=True, timeout=60, check=True,
        )
        assert res_file.is_file(), f'{label}: self-test did not write {res_file}'
        data = json.loads(res_file.read_text(encoding='utf-8'))
        assert data.get('version') == read_version(), f'{label}: unexpected version: {data}'
        assert data.get('ok') is True, f'{label}: unexpected self-test payload: {data}'
        verify_payload(exe)
        assert data.get('windows_network_loaded') is True, f'{label}: WindowsNetwork not loaded: {data}'
        assert data.get('windows_network'), f'{label}: WindowsNetwork diagnostic empty: {data}'
        print(f'[test] {label}: {json.dumps(data, ensure_ascii=False)}')
        return data


def verify_windows_build(exe: Path, installer: Path) -> None:
    print('[test] Running frozen --self-test...')
    _verify_self_test(exe, 'Frozen self-test')

    # Test frozen --worker save mode end-to-end
    print('[test] Testing frozen --worker save mode...')
    with tempfile.TemporaryDirectory(prefix='win-worker-test-') as tmp:
        src = Path(tmp) / 'sample.mp3'
        src.write_bytes(b'ID3' + b'\x00' * 4096)
        dst = Path(tmp) / 'saved.mp3'
        work = Path(tmp) / 'work'
        subprocess.run([str(exe), '--worker', 'save', str(src), str(dst), str(work)], check=True, timeout=30)
        assert dst.is_file() and dst.stat().st_size == src.stat().st_size, 'Worker save failed'
        result_txt = (work / 'result.txt').read_text(encoding='utf-8').strip()
        assert result_txt.startswith('OK\n'), f'Unexpected result.txt: {result_txt}'
    print('[test] Frozen --worker save OK')

    # Never install over an existing user's application. Use only a disposable hosted VM.
    if (os.name != 'nt' or os.environ.get('GITHUB_ACTIONS') != 'true'
            or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or os.environ.get('RUNNER_OS') != 'Windows'):
        return
    install_dir = Path(os.environ['LOCALAPPDATA']) / 'Programs' / 'ElBaixador'
    installed_exe = install_dir / 'ElBaixador.exe'
    subprocess.run([sys.executable, str(ROOT / 'tests' / 'windows_upgrade.py'),
                    str(installer), str(installed_exe)], check=True, timeout=700)
    _verify_self_test(installed_exe, 'After automatic restart')
    sys.path.insert(0, str(ROOT / 'tests'))
    from windows_reinstall import exercise_reinstall
    exercise_reinstall(installer, installed_exe)
    uninstaller = install_dir / 'Desinstalla.exe'
    assert installed_exe.is_file(), f'Installed exe missing: {installed_exe}'
    assert uninstaller.is_file(), f'Uninstaller missing: {uninstaller}'
    try:
        _verify_self_test(installed_exe, 'Installed self-test')

        assert sha256_file(exe) == sha256_file(installed_exe)
        from verify_engine_upgrade import exercise_installed_engine
        exercise_installed_engine([str(installed_exe), '--smoke-engine'], [str(installed_exe), '--worker'])
    finally:
        subprocess.run([str(uninstaller), '/S'], check=True, timeout=60)
        time.sleep(2.0)
    print('[test] Silent install/uninstall cycle OK')


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    version = read_version()
    syntax_check()
    ffmpeg = ensure_ffmpeg()
    qjs = ensure_qjs()
    exe = run_pyinstaller(ffmpeg, qjs)
    installer = build_nsis(version)
    verify_windows_build(exe, installer)
    size = installer.stat().st_size
    digest = sha256_file(installer)
    print(f'[done] Installer: {installer}')
    print(f'[done] Size: {size} bytes ({size / (1024 * 1024):.1f} MB)')
    print(f'[done] SHA-256: {digest}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
