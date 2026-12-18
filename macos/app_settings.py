"""Shared app settings. No engine update, diagnostics, or automatic submission."""
import json
import queue
import threading
from urllib.parse import urlencode, quote

from updater import check_app_update, OFFICIAL_REPO


def suggestion_url(message):
    if not isinstance(message, str) or not message.strip() or len(message) > 400:
        raise ValueError('Invalid message')
    query = urlencode({'title': 'Suggeriment per a El Baixador', 'body': message.strip()}, quote_via=quote)
    url = f'https://github.com/{OFFICIAL_REPO}/issues/new?{query}'
    if len(url) > 1900:
        raise ValueError('Message too long')
    return url


class Settings:
    def __init__(self, version, open_browser, confirm=None, *, offer_update=None):
        self.version = version
        self.open_browser = open_browser
        self.confirm = confirm
        self.offer_update = offer_update
        self.events = queue.SimpleQueue()
        self.lock = threading.Lock()
        self.checking = False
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
            try:
                url = suggestion_url(payload.get('message'))
            except ValueError:
                self._emit(notice='shorten')
            else:
                self._open(url, 'draft')
        else:
            return False
        return True

    def _open(self, url, kind):
        try:
            ok = self.open_browser(url)
        except Exception:
            ok = False
        self._emit(notice=kind if ok else 'failed')
