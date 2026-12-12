"""Build a local development launcher using dependencies in macos/runtime and bin.

Resources point to editable sources; this is not a distributable installer.
"""
from pathlib import Path
import plistlib
import subprocess

root = Path(__file__).resolve().parents[1]
source = root / 'macos'
app = root / 'build/Audio-MP3-Dev.app'
contents = app / 'Contents'
(contents / 'MacOS').mkdir(parents=True, exist_ok=True)
resources = contents / 'Resources'
if not resources.is_symlink():
    resources.symlink_to(source, target_is_directory=True)
info = plistlib.loads((source / 'Info.plist').read_bytes())
info['CFBundleIdentifier'] = 'cat.audiomp3.development'
info['CFBundleDisplayName'] = 'El Baixador (Desenvolupament)'
(contents / 'Info.plist').write_bytes(plistlib.dumps(info))
subprocess.run(['clang', '-arch', 'arm64', '-mmacosx-version-min=13.0',
                '-I' + str(source / 'runtime/include/python3.13'), str(source / 'Launcher.c'),
                '-o', str(contents / 'MacOS/AudioMp3')], check=True)
subprocess.run(['clang', '-dynamiclib', '-arch', 'arm64', '-mmacosx-version-min=13.0',
                '-framework', 'Foundation', '-framework', 'WebKit',
                str(source / 'NavigationBridge.c'), '-o', str(source / 'bin/NavigationBridge.dylib')], check=True)
print(app)
