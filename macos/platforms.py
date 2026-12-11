"""Trusted platform routing for the single link field (no network requests)."""
from urllib.parse import urlsplit

HOSTS = (
    ('youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be'),
    ('x.com', 'twitter.com', 'mobile.twitter.com', 'm.twitter.com'),
    ('instagram.com', 'm.instagram.com'),
    ('open.spotify.com',),
    ('tiktok.com', 'm.tiktok.com', 'vm.tiktok.com', 'vt.tiktok.com'),
)


def platform_index(url):
    try:
        parsed = urlsplit(url.strip())
        if (parsed.scheme != 'https' or parsed.username or parsed.password
                or parsed.port not in (None, 443)):
            return None
        host = (parsed.hostname or '').lower().removeprefix('www.')
        return next((i for i, hosts in enumerate(HOSTS) if host in hosts), None)
    except (ValueError, AttributeError):
        return None
