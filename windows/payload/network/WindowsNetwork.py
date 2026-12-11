"""yt-dlp transport using Windows' configured networking and certificate trust.

WinHTTP automatic proxy uses existing OS/per-user settings. No public proxy,
certificate bypass, browser-cookie access, or platform-authentication bypass.
"""
from __future__ import annotations
import ctypes
import io
import os
from email.parser import Parser
import urllib.parse
import urllib.request
from yt_dlp.networking.common import Features, RequestHandler, Response, register_preference, register_rh
from yt_dlp.networking.exceptions import HTTPError, TransportError, UnsupportedRequest

DWORD = ctypes.c_uint32
BOOL = ctypes.c_int32
HANDLE = ctypes.c_void_p
LPVOID = ctypes.c_void_p
LPWSTR = ctypes.c_wchar_p
DWORDP = ctypes.POINTER(DWORD)


class IEProxyConfig(ctypes.Structure):
    _fields_ = [('auto', BOOL), ('pac', LPVOID), ('proxy', LPVOID), ('bypass', LPVOID)]


class NativeStream(io.RawIOBase):
    def __init__(self, api, handles):
        super().__init__()
        self.api, self.handles = api, list(handles)

    def readable(self):
        return True

    def read(self, size=-1):
        if self.closed or size == 0:
            return b''
        try:
            if size is None or size < 0:
                chunks = []
                while True:
                    data = self.api.read(self.handles[-1], 65536)
                    if not data:
                        return b''.join(chunks)
                    chunks.append(data)
            return self.api.read(self.handles[-1], min(size, 1048576))
        except OSError as error:
            raise TransportError(cause=error) from error

    def close(self):
        if not self.closed:
            for handle in reversed(self.handles):
                self.api.close(handle)
            self.handles.clear()
        super().close()


class WinHTTP:
    def __init__(self):
        if os.name != 'nt':
            raise OSError('WinHTTP només està disponible en Windows.')
        self.dll = ctypes.WinDLL('winhttp', use_last_error=True)
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        declarations = {
            'WinHttpOpen': (HANDLE, [LPWSTR, DWORD, LPWSTR, LPWSTR, DWORD]),
            'WinHttpConnect': (HANDLE, [HANDLE, LPWSTR, ctypes.c_uint16, DWORD]),
            'WinHttpOpenRequest': (HANDLE, [HANDLE, LPWSTR, LPWSTR, LPWSTR, LPWSTR, LPVOID, DWORD]),
            'WinHttpSetTimeouts': (BOOL, [HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]),
            'WinHttpSetOption': (BOOL, [HANDLE, DWORD, LPVOID, DWORD]),
            'WinHttpSendRequest': (BOOL, [HANDLE, LPWSTR, DWORD, LPVOID, DWORD, DWORD, ctypes.c_size_t]),
            'WinHttpReceiveResponse': (BOOL, [HANDLE, LPVOID]),
            'WinHttpQueryHeaders': (BOOL, [HANDLE, DWORD, LPWSTR, LPVOID, DWORDP, DWORDP]),
            'WinHttpReadData': (BOOL, [HANDLE, LPVOID, DWORD, DWORDP]),
            'WinHttpCloseHandle': (BOOL, [HANDLE]),
            'WinHttpGetIEProxyConfigForCurrentUser': (BOOL, [ctypes.POINTER(IEProxyConfig)]),
        }
        for name, (result, args) in declarations.items():
            fn = getattr(self.dll, name)
            fn.restype, fn.argtypes = result, args
        self.kernel.GlobalFree.restype = HANDLE
        self.kernel.GlobalFree.argtypes = [HANDLE]

    def check(self, value, operation):
        if not value:
            code = ctypes.get_last_error()
            raise OSError(code, f'{operation}: {ctypes.FormatError(code).strip()}')
        return value

    def close(self, handle):
        if handle:
            self.dll.WinHttpCloseHandle(handle)

    def read(self, handle, size):
        data = ctypes.create_string_buffer(size)
        received = DWORD()
        self.check(self.dll.WinHttpReadData(handle, data, size, ctypes.byref(received)), 'WinHttpReadData')
        return data.raw[:received.value]

    def proxy_summary(self):
        config = IEProxyConfig()
        if not self.dll.WinHttpGetIEProxyConfigForCurrentUser(ctypes.byref(config)):
            return 'WinHTTP; configuració de xarxa del sistema'
        try:
            if config.pac or config.auto:
                return 'WinHTTP; configuració automàtica de proxy de Windows'
            if config.proxy:
                return 'WinHTTP; proxy configurat a Windows'
            return 'WinHTTP; configuració de Windows sense proxy estàtic'
        finally:
            for pointer in (config.pac, config.proxy, config.bypass):
                if pointer:
                    self.kernel.GlobalFree(pointer)

    def open(self, url, method, headers, data, timeout):
        parts = urllib.parse.urlsplit(url)
        handles = []
        try:
            # 4 = WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY: system/per-user PAC,
            # proxy failover and authentication are handled by Windows itself.
            session = self.check(self.dll.WinHttpOpen('AudioWhatsAppMp3/3.2', 4, None, None, 0), 'WinHttpOpen')
            handles.append(session)
            milliseconds = max(1000, int(timeout * 1000))
            self.check(self.dll.WinHttpSetTimeouts(session, milliseconds, milliseconds, milliseconds, milliseconds), 'WinHttpSetTimeouts')
            connection = self.check(self.dll.WinHttpConnect(session, parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80), 0), 'WinHttpConnect')
            handles.append(connection)
            target = urllib.parse.urlunsplit(('', '', parts.path or '/', parts.query, ''))
            request = self.check(self.dll.WinHttpOpenRequest(connection, method, target, None, None, None, 0x00800000 if parts.scheme == 'https' else 0), 'WinHttpOpenRequest')
            handles.append(request)
            # Redirects and cookies are managed by the shared yt-dlp CookieJar.
            disable = DWORD(1 | 2)
            self.check(self.dll.WinHttpSetOption(request, 63, ctypes.byref(disable), ctypes.sizeof(disable)), 'WinHttpSetOption')
            # Download byte ranges must stay byte-for-byte identical. Never
            # override yt-dlp's explicit Accept-Encoding: identity for media.
            preserve_bytes = any(k.lower() == 'range' or (k.lower() == 'accept-encoding' and v.strip().lower() == 'identity') for k, v in headers.items())
            decompression = DWORD(3)
            decompress = False if preserve_bytes else bool(self.dll.WinHttpSetOption(request, 118, ctypes.byref(decompression), ctypes.sizeof(decompression)))
            headers = {key: value for key, value in headers.items() if key.lower() not in ('accept-encoding', 'host', 'connection', 'content-length')}
            headers['Accept-Encoding'] = 'identity' if preserve_bytes or not decompress else 'gzip, deflate'
            header_text = ''.join(f'{key}: {value}\r\n' for key, value in headers.items())
            body = ctypes.create_string_buffer(data) if data else None
            self.check(self.dll.WinHttpSendRequest(request, header_text, len(header_text), body, len(data), len(data), 0), 'WinHttpSendRequest')
            self.check(self.dll.WinHttpReceiveResponse(request, None), 'WinHttpReceiveResponse')
            status = DWORD()
            size = DWORD(ctypes.sizeof(status))
            self.check(self.dll.WinHttpQueryHeaders(request, 19 | 0x20000000, None, ctypes.byref(status), ctypes.byref(size), None), 'WinHttpQueryHeaders')
            size = DWORD()
            self.dll.WinHttpQueryHeaders(request, 22, None, None, ctypes.byref(size), None)
            buffer = ctypes.create_unicode_buffer(size.value // ctypes.sizeof(ctypes.c_wchar) + 1)
            self.check(self.dll.WinHttpQueryHeaders(request, 22, None, buffer, ctypes.byref(size), None), 'WinHttpQueryHeaders')
            raw = buffer.value
            _, _, header_block = raw.partition('\r\n')
            parsed = Parser().parsestr(header_block)
            if decompress and parsed.get('Content-Encoding', '').lower() in ('gzip', 'deflate'):
                del parsed['Content-Encoding']
                if 'Content-Length' in parsed:
                    del parsed['Content-Length']
            return NativeStream(self, handles), parsed, status.value
        except Exception:
            for handle in reversed(handles):
                self.close(handle)
            raise


_API = None

def get_api():
    global _API
    if _API is None:
        _API = WinHTTP()
    return _API


def diagnostic():
    try:
        return get_api().proxy_summary()
    except Exception:
        return 'WinHTTP; no s’ha pogut consultar la configuració'


@register_rh
class WindowsRH(RequestHandler):
    RH_NAME = 'Windows WinHTTP'
    _SUPPORTED_URL_SCHEMES = ('http', 'https')
    _SUPPORTED_PROXY_SCHEMES = ('http', 'https')
    _SUPPORTED_FEATURES = (Features.ALL_PROXY, Features.NO_PROXY)

    def _check_extensions(self, extensions):
        super()._check_extensions(extensions)
        for key in ('cookiejar', 'timeout', 'legacy_ssl', 'keep_header_casing'):
            extensions.pop(key, None)

    def _send(self, request):
        if os.name != 'nt' and _API is None:
            raise UnsupportedRequest('WinHTTP requires Windows')
        if request.data is None:
            data = b''
        elif isinstance(request.data, bytes):
            data = request.data
        elif hasattr(request.data, 'read'):
            data = request.data.read()
        else:
            data = b''.join(request.data)
        method, url = request.method, request.url
        base_headers = self._get_headers(request)
        jar = self._get_cookiejar(request)
        for _ in range(11):
            adapted = urllib.request.Request(url, data=data if data else None, headers=base_headers, method=method)
            jar.add_cookie_header(adapted)
            try:
                stream, headers, status = get_api().open(url, method, dict(adapted.header_items()), data, self._calculate_timeout(request))
            except OSError as error:
                raise TransportError(cause=error) from error
            response = Response(stream, url=url, headers=headers, status=status)
            class CookieResponse:
                def info(self):
                    return response.headers
            jar.extract_cookies(CookieResponse(), adapted)
            location = response.get_header('Location')
            if status in (301, 302, 303, 307, 308) and location:
                response.close()
                next_url = urllib.parse.urljoin(url, location)
                if urllib.parse.urlsplit(next_url).scheme not in ('http', 'https'):
                    raise TransportError('Unsupported redirect scheme')
                if url.startswith('https://') and next_url.startswith('http://'):
                    raise TransportError('Insecure redirect refused')
                if urllib.parse.urlsplit(url).netloc != urllib.parse.urlsplit(next_url).netloc:
                    base_headers = {k: v for k, v in base_headers.items() if k.lower() not in ('authorization', 'cookie', 'proxy-authorization')}
                if status == 303 and method != 'HEAD' or status in (301, 302) and method == 'POST':
                    method, data = 'GET', b''
                    base_headers = {k: v for k, v in base_headers.items() if k.lower() not in ('content-type', 'content-length')}
                url = next_url
                continue
            if status >= 400:
                raise HTTPError(response)
            return response
        raise TransportError('Too many redirects')


@register_preference(WindowsRH)
def prefer_windows(handler, request):
    return 1000 if os.name == 'nt' else -1000
