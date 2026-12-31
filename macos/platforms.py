"""Trusted platform routing for the single link field (no network requests)."""
from urllib.parse import parse_qs, unquote_plus, urlsplit
import re

HOSTS = (
    ('youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be'),
    ('x.com', 'twitter.com', 'mobile.twitter.com', 'm.twitter.com', 'mobile.x.com', 'm.x.com'),
    ('instagram.com', 'm.instagram.com'),
    ('open.spotify.com',),
    ('tiktok.com', 'm.tiktok.com', 'vm.tiktok.com', 'vt.tiktok.com'),
)


def platform_index(url):
    try:
        if not isinstance(url, str) or len(url) > 4096 or re.search(r'[\\\x00-\x1f\x7f]', url):
            return None
        if re.search(r'\s|https?://.*https?://', url.strip(), re.IGNORECASE):
            return None
        parsed = urlsplit(url.strip())
        if parsed.scheme != 'https' or not re.fullmatch(r'[A-Za-z0-9.-]+(?::443)?', parsed.netloc):
            return None
        host = (parsed.hostname or '').lower().removeprefix('www.')
        if parsed.hostname != host and host.count('.') > 1:
            return None
        return next((i for i, hosts in enumerate(HOSTS) if host in hosts), None)
    except (ValueError, AttributeError):
        return None


class MediaLinkError(ValueError):
    """Keep the useful action visible even if the worker handles the URL directly."""

    @property
    def user_message(self):
        return str(self)


def _youtube_id(parsed):
    values = parse_qs(parsed.query, keep_blank_values=True).get('v', [])
    if (parsed.hostname or '').removeprefix('www.') == 'youtu.be':
        match = re.fullmatch(r'/([A-Za-z0-9_-]{11})/?', parsed.path)
    elif parsed.path in ('/watch', '/watch/'):
        match = re.fullmatch(r'([A-Za-z0-9_-]{11})', values[0]) if len(values) == 1 else None
    else:
        match = re.fullmatch(r'/(?:shorts|live|embed)/([A-Za-z0-9_-]{11})/?', parsed.path)
    if not match or match[1] == 'videoseries' or (values and values != [match[1]]):
        raise MediaLinkError('Copia l’enllaç d’un vídeo de YouTube.')
    return match[1]


def probe_key(url):
    # The cache contains full public videos, never a playlist, a shared timestamp or a login.
    if platform_index(url) != 0:
        raise MediaLinkError('Copia l’enllaç d’un vídeo de YouTube.')
    return 'https://youtu.be/' + _youtube_id(urlsplit(url.strip()))


def instagram_item(parsed):
    indices = parse_qs(parsed.query, keep_blank_values=True).get('img_index', [])
    if not indices:
        return '1'
    if len(indices) != 1 or not re.fullmatch(r'[1-9][0-9]?', indices[0]):
        raise MediaLinkError('Copia de nou l’enllaç del vídeo d’Instagram.')
    return indices[0]


def media_url(url: str) -> str:
    """Map equivalent public page paths to their extractor. Never infer a different clip."""
    index = platform_index(url)
    if index not in (0, 1, 2, 4):
        raise MediaLinkError('Enganxa un enllaç HTTPS d’una plataforma compatible.')
    parsed = urlsplit(url.strip())
    host, path = parsed.hostname, parsed.path
    # Keep useful selectors (e.g. t, img_index) without forwarding sharing identifiers.
    tracking = {'utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term'}
    if index == 0:
        code = _youtube_id(parsed)
        host, path = 'www.youtube.com', '/watch'
        tracking.update(('si', 'feature', 'list', 'index', 'v'))
    elif index == 1:
        match = re.fullmatch(r'/(?:(?P<user>i/web|[A-Za-z0-9_]+)/status(?:es)?|statuses)/'
                             r'(?P<id>[0-9]+)(?P<part>/(?:video|photo)/[1-9][0-9]*)?/?', path)
        if not match:
            raise MediaLinkError('Copia l’enllaç d’una publicació d’X.')
        prefix = f'/{match["user"]}/status' if match['user'] else '/statuses'
        path = f'{prefix}/{match["id"]}{match["part"] or ""}'
        tracking.update(('s', 't'))
    elif index == 2:
        if path.startswith('/share/'):
            # These tokens are not post shortcodes.
            raise MediaLinkError('Obre la publicació d’Instagram i copia l’enllaç amb /p/ o /reel/.')
        post = re.fullmatch(r'/(?:[A-Za-z0-9_.]+/)?(?:p|reels?|tv)/[A-Za-z0-9_-]+/?', path)
        story = re.fullmatch(r'/stories/[A-Za-z0-9_.]+(?:/[0-9]+)?/?', path)
        if (not (post or story) or re.search(r'/reels?/audio/?$', path) or path.startswith('/stories/highlights/')
                or any(part in ('.', '..') for part in path.split('/'))):
            raise MediaLinkError('Copia l’enllaç d’una publicació o història d’Instagram.')
        if post:
            instagram_item(parsed)
        host = 'www.instagram.com'
        tracking.update(('igsh', 'igshid'))
    else:
        tracking.update(('_r', '_t', 'is_from_webapp', 'sender_device', 'sender_web_id'))
        if host in ('vm.tiktok.com', 'vt.tiktok.com'):
            valid = re.fullmatch(r'/[A-Za-z0-9_][A-Za-z0-9_-]*/?', path)
        else:
            host = 'www.tiktok.com'
            if re.fullmatch(r'/@[\w.-]+/photo/[0-9]+/?', path):
                raise MediaLinkError('La publicació és de fotos. Tria un vídeo de TikTok.')
            legacy = re.fullmatch(r'/(?:v/([0-9]+)(?:\.html)?|video/([0-9]+))/?', path)
            if legacy:
                path = '/share/video/' + (legacy[1] or legacy[2])
            valid = re.fullmatch(r'/(?:(?:@[\w.-]+/video|share/video|embed)/[0-9]+|t/[A-Za-z0-9_][A-Za-z0-9_-]*)/?', path)
        if not valid:
            raise MediaLinkError('Copia l’enllaç d’un vídeo de TikTok.')
    # Preserve values verbatim, including escaped characters and duplicate non-tracking keys.
    query = [pair for pair in parsed.query.split('&') if pair
             and unquote_plus(pair.split('=', 1)[0]) not in tracking]
    if index == 0:
        query.insert(0, 'v=' + code)
    return parsed._replace(netloc=host, path=path, query='&'.join(query)).geturl()


def instagram_share(url):
    if platform_index(url) != 2:
        return None
    path = urlsplit(url.strip()).path
    if re.fullmatch(r'/share/(?:(?:reel|p)/)?[A-Za-z0-9_-]{6,128}/?', path):
        return 'https://www.instagram.com' + path
    return None
