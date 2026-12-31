"""macOS Cocoa shell with a bundled local WebKit interface. No local web server."""
from __future__ import annotations
import json
import os
from pathlib import Path
import platform
import plistlib
import sys
import threading
import traceback
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from bootstrap import configure_stdio
configure_stdio()
sys.path.insert(0, str(ROOT / 'network'))
os.umask(0o077)

import objc
from Foundation import NSObject, NSURL, NSTimer, NSMakeRect, NSProcessInfo, NSURLQuarantinePropertiesKey
import AppKit as A
import WebKit as W
from app_settings import Settings
import release_asset
from updater import APP_SUPPORT
from core import Row, LocalFiles, QualityProbe, SaveFolder, parse_row_index
from platforms import media_url, platform_index
from session_state import connected as session_connected

CONTROLLER = None
UPDATES = APP_SUPPORT / 'Updates'


def installer_url(path, source):
    """Keep normal macOS download protections on the verified disk image."""
    file_url = NSURL.fileURLWithPath_(str(path))
    ok, _ = file_url.setResourceValue_forKey_error_(
        {'LSQuarantineType': 'LSQuarantineTypeWebDownload',
         'LSQuarantineDataURL': NSURL.URLWithString_(source)},
        NSURLQuarantinePropertiesKey, None)
    if not ok:
        raise OSError('Could not set the download origin')
    return file_url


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
        self.save_folder = SaveFolder()
        from youtube_check import Check
        self.youtube = Check(ROOT)
        self.rows = [Row(ROOT, i) for i in range(5)]
        self.probe = QualityProbe(ROOT)
        self.instagram = None
        self.ready = False
        self.opened_at = time.monotonic()
        self.startup_prompted = False
        self.last_state = ''
        self.pending_paths = []
        self.pending_prepare = None
        self.update_checking = False
        self.pending_update_dialog = None
        self.next_update_check = self.opened_at + 8.0
        self.update_transfer = False
        self.update_result = None
        self.update_percent = self.shown_percent = 0
        release_asset.cleanup(UPDATES)
        self.app_version, self.github_repo = self._read_bundle_meta()
        self.settings = Settings(
            self.app_version,
            lambda url: A.NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(url)),
            offer_update=self.offer_update,
        )
        self.app = A.NSApplication.sharedApplication()
        self.app.setActivationPolicy_(A.NSApplicationActivationPolicyRegular)
        NSProcessInfo.processInfo().setProcessName_('El Baixador')
        self.app.setApplicationIconImage_(A.NSImage.alloc().initWithContentsOfFile_(str(ROOT / 'ui/assets/app.png')))
        menu = A.NSMenu.alloc().init()
        app_item = A.NSMenuItem.alloc().init()
        menu.addItem_(app_item)
        app_menu = A.NSMenu.alloc().initWithTitle_('El Baixador')
        app_menu.addItemWithTitle_action_keyEquivalent_('Quant a El Baixador', 'showAbout:', '')
        app_menu.addItemWithTitle_action_keyEquivalent_('Prova YouTube…', 'checkYouTube:', '')
        app_menu.addItemWithTitle_action_keyEquivalent_('Comprova actualitzacions…', 'checkUpdates:', '')
        app_menu.addItemWithTitle_action_keyEquivalent_('Mostra la finestra', 'showMainWindow:', '0')
        app_menu.addItem_(A.NSMenuItem.separatorItem())
        app_menu.addItemWithTitle_action_keyEquivalent_('Surt d’El Baixador', 'terminate:', 'q')
        app_item.setSubmenu_(app_menu)
        edit_item = A.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_('Edita', None, '')
        edit_menu = A.NSMenu.alloc().initWithTitle_('Edita')
        for title, action, key in [('Desfés','undo:','z'),('Retalla','cut:','x'),('Copia','copy:','c'),('Enganxa','paste:','v'),('Selecciona-ho tot','selectAll:','a')]:
            edit_menu.addItemWithTitle_action_keyEquivalent_(title, action, key)
        edit_item.setSubmenu_(edit_menu)
        menu.addItem_(edit_item)
        self.app.setMainMenu_(menu)
        style = A.NSWindowStyleMaskTitled | A.NSWindowStyleMaskClosable | A.NSWindowStyleMaskMiniaturizable | A.NSWindowStyleMaskResizable
        self.window = A.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(NSMakeRect(0, 0, 760, 680), style, A.NSBackingStoreBuffered, False)
        self.window.setTitle_('El Baixador')
        self.window.setMinSize_((700, 640))
        self.window.setReleasedWhenClosed_(False)
        configuration = W.WKWebViewConfiguration.alloc().init()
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
        self.window_check_at = None
        self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(.15, self, 'tick:', None, True)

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

    @objc.python_method
    def _read_bundle_meta(self):
        version, repo = '', 'andiefs23/audio-a-mp3'
        for plist_path in (ROOT.parent / 'Info.plist', ROOT / 'Info.plist'):
            if plist_path.is_file():
                try:
                    info = plistlib.loads(plist_path.read_bytes())
                    version = str(info.get('CFBundleShortVersionString') or version)
                    repo = str(info.get('ElBaixadorGitHubRepo') or repo)
                    break
                except Exception:
                    pass
        return version, repo

    def showAbout_(self, sender):
        from updater import installed_engine_versions
        eng = installed_engine_versions()
        try:
            revision = (ROOT / 'BUILD.txt').read_text(encoding='ascii').strip()[:12]
        except OSError:
            revision = ''
        self.alert(
            'El Baixador (Apple Silicon)',
            f'Versió {self.app_version}' + (f' ({revision})' if revision else '') + f'\nMotor yt-dlp {eng.get("yt-dlp", "?")} ({eng.get("source", "integrat")})',
        )

    def checkUpdates_(self, sender):
        self.start_update_check(silent=False)

    def checkYouTube_(self, sender):
        from youtube_check import PROMPT, MESSAGES
        if self.youtube.busy:
            job = self.youtube.job
            if (self.alert('Vols aturar la prova de YouTube?', '', ('Continua', 'Atura')) == A.NSAlertSecondButtonReturn
                    and self.youtube.job is job):
                self.youtube.cancel()
            return
        if self.alert('Vols provar YouTube?', PROMPT, ('Prova', 'Cancel·la')) == A.NSAlertFirstButtonReturn:
            try:
                self.youtube.start()
            except OSError:
                self.alert('Prova de YouTube', MESSAGES['storage'])

    @objc.python_method
    def start_update_check(self, silent=False):
        if self.update_checking or self.update_transfer:
            if not silent:
                self.alert('Comprovant actualitzacions', 'Ja hi ha una comprovació d’actualitzacions en curs.')
            return
        self.update_checking = True

        def _worker():
            from updater import check_updates
            try:
                self.pending_update_dialog = (silent, *check_updates(self.app_version, self.github_repo))
            finally:
                self.update_checking = False

        threading.Thread(target=_worker, daemon=True).start()

    @objc.python_method
    def offer_update(self, release):
        if self.update_transfer:
            return
        choice = self.alert(
            f'Vols descarregar El Baixador {release["version"]}?',
            f'Tens la versió {self.app_version}. Descarregarem i verificarem l’actualització. '
            'Quan s’obri el disc, tanca El Baixador i arrossega la nova versió a Aplicacions.',
            ('Descarrega', 'Més endavant'),
        )
        if choice != A.NSAlertFirstButtonReturn:
            return
        self.update_transfer = True
        self.update_percent = self.shown_percent = 0
        self.js('window.updateProgress(0)')

        def worker():
            try:
                path = release_asset.download(
                    release, self.app_version, lambda pct: setattr(self, 'update_percent', pct),
                    platform='darwin', directory=UPDATES,
                )
                self.update_result = (path, release['url'])
            except Exception:
                self.update_result = (None, None)
        threading.Thread(target=worker, daemon=True).start()

    @objc.python_method
    def poll_update_transfer(self):
        if self.update_result is None:
            if self.update_percent != self.shown_percent:
                self.shown_percent = self.update_percent
                self.js(f'window.updateProgress({self.shown_percent})')
            return
        path, url = self.update_result
        self.update_result = None
        self.update_transfer = False
        self.js('window.updateProgress(null)')
        try:
            if path and A.NSWorkspace.sharedWorkspace().openURL_(installer_url(path, url)):
                return
        except Exception:
            pass
        self.alert('No s’ha pogut obrir l’actualització.',
                   'Torna-ho a provar des de «Comprova actualitzacions». La versió actual continua instal·lada.')

    @objc.python_method
    def present_update_dialog(self, result):
        silent, eng_res, eng_err, app_res, app_err = result
        if app_res and app_res.get('available'):
            self.offer_update(app_res)
            return
        if silent:
            return
        if app_err:
            self.alert('No s’ha pogut comprovar la versió de l’app.', 'Torna-ho a provar més tard.')
            return
        if eng_res and eng_res.get('updated'):
            self.alert(
                'Motor de descàrregues actualitzat',
                f'S’ha actualitzat a yt-dlp {eng_res.get("yt-dlp")} i yt-dlp-ejs {eng_res.get("yt-dlp-ejs")}. L’app està al dia (versió {self.app_version}).',
            )
        elif eng_res is not None:
            self.alert(
                'El Baixador està al dia',
                f'Tens l’última versió de l’app ({self.app_version}) i del motor de descàrregues (yt-dlp {eng_res.get("yt-dlp")}).',
            )
        else:
            detail = eng_err or app_err or 'Comprova la connexió a Internet i torna-ho a provar.'
            self.alert('No s’han pogut comprovar les actualitzacions', detail)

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
    def reveal(self, path):
        if path and Path(path).is_file():
            A.NSWorkspace.sharedWorkspace().activateFileViewerSelectingURLs_([NSURL.fileURLWithPath_(path)])

    @objc.python_method
    def handle(self, payload):
        if self.settings.handle(payload):
            return
        action = payload.get('action')
        if action == 'ready':
            print('AudioMp3 4.9.0: UI_READY', flush=True)
            self._window_status('READY')
            self.window_check_at = time.monotonic() + 2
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
            if self.files.busy == (payload.get('stop') is True):
                self.files.cancel() if self.files.busy else self.files.start()
        elif action == 'fileDetails':
            self.alert('Detall de l’operació', self.files.error)
        elif action == 'reveal':
            self.reveal(self.files.output)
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
                if any(r.busy for r in self.rows):
                    return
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
                    row.invalidate(payload)
                self.render()
                return
            index = parse_row_index(payload.get('row'), len(self.rows))
            if index is None:
                return
            row = self.rows[index]
            if action == 'prepare':
                if any(other.busy for other in self.rows if other is not row):
                    return
                if not row.begin_action(payload):
                    return
                if row.busy:
                    if self.pending_prepare and self.pending_prepare[0] == index:
                        self.pending_prepare = None
                        self.probe.cancel()
                        row.native_pending = False
                        row.progress = None
                        row.message = 'Operació aturada.'
                    elif row.native_pending and self.instagram is not None:
                        self.instagram.cancel()
                    else:
                        row.cancel()
                else:
                    url = str(payload.get('url', '')).strip()
                    try:
                        self.probe.validate_request(index, url, retry_probe=payload.get('retryProbe') is True)
                    except ValueError as error:
                        row.message = str(error)
                        row.error = str(error)
                    else:
                        media_format = 'mp4' if payload.get('format') == 'mp4' and index != 3 else 'mp3'
                        quality = str(payload.get('quality') or 'best')
                        row.auth_needed = False
                        row.retry_url = url
                        row.media_format = media_format
                        row.quality = quality
                        if self.probe.loading and self.probe.url == url:
                            # Reuse the in-flight probe instead of discarding its work!
                            self.pending_prepare = (index, url, media_format, quality)
                            row.native_pending = True
                            row.message = 'Connectant…'
                            row.progress = dict(percent=8, stage='Connectant…', detail='', indeterminate=True)
                        else:
                            if self.probe.loading:
                                self.probe.cancel()
                            self.start_prepare(index, url, media_format, quality)
            elif action == 'download' and row.ready and not row.busy and row.matches_choice(payload):
                ready = row.ready
                is_video = Path(row.ready).suffix.lower() == '.mp4'
                panel = A.NSSavePanel.savePanel()
                panel.setTitle_('Desa el vídeo' if is_video else 'Desa l’àudio')
                panel.setNameFieldStringValue_(Path(row.ready).name)
                panel.setAllowedFileTypes_(['mp4'] if is_video else ['mp3'])
                panel.setCanCreateDirectories_(True)
                panel.setDirectoryURL_(NSURL.fileURLWithPath_(str(self.save_folder.current())))
                if (panel.runModal() == A.NSModalResponseOK and not row.busy
                        and row.ready == ready and row.matches_choice(payload)):
                    row.start('save', ready, str(panel.URL().path()))
            elif action == 'details' and row.matches_choice(payload):
                self.alert('Detall de l’operació', row.error)
        self.render()

    @objc.python_method
    def start_prepare(self, index, url, media_format='mp3', quality='best'):
        from urllib.parse import urlsplit
        if index == 2 and urlsplit(url).path.startswith('/stories/'):
            self.rows[index].media_format = media_format
            self.rows[index].quality = quality
            self.instagram_service().story(media_url(url))
        else:
            self.probe.start_media(self.rows[index], url, media_format, quality)

    def tick_(self, timer):
        try:
            self.poll_jobs()
        except Exception:
            # Never propagate Python exceptions through the AppKit timer ABI.
            traceback.print_exc()

    @objc.python_method
    def poll_jobs(self):
        if self.youtube.busy and self.app.modalWindow() is None:
            result = self.youtube.poll()
            if result is not None:
                from youtube_check import report
                try:
                    build = (ROOT / 'BUILD.txt').read_text(encoding='ascii').strip()[:12]
                except OSError:
                    build = self.app_version
                self.alert(*report(result, build))
        if self.window_check_at is not None and time.monotonic() >= self.window_check_at:
            self.window_check_at = None
            self._window_status('TICK')
        if self.ready:
            self.settings.flush(self.js)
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
        if self.update_transfer:
            self.poll_update_transfer()
        if self.pending_update_dialog is not None and not self.update_transfer:
            dialog = self.pending_update_dialog
            self.pending_update_dialog = None
            self.present_update_dialog(dialog)
        if self.ready and time.monotonic() >= self.next_update_check:
            self.next_update_check = time.monotonic() + 3600
            from updater import should_auto_check
            if should_auto_check():
                self.start_update_check(silent=True)
        active = (
            self.files.busy
            or self.probe.loading
            or self.pending_prepare is not None
            or self.instagram is not None
            or any(row.busy for row in self.rows)
        )
        if not active:
            return
        self.probe.tick()
        if self.pending_prepare and not self.probe.loading:
            p_index, p_url, p_fmt, p_qual = self.pending_prepare
            self.pending_prepare = None
            if self.probe.finish_wait(self.rows[p_index], p_url):
                self.start_prepare(p_index, p_url, p_fmt, p_qual)
        if self.files.tick():
            self.reveal(self.files.output)
        for row in self.rows:
            event = self.probe.tick_row(row)
            if event and event[0] == 'saved':
                self.save_folder.remember(event[1])
                self.reveal(event[1])
            elif event and event[0] == 'auth' and event[1]:
                self.start_prepare(row.number, event[1], row.media_format, row.quality)
        self.render()

    @objc.python_method
    def _window_status(self, event):
        w = self.window
        print(f"AudioMp3 WINDOW {time.strftime('%H:%M:%S')} {event} "
              f"visible={int(w.isVisible())} mini={int(w.isMiniaturized())} "
              f"hidden={int(self.app.isHidden())} active={int(self.app.isActive())} "
              f"key={int(w.isKeyWindow())} space={int(w.isOnActiveSpace())}", flush=True)

    @objc.python_method
    def _show_window(self, event, recenter=False):
        if self.app.modalWindow() is not None:
            self.app.modalWindow().makeKeyAndOrderFront_(None)
            return
        w = self.window
        if self.app.isHidden():
            self.app.unhide_(None)
        if w.isMiniaturized():
            w.deminiaturize_(None)
        if recenter or w.screen() is None:
            w.center()
        w.makeKeyAndOrderFront_(None)
        if hasattr(self.app, 'activate'):
            self.app.activate()
        else:
            self.app.activateIgnoringOtherApps_(True)
        self._window_status(event)
        self.window_check_at = time.monotonic() + 2

    def applicationDidFinishLaunching_(self, notification):
        self._show_window('LAUNCH')

    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
        self._show_window('DOCK')
        return False

    def showMainWindow_(self, sender):
        self._show_window('MENU', recenter=True)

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
        self.youtube.cancel()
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
    print('AudioMp3 4.9.0: STARTING', flush=True)
    app = A.NSApplication.sharedApplication()
    CONTROLLER = Controller.alloc().init()
    app.setDelegate_(CONTROLLER)
    CONTROLLER.setup()
    app.run()


if __name__ == '__main__':
    main()
