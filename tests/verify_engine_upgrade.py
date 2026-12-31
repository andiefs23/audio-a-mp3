"""Verify the download engine with offline fixtures and the installed modules."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def package_files(ytdlp='2098.10.02', ejs='0.8.1', *, required='0.8.0'):
    return {
        'yt-dlp': {'yt_dlp/__init__.py': 'from . import version\nclass YoutubeDL: pass\n',
                   'yt_dlp/version.py': f'__version__ = {ytdlp!r}\n',
                   'yt_dlp/extractor/youtube/jsc/_builtin/vendor/__init__.py': f'VERSION = {required!r}\n'},
        'yt-dlp-ejs': {
            'yt_dlp_ejs/__init__.py': f'version = {ejs!r}\n',
            'yt_dlp_ejs/yt/solver/__init__.py': (
                'from pathlib import Path\n'
                'def core(): return Path(__file__).with_name("core.min.js").read_text()\n'
                'def lib(): return Path(__file__).with_name("lib.min.js").read_text()\n'),
            'yt_dlp_ejs/yt/solver/core.min.js': '/* sample core */',
            'yt_dlp_ejs/yt/solver/lib.min.js': '/* sample library */',
        },
    }


def exercise_engine(command):
    def run(folder, expected):
        p = subprocess.run([*command, str(folder)], capture_output=True, timeout=30)
        if p.returncode != expected:
            raise AssertionError(f'Engine checker returned {p.returncode}, expected {expected}')
    with tempfile.TemporaryDirectory(prefix='check-motor-') as tmp:
        folder = Path(tmp) / 'Motor de prova à 1'
        folder.mkdir()
        (folder / 'manifest.json').write_text(
            json.dumps({'yt-dlp': '2098.10.2', 'yt-dlp-ejs': '0.8.1'}), encoding='utf-8')
        # If either import falls through to the embedded engine these checks must fail.
        run(folder, 1)
        for package, files in package_files().items():
            for name, body in files.items():
                dest = folder / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(body, encoding='utf-8')
            run(folder, 1 if package == 'yt-dlp' else 0)
        (folder / 'manifest.json').write_text(
            json.dumps({'yt-dlp': '2098.10.2', 'yt-dlp-ejs': '0.8.2'}), encoding='utf-8')
        run(folder, 1)
    print('[engine] Both staged versions verified, empty, missing and mismatched engines rejected')


def exercise_installed_engine(command, worker=None):
    """Run the actual installed binary with the CI's pinned engine modules."""
    import yt_dlp
    import yt_dlp_ejs
    expected = {'yt-dlp': yt_dlp.version.__version__, 'yt-dlp-ejs': yt_dlp_ejs.version}
    with tempfile.TemporaryDirectory(prefix='actualització motor ') as tmp:
        folder = Path(tmp) / 'engine'
        folder.mkdir()
        manifest = folder / 'manifest.json'
        manifest.write_text(json.dumps(expected), encoding='utf-8')
        def verify(want):
            result = subprocess.run([*command, str(folder)], capture_output=True, timeout=30)
            assert result.returncode == want, (result.returncode, want)
        verify(1)
        for module in (yt_dlp, yt_dlp_ejs):
            shutil.copytree(Path(module.__file__).parent, folder / module.__name__,
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            if module is yt_dlp:
                verify(1)
        verify(0)
        for name in ('core.min.js', 'lib.min.js'):
            resource = folder / 'yt_dlp_ejs' / 'yt' / 'solver' / name
            data = resource.read_bytes()
            resource.unlink()
            verify(1)
            resource.write_bytes(data)
        manifest.write_text(json.dumps(dict(expected, **{'yt-dlp-ejs': '0.0.0'})), encoding='utf-8')
        verify(1)
        if worker:
            # Only the child sees this empty profile. Exercise a fresh worker
            # with a valid engine, then ensure a damaged copy is put aside.
            target = Path(tmp) / Path(worker[0]).stem / 'engine'
            target.parent.mkdir()
            manifest.write_text(json.dumps(expected), encoding='utf-8')
            folder.rename(target)
            for damaged in (False, True):
                if damaged:
                    (target / 'yt_dlp_ejs/yt/solver/core.min.js').unlink()
                run = subprocess.run([*worker, '--help'], capture_output=True, timeout=30,
                                     env=dict(os.environ, LOCALAPPDATA=tmp))
                assert run.returncode == 0, run.returncode
                assert target.is_dir() != damaged
                assert target.with_name('engine.broken').is_dir() == damaged
            print('[engine] Installed worker quarantined the damaged EJS copy inside a disposable profile')
    print('[engine] Installed program loaded a complete staged pair, rejected empty, partial and mismatched versions')
