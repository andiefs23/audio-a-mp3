"""Read the updater's fixed origins using Windows' normal proxy and TLS policy."""
from contextlib import closing
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.response import addinfourl


def _get(url, headers, timeout):
    # This low-level WinHTTP entry point follows no redirects and has cookies
    # disabled. No fallback to a direct client on PAC or TLS failure.
    from WindowsNetwork import get_api
    return get_api().open(url, 'GET', {**headers, 'Accept-Encoding': 'identity'}, b'', timeout)


def read_data(request, timeout, *, wheel=False):
    """Metadata and PyPI wheels must be direct responses, never a redirect."""
    url = request.full_url
    parts = urlsplit(url)
    allowed = ('files.pythonhosted.org',) if wheel else ('pypi.org', 'api.github.com')
    if parts.scheme != 'https' or parts.netloc not in allowed:
        raise ValueError('Unexpected update origin')
    headers = {k: v for k, v in request.header_items() if k.lower() in ('user-agent', 'accept')}
    limit = (64 if wheel else 16) * 1024 * 1024
    stream, reply, status = _get(url, headers, timeout)
    with closing(stream):
        if status != 200:
            raise HTTPError(url, status, 'Update request failed', reply, None)
        length = reply.get('Content-Length')
        if length is not None and not 0 < int(length) <= limit:
            raise ValueError('Unexpected update length')
        data = bytearray()
        while len(data) <= limit:
            chunk = stream.read(min(limit + 1 - len(data), 256 * 1024))
            if not chunk:
                break
            data.extend(chunk)
        if not 0 < len(data) <= limit or (length is not None and len(data) != int(length)):
            raise ValueError('Incomplete or oversized update')
    return bytes(data)


def open_installer(url, user_agent):
    """Validate every GitHub hop before requesting it. Stream the final file."""
    from release_asset import _trusted
    for _ in range(6):
        if not _trusted(url):
            raise ValueError('Unexpected installer origin')
        stream, headers, status = _get(url, {'User-Agent': user_agent}, 30)
        if status == 200:
            return addinfourl(stream, headers, url, status)
        with closing(stream):
            target = headers.get('Location')
            if status not in (301, 302, 303, 307, 308) or not target:
                raise ValueError('Unexpected installer response')
            url = urljoin(url, target)
    raise ValueError('Too many installer redirects')
