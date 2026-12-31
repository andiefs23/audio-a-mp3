"""Instagram login and story reading in the app's own persistent WebKit store."""
from __future__ import annotations
import json
from pathlib import Path
import tempfile
import time
import traceback
from urllib.parse import urlsplit
import objc
import BrowserLogin
from Foundation import NSObject, NSURL, NSDate, NSMakeRect, NSURLRequest
import AppKit as A
import WebKit as W
from instagram_support import instagram_url, matching_story, story_identity, validate_media_url

ROOT = Path(__file__).resolve().parent


class InstagramMessageHandler(NSObject, protocols=[objc.protocolNamed('WKScriptMessageHandler')]):
    def userContentController_didReceiveScriptMessage_(self, controller, message):
        try:
            if not message.frameInfo().isMainFrame():
                return
            url = message.frameInfo().request().URL()
            if url and instagram_url(str(url.absoluteString())):
                raw = message.body()
                self.owner.receive(json.loads(raw) if isinstance(raw, str) else dict(raw))
        except Exception:
            traceback.print_exc()
            self.owner.fail('No s’ha pogut llegir aquesta història. Torna-ho a provar.')


class InstagramWebKit(NSObject):
    @objc.python_method
    def configure(self, owner):
        self.owner = owner
        self.mode = ''
        self.window = self.web = None
        self.generation = 0
        self.cookies_pending = False
        self.next_cookie = 0
        self.user_agent = ''
        self.url = ''

    @objc.python_method
    def row(self):
        return self.owner.rows[2]

    @objc.python_method
    def _work(self):
        row = self.row()
        if row.work is None:
            row.work = Path(tempfile.mkdtemp(prefix='AudioMp3-Instagram-'))
            row.work.chmod(0o700)
        return row.work

    @objc.python_method
    def _open(self, mode, url):
        self.close()
        row = self.row()
        if mode == 'story':
            row.clean()
        self.mode, self.url = mode, url
        self.deadline = time.monotonic() + (900 if mode == 'login' else 150)
        self.next_cookie = 0
        self.cookies_pending = False
        row.native_pending = True
        row.error = ''
        row.message = 'Inicia sessió a la finestra d’Instagram.' if mode == 'login' else 'Obrint la història. Si Instagram ho demana, inicia sessió i prem «Veure història».'
        self.generation += 1
        configuration = W.WKWebViewConfiguration.alloc().init()
        configuration.setWebsiteDataStore_(W.WKWebsiteDataStore.defaultDataStore())
        configuration.setApplicationNameForUserAgent_('Version/18.0 Safari/605.1.15')
        self.handler = InstagramMessageHandler.alloc().init()
        self.handler.owner = self
        configuration.userContentController().addScriptMessageHandler_name_(self.handler, 'instagram')
        source = (ROOT / 'ui/instagram-reader.js').read_text(encoding='utf-8').replace('__WANTED_URL__', json.dumps(url)).replace('__READING__', 'true' if mode == 'story' else 'false')
        script = W.WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_(source, W.WKUserScriptInjectionTimeAtDocumentStart, True)
        configuration.userContentController().addUserScript_(script)
        style = A.NSWindowStyleMaskTitled | A.NSWindowStyleMaskClosable | A.NSWindowStyleMaskMiniaturizable | A.NSWindowStyleMaskResizable
        self.window = A.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(NSMakeRect(0, 0, 620, 750), style, A.NSBackingStoreBuffered, False)
        self.window.setTitle_('Instagram (www.instagram.com)')
        self.window.setReleasedWhenClosed_(False)
        self.web = W.WKWebView.alloc().initWithFrame_configuration_(self.window.contentView().bounds(), configuration)
        self.web.setAutoresizingMask_(A.NSViewWidthSizable | A.NSViewHeightSizable)
        self.window.setContentView_(self.web)
        self.window.center()
        self.window.makeKeyAndOrderFront_(None)
        self.web.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(url)))
        self.owner.render()

    @objc.python_method
    def login(self):
        self._open('login', 'https://www.instagram.com/accounts/login/')

    @objc.python_method
    def story(self, url):
        story_identity(url)
        self._open('story', url)

    @objc.python_method
    def close(self):
        self.generation += 1
        self.mode = ''
        self.cookies_pending = False
        if self.window:
            self.window.close()
        self.window = self.web = None

    @objc.python_method
    def cancel(self, silent=False):
        pending = self.row().native_pending
        self.close()
        if pending:
            self.row().cancel()
            if silent:
                self.row().message = ''

    @objc.python_method
    def fail(self, message, detail=''):
        self.close()
        row = self.row()
        row.native_pending = False
        row.message, row.error = message, detail or message
        self.owner.render()

    @objc.python_method
    def receive(self, body):
        if not self.mode:
            return
        if body.get('kind') == 'page':
            self.user_agent = str(body.get('userAgent', ''))[:1000]
            return
        if self.mode != 'story' or body.get('kind') != 'media' or not matching_story(self.url, str(body.get('href', ''))):
            return
        _, identity = story_identity(self.url)
        source = str(body.get('source', ''))
        metadata = body.get('metadata')
        if metadata:
            from BrowserMedia import find_story_video
            try:
                # Round-trip via JSON removes bridged Foundation wrapper types.
                data = json.loads(json.dumps(dict(metadata)))
                alternative = find_story_video(data, identity or None)
                if alternative:
                    source = alternative
            except (TypeError, ValueError):
                pass
        if not source:
            return
        validate_media_url(source)
        path = self._work() / 'native-media.json'
        username, identity = story_identity(self.url)
        path.write_text(json.dumps({'url': source, 'referer': self.url, 'user_agent': self.user_agent, 'title': f'Instagram - {username} - {identity or "història"}'}, ensure_ascii=True), encoding='utf-8')
        path.chmod(0o600)
        self.row().native_pending = False
        self.close()
        self.row().start('native-media', path)
        self.owner.render()

    @objc.python_method
    def tick(self):
        if not self.mode:
            return
        if self.mode == 'disconnect':
            return
        if not self.window or not self.window.isVisible():
            self.cancel()
            return
        if time.monotonic() > self.deadline:
            self.fail('No s’ha pogut completar l’accés a Instagram. Torna-ho a provar.')
            return
        url = self.web.URL()
        if url:
            self.window.setTitle_('Instagram (' + (urlsplit(str(url.absoluteString())).hostname or '') + ')')
        if self.cookies_pending or time.monotonic() < self.next_cookie:
            return
        self.next_cookie = time.monotonic() + 1
        self.cookies_pending = True
        generation = self.generation
        def received(cookies):
            try:
                if generation != self.generation:
                    return
                self.cookies_pending = False
                exported = []
                for cookie in cookies:
                    domain = str(cookie.domain()).lstrip('.').lower()
                    if domain != 'instagram.com' and not domain.endswith('.instagram.com'):
                        continue
                    expiry = cookie.expiresDate()
                    exported.append({'name': str(cookie.name()), 'value': str(cookie.value()), 'domain': str(cookie.domain()), 'path': str(cookie.path()), 'secure': bool(cookie.isSecure()), 'httpOnly': bool(cookie.isHTTPOnly()), 'expires': expiry.timeIntervalSince1970() if expiry else -1})
                connected = any(c['name'] == 'sessionid' and c['value'] for c in exported)
                current = str(self.web.URL().absoluteString()) if self.web and self.web.URL() else ''
                if not connected or not instagram_url(current) or any(part in urlsplit(current).path for part in ('/accounts/login', '/challenge', '/two_factor', '/checkpoint')):
                    return
                if self.mode == 'login' or (self.mode == 'story' and not (BrowserLogin.has_browser_session() and BrowserLogin.preferred_browser() == 'webkit')):
                    path = self._work() / 'native-session.json'
                    path.write_text(json.dumps({'cookies': exported, 'user_agent': self.user_agent}), encoding='utf-8')
                    path.chmod(0o600)
                    self.row().native_pending = False
                    self.close()
                    self.row().start('save-session', path)
                    self.row().message = 'Recordant la sessió d’Instagram…'
                elif self.mode == 'story' and not matching_story(self.url, current):
                    self.web.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(self.url)))
            except Exception as error:
                traceback.print_exc()
                self.fail('No s’ha pogut recordar la sessió d’Instagram.', str(error))
        self.web.configuration().websiteDataStore().httpCookieStore().getAllCookies_(received)

    @objc.python_method
    def disconnect(self):
        self.close()
        self.mode = 'disconnect'
        self.row().native_pending = True
        self.row().message = 'Desconnectant Instagram…'
        generation = self.generation
        def complete():
            try:
                if generation != self.generation:
                    return
                self.mode = ''
                self.row().native_pending = False
                self.row().start('logout')
                self.owner.render()
            except Exception as error:
                self.fail('No s’ha pogut desconnectar Instagram.', str(error))
        store = W.WKWebsiteDataStore.defaultDataStore()
        store.removeDataOfTypes_modifiedSince_completionHandler_(W.WKWebsiteDataStore.allWebsiteDataTypes(), NSDate.dateWithTimeIntervalSince1970_(0), complete)
        self.owner.render()
