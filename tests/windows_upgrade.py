"""Destructive only to our disposable CI installation. Never run on a user's machine."""
from pathlib import Path
import hashlib
import os
import subprocess
import sys
import time
from unittest.mock import Mock, patch
from urllib.response import addinfourl

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'macos'), str(ROOT / 'windows')]
import app_win
import release_asset
import auto_update
import updater


def metadata(version, size, digest):
    name = f'El-Baixador-{version}-x64-Setup.exe'
    url = f'https://github.com/{updater.OFFICIAL_REPO}/releases/download/v{version}/{name}'
    return dict(tag_name='v'+version, draft=False, prerelease=False, assets=[
        dict(name=name, state='uploaded', size=size, digest='sha256:'+digest, browser_download_url=url)])


def accept(installer, installed):
    """The new controller at the previous version, using the real candidate as the API response."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\ElBaixador') as key:
        assert Path(winreg.QueryValueEx(key, 'InstallDir')[0]) == installed.parent
    info = metadata(app_win.APP_VERSION, installer.stat().st_size, hashlib.sha256(installer.read_bytes()).hexdigest())
    def preview(url):
        assert url == info['assets'][0]['browser_download_url']
        return addinfourl(installer.open('rb'), {'Content-Length': str(installer.stat().st_size)}, url, 200)
    with (patch.object(updater, '_fetch_json', return_value=info),
          patch.object(app_win, 'APP_VERSION', '4.7.1'),
          patch.object(release_asset, '_open', side_effect=preview),
          patch.object(app_win, '_msgbox', return_value=6) as confirm,
          patch.object(app_win.webbrowser, 'open') as browser,
          patch.object(sys, 'frozen', True, create=True),
          patch.object(sys, 'executable', str(installed)),
          patch.object(sys, '_MEIPASS', str(installed.parent / '_internal'), create=True)):
        controller = app_win.WindowsController()
        controller.window = Mock()
        controller.ready = True
        result = updater.check_app_update(app_win.APP_VERSION, updater.OFFICIAL_REPO)
        controller._present_update_dialog(True, None, '', result, '')
        assert confirm.call_count == 1, confirm.call_args_list
        browser.assert_not_called()
        controller.window.destroy.assert_called_once()
        assert controller.on_closing() and controller.installer.poll() is None
        print(controller.installer.pid, flush=True)


def run(installer, installed):
    import psutil
    import winreg
    import _winapi
    # Exercise redirects, TLS and streaming verification against the real public previous release.
    info = metadata('4.7.1', 76084431, '662bb1a933792a4984e0c6c62cf1d7334bc5b761fe778461af12c84d3472d33c')
    with patch.object(updater, '_fetch_json', return_value=info):
        previous = updater.check_app_update('4.7', updater.OFFICIAL_REPO)
    setup = auto_update.download(previous, '4.7', lambda pct: None)
    subprocess.run([str(setup), '/S'], check=True, timeout=90)
    version = installed.parent / '_internal' / 'VERSION'
    assert version.read_text().strip() == '4.7.1'
    print('[test] SHA-256 matched real GitHub download of 4.7.1, installed', flush=True)
    # The child represents the accepting app and must exit before the installer proceeds.
    with subprocess.Popen([sys.executable, __file__, str(installer), str(installed), 'accept'],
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
    assert version.read_text().strip() == app_win.APP_VERSION
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
            r'Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador') as key:
        assert winreg.QueryValueEx(key, 'DisplayVersion')[0] == app_win.APP_VERSION
    # Only terminate this test's newly launched app on the fresh hosted runner.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        for proc in psutil.process_iter(['name', 'exe', 'ppid']):
            if (proc.info['ppid'] == int(child_pid) and proc.info['exe'] and
                    Path(proc.info['exe']) == installed):
                time.sleep(2)
                assert proc.is_running(), 'Restarted app exited immediately'
                print(f'[test] One acceptance, no browser, silent upgrade and automatic restart {app_win.APP_VERSION}', flush=True)
                proc.terminate()
                proc.wait(timeout=10)
                return
        time.sleep(0.2)
    raise AssertionError('No relaunched ElBaixador.exe detected')


if __name__ == '__main__':
    if os.name != 'nt' or os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise RuntimeError('Only for a fresh GitHub-hosted Windows runner')
    installer, installed = map(Path, sys.argv[1:3])
    (accept if sys.argv[3:] == ['accept'] else run)(installer, installed)
