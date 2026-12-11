"""Lightweight UI state; no crypto or browser runtime is imported at startup."""
import json
from pathlib import Path

def connected():
    folder = Path.home() / 'Library/Application Support/AudioMp3'
    try:
        settings = json.loads((folder / 'BrowserChoice.json').read_text(encoding='utf-8'))
        return isinstance(settings, dict) and (folder / 'InstagramSession.dat').is_file() and settings.get('browser') == 'webkit'
    except (OSError, ValueError, TypeError):
        return False
