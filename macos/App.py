"""macOS Cocoa shell with a bundled local WebKit interface. No local web server."""
from __future__ import annotations
import json
import os
from pathlib import Path
import platform
import sys
import traceback
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from bootstrap import configure_stdio
configure_stdio()
sys.path.insert(0, str(ROOT / 'network'))
os.umask(0o077)

import objc
from Foundation import NSObject, NSURL, NSTimer, NSMakeRect, NSProcessInfo, NSData, NSHTTPURLResponse
import AppKit as A
import WebKit as W
from core import Row, LocalFiles, QualityProbe, parse_row_index
from platforms import platform_index
from session_state import connected as session_connected

CONTROLLER = None


class FileWebView(W.WKWebView):
    def draggingEntered_(self, sender):
        urls = sender.draggingPasteboard().readObjectsForClasses_options_([NSURL], {A.NSPasteboardURLReadingFileURLsOnlyKey: True}) or []
        if urls:
            self.evaluateJavaScript_completionHandler_('window.dragHighlight&&window.dragHighlight(true)', None)
            return A.NSDragOperationCopy
        return A.NSDragOperationNone

    def draggingUpdated_(self, sender):
        return self.draggingEntered_(sender)

    def draggingExited_(self, sender):
        self.evaluateJavaScript_completionHandler_('window.dragHighlight&&window.dragHighlight(false)', None)

    def prepareForDragOperation_(self, sender):
        return True

    def performDragOperation_(self, sender):
        urls = sender.draggingPasteboard().readObjectsForClasses_options_([NSURL], {A.NSPasteboardURLReadingFileURLsOnlyKey: True}) or []
        if CONTROLLER and urls:
            CONTROLLER.files.add([str(url.path()) for url in urls if url.isFileURL()])
            CONTROLLER.js('window.dragHighlight(false);window.nativeDrop()')
            CONTROLLER.render()
            return True
        return False


class MediaSchemeHandler(NSObject, protocols=[objc.protocolNamed('WKURLSchemeHandler')]):
    """Serve only the app's currently authorized local media file with HTTP 206 Range support for instant 4K scrubbing."""
    def webView_startURLSchemeTask_(self, webview, task):
        try:
            url = task.request().URL()
            media_path = Path(CONTROLLER.allowed_media_path) if (CONTROLLER and CONTROLLER.allowed_media_path) else None
            if not media_path or not media_path.is_file():
                resp = NSHTTPURLResponse.alloc().initWithURL_statusCode_HTTPVersion_headerFields_(url, 404, 'HTTP/1.1', {'Content-Length': '0'})
                task.didReceiveResponse_(resp)
                task.didFinish()
                return
            size = media_path.stat().st_size
            ext = media_path.suffix.lower()
            mime = {
                '.mp4': 'video/mp4', '.m4v': 'video/mp4', '.mov': 'video/quicktime',
                '.webm': 'video/webm', '.mp3': 'audio/mpeg', '.m4a': 'audio/mp4',
                '.wav': 'audio/wav', '.ogg': 'audio/ogg',
            }.get(ext, 'application/octet-stream')

            range_hdr = task.request().valueForHTTPHeaderField_('Range')
            start, end = 0, min(size - 1, 4 * 1024 * 1024 - 1) if size > 0 else 0
            status_code = 200
            if range_hdr and str(range_hdr).startswith('bytes='):
                spec = str(range_hdr)[6:].split(',')[0].strip()
                s_str, _, e_str = spec.partition('-')
                if s_str:
                    start = max(0, min(int(s_str), max(0, size - 1)))
                    if e_str:
                        end = min(int(e_str), size - 1)
                    else:
                        end = min(start + 4 * 1024 * 1024 - 1, size - 1)
                elif e_str:
                    length = int(e_str)
                    start = max(0, size - length)
                    end = size - 1
                status_code = 206

            length = max(0, end - start + 1) if size > 0 else 0
            headers = {
                'Content-Type': mime,
                'Accept-Ranges': 'bytes',
                'Content-Length': str(length),
                'Cache-Control': 'no-store',
            }
            if status_code == 206 and size > 0:
                headers['Content-Range'] = f'bytes {start}-{end}/{size}'
            resp = NSHTTPURLResponse.alloc().initWithURL_statusCode_HTTPVersion_headerFields_(url, status_code, 'HTTP/1.1', headers)
            task.didReceiveResponse_(resp)
            if length > 0:
                with media_path.open('rb') as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(512 * 1024, remaining))
                        if not chunk:
                            break
                        task.didReceiveData_(NSData.dataWithBytes_length_(chunk, len(chunk)))
                        remaining -= len(chunk)
            task.didFinish()
        except Exception:
            traceback.print_exc()
            try:
                task.didFinish()
            except Exception:
                pass

    def webView_stopURLSchemeTask_(self, webview, task):
        pass


class Bridge(NSObject, protocols=[objc.protocolNamed('WKScriptMessageHandler')]):
    def userContentController_didReceiveScriptMessage_(self, controller, message):
        # Only our packaged main document may call native operations.
        if not message.frameInfo().isMainFrame():
            return
        url = message.frameInfo().request().URL()
        try:
            if not url or not url.isFileURL() or not os.path.samefile(str(url.path()), ROOT / 'ui/index.html'):
                return
        except OSError:
            return
        try:
            raw = message.body()
            payload = json.loads(raw) if isinstance(raw, str) else dict(raw)
            if CONTROLLER:
                CONTROLLER.handle(payload)
        except Exception:
            traceback.print_exc()
            if CONTROLLER:
                CONTROLLER.alert('No s’ha pogut completar l’acció.', 'Torna-ho a provar. Si continua passant, tanca i torna a obrir l’app.')


def native_navigation_delegate():
    # Keep the WebKit completion block in native code. Never invoke it from Python.
    import ctypes
    bridge = ctypes.CDLL(str(ROOT / 'bin/NavigationBridge.dylib'))
    bridge.AudioMp3SetNavigationPath.argtypes = [ctypes.c_char_p]
    bridge.AudioMp3SetNavigationPath.restype = ctypes.c_int
    bridge.AudioMp3RegisterNavigation.argtypes = []
    bridge.AudioMp3RegisterNavigation.restype = ctypes.c_int
    if not bridge.AudioMp3SetNavigationPath(os.fsencode(ROOT / 'ui/index.html')) or not bridge.AudioMp3RegisterNavigation():
        raise RuntimeError('No s’ha pogut preparar la finestra de l’app.')
    return bridge, objc.lookUpClass('AudioMp3NativeNavigation').alloc().init()


class Controller(NSObject):
    @objc.python_method
    def setup(self):
        self.files = LocalFiles(ROOT / 'bin/ffmpeg')
        self.rows = [Row(ROOT, i) for i in range(5)]
        self.probe = QualityProbe(ROOT)
        self.instagram = None
        self.ready = False
        self.opened_at = time.monotonic()
        self.startup_prompted = False
        self.last_state = ''
        self.pending_paths = []
        self.allowed_media_path = ''
        self.app = A.NSApplication.sharedApplication()
        self.app.setActivationPolicy_(A.NSApplicationActivationPolicyRegular)
        NSProcessInfo.processInfo().setProcessName_('Àudio a MP3')
        self.app.setApplicationIconImage_(A.NSImage.alloc().initWithContentsOfFile_(str(ROOT / 'ui/assets/app.png')))
        menu = A.NSMenu.alloc().init()
        app_item = A.NSMenuItem.alloc().init()
        menu.addItem_(app_item)
        app_menu = A.NSMenu.alloc().initWithTitle_('Àudio a MP3')
        app_menu.addItemWithTitle_action_keyEquivalent_('Quant a Àudio a MP3', 'showAbout:', '')
        app_menu.addItem_(A.NSMenuItem.separatorItem())
        app_menu.addItemWithTitle_action_keyEquivalent_('Surt de Àudio a MP3', 'terminate:', 'q')
        app_item.setSubmenu_(app_menu)
        edit_item = A.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_('Edita', None, '')
        edit_menu = A.NSMenu.alloc().initWithTitle_('Edita')
        for title, action, key in [('Desfés','undo:','z'),('Retalla','cut:','x'),('Copia','copy:','c'),('Enganxa','paste:','v'),('Selecciona-ho tot','selectAll:','a')]:
            edit_menu.addItemWithTitle_action_keyEquivalent_(title, action, key)
        edit_item.setSubmenu_(edit_menu)
        menu.addItem_(edit_item)
        self.app.setMainMenu_(menu)
        style = A.NSWindowStyleMaskTitled | A.NSWindowStyleMaskClosable | A.NSWindowStyleMaskMiniaturizable | A.NSWindowStyleMaskResizable
        self.window = A.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(NSMakeRect(0, 0, 760, 740), style, A.NSBackingStoreBuffered, False)
        self.window.setTitle_('Àudio a MP3')
        self.window.setMinSize_((700, 690))
        self.window.setReleasedWhenClosed_(False)
        configuration = W.WKWebViewConfiguration.alloc().init()
        try:
            configuration.preferences().setElementFullscreenEnabled_(True)
        except Exception:
            pass
        self.media_handler = MediaSchemeHandler.alloc().init()
        configuration.setURLSchemeHandler_forURLScheme_(self.media_handler, 'audiomp3-media')
        self.bridge = Bridge.alloc().init()
        configuration.userContentController().addScriptMessageHandler_name_(self.bridge, 'app')
        self.web = FileWebView.alloc().initWithFrame_configuration_(self.window.contentView().bounds(), configuration)
        self.web.setAutoresizingMask_(A.NSViewWidthSizable | A.NSViewHeightSizable)
        self.web.registerForDraggedTypes_([A.NSPasteboardTypeFileURL])
        try:
            self.navigation_library, self.navigation = native_navigation_delegate()
            self.web.setNavigationDelegate_(self.navigation)
        except Exception:
            # Main UI has no links/frames and a strict CSP. The native-message
            # handler also rejects every document except our packaged HTML.
            # A missing optional navigation helper must not stop the whole app.
            traceback.print_exc()
            self.navigation_library = self.navigation = None
        self.window.setContentView_(self.web)
        self.web.loadFileURL_allowingReadAccessToURL_(NSURL.fileURLWithPath_(str(ROOT / 'ui/index.html')), NSURL.fileURLWithPath_(str(ROOT / 'ui')))
        self.window.center()
        self.window.makeKeyAndOrderFront_(None)
        self.app.activateIgnoringOtherApps_(True)
        self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(.25, self, 'tick:', None, True)

    @objc.python_method
    def instagram_service(self):
        if self.instagram is None:
            from InstagramWebKit import InstagramWebKit
            service = InstagramWebKit.alloc().init()
            service.configure(self)
            self.instagram = service
        return self.instagram

    @objc.python_method
    def alert(self, title, detail='', choices=('D’acord',)):
        box = A.NSAlert.alloc().init()
        box.setMessageText_(title)
        box.setInformativeText_(detail)
        for label in choices:
            box.addButtonWithTitle_(label)
        return box.runModal()

    def showAbout_(self, sender):
        self.alert('Àudio a MP3 · Apple Silicon', 'Versió 4.5-mac. Àudios a MP3 i vídeos a MP4 (YouTube, X, Instagram, TikTok i Spotify).')

    @objc.python_method
    def js(self, script):
        if self.ready:
            self.web.evaluateJavaScript_completionHandler_(script, None)

    @objc.python_method
    def render(self):
        try:
            connected = session_connected() and not self.rows[2].auth_needed
        except OSError:
            connected = False
        state = json.dumps(dict(files=self.files.state(), rows=[row.state() for row in self.rows], connected=connected, probe=self.probe.state()), ensure_ascii=True)
        if state != self.last_state:
            self.js('window.render(' + state + ')')
            self.last_state = state

    @objc.python_method
    def open_player(self, path):
        media = Path(path)
        if not media.is_file():
            return
        self.allowed_media_path = str(media)
        payload = json.dumps({
            'src': f'audiomp3-media://local/video{media.suffix.lower()}?t={int(time.time() * 1000)}',
            'title': media.name,
            'isAudio': media.suffix.lower() in ('.mp3', '.m4a', '.wav', '.ogg'),
        }, ensure_ascii=True)
        self.js(f'window.openPlayer && window.openPlayer({payload})')

    @objc.python_method
    def reveal(self, path):
        if path and Path(path).is_file():
            A.NSWorkspace.sharedWorkspace().activateFileViewerSelectingURLs_([NSURL.fileURLWithPath_(path)])

    @objc.python_method
    def handle(self, payload):
        action = payload.get('action')
        if action == 'ready':
            print('AudioMp3 4.5: UI_READY', flush=True)
            self.ready = True
            self.last_state = ''
            self.files.add(self.pending_paths)
            self.pending_paths = []
        elif action == 'add' and not self.files.busy:
            panel = A.NSOpenPanel.openPanel()
            panel.setTitle_('Afegeix arxius')
            panel.setAllowsMultipleSelection_(True)
            panel.setCanChooseDirectories_(False)
            panel.setCanChooseFiles_(True)
            if panel.runModal() == A.NSModalResponseOK:
                self.files.add([str(url.path()) for url in panel.URLs()])
        elif action == 'clear':
            self.files.clear()
        elif action == 'convertFiles':
            self.files.cancel() if self.files.busy else self.files.start()
        elif action == 'fileDetails':
            self.alert('Detall de l’operació', self.files.error)
        elif action == 'reveal':
            self.reveal(self.files.output)
        elif action == 'playReady':
            index = parse_row_index(payload.get('row'), len(self.rows))
            if index is not None and self.rows[index].ready and Path(self.rows[index].ready).is_file():
                self.open_player(self.rows[index].ready)
        elif action == 'openPlayerFile':
            panel = A.NSOpenPanel.openPanel()
            panel.setTitle_('Obre un vídeo o àudio per reproduir')
            panel.setAllowsMultipleSelection_(False)
            panel.setCanChooseDirectories_(False)
            panel.setCanChooseFiles_(True)
            panel.setAllowedFileTypes_(['mp4', 'm4v', 'mov', 'webm', 'mp3', 'm4a', 'wav', 'ogg'])
            if panel.runModal() == A.NSModalResponseOK and panel.URL():
                self.open_player(str(panel.URL().path()))
        elif action == 'auth':
            row = self.rows[2]
            if row.busy:
                return
            if session_connected() and not row.auth_needed:
                self.instagram_service().disconnect()
            else:
                self.instagram_service().login()
        elif action in ('prepare', 'download', 'details', 'urlChanged', 'probe'):
            if action == 'probe':
                url = str(payload.get('url', '')).strip()
                if not url:
                    self.probe.reset()
                else:
                    try:
                        if platform_index(url) == 0:
                            from Download import validate_url
                            validate_url(url)
                            self.probe.start(url)
                        else:
                            self.probe.reset()
                    except ValueError:
                        self.probe.reset()
                self.render()
                return
            if action == 'urlChanged':
                url = str(payload.get('url', '')).strip()
                if url != self.probe.url:
                    self.probe.reset()
                for row in self.rows:
                    if not row.busy:
                        row.clean()
                        row.message = row.error = row.retry_url = ''
                        row.auth_needed = False
                self.render()
                return
            index = parse_row_index(payload.get('row'), len(self.rows))
            if index is None:
                return
            row = self.rows[index]
            if action == 'prepare':
                if any(other.busy for other in self.rows if other is not row):
                    return
                if row.busy:
                    self.instagram.cancel() if row.native_pending else row.cancel()
                else:
                    url = str(payload.get('url', '')).strip()
                    try:
                        if platform_index(url) != index:
                            raise ValueError('No s’ha reconegut la plataforma de l’enllaç.')
                        from Download import validate_url
                        validate_url(url)
                    except ValueError as error:
                        row.message = str(error)
                        row.error = str(error)
                    else:
                        media_format = 'mp4' if payload.get('format') == 'mp4' and index != 3 else 'mp3'
                        quality = str(payload.get('quality') or 'best')
                        if self.probe.loading:
                            self.probe.cancel()
                        row.auth_needed = False
                        row.retry_url = url
                        row.media_format = media_format
                        row.quality = quality
                        self.start_prepare(index, url, media_format, quality)
            elif action == 'download' and row.ready and not row.busy:
                is_video = Path(row.ready).suffix.lower() == '.mp4'
                panel = A.NSSavePanel.savePanel()
                panel.setTitle_('Desa el vídeo' if is_video else 'Descarrega l’àudio')
                panel.setNameFieldStringValue_(Path(row.ready).name)
                panel.setAllowedFileTypes_(['mp4'] if is_video else ['mp3'])
                panel.setCanCreateDirectories_(True)
                panel.setDirectoryURL_(NSURL.fileURLWithPath_(str(Path.home() / 'Downloads')))
                if panel.runModal() == A.NSModalResponseOK:
                    row.start('save', row.ready, str(panel.URL().path()))
            elif action == 'details':
                self.alert('Detall de l’operació', row.error)
        self.render()

    @objc.python_method
    def start_prepare(self, index, url, media_format='mp3', quality='best'):
        from urllib.parse import urlsplit
        if index == 2 and urlsplit(url).path.startswith('/stories/'):
            self.rows[index].media_format = media_format
            self.rows[index].quality = quality
            self.instagram_service().story(url)
        else:
            self.rows[index].start('prepare', url, media_format=media_format, quality=quality)

    def tick_(self, timer):
        try:
            self.poll_jobs()
        except Exception:
            # Never propagate Python exceptions through the AppKit timer ABI.
            traceback.print_exc()

    @objc.python_method
    def poll_jobs(self):
        if not self.ready and not self.startup_prompted and time.monotonic() - self.opened_at > 15:
            self.startup_prompted = True
            choice = self.alert('No s’ha pogut carregar la finestra.', 'Pots tornar-ho a provar o obrir el registre per veure què ha passat.', ('Torna-ho a provar', 'Mostra el registre'))
            if choice == A.NSAlertFirstButtonReturn:
                self.opened_at = time.monotonic()
                self.startup_prompted = False
                self.web.reload()
            else:
                self.reveal(str(Path.home() / 'Library/Logs/AudioMp3/app.log'))
        if self.instagram is not None:
            try:
                self.instagram.tick()
            except Exception as error:
                traceback.print_exc()
                try:
                    self.instagram.cancel(silent=True)
                except Exception:
                    traceback.print_exc()
                self.instagram = None
                self.rows[2].native_pending = False
                self.rows[2].message = 'Instagram no ha pogut completar l’operació. Pots tornar-ho a provar.'
                self.rows[2].error = str(error)
        self.probe.tick()
        if self.files.tick():
            self.reveal(self.files.output)
        for row in self.rows:
            event = row.tick()
            if event and event[0] == 'saved':
                self.reveal(event[1])
            elif event and event[0] == 'auth' and event[1]:
                self.start_prepare(row.number, event[1], row.media_format, row.quality)
        self.render()

    def applicationShouldTerminateAfterLastWindowClosed_(self, application):
        return True

    def applicationShouldTerminate_(self, application):
        if self.files.busy or any(row.busy for row in self.rows):
            answer = self.alert('Hi ha operacions en curs.', 'Vols aturar-les i sortir?', ('Continua treballant', 'Atura i surt'))
            if answer != A.NSAlertSecondButtonReturn:
                self.window.makeKeyAndOrderFront_(None)
                return A.NSTerminateCancel
        if self.instagram is not None:
            self.instagram.cancel(silent=True)
        self.probe.cancel()
        self.files.cancel()
        for row in self.rows:
            if row.busy:
                row.cancel()
            row.clean()
        return A.NSTerminateNow

    def application_openFiles_(self, app, filenames):
        if self.ready:
            self.files.add(list(filenames))
            self.js('window.nativeDrop()')
            self.render()
        else:
            self.pending_paths.extend(filenames)
        app.replyToOpenOrPrint_(A.NSApplicationDelegateReplySuccess)


def main():
    global CONTROLLER
    if sys.platform != 'darwin' or platform.machine() != 'arm64':
        raise RuntimeError('Aquesta edició necessita un Mac amb Apple Silicon.')
    print('AudioMp3 4.5: STARTING', flush=True)
    app = A.NSApplication.sharedApplication()
    CONTROLLER = Controller.alloc().init()
    app.setDelegate_(CONTROLLER)
    CONTROLLER.setup()
    app.run()


if __name__ == '__main__':
    main()
