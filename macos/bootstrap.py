"""Explicit UTF-8 for GUI and background processes, independent of Finder locale."""
import sys


def configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='backslashreplace')
