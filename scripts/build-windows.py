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


def ensure_ffmpeg() -> Path:
    target = WIN_BIN / 'ffmpeg.exe'
    if target.is_file() and target.stat().st_size > 10_000_000:
        print(f'[deps] Using cached {target}')
        return target
    WIN_BIN.mkdir(parents=True, exist_ok=True)
    urls = [
        'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip',
        'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip',
    ]
    with tempfile.TemporaryDirectory(prefix='ffmpeg-win-') as tmp:
        zip_path = Path(tmp) / 'ffmpeg.zip'
        last_err = None
        for url in urls:
            try:
                print(f'[deps] Downloading FFmpeg x64 from {url}...')
                download_file(url, zip_path)
                with zipfile.ZipFile(zip_path) as zf:
                    member = next((m for m in zf.namelist() if m.lower().endswith('/bin/ffmpeg.exe') or m.lower() == 'ffmpeg.exe'), None)
                    if not member:
                        raise RuntimeError('ffmpeg.exe not found inside archive')
                    with zf.open(member) as src, target.open('wb') as dst:
                        shutil.copyfileobj(src, dst)
                break
            except Exception as exc:
                last_err = exc
                print(f'[deps] FFmpeg download attempt failed: {exc}')
        else:
            raise RuntimeError(f'Could not download Windows FFmpeg: {last_err}')
    res = subprocess.run([str(target), '-version'], capture_output=True, text=True, check=True)
    print('[deps] FFmpeg:', res.stdout.splitlines()[0])
    return target


def ensure_qjs() -> Path:
    target = WIN_BIN / 'qjs.exe'
    if target.is_file() and target.stat().st_size > 200_000:
        print(f'[deps] Using cached {target}')
        return target
    WIN_BIN.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        'https://api.github.com/repos/quickjs-ng/quickjs/releases/latest',
        headers={'User-Agent': USER_AGENT, 'Accept': 'application/vnd.github+json'},
    )
    release = json.loads(urllib.request.urlopen(req, timeout=30).read().decode('utf-8'))
    assets = release.get('assets') or []
    chosen = None
    for asset in assets:
        name = str(asset.get('name') or '').lower()
        if 'win' in name and ('x86_64' in name or 'x64' in name or 'amd64' in name) and (name.endswith('.exe') or name.endswith('.zip')):
            chosen = asset
            break
    if not chosen:
        raise RuntimeError(f'No Windows x64 QuickJS asset found in {[a.get("name") for a in assets]}')
    url = chosen['browser_download_url']
    name = chosen['name'].lower()
    print(f'[deps] Downloading QuickJS x64 from {url}...')
    with tempfile.TemporaryDirectory(prefix='qjs-win-') as tmp:
        dl = Path(tmp) / chosen['name']
        download_file(url, dl)
        if name.endswith('.exe'):
            shutil.copyfile(dl, target)
        else:
            with zipfile.ZipFile(dl) as zf:
                member = next((m for m in zf.namelist() if m.lower().endswith('qjs.exe')), None)
                if not member:
                    raise RuntimeError('qjs.exe not found inside QuickJS archive')
                with zf.open(member) as src, target.open('wb') as dst:
                    shutil.copyfileobj(src, dst)
    res = subprocess.run([str(target), '--version'], capture_output=True, text=True, check=True)
    print('[deps] QuickJS:', (res.stdout or res.stderr).strip().splitlines()[0])
    return target


def syntax_check() -> None:
    print('[check] Syntax-checking Python sources...')
    files = [
        WIN_DIR / 'app_win.py',
        WIN_DIR / 'auto_update.py',
        MACOS_DIR / 'app_settings.py',
        MACOS_DIR / 'core.py',
        MACOS_DIR / 'worker.py',
        MACOS_DIR / 'platforms.py',
        MACOS_DIR / 'updater.py',
        MACOS_DIR / 'release_asset.py',
        MACOS_DIR / 'session_state.py',
        MACOS_DIR / 'bootstrap.py',
        MACOS_DIR / 'network' / 'Download.py',
        MACOS_DIR / 'network' / 'SpotifyMatch.py',
        MACOS_DIR / 'network' / 'BrowserLogin.py',
        MACOS_DIR / 'network' / 'BrowserMedia.py',
        WIN_NETWORK / 'WindowsNetwork.py',
    ]
    subprocess.run([sys.executable, '-m', 'py_compile', *[str(f) for f in files]], check=True)


def run_pyinstaller(ffmpeg: Path, qjs: Path) -> Path:
    print('[build] Running PyInstaller...')
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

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
        '--paths', str(MACOS_DIR / 'network'),
        '--paths', str(WIN_NETWORK),
        '--paths', str(WIN_DIR),
        '--add-data', f'{WIN_DIR / "VERSION"}{sep}.',
        '--add-data', f'{MACOS_DIR / "ui"}{sep}ui',
        '--add-data', f'{MACOS_DIR / "network"}{sep}network',
        '--add-data', f'{MACOS_DIR / "licenses"}{sep}licenses',
        '--add-data', f'{WIN_DIR / "payload" / "App.ico"}{sep}.',
        '--add-data', f'{ffmpeg}{sep}bin',
        '--add-data', f'{qjs}{sep}bin',
        '--collect-all', 'yt_dlp',
        '--collect-all', 'yt_dlp_ejs',
        '--collect-all', 'webview',
        '--collect-all', 'certifi',
        '--hidden-import', 'core',
        '--hidden-import', 'platforms',
        '--hidden-import', 'app_settings',
        '--hidden-import', 'updater',
        '--hidden-import', 'release_asset',
        '--hidden-import', 'auto_update',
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
        assert data.get('windows_network_loaded') is True, f'{label}: WindowsNetwork not loaded: {data}'
        assert data.get('windows_network'), f'{label}: WindowsNetwork diagnostic empty: {data}'
        print(f'[test] {label}: {json.dumps(data, ensure_ascii=False)}')
        return data


def _verify_live_mp3(exe: Path, ffmpeg: Path, source: str, url: str) -> bool:
    from mutagen.mp3 import MP3
    with tempfile.TemporaryDirectory(prefix='win-live-') as tmp:
        work = Path(tmp) / 'work'
        output = Path(tmp) / 'ready'
        result = subprocess.run(
            [str(exe), '--worker', 'prepare', url, str(output), str(work), '--format', 'mp3'],
            capture_output=True, timeout=180,
        )
        report = (work / 'result.txt').read_text(encoding='utf-8').strip()
        if result.returncode or not report.startswith('OK\n'):
            assert report.startswith('ERROR\n'), report
            assert 'No module named' not in report and 'ModuleNotFoundError' not in report, report
            print(f'[test] Installed {source} LIVE_UNVERIFIED: {report[:550]}')
            return False
        prepared = Path(report.splitlines()[1])
        assert prepared.is_file() and prepared.suffix.lower() == '.mp3'
        saved = Path(tmp) / 'saved.mp3'
        subprocess.run([str(exe), '--worker', 'save', str(prepared), str(saved), str(work)],
                       timeout=60, check=True)
        assert sha256_file(saved) == sha256_file(prepared)
        audio = MP3(saved).info
        assert audio.length > 1 and audio.channels == 2 and audio.bitrate == 320000
        subprocess.run([str(ffmpeg), '-v', 'error', '-xerror', '-nostdin', '-i', str(saved),
                        '-map', '0:a:0', '-f', 'null', '-'], timeout=90, check=True)
        print(f'[test] Installed {source} MP3 SAVED + DECODED: {audio.length:.2f}s {audio.bitrate} bps {saved.stat().st_size} bytes')
        return True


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

    # Best-effort live YouTube probe + MP3/MP4 download test via frozen --worker
    print('[test] Testing live YouTube probe & MP4/MP3 via frozen --worker...')
    yt_url = 'https://www.youtube.com/watch?v=YE7VzlLtp-4'
    with tempfile.TemporaryDirectory(prefix='win-yt-test-') as tmp:
        pwork = Path(tmp) / 'probe_work'
        pout = Path(tmp) / 'probe.json'
        probe_res = subprocess.run(
            [str(exe), '--worker', 'probe', yt_url, str(pout), str(pwork)],
            capture_output=True, text=True, timeout=60,
        )
        if probe_res.returncode == 0 and pout.is_file():
            pdata = json.loads(pout.read_text(encoding='utf-8'))
            print('[test] Live YouTube probe OK:', pdata.get('qualities'))
            for fmt in ('mp3', 'mp4'):
                w = Path(tmp) / f'work_{fmt}'
                out = Path(tmp) / f'out_{fmt}'
                r = subprocess.run(
                    [str(exe), '--worker', 'prepare', yt_url, str(out), str(w), '--format', fmt, '--quality', '360'],
                    capture_output=True, text=True, timeout=120,
                )
                rtxt = (w / 'result.txt').read_text(encoding='utf-8').strip() if (w / 'result.txt').is_file() else ''
                if r.returncode == 0 and rtxt.startswith('OK\n'):
                    produced = Path(rtxt.splitlines()[1])
                    assert produced.is_file() and produced.stat().st_size > 10_000
                    print(f'[test] Live YouTube {fmt.upper()} OK: {produced.name} ({produced.stat().st_size} bytes)')
                else:
                    print(f'[test] Live YouTube {fmt.upper()} note (possible CI IP gate): {rtxt[:200]}')
        else:
            print('[test] Live YouTube probe note (possible CI IP gate):', (probe_res.stdout + probe_res.stderr)[:200])

    install_dir = Path(os.environ['LOCALAPPDATA']) / 'Programs' / 'ElBaixador'
    # Exercise an in-place upgrade from the original public build only on a fresh CI VM.
    if os.environ.get('GITHUB_ACTIONS') == 'true' and read_version() == '4.8.0':
        with tempfile.TemporaryDirectory(prefix='win-upgrade-') as tmp:
            previous = Path(tmp) / '4.7-Setup.exe'
            download_file('https://github.com/andiefs23/audio-a-mp3/releases/download/v4.7/El-Baixador-4.7-x64-Setup.exe', previous)
            assert sha256_file(previous) == '5bb3278886a613602b1c46f8225af483c70dcab265cb139981d4d3ee3bdc77c0'
            subprocess.run([str(previous), '/S'], check=True, timeout=120)
            assert (install_dir / 'ElBaixador.exe').is_file()
            print('[test] Installed previous 4.7 for upgrade test')

    installed_exe = install_dir / 'ElBaixador.exe'
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        subprocess.run([sys.executable, str(ROOT / 'tests' / 'windows_upgrade.py'),
                        str(installer), str(installed_exe)], check=True, timeout=260)
        _verify_self_test(installed_exe, 'After automatic restart')
    print('[test] Testing silent NSIS install & installed executable...')
    subprocess.run([str(installer), '/S'], check=True, timeout=120)
    uninstaller = install_dir / 'Desinstalla.exe'
    installed_ffmpeg = install_dir / '_internal' / 'bin' / 'ffmpeg.exe'
    assert installed_exe.is_file(), f'Installed exe missing: {installed_exe}'
    assert uninstaller.is_file(), f'Uninstaller missing: {uninstaller}'
    try:
        _verify_self_test(installed_exe, 'Installed self-test')

        # Both tests use real public media. External platform failures are logged separately.
        if not _verify_live_mp3(installed_exe, installed_ffmpeg, 'YouTube',
                                'https://www.youtube.com/watch?v=YE7VzlLtp-4'):
            _verify_live_mp3(installed_exe, installed_ffmpeg, 'X-NASA',
                             'https://x.com/NASAPersevere/status/1363937472971907072')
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
