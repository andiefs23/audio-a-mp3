"""Pin the pre-signing tools and check every bundled Mach-O against the app's macOS target."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import plistlib
import posixpath
import re
import subprocess

TOOLS = {'qjs': 'qjs-arm64-macos13-before-codesign', 'ffmpeg': 'ffmpeg-arm64-before-codesign'}
MACH_O = {bytes.fromhex(value) for value in (
    'feedface', 'feedfacf', 'cefaedfe', 'cffaedfe', 'cafebabe', 'cafebabf', 'bebafeca', 'bfbafeca',
)}


def verify_download(path: Path, expected_digest: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Expected a regular file: {path.name}')
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    if digest.hexdigest() != expected_digest:
        raise ValueError(f'Unexpected SHA-256 for {path.name}. Check the pinned version and rebuild the Mac dependencies.')


def require_inputs(source: Path) -> None:
    data = json.loads((source / 'licenses/DEPENDENCIES.json').read_text(encoding='utf-8'))
    for binary, key in TOOLS.items():
        verify_download(source / 'bin' / binary, data['sha256'][key])
    verify_download(source / 'licenses/QuickJS-ng-MIT.txt', data['sha256']['quickjs-license'])
    qjs = json.loads((source / 'licenses/QuickJS-ng-build.json').read_text(encoding='utf-8'))
    if qjs['sha256'] != data['sha256'][TOOLS['qjs']] or qjs['minimum_system'] != '13.0':
        raise ValueError('QuickJS metadata does not match the pinned tool')


def version(value: str) -> tuple[int, int, int]:
    if not re.fullmatch(r'\d+(?:\.\d+){0,2}', value):
        raise ValueError(f'Invalid macOS deployment target: {value!r}')
    major, minor, patch = (value.split('.') + ['0', '0'])[:3]
    return int(major), int(minor), int(patch)


def _bundle_path(value: str, current: str, executable: str) -> str:
    """Resolve an install name lexically inside Contents. No host paths or searches."""
    token, _, suffix = value.partition('/')
    if token == '@loader_path':
        parent = posixpath.dirname(current)
    elif token == '@executable_path':
        parent = posixpath.dirname(executable)
    else:
        raise ValueError(f'Path outside bundle in {current}: {value}')
    result = posixpath.normpath(posixpath.join(parent, suffix))
    if result == '..' or result.startswith(('../', '/')) or '@' in result:
        raise ValueError(f'Path outside bundle in {current}: {value}')
    return result


def _check_links(names: set[str], paths: dict[str, list[str]], dependencies: list[tuple[str, str]]) -> None:
    def main_object(current):
        # Python loads its own extensions. Their run paths can inherit
        # python3.13's, but never those of another program inside the app.
        if current.startswith('Resources/runtime/lib/'):
            return 'Resources/runtime/bin/python3.13'
        return current

    def system(value):
        return '..' not in value.split('/') and value.startswith(('/usr/lib/', '/System/Library/'))

    roots = {}
    for current, raw in paths.items():
        roots[current] = [_bundle_path(path, current, main_object(current)) for path in raw]
    for current, dep in dependencies:
        if system(dep):
            continue
        executable = main_object(current)
        if dep.startswith('@rpath/'):
            tail = dep.removeprefix('@rpath/')
            if tail.startswith('/') or '..' in tail.split('/') or '@' in tail:
                raise ValueError(f'Path outside bundle in {current}: {dep}')
            candidates = {posixpath.normpath(posixpath.join(root, tail))
                          for source in (current, executable) for root in roots.get(source, ())}
        else:
            candidates = {_bundle_path(dep, current, executable)}
        if not candidates.intersection(names):
            raise ValueError(f'Unresolved bundled dependency in {current}: {dep}')


def check_load_commands(report: str, names: set[str], target: str) -> None:
    limit = version(target)
    current = None
    kind = ''
    seen = set()
    paths = {}
    dependencies = []
    for line in report.splitlines():
        if line.endswith(':') and not line.startswith(' '):
            current = line[:-1].removesuffix(' (architecture arm64)')
            if current not in names:
                raise ValueError(f'Unexpected Mach-O header: {current}')
            kind = ''
        elif line.strip().startswith('cmd LC_'):
            kind = line.split()[1]
        elif kind == 'LC_BUILD_VERSION' and line.strip().startswith('platform '):
            if line.split()[1].lower() not in ('1', 'macos'):
                raise ValueError(f'{current} is not built for macOS')
        elif ((kind == 'LC_BUILD_VERSION' and line.strip().startswith('minos ')) or
              (kind == 'LC_VERSION_MIN_MACOSX' and line.strip().startswith('version '))):
            minimum = line.split()[1]
            if current is None or current in seen or version(minimum) > limit:
                raise ValueError(f'{current} deployment target {minimum} is incompatible with macOS {target}')
            seen.add(current)
        elif kind == 'LC_RPATH' and line.strip().startswith('path '):
            paths.setdefault(current, []).append(line.strip()[5:].partition(' (offset')[0])
        elif ((kind.startswith('LC_LOAD_') or kind in ('LC_REEXPORT_DYLIB', 'LC_LAZY_LOAD_DYLIB'))
              and line.strip().startswith('name ')):
            dependencies.append((current, line.strip()[5:].partition(' (offset')[0]))
    _check_links(names, paths, dependencies)
    if seen != names:
        raise ValueError(f'Missing arm64 deployment targets for {sorted(names - seen)}')


def verify_bundle(app: Path) -> int:
    contents = (app / 'Contents').resolve(strict=True)
    info = plistlib.loads((contents / 'Info.plist').read_bytes())
    target = info['LSMinimumSystemVersion']
    if version(target) != (13, 0, 0):
        raise ValueError(f'Unexpected minimum system in Info.plist: {target}')
    names = set()
    for path in contents.rglob('*'):
        if path.is_symlink():
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(contents):
                raise ValueError(f'External link in bundle: {path.name}')
        elif path.is_file():
            with path.open('rb') as stream:
                if stream.read(4) in MACH_O:
                    names.add(path.relative_to(contents).as_posix())
    required = {'MacOS/' + info['CFBundleExecutable'], 'Resources/bin/NavigationBridge.dylib',
                'Resources/bin/qjs', 'Resources/bin/ffmpeg', 'Resources/runtime/bin/python3.13'}
    if not required <= names:
        raise ValueError(f'Missing required native files: {sorted(required - names)}')
    proc = subprocess.run(['/usr/bin/otool', '-arch', 'arm64', '-l', *sorted(names)], cwd=contents,
                          check=True, capture_output=True, text=True, timeout=90)
    if proc.stderr.strip():
        raise ValueError(proc.stderr[:500])
    check_load_commands(proc.stdout, names, target)

    resources = contents / 'Resources'
    deps = json.loads((resources / 'licenses/DEPENDENCIES.json').read_text(encoding='utf-8'))
    if deps['bundle_version'] != info['CFBundleShortVersionString']:
        raise ValueError('The dependency list belongs to another app version')
    expected = {name.split('-')[0].casefold() + '-' + name.split('-')[1]
                for name in deps['sha256'] if name.endswith('.whl')}
    installed = {path.name.removesuffix('.dist-info').casefold() for path in
                 (resources / 'runtime/lib/python3.13/site-packages').glob('*.dist-info')}
    if not expected or installed != expected:
        raise ValueError(f'Python packages do not match the manifest: {sorted(expected ^ installed)}')
    print(f'[checked] {len(names)} arm64 files for macOS {target}. {len(installed)} Python packages.')
    return len(names)
