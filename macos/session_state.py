"""Lightweight UI state; no crypto or browser runtime is imported at startup."""
import json
import os
from pathlib import Path
import sys

def connected():
    if sys.platform == 'win32':
        folder = Path(os.environ.get('LOCALAPPDATA') or (Path.home() / 'AppData/Local')) / 'AudioMp3'
        return (folder / 'InstagramSession.dat').is_file()
    folder = Path.home() / 'Library/Application Support/AudioMp3'
    try:
        settings = json.loads((folder / 'BrowserChoice.json').read_text(encoding='utf-8'))
        return isinstance(settings, dict) and (folder / 'InstagramSession.dat').is_file() and settings.get('browser') == 'webkit'
    except (OSError, ValueError, TypeError):
        return False
