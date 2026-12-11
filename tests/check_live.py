"""Opt-in live smoke checks. No browser sessions or credentials are loaded."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
URLS = {
    'YouTube': 'https://www.youtube.com/watch?v=YE7VzlLtp-4',
    'X-Twitter': 'https://twitter.com/starwars/status/665052190608723968',
    'Instagram': 'https://www.instagram.com/reel/Chunk8-jurw/',
    'Spotify': 'https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT',
}

def check(pair):
    name, url = pair
    started = time.monotonic()
    try:
        result = subprocess.run([sys.executable, __file__, name], capture_output=True, text=True, timeout=100, cwd=ROOT)
        return {'platform': name, 'url': url, 'seconds': round(time.monotonic()-started, 1), 'exit_code': result.returncode, 'result': result.stdout.strip(), 'diagnostic': result.stderr[-2500:]}
    except subprocess.TimeoutExpired:
        return {'platform': name, 'url': url, 'seconds': 100, 'result': 'TIMEOUT'}

if len(sys.argv) > 1:
    import tempfile
    from unittest.mock import patch
    sys.path[:0] = [str(ROOT / 'macos'), str(ROOT / 'macos/network')]
    import Download as D
    from mutagen.mp3 import MP3
    original = D.options
    def public_options(*args, **kwargs):
        opts = original(*args, **kwargs)
        opts.update(socket_timeout=10, retries=0, fragment_retries=0, extractor_retries=0)
        return opts
    with tempfile.TemporaryDirectory(prefix='AudioMp3-public-qa-') as folder:
        work = Path(folder)
        try:
            with patch.object(D, 'instagram_session', return_value=None), patch.object(D, 'options', public_options):
                url = URLS[sys.argv[1]]
                D.validate_url(url)
                ready = D.download(url, work / 'ready', work)
                saved = D.save_prepared(ready, work / 'downloaded.mp3', work)
                audio = MP3(saved)
                print(json.dumps({'status': 'PASS', 'bytes': saved.stat().st_size, 'seconds': audio.info.length, 'channels': audio.info.channels, 'bitrate': audio.info.bitrate}))
        except Exception as error:
            print(json.dumps({'status': 'BLOCKED', 'error': str(error), 'message': getattr(error, 'user_message', D.friendly_error(str(error)))}, ensure_ascii=False))
            sys.exit(1)
else:
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(check, URLS.items()))
    output = ROOT / 'qa-output'
    output.mkdir(exist_ok=True)
    (output / 'live-results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(json.dumps(results, ensure_ascii=False, indent=2))
