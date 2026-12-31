"""Install and upgrade only the disposable stable app on a fresh hosted CI runner."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
import urllib.request
from urllib.response import addinfourl

ROOT = Path(__file__).resolve().parents[1]
REPO = 'andiefs23/audio-a-mp3'
PREVIOUS = '4.8.0'
PREVIOUS_COMMIT = 'f51fbf5216b84dc2bfb5c67ea3cff113d5dc9598'
PREVIOUS_SIZE = 56289513
PREVIOUS_SHA256 = '836757645f708ca4af03144b7c541d8d0d233aff394196288a2a2c0920d9199d'
PREVIOUS_FILES = ('windows/app_win.py', 'windows/auto_update.py', 'windows/VERSION',
                  'macos/app_settings.py', 'macos/core.py', 'macos/release_asset.py', 'macos/updater.py')
INSTALL_KEY = r'Software\ElBaixador'
UNINSTALL_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador'


def require_runner(installer, installed):
    if (not __debug__ or os.name != 'nt' or sys.platform != 'win32'
            or os.environ.get('GITHUB_ACTIONS') != 'true'
            or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or os.environ.get('RUNNER_OS') != 'Windows'):
        raise RuntimeError('Only for a fresh GitHub-hosted Windows runner with assertions enabled')
    target = (ROOT / 'windows' / 'VERSION').read_text(encoding='ascii').strip()
    if tuple(map(int, target.split('.'))) <= tuple(map(int, PREVIOUS.split('.'))):
        raise RuntimeError('The candidate must be newer than the public installation')
    expected = Path(os.environ['LOCALAPPDATA']) / 'Programs' / 'ElBaixador' / 'ElBaixador.exe'
    candidate = ROOT / 'build' / 'release' / f'El-Baixador-{target}-x64-Setup.exe'
    if (installed != expected or not installed.is_absolute() or installer != candidate
            or not installer.is_file() or installer.is_symlink()):
        raise RuntimeError('Unexpected stable installation or candidate path')
    return target


def check_installation(installed, expected):
    import winreg
    assert installed.is_file() and not installed.is_symlink()
    assert (installed.parent / '_internal' / 'VERSION').read_text().strip() == expected
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INSTALL_KEY) as key:
        assert Path(winreg.QueryValueEx(key, 'InstallDir')[0]) == installed.parent
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
        assert Path(winreg.QueryValueEx(key, 'InstallLocation')[0]) == installed.parent
        assert winreg.QueryValueEx(key, 'DisplayVersion')[0] == expected


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def metadata(version, size, digest):
    name = f'El-Baixador-{version}-x64-Setup.exe'
    url = f'https://github.com/{REPO}/releases/download/v{version}/{name}'
    return dict(tag_name='v'+version, draft=False, prerelease=False, assets=[
        dict(name=name, state='uploaded', size=size, digest='sha256:'+digest, browser_download_url=url)])


def previous_source(directory):
    """Use only the original commit's blobs, even if the secondary checkout was edited."""
    repo = ROOT / '.upgrade-base'
    if not repo.is_dir():
        repo = ROOT
    for name in PREVIOUS_FILES:
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(subprocess.check_output(
            ['git', '--no-replace-objects', '-C', str(repo), 'show', f'{PREVIOUS_COMMIT}:{name}'],
            timeout=10))


def check_and_accept(installer, installed, source):
    """Exercise 4.8's actual startup poll, API parser, consent and verified download."""
    target = require_runner(installer, installed)
    sys.path[:0] = [str(source / 'macos'), str(source / 'windows')]
    import app_win
    import auto_update
    import release_asset
    import updater
    for module in (app_win, auto_update, release_asset, updater):
        assert Path(module.__file__).is_relative_to(source), module.__file__
    assert app_win.APP_VERSION == PREVIOUS and app_win.GITHUB_REPO == REPO
    info = metadata(target, installer.stat().st_size, sha256(installer))

    def api(request, **kwargs):
        assert request.get_method() == 'GET'
        assert request.full_url == f'https://api.github.com/repos/{REPO}/releases/latest'
        return addinfourl(io.BytesIO(json.dumps(info).encode()), {}, request.full_url, 200)

    def preview(request, **kwargs):
        url = info['assets'][0]['browser_download_url']
        assert request.get_method() == 'GET' and request.full_url == url
        return addinfourl(installer.open('rb'), {'Content-Length': str(installer.stat().st_size)}, url, 200)

    with (patch.object(urllib.request, 'urlopen', side_effect=api) as lookup,
          patch.object(urllib.request.OpenerDirector, 'open', side_effect=preview) as fetch,
          patch.object(updater, 'update_engine', side_effect=OSError('engine offline')),
          patch.object(updater, 'STATE_PATH', source / 'update_state.json'),
          patch.object(app_win, '_msgbox', return_value=6) as confirm,
          patch.object(app_win.webbrowser, 'open') as browser,
          patch.object(sys, 'frozen', True, create=True),
          patch.object(sys, 'executable', str(installed)),
          patch.object(sys, '_MEIPASS', str(installed.parent / '_internal'), create=True)):
        controller = app_win.WindowsController()
        controller.window = Mock()
        controller.ready = True
        controller.next_update_check = 0
        # Run the startup worker synchronously so its assertions propagate to CI.
        with patch.object(app_win, 'threading') as threads:
            threads.Thread.side_effect = lambda *, target, daemon: SimpleNamespace(start=target)
            controller.poll_once()
        lookup.assert_called_once()
        fetch.assert_called_once()
        if not controller.restart_ready:
            raise RuntimeError('The previous updater rejected the candidate')
        confirm.assert_called_once()
        assert target in confirm.call_args.args[0] and PREVIOUS in confirm.call_args.args[1]
        browser.assert_not_called()
        controller.window.destroy.assert_called_once()
        assert controller.on_closing() and controller.installer.poll() is None
        return controller.installer.pid


def accept(installer, installed):
    require_runner(installer, installed)
    check_installation(installed, PREVIOUS)
    with tempfile.TemporaryDirectory(prefix='upgrade-source-') as tmp:
        source = Path(tmp)
        previous_source(source)
        pid = check_and_accept(installer, installed, source)
    print(pid, flush=True)


def upgrade_legacy_47(installer, installed):
    """First exercise the last official package that did not have _internal/VERSION."""
    import urllib.request
    import winreg
    target = require_runner(installer, installed)
    if installed.parent.exists() or installed.parent.is_symlink() or installed.parent.is_junction():
        raise RuntimeError('Refusing to overwrite an existing folder for the 4.7 exercise')
    for key in (INSTALL_KEY, UNINSTALL_KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key):
                raise RuntimeError('Refusing to overwrite an existing registration')
        except FileNotFoundError:
            pass
    with tempfile.TemporaryDirectory(prefix='legacy-47-') as tmp:
        setup = Path(tmp) / 'legacy-47.exe'
        url = f'https://github.com/{REPO}/releases/download/v4.7/El-Baixador-4.7-x64-Setup.exe'
        with urllib.request.urlopen(url, timeout=60) as response:
            if not response.geturl().startswith('https://'):
                raise ValueError('Invalid redirect for 4.7')
            setup.write_bytes(response.read(56258462))
        if (setup.stat().st_size != 56258461 or
                sha256(setup) != '5bb3278886a613602b1c46f8225af483c70dcab265cb139981d4d3ee3bdc77c0'):
            raise RuntimeError('Unexpected public 4.7 installer')
        subprocess.run([str(setup), '/S'], check=True, timeout=100)
    lib = installed.parent / '_internal'
    assert (lib / 'Info.plist').is_file() and not (lib / 'VERSION').exists()
    assert installed.is_file() and (installed.parent / 'Desinstalla.exe').is_file()
    subprocess.run([str(installer), '/S'], check=True, timeout=180)
    check_installation(installed, target)
    assert not (lib / 'Info.plist').exists()
    assert sha256(installed) == sha256(ROOT / 'build' / 'windows' / 'dist' / 'ElBaixador' / 'ElBaixador.exe')
    subprocess.run([str(installed.parent / 'Desinstalla.exe'), '/S'], check=True, timeout=60)
    until = time.monotonic() + 30
    while installed.parent.exists() and time.monotonic() < until:
        time.sleep(0.25)
    assert not installed.parent.exists()
    print('[test] Official 4.7 manual upgrade and uninstall OK', flush=True)


def run(installer, installed):
    target = require_runner(installer, installed)
    import psutil
    import winreg
    import _winapi
    if installed.parent.exists() or installed.parent.is_symlink() or installed.parent.is_junction():
        raise RuntimeError('Refusing to overwrite an existing installation')
    for key in (INSTALL_KEY, UNINSTALL_KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key):
                raise RuntimeError('Refusing to overwrite an existing registration')
        except FileNotFoundError:
            pass

    upgrade_legacy_47(installer, installed)
    sys.path[:0] = [str(ROOT / 'macos'), str(ROOT / 'windows')]
    import app_win
    import auto_update
    import updater
    app_win._ensure_paths()  # Select the same WinHTTP transport as the candidate.
    assert app_win.APP_VERSION == target and updater.OFFICIAL_REPO == REPO
    # Exercise redirects, TLS and streaming verification against the real public previous release.
    info = metadata(PREVIOUS, PREVIOUS_SIZE, PREVIOUS_SHA256)
    empty_version = '0.0.0'  # No application exists on the fresh runner.
    with patch.object(updater, '_fetch_json', return_value=info):
        previous = updater.check_app_update(empty_version, REPO)
    setup = auto_update.download(previous, empty_version, lambda pct: None)
    if setup.stat().st_size != PREVIOUS_SIZE or sha256(setup) != PREVIOUS_SHA256:
        raise RuntimeError('Unexpected public installer')
    subprocess.run([str(setup), '/S'], check=True, timeout=90)
    check_installation(installed, PREVIOUS)
    with tempfile.TemporaryDirectory(prefix='upgrade-check-') as tmp:
        result = Path(tmp) / 'self-test.json'
        subprocess.run([str(installed), '--self-test', '--self-test-result', str(result)],
                       check=True, timeout=60)
        report = json.loads(result.read_text(encoding='utf-8'))
        assert report['ok'] is True and report['version'] == PREVIOUS
    print(f'[test] Official {PREVIOUS} installer verified, installed and self-tested', flush=True)
    # A clean interpreter loads the previous controller. NSIS waits for this child to exit.
    with subprocess.Popen([sys.executable, '-I', '-B', __file__, str(installer), str(installed), 'accept'],
                          stdout=subprocess.PIPE, text=True) as host:
        child_pid = host.stdout.readline().strip()
        assert child_pid.isdigit(), child_pid
        handle = _winapi.OpenProcess(0x100000 | 0x1000, False, int(child_pid))
        try:
            assert host.wait(timeout=20) == 0
            assert _winapi.WaitForSingleObject(handle, 120000) == 0, 'Installer timeout'
            code = _winapi.GetExitCodeProcess(handle)
        finally:
            _winapi.CloseHandle(handle)
        assert code == 0, f'Automatic installer exit code {code}'
    check_installation(installed, target)
    assert sha256(installed) == sha256(ROOT / 'build' / 'windows' / 'dist' / 'ElBaixador' / 'ElBaixador.exe')
    # Only terminate this test's newly launched app on the fresh hosted runner.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        for proc in psutil.process_iter(['name', 'exe', 'ppid']):
            if (proc.info['ppid'] == int(child_pid) and proc.info['exe'] and
                    Path(proc.info['exe']) == installed):
                time.sleep(2)
                assert proc.is_running(), 'Restarted app exited immediately'
                print(f'[test] Startup poll from {PREVIOUS_COMMIT}, local API and setup, '
                      f'one acceptance, no browser, silent upgrade and automatic restart {target}', flush=True)
                proc.terminate()
                proc.wait(timeout=10)
                return
        time.sleep(0.2)
    raise AssertionError('No relaunched ElBaixador.exe detected')


if __name__ == '__main__':
    if len(sys.argv) != 3 and sys.argv[3:] != ['accept']:
        raise SystemExit('Expected the setup path, installed path and optional accept mode')
    installer, installed = map(Path, sys.argv[1:3])
    (accept if sys.argv[3:] == ['accept'] else run)(installer, installed)
