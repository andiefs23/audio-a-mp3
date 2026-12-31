"""Short-lived YouTube format choices for one link and its private workers.

The UI never receives media URLs or headers. Accept only the extractor's
public HTTPS video and audio tracks. If they cannot be represented without
loss, let the next user action use its normal extractor instead.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from platforms import probe_key

NAME = 'youtube-formats.json'
MAX_BYTES = 512 * 1024
TTL = 150
_HEADERS = {'user-agent','accept','referer','origin','accept-language'}
_AUTH = {'authorization','proxy-authorization','cookie','cookie2','set-cookie'}
_STRINGS = ('format_id','vcodec','acodec','ext','protocol','format_note','language','dynamic_range')
_NUMBERS = ('width','height','fps','tbr','abr','vbr','filesize','filesize_approx','asr','audio_channels',
            'language_preference','preference','source_preference','quality')
_RANKING = {'preference','language_preference','source_preference','quality'}


def _public(item):
    headers = item.get('http_headers') or {}
    return (not item.get('has_drm') and not item.get('cookies') and not item.get('fragments')
            and isinstance(headers,dict) and not _AUTH.intersection(str(k).lower() for k in headers))


def _format(f, key):
    if not isinstance(f,dict) or not _public(f):
        return None
    target = f.get('url')
    if not isinstance(target,str) or len(target)>16384 or re.search(r'[\\\x00-\x20\x7f]',target):
        return None
    origin = urlsplit(target)
    direct = (f.get('protocol') == 'https' and origin.path == '/videoplayback'
              and re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)*\.googlevideo\.com(?::443)?',origin.netloc.lower()))
    manifest = (f.get('protocol') == 'm3u8_native'
                and origin.netloc.lower() in ('manifest.googlevideo.com','manifest.googlevideo.com:443')
                and origin.path.startswith('/api/manifest/hls_playlist/') and '..' not in origin.path)
    if (origin.scheme!='https' or not (direct or manifest) or origin.fragment
            or f.get('ext') not in ('webm','m4a','mp4','opus')
            or not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}',str(f.get('format_id') or ''))):
        return None
    result = {'url':target}
    for field in _STRINGS:
        value = f.get(field)
        if value is not None:
            if not isinstance(value,str) or len(value)>256:
                return None
            result[field] = value
    for field in _NUMBERS:
        value = f.get(field)
        if value is not None:
            if (type(value) not in (int,float) or not math.isfinite(value) or abs(value)>1e13
                    or (field not in _RANKING and value < 0)):
                return None
            result[field] = value
    headers = {}
    for field,value in (f.get('http_headers') or {}).items():
        if isinstance(field,str) and field.lower() in _HEADERS:
            if not isinstance(value,str) or len(value)>1024 or re.search(r'[\x00-\x1f\x7f]',value):
                return None
            if field.lower() in ('referer','origin'):
                root = re.fullmatch(r'https://(?:(?:www|m|music)\.)?youtube\.com/?',value)
                if not root and (field.lower()!='referer' or not re.fullmatch(
                        r'https://(?:(?:www|m|music)\.)?youtube\.com/watch\?v=' + re.escape(key[-11:]),value)):
                    return None
            headers[field] = value
    result['http_headers'] = headers
    return result


def selection(page, info):
    """Check the same fields again at the handoff. Never pass arbitrary keys to yt-dlp."""
    try:
        key = probe_key(page)
        if (not isinstance(info,dict) or info.get('id')!=key.rsplit('/',1)[1]
                or info.get('extractor')!='youtube' or info.get('extractor_key')!='Youtube'
                or info.get('_type','video')!='video' or 'entries' in info
                or info.get('availability') not in (None,'public')
                or info.get('is_live') or info.get('live_status') not in (None,'not_live','was_live')
                or (info.get('age_limit') or 0)>=18 or not _public(info)
                or (info.get('webpage_url') and probe_key(info['webpage_url'])!=key)):
            return None
        duration = info.get('duration')
        if type(duration) not in (int,float) or not 0 < duration <= 7*86400:
            return None
        values = info.get('formats')
        if not isinstance(values,list) or not 1<=len(values)<=256:
            return None
        formats = []
        for f in values:
            if not isinstance(f,dict):
                return None
            if f.get('vcodec')=='none' and f.get('acodec')=='none':
                continue  # storyboards
            item = _format(f,key)
            if item is None:
                # A login or unknown protocol may be the only source
                # at the requested resolution. Do not silently drop it.
                return None
            formats.append(item)
        if not formats:
            return None
        return dict(id=info['id'], extractor='youtube', extractor_key='Youtube', webpage_url=key,
                    title=str(info.get('title') or 'YouTube')[:512],duration=duration,formats=formats)
    except (ValueError,TypeError,AttributeError,OverflowError):
        return None


def read(raw, page):
    """Only an unexpired, exact match can replace a new metadata lookup."""
    try:
        if not raw or len(raw)>MAX_BYTES:
            return None
        data = json.loads(raw)
        if type(data['created']) not in (int,float) or not 0 <= time.time()-data['created'] <= TTL:
            return None
        return selection(page,data['video'])
    except (TypeError,ValueError,KeyError,OverflowError,RecursionError):
        return None


def store(work, page, info):
    """Write one optional handoff in the worker's private directory only."""
    data = selection(page,info)
    if not data:
        return
    try:
        raw = json.dumps(dict(created=time.time(),video=data)).encode('utf-8')
        if len(raw)<=MAX_BYTES:
            with (Path(work)/NAME).open('xb') as f:
                f.write(raw)
    except (OSError,ValueError,TypeError):
        pass


def from_worker(work, page):
    path = Path(work)/NAME
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size>MAX_BYTES:
            return None
        raw = path.read_bytes()
        path.unlink()
        info = read(raw,page)
        if info:
            # Drop extra fields even when a different version wrote the file.
            return json.dumps(dict(created=json.loads(raw)['created'],video=info),
                              ensure_ascii=False).encode('utf-8')
    except (OSError,ValueError,TypeError):
        pass
    return None
