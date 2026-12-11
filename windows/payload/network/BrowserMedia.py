"""Media retrieval through the isolated browser owned by this app."""
from __future__ import annotations
import base64
import json
from pathlib import Path
import time
import xml.etree.ElementTree as ET
import urllib.parse
from BrowserLogin import BrowserWindow, preferred_browser


class InstagramAccessError(ValueError):
    def __init__(self, message):
        super().__init__(message)
        self.user_message = message
        self.auth_denied = True


class BrowserReadError(ValueError):
    def __init__(self, detail):
        super().__init__(detail)
        self.user_message = 'L’app no ha pogut llegir el vídeo que mostra el navegador.'
        self.auth_denied = True


def evaluate(browser, page, expression):
    result = browser.cdp.call('Runtime.evaluate', {'expression': expression, 'awaitPromise': True, 'returnByValue': True}, session_id=page, timeout=60)
    if result.get('exceptionDetails'):
        details = result['exceptionDetails']
        description = details.get('exception', {}).get('description') or details.get('text') or 'error de lectura'
        raise BrowserReadError(str(description)[:1200])
    return result.get('result', {}).get('value')


def fetch_resource(browser, page, url: str, target: Path, credentials=False, progress=None):
    browser.cdp.call('Network.enable', session_id=page)
    tree = browser.cdp.call('Page.getFrameTree', session_id=page)
    frame = tree['frameTree']['frame']['id']
    resource = browser.cdp.call('Network.loadNetworkResource', {'frameId': frame, 'url': url, 'options': {'disableCache': True, 'includeCredentials': credentials}}, session_id=page, timeout=120).get('resource', {})
    stream = resource.get('stream')
    if not resource.get('success') or not stream or resource.get('httpStatusCode', 200) >= 400:
        raise ValueError('El navegador no ha pogut obtenir el fitxer complet del vídeo.')
    target.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    try:
        with target.open('wb') as output:
            while True:
                block = browser.cdp.call('IO.read', {'handle': stream, 'size': 262144}, session_id=page, timeout=120)
                data = block.get('data', '')
                decoded = base64.b64decode(data) if block.get('base64Encoded') else data.encode('utf-8')
                output.write(decoded)
                count += len(decoded)
                if progress:
                    progress(f'Obtenint el vídeo amb el navegador… {count // 1024} KB')
                if block.get('eof'):
                    break
                if not decoded:
                    time.sleep(.05)
    finally:
        browser.cdp.call('IO.close', {'handle': stream}, session_id=page)
    if count == 0:
        raise ValueError('El navegador ha rebut un vídeo buit.')
    headers = {key.lower(): value for key, value in resource.get('headers', {}).items()}
    length = headers.get('content-length', '')
    if str(length).isdigit() and not headers.get('content-encoding') and count != int(length):
        raise ValueError('El navegador ha rebut el vídeo incomplet. Torna-ho a provar.')
    if headers.get('content-range'):
        total = headers['content-range'].rsplit('/', 1)[-1]
        if total.isdigit() and count != int(total):
            raise ValueError('El navegador només ha rebut una part del vídeo. La xarxa no n’ha lliurat el fitxer complet.')
    return target


def public_media(url: str, target: Path, work: Path, progress):
    progress('Tornant a obtenir el vídeo amb el navegador…')
    with BrowserWindow(work, choice='auto', persistent=False, visible=False) as browser:
        page = browser.page()
        return fetch_resource(browser, page, url, target, progress=progress)


def dash_audio(manifest):
    if not isinstance(manifest, str) or len(manifest) > 1000000 or '<!DOCTYPE' in manifest.upper():
        return []
    try:
        root = ET.fromstring(manifest)
    except ET.ParseError:
        return []
    candidates = []
    for adaptation in root.iter():
        if adaptation.tag.rsplit('}', 1)[-1] != 'AdaptationSet':
            continue
        for representation in adaptation:
            if representation.tag.rsplit('}', 1)[-1] != 'Representation':
                continue
            mime = representation.get('mimeType', adaptation.get('mimeType', ''))
            codec = representation.get('codecs', adaptation.get('codecs', ''))
            if not (mime.startswith('audio/') or adaptation.get('contentType') == 'audio' or codec.startswith(('mp4a', 'opus'))):
                continue
            base = next((e.text for e in representation.iter() if e.tag.rsplit('}', 1)[-1] == 'BaseURL'), None)
            if base and base.startswith('https://'):
                candidates.append((1000000000 + int(representation.get('bandwidth', '0')), base))
    return candidates


def find_story_video(data, story_id=None):
    candidates = []
    def walk(node, inherited=None):
        if isinstance(node, dict):
            identity = str(node.get('pk') or node.get('media_id') or node.get('id') or '').split('_')[0] or inherited
            if story_id and identity and story_id in identity:
                identity = story_id
            matching = not story_id or identity == story_id
            if matching:
                variants = node.get('video_versions') or node.get('video_resources') or []
                if node.get('video_url'):
                    variants = [*variants, {'url': node['video_url']}]
                for variant in variants:
                    url = variant.get('url') or variant.get('src')
                    if url and url.startswith('https://'):
                        score = (variant.get('width') or variant.get('config_width') or 0) * (variant.get('height') or variant.get('config_height') or 0)
                        candidates.append((score, url))
                for key in ('video_dash_manifest', 'dash_manifest'):
                    if node.get(key):
                        candidates.extend(dash_audio(node[key]))
            for value in node.values():
                walk(value, identity)
        elif isinstance(node, list):
            for value in node:
                walk(value, inherited)
    walk(data)
    return max(candidates, default=(0, None), key=lambda item: item[0])[1]


def json_payloads(text):
    text = text.lstrip()
    if text.startswith('for (;;);'):
        text = text[len('for (;;);'):].lstrip()
    if text.startswith(")]}'"):
        text = text.partition('\n')[2]
    try:
        return [json.loads(text)]
    except ValueError:
        payloads = []
        for line in text.splitlines():
            try:
                payloads.append(json.loads(line))
            except ValueError:
                pass
        return payloads


def observed_story_video(browser, page, story_id, state=None, duration=.3):
    state = state if state is not None else {}
    responses, finished = state.setdefault('responses', {}), state.setdefault('finished', set())
    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        evaluate(browser, page, 'document.readyState')
        while browser.cdp.events:
            event = browser.cdp.events.popleft()
            if event.get('sessionId') != page:
                continue
            params = event.get('params', {})
            if event.get('method') == 'Network.responseReceived':
                response = params.get('response', {})
                host = urllib.parse.urlsplit(response.get('url', '')).hostname or ''
                if (host == 'instagram.com' or host.endswith('.instagram.com')) and ('json' in response.get('mimeType', '') or '/graphql' in response.get('url', '') or '/api/' in response.get('url', '')):
                    responses[params.get('requestId')] = True
            elif event.get('method') == 'Network.loadingFinished':
                finished.add(params.get('requestId'))
        for request in list(responses):
            if request not in finished:
                continue
            del responses[request]
            try:
                body = browser.cdp.call('Network.getResponseBody', {'requestId': request}, session_id=page)
                text = base64.b64decode(body['body']).decode('utf-8') if body.get('base64Encoded') else body.get('body', '')
                for payload in json_payloads(text):
                    video = find_story_video(payload, story_id)
                    if video:
                        return video
            except (ValueError, KeyError):
                pass
        time.sleep(.3)
    return None


def media_snapshot(browser, page, username, story_id):
    expression = r'''(() => {
      const user = USERNAME, target = STORY_ID;
      const parts = location.pathname.split('/').filter(Boolean);
      const matching = parts[0] === 'stories' && parts[1]?.toLowerCase() === user.toLowerCase() && (!target || !parts[2] || parts[2] === target);
      const media = [];
      for (const element of document.querySelectorAll('video,audio')) {
        const r = element.getBoundingClientRect(), style = getComputedStyle(element);
        const area = Math.max(0,Math.min(r.right,innerWidth)-Math.max(r.left,0)) * Math.max(0,Math.min(r.bottom,innerHeight)-Math.max(r.top,0));
        const playing = !element.paused && !element.ended && element.readyState >= 2;
        const shown = area > 0 && style.visibility !== 'hidden' && style.display !== 'none';
        if (!matching || (!shown && !(playing && !element.muted && element.currentTime > 0.1))) continue;
        const src = element.currentSrc || element.src || element.querySelector('source')?.src || '';
        media.push({src, area, playing, ready: element.readyState});
        if (playing && src.startsWith('https://')) element.pause();
      }
      const inline = [];
      function walk(node, depth=0) {
        if (!node || typeof node !== 'object' || depth > 60 || inline.length >= 8) return;
        if (!Array.isArray(node)) {
          const id = String(node.pk || node.media_id || node.id || '').split('_')[0];
          if (target && (id === target || id.includes(target)) && (node.video_versions || node.video_resources || node.video_url || node.video_dash_manifest || node.dash_info)) {
            inline.push({id: target, video_versions:node.video_versions, video_resources:node.video_resources, video_url:node.video_url, video_dash_manifest:node.video_dash_manifest, dash_info:node.dash_info});
          }
        }
        for (const value of Object.values(node)) walk(value,depth+1);
      }
      for (const script of document.querySelectorAll('script[type="application/json"]')) {
        const text = script.textContent || '';
        if (target && text.includes(target) && text.length < 3000000) {try {walk(JSON.parse(text));} catch {}}
      }
      media.sort((a,b) => Number(b.playing)-Number(a.playing) || b.area-a.area);
      return {url:location.href, ready:document.readyState, matching, media, inline};
    })()'''.replace('USERNAME', json.dumps(username)).replace('STORY_ID', json.dumps(story_id))
    return evaluate(browser, page, expression) or {}


def instagram_story(url: str, work: Path, progress) -> tuple[Path, str]:
    parts = urllib.parse.urlsplit(url).path.strip('/').split('/')
    if len(parts) < 2 or parts[0] != 'stories':
        raise ValueError('Enganxa l’enllaç directe de la història d’Instagram.')
    username, story_id = parts[1], parts[2] if len(parts) > 2 else None
    progress('Obrint la història amb la sessió del navegador…')
    with BrowserWindow(work, url, preferred_browser(), persistent=True, visible=True) as browser:
        page = browser.page()
        browser.cdp.call('Page.enable', session_id=page)
        browser.cdp.call('Network.enable', session_id=page)
        browser.cdp.call('Runtime.enable', session_id=page)
        browser.cdp.call('Page.navigate', {'url': url}, session_id=page)
        deadline, last_error, events = time.monotonic() + 90, '', {}
        while time.monotonic() < deadline:
            try:
                snapshot = media_snapshot(browser, page, username, story_id)
                current = urllib.parse.urlsplit(snapshot.get('url', ''))
                host = current.hostname or ''
                if host != 'instagram.com' and not host.endswith('.instagram.com'):
                    time.sleep(.4)
                    continue
                if current.path.startswith(('/accounts/login', '/challenge')):
                    raise InstagramAccessError('Instagram necessita que completis l’accés a la finestra del navegador abans d’obtenir aquesta història.')
                selected = next((v['src'] for v in snapshot.get('media', []) if v.get('ready', 0) >= 1 and v.get('src', '').startswith('https://')), None)
                selected = selected or find_story_video(snapshot.get('inline'), story_id)
                if not selected and story_id:
                    selected = observed_story_video(browser, page, story_id, events)
                if selected:
                    progress('Vídeo de la història localitzat. Preparant l’àudio…')
                    target = work / 'media' / 'story.mp4'
                    fetch_resource(browser, page, selected, target, credentials=True, progress=progress)
                    return target, f'Instagram - {username}' + (f' - {story_id}' if story_id else '')
                progress('Esperant el vídeo. Si Instagram ho demana, prem «Veure història» al navegador.')
            except InstagramAccessError:
                raise
            except ValueError as error:
                last_error = str(error)[:800]
            time.sleep(.5)
        detail = 'No s’ha pogut localitzar el vídeo de la història que mostra el navegador.'
        if last_error:
            raise BrowserReadError(detail + ' Últim detall: ' + last_error)
        raise InstagramAccessError(detail + ' Comprova que estigui oberta la història indicada.')
