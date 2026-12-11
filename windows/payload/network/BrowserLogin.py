"""Explicit Instagram login in a separate, app-owned browser profile.

Never opens a user's normal browser profile or reads saved passwords. The
app-owned profile persists until disconnect to retain website session state;
the auxiliary cookie export contains only Instagram cookies, DPAPI encrypted.
"""
from __future__ import annotations
import ctypes
from collections import deque
import http.cookiejar
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import urllib.parse
import urllib.request

DWORD = ctypes.c_uint32


class Blob(ctypes.Structure):
    _fields_ = [('size', DWORD), ('data', ctypes.c_void_p)]


def session_path() -> Path:
    base = os.environ.get('LOCALAPPDATA')
    if not base:
        raise ValueError('No s’ha pogut accedir a la carpeta privada de l’usuari de Windows.')
    return Path(base) / 'AudioWhatsAppMp3' / 'InstagramSession.dat'


def protect(data: bytes, decrypt=False) -> bytes:
    if os.name != 'nt':
        raise OSError('La sessió protegida requereix Windows.')
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel.GlobalFree.restype = ctypes.c_void_p
    payload = ctypes.create_string_buffer(data)
    source, target = Blob(len(data), ctypes.cast(payload, ctypes.c_void_p)), Blob()
    if decrypt:
        fn = crypt.CryptUnprotectData
        fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, DWORD, ctypes.POINTER(Blob)]
        args = (ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target))
    else:
        fn = crypt.CryptProtectData
        fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, DWORD, ctypes.POINTER(Blob)]
        args = (ctypes.byref(source), 'Audio WhatsApp - Instagram', None, None, None, 1, ctypes.byref(target))
    fn.restype = ctypes.c_int32
    if not fn(*args):
        raise OSError(ctypes.get_last_error(), 'Windows no ha pogut protegir o recuperar la sessió.')
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.GlobalFree(target.data)


def instagram_cookies(cookies):
    return [cookie for cookie in cookies if (cookie.get('domain') or '').lstrip('.').lower() == 'instagram.com' or (cookie.get('domain') or '').lstrip('.').lower().endswith('.instagram.com')]


def save_session(cookies, user_agent='', browser='edge') -> None:
    cookies = instagram_cookies(cookies)
    if not any(c.get('name') == 'sessionid' and c.get('value') for c in cookies):
        raise ValueError('Instagram encara no ha completat l’inici de sessió.')
    path = session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.new')
    temporary.write_bytes(protect(json.dumps({'version': 2, 'cookies': cookies, 'user_agent': user_agent, 'browser': browser}, ensure_ascii=True).encode('utf-8')))
    os.replace(temporary, path)


def session_cookiefile(work: Path) -> str | None:
    path = session_path()
    if not path.is_file():
        return None
    try:
        if path.stat().st_size > 1024 * 1024:
            return None
        saved = json.loads(protect(path.read_bytes(), decrypt=True))
        cookies = instagram_cookies(saved.get('cookies', []) if isinstance(saved, dict) else saved)
    except (OSError, ValueError, TypeError):
        return None
    jar = http.cookiejar.MozillaCookieJar(str(work / 'session.txt'))
    for c in cookies:
        expires = c.get('expires')
        expires = int(expires) if expires and expires > 0 else None
        if expires and expires <= time.time():
            continue
        jar.set_cookie(http.cookiejar.Cookie(
            version=0, name=c['name'], value=c['value'], port=None, port_specified=False,
            domain=c['domain'], domain_specified=True, domain_initial_dot=c['domain'].startswith('.'),
            path=c.get('path') or '/', path_specified=True, secure=c.get('secure', True),
            expires=expires, discard=expires is None, comment=None, comment_url=None,
            rest={'HttpOnly': c.get('httpOnly', False)}, rfc2109=False))
    if not any(c.name == 'sessionid' for c in jar):
        return None
    jar.save(ignore_discard=True, ignore_expires=False)
    return str(work / 'session.txt')


def preferences_path() -> Path:
    return session_path().parent / 'BrowserChoice.json'


def preferred_browser() -> str:
    try:
        value = json.loads(preferences_path().read_text(encoding='utf-8')).get('browser')
        return value if value in ('edge', 'chrome') else 'edge'
    except (OSError, ValueError):
        return 'edge'


def remember_browser(choice: str) -> None:
    path = preferences_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'browser': choice}), encoding='utf-8')


def profile_path(choice: str) -> Path:
    if choice not in ('edge', 'chrome'):
        raise ValueError('Tria Microsoft Edge o Google Chrome.')
    return session_path().parent / 'BrowserProfiles' / choice


def has_browser_session() -> bool:
    return session_path().is_file() and profile_path(preferred_browser()).is_dir()


def saved_user_agent() -> str:
    try:
        saved = json.loads(protect(session_path().read_bytes(), decrypt=True))
        return saved.get('user_agent', '') if isinstance(saved, dict) else ''
    except (OSError, ValueError, TypeError):
        return ''


def disconnect() -> None:
    profiles = session_path().parent / 'BrowserProfiles'
    if profiles.exists():
        try:
            shutil.rmtree(profiles)
        except OSError:
            raise ValueError('Tanca la finestra d’Instagram oberta per l’app i torna a prémer Desconnecta.') from None
    session_path().unlink(missing_ok=True)


def browser_path(choice='auto') -> Path:
    import winreg
    choices = (choice,) if choice in ('edge', 'chrome') else (preferred_browser(), 'chrome' if preferred_browser() == 'edge' else 'edge')
    for selected in choices:
        name = 'msedge.exe' if selected == 'edge' else 'chrome.exe'
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for flag in (0, winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, rf'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}', 0, winreg.KEY_READ | flag) as key:
                        candidate = Path(winreg.QueryValueEx(key, '')[0].strip('"'))
                        if candidate.is_file():
                            return candidate
                except OSError:
                    pass
        suffix = 'Microsoft/Edge/Application/msedge.exe' if selected == 'edge' else 'Google/Chrome/Application/chrome.exe'
        for base in ('PROGRAMFILES(X86)', 'PROGRAMFILES', 'LOCALAPPDATA'):
            candidate = Path(os.environ.get(base, '')) / suffix
            if candidate.is_file():
                return candidate
    label = 'Microsoft Edge' if choice == 'edge' else 'Google Chrome' if choice == 'chrome' else 'Edge o Chrome'
    raise ValueError(f'No s’ha trobat {label} instal·lat. Tria un altre navegador.')


class BrowserControlError(ValueError):
    def __init__(self, detail, user_message='No s’ha pogut completar la connexió amb el navegador.'):
        super().__init__(detail)
        self.user_message = user_message
        self.auth_denied = True


def browser_policy_blocked(family):
    if os.name != 'nt':
        return False
    import winreg
    key_name = r'SOFTWARE\Policies\Google\Chrome' if family == 'chrome' else r'SOFTWARE\Policies\Microsoft\Edge'
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, key_name) as key:
                if winreg.QueryValueEx(key, 'RemoteDebuggingAllowed')[0] == 0:
                    return True
        except OSError:
            pass
    return False


class CDP:
    def __init__(self, socket):
        self.socket, self.number = socket, 0
        self.events = deque(maxlen=1200)

    def call(self, method, params=None, session_id=None, timeout=15):
        self.number += 1
        request_id = self.number
        payload = {'id': request_id, 'method': method, 'params': params or {}}
        if session_id:
            payload['sessionId'] = session_id
        self.socket.send(json.dumps(payload))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = json.loads(self.socket.recv(timeout=timeout))
            if 'method' in message:
                self.events.append(message)
            if message.get('id') == request_id:
                if 'error' in message:
                    raise BrowserControlError(f'{method}: {message["error"].get("message", "error del navegador")}')
                return message.get('result', {})
        raise TimeoutError('El navegador no ha respost.')


def login_complete(cookies, targets) -> bool:
    if not any(c.get('name') == 'sessionid' and c.get('value') for c in instagram_cookies(cookies)):
        return False
    for target in targets:
        url = urllib.parse.urlsplit(target.get('url', ''))
        host = (url.hostname or '').lower()
        if target.get('type') == 'page' and (host == 'instagram.com' or host.endswith('.instagram.com')):
            if not any(part in url.path for part in ('/accounts/login', '/challenge', '/two_factor', '/checkpoint')):
                return True
    return False


class BrowserWindow:
    def __init__(self, work: Path, url='about:blank', choice='auto', persistent=False, visible=True, progress=None):
        self.work, self.url, self.choice = work, url, choice
        self.persistent, self.visible = persistent, visible
        self.socket = self.process = self.cdp = None
        self.progress = progress or (lambda message: None)
        self.start_log = None

    def __enter__(self):
        from websockets.sync.client import connect
        executable = browser_path(self.choice)
        self.family = 'edge' if executable.name.lower() in ('msedge.exe', 'edge.exe') else 'chrome'
        if browser_policy_blocked(self.family):
            label = 'Chrome' if self.family == 'chrome' else 'Edge'
            raise BrowserControlError('RemoteDebuggingAllowed està desactivat a la política de Windows.', f'Aquest ordinador no permet connectar l’app amb {label}. Tria l’altre navegador.')
        self.profile = profile_path(self.family) if self.persistent else self.work / 'browser-transfer'
        self.profile.mkdir(parents=True, exist_ok=True)
        active = self.profile / 'DevToolsActivePort'
        if self.persistent and active.is_file():
            try:
                lines = active.read_text(encoding='utf-8').splitlines()
                port = int(lines[0])
                if 1 <= port <= 65535 and len(lines) > 1 and lines[1].startswith('/devtools/browser/'):
                    self.socket = connect(f'ws://127.0.0.1:{port}{lines[1]}', proxy=None, open_timeout=2, close_timeout=2, max_size=16 * 1024 * 1024)
                    self.cdp = CDP(self.socket)
                    self.cdp.call('Target.createTarget', {'url': self.url, 'newWindow': True})
                    return self
            except Exception:
                if self.socket:
                    self.socket.close()
                self.socket = self.cdp = None
        # This is exclusively the app-owned profile. Password saving is disabled.
        if self.persistent:
            preferences = self.profile / 'Default' / 'Preferences'
            preferences.parent.mkdir(parents=True, exist_ok=True)
            try:
                values = json.loads(preferences.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                values = {}
            values['credentials_enable_service'] = False
            values.setdefault('profile', {})['password_manager_enabled'] = False
            preferences.write_text(json.dumps(values), encoding='utf-8')
        active = self.profile / 'DevToolsActivePort'
        active.unlink(missing_ok=True)
        command = [str(executable), '--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1', f'--user-data-dir={self.profile}', '--no-first-run', '--no-default-browser-check']
        if not self.visible:
            command.append('--headless=new')
        command += ['--new-window', self.url]
        self.progress('Obrint Google Chrome…' if self.family == 'chrome' else 'Obrint Microsoft Edge…')
        self.start_log = (self.work / 'browser-start.log').open('wb')
        try:
            self.process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=self.start_log, creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as error:
            self.start_log.close()
            raise BrowserControlError(str(error), 'No s’ha pogut obrir el navegador seleccionat. Tria l’altre navegador.') from error
        try:
            deadline = time.monotonic() + 35
            while time.monotonic() < deadline and not active.is_file():
                time.sleep(.25)
            if not active.is_file():
                self.start_log.flush()
                raw = (self.work / 'browser-start.log').read_bytes()[-1800:].decode('utf-8', errors='replace')
                exit_code = self.process.poll()
                raise BrowserControlError(f'Arrencada {self.family}; codi {exit_code}; {raw[-900:]}', 'El navegador no ha completat l’arrencada. Tanca les finestres obertes per l’app o tria l’altre navegador.')
            lines = active.read_text(encoding='utf-8').splitlines()
            port = int(lines[0])
            if not 1 <= port <= 65535 or len(lines) < 2 or not lines[1].startswith('/devtools/browser/'):
                raise ValueError('No s’ha pogut completar la connexió local amb el navegador.')
            self.socket = connect(f'ws://127.0.0.1:{port}{lines[1]}', proxy=None, open_timeout=15, close_timeout=3, max_size=16 * 1024 * 1024)
            self.cdp = CDP(self.socket)
            return self
        except Exception:
            self.close()
            raise

    def page(self):
        targets = self.cdp.call('Target.getTargets').get('targetInfos', [])
        pages = [t for t in targets if t.get('type') == 'page']
        target = next((t for t in pages if t.get('url') == self.url), None)
        if not target and self.url.startswith('https://www.instagram.com/stories/'):
            wanted_path = urllib.parse.urlsplit(self.url).path
            target = next((t for t in pages if urllib.parse.urlsplit(t.get('url', '')).path == wanted_path), None)
        target = target or next(iter(pages), None)
        if not target:
            target = self.cdp.call('Target.createTarget', {'url': 'about:blank'})
        return self.cdp.call('Target.attachToTarget', {'targetId': target.get('targetId'), 'flatten': True})['sessionId']

    def close(self):
        if self.socket:
            try:
                self.cdp.call('Browser.close', timeout=5)
            except Exception:
                pass
            self.socket.close()
            self.socket = None
        if self.process:
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
        if self.start_log:
            self.start_log.close()
            self.start_log = None
        if not self.persistent and hasattr(self, 'profile'):
            shutil.rmtree(self.profile, ignore_errors=True)

    def __exit__(self, *args):
        self.close()


def run(work: Path, progress, choice='auto') -> None:
    from websockets.exceptions import ConnectionClosed
    if os.name != 'nt':
        raise OSError('L’inici de sessió integrat requereix Windows.')
    progress('Inicia sessió a Instagram al navegador que has triat.')
    try:
        with BrowserWindow(work, 'https://www.instagram.com/accounts/login/', choice, persistent=True, progress=progress) as browser:
            deadline = time.monotonic() + 900
            while time.monotonic() < deadline:
                cookies = browser.cdp.call('Storage.getCookies').get('cookies', [])
                targets = browser.cdp.call('Target.getTargets').get('targetInfos', [])
                if login_complete(cookies, targets):
                    agent = browser.cdp.call('Browser.getVersion').get('userAgent', '')
                    save_session(cookies, user_agent=agent, browser=browser.family)
                    remember_browser(browser.family)
                    progress('Instagram connectat. La sessió queda recordada per aquesta app.')
                    return
                time.sleep(1)
            raise ValueError('S’ha esgotat el temps per iniciar sessió. Pots tornar-ho a provar.')
    except ConnectionClosed:
        raise ValueError('La finestra d’Instagram s’ha tancat abans de completar la connexió.') from None
    except (TimeoutError, ConnectionError):
        raise ValueError('No s’ha pogut completar la connexió amb el navegador. Torna-ho a provar.') from None
