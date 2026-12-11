"""Pure helpers shared by the native WebKit reader and its background worker."""
from urllib.parse import urlsplit


def instagram_url(value):
    try:
        p = urlsplit(str(value))
        host = (p.hostname or '').lower()
        return p.scheme == 'https' and not p.username and not p.password and p.port in (None, 443) and (host == 'instagram.com' or host.endswith('.instagram.com'))
    except ValueError:
        return False


def story_identity(url):
    if not instagram_url(url):
        raise ValueError('Enganxa un enllaç directe d’una història d’Instagram.')
    parts = urlsplit(url).path.strip('/').split('/')
    if len(parts) < 2 or parts[0] != 'stories' or not parts[1]:
        raise ValueError('Enganxa un enllaç directe d’una història d’Instagram.')
    return parts[1], parts[2] if len(parts) > 2 else ''


def matching_story(wanted, current):
    try:
        user, identity = story_identity(wanted)
        actual_user, actual_id = story_identity(current)
        return user.lower() == actual_user.lower() and (not identity or identity == actual_id)
    except ValueError:
        return False


def validate_media_url(value):
    p = urlsplit(str(value))
    host = (p.hostname or '').lower()
    allowed = ('cdninstagram.com', 'fbcdn.net', 'instagram.com', 'fbsbx.com')
    if p.scheme != 'https' or p.username or p.password or p.port not in (None, 443) or len(value) > 16384 or not any(host == suffix or host.endswith('.' + suffix) for suffix in allowed):
        raise ValueError('Instagram no ha proporcionat una adreça d’àudio o vídeo compatible.')
    return value
