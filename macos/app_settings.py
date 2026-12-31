"""Shared app settings. Only an explicit submission sends the message."""
import json
import queue
import threading
import ssl
import sys
from contextlib import closing
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from updater import check_app_update, OFFICIAL_REPO


SUGGESTIONS = 'https://itsandie.com/el-baixador/suggeriments'


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _delivery_result(stream, status):
    if status != 200:
        return 'limited' if status == 429 else 'unsent'
    # Handle short WinHTTP reads and refuse a truncated success response.
    data = bytearray()
    while len(data) <= 2048:
        chunk = stream.read(2049 - len(data))
        if not chunk:
            break
        data.extend(chunk)
    if len(data) > 2048:
        return 'unsent'
    try:
        result = json.loads(data)
    except ValueError:
        return 'unsent'
    return 'sent' if isinstance(result, dict) and result.get('success') is True else 'unsent'


def send_suggestion(message):
    """Send only the user-entered message. Do not follow redirects or retry a POST."""
    if not isinstance(message, str) or not message.strip():
        return 'empty'
    message = message.strip()
    if len(message.encode('utf-16-le', 'replace')) > 3200:
        return 'shorten'
    body = json.dumps({'missatge': message}, ensure_ascii=False).encode('utf-8')
    req = Request(SUGGESTIONS, data=body, headers={
        'Content-Type': 'application/json', 'Accept': 'application/json', 'Accept-Encoding': 'identity',
        'User-Agent': 'ElBaixador', 'X-El-Baixador': '1',
    })
    if sys.platform == 'win32':
        from WindowsNetwork import get_api
        # The Windows client owns PAC, proxy authentication and TLS. No
        # automatic POST retry or redirect, even for an HTTP 307 response.
        stream, _, status = get_api().open(SUGGESTIONS, 'POST', dict(req.header_items()), body, 30)
        with closing(stream):
            return _delivery_result(stream, status)
    import certifi
    context = ssl.create_default_context(cafile=certifi.where())
    opener = build_opener(_NoRedirect(), HTTPSHandler(context=context))
    try:
        with opener.open(req, timeout=30) as reply:
            return _delivery_result(reply, reply.status)
    except HTTPError as exc:
        exc.close()
        return 'limited' if exc.code == 429 else 'unsent'


class Settings:
    def __init__(self, version, open_browser, confirm=None, *, offer_update=None):
        self.version = version
        self.open_browser = open_browser
        self.confirm = confirm
        self.offer_update = offer_update
        self.events = queue.SimpleQueue()
        self.lock = threading.Lock()
        self.checking = False
        self.sending = False
        self.release = None

    def _emit(self, **data):
        self.events.put(dict(installed=self.version, **data))

    def flush(self, js):
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                return
            js('window.settingsChanged(' + json.dumps(event, ensure_ascii=True) + ')')

    def _check(self):
        try:
            result = check_app_update(self.version, OFFICIAL_REPO)
            state = 'available' if result['available'] else 'current'
        except HTTPError as exc:
            exc.close()
            result, state = None, 'unknown'
        except OSError:
            result, state = None, 'offline'
        except Exception:
            result, state = None, 'unknown'
        with self.lock:
            self.release = result
            self.checking = False
            self._emit(state=state, latest=result['version'] if result else '')

    def handle(self, payload):
        action = payload.get('action')
        if action == 'settingsCheck':
            with self.lock:
                self._emit(state='checking')
                if not self.checking:
                    self.checking = True
                    self.release = None
                    threading.Thread(target=self._check, daemon=True).start()
        elif action == 'settingsDownload':
            with self.lock:
                release = self.release
            if release and release['available']:
                if self.offer_update:
                    self.offer_update(release)
                elif self.confirm and self.confirm(release['version']):
                    self._open(release['url'], 'download')
        elif action == 'settingsSuggest':
            with self.lock:
                if self.sending:
                    return True
                self.sending = True
            try:
                threading.Thread(target=self._suggest, args=(payload.get('message'),), daemon=True).start()
            except RuntimeError:
                with self.lock:
                    self.sending = False
                    self._emit(notice='unsent')
        else:
            return False
        return True

    def _suggest(self, message):
        try:
            notice = send_suggestion(message)
        except Exception:
            # Never put the message or transport details into UI errors or logs.
            notice = 'unsent'
        with self.lock:
            self.sending = False
            self._emit(notice=notice)

    def _open(self, url, kind):
        try:
            ok = self.open_browser(url)
        except Exception:
            ok = False
        self._emit(notice=kind if ok else 'failed')
