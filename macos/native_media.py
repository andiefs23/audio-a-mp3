"""Fetch a signed Instagram media URL selected by the app-owned WebKit view."""
import json
from pathlib import Path
import urllib.request
from instagram_support import validate_media_url, instagram_url


def prepare(payload_path, output, work, media_format='mp3'):
    from Download import (
        configure_windows_network, status, validate_mp4, convert_media,
        convert_video_mp4, publish, atomic_text, normalize_media_format, ROOT,
    )
    is_video = normalize_media_format(media_format) == 'mp4'
    configure_windows_network()
    if Path(payload_path).stat().st_size > 65536:
        raise ValueError('La informació de la història és massa gran.')
    payload = json.loads(Path(payload_path).read_text(encoding='utf-8'))
    url = validate_media_url(payload['url'])
    referer = payload.get('referer', 'https://www.instagram.com/')
    if not instagram_url(referer):
        raise ValueError('No s’ha pogut identificar la història d’Instagram.')
    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, request, response, code, message, headers, new_url):
            validate_media_url(new_url)
            return super().redirect_request(request, response, code, message, headers, new_url)
    agent = str(payload.get('user_agent') or 'Mozilla/5.0 AppleWebKit/605.1.15 Safari/605.1.15').replace('\r', '').replace('\n', '')[:1000]
    request = urllib.request.Request(url, headers={'User-Agent': agent, 'Referer': referer, 'Accept-Encoding': 'identity'})
    folder = work / 'media';folder.mkdir(exist_ok=True)
    media = folder / 'instagram.mp4'
    status(work, 'Obtenint el vídeo d’Instagram…' if is_video else 'Obtenint l’àudio d’Instagram…')
    with urllib.request.build_opener(Redirect()).open(request, timeout=45) as response, media.open('wb') as target:
        validate_media_url(response.geturl())
        length = int(response.headers.get('Content-Length', '0'))
        if length > 512 * 1024 * 1024:
            raise ValueError('Aquesta història és massa gran per preparar-la.')
        received = 0
        while chunk := response.read(256 * 1024):
            received += len(chunk)
            if received > 512 * 1024 * 1024:
                raise ValueError('Aquesta història és massa gran per preparar-la.')
            target.write(chunk)
            label = 'Descarregant el vídeo…' if is_video else 'Descarregant l’àudio…'
            status(work, label + (f' {received / length:.0%}' if length else ''))
        if length and received != length:
            raise ValueError('La connexió s’ha tallat abans de rebre tota la història. Torna-ho a provar.')
    validate_mp4(media)
    ext = '.mp4' if is_video else '.mp3'
    converted = work / ('converted' + ext)
    if is_video:
        status(work, 'Preparant el vídeo MP4…')
        convert_video_mp4(media, converted, ROOT.parent / 'bin/ffmpeg')
    else:
        status(work, 'Convertint l’àudio…')
        convert_media(media, converted, ROOT.parent / 'bin/ffmpeg')
    result = publish(converted, output, payload.get('title') or 'Instagram', work, ext=ext)
    atomic_text(work / 'result.txt', 'OK\n' + str(result))
    status(work, 'Vídeo preparat. Ja el pots descarregar.' if is_video else 'Àudio preparat. Ja el pots descarregar.')
    return result
