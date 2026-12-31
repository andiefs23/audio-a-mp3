"""Lightweight UI state; no crypto or browser runtime is imported at startup."""
import json
import os
from pathlib import Path
import sys

def windows_session_path():
    root = os.environ.get('LOCALAPPDATA')
    if not root:
        raise ValueError('No s’ha pogut accedir a la carpeta privada de l’usuari de Windows.')
    return Path(root) / 'AudioWhatsAppMp3' / 'InstagramSession.dat'


def connected():
    if sys.platform == 'win32':
        try:
            return windows_session_path().is_file()
        except (OSError, ValueError):
            return False
    folder = Path.home() / 'Library/Application Support/AudioMp3'
    try:
        settings = json.loads((folder / 'BrowserChoice.json').read_text(encoding='utf-8'))
        return isinstance(settings, dict) and (folder / 'InstagramSession.dat').is_file() and settings.get('browser') == 'webkit'
    except (OSError, ValueError, TypeError):
        return False
