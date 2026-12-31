"""Exercise manual NSIS replacement on a disposable Windows runner only."""
from pathlib import Path
import hashlib
import os
import subprocess


def exercise_reinstall(installer: Path, installed: Path) -> None:
    if (os.name != 'nt' or os.environ.get('GITHUB_ACTIONS') != 'true'
            or os.environ.get('RUNNER_OS') != 'Windows'
            or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'):
        raise RuntimeError('The reinstall test requires an isolated, hosted Windows runner')
    base = Path(os.environ['LOCALAPPDATA']) / 'Programs' / 'ElBaixador'
    if installed != base / 'ElBaixador.exe' or not installed.is_file() or base.resolve() != base:
        raise ValueError('Unexpected test installation')
    runtime = base / '_internal'
    uninstaller = base / 'Desinstalla.exe'
    paths = (installed, runtime / 'VERSION', uninstaller)

    def fingerprints():
        return [hashlib.sha256(p.read_bytes()).digest() for p in paths]

    before = fingerprints()
    user = base / 'keep-this-fixture.txt'
    stale = (runtime / 'retired.fixture', runtime / 'licenses' / 'retired.fixture')
    for path in (user, *stale):
        with path.open('xb') as f:
            f.write(b'keep until successful replacement')
    names = {p.name for p in base.iterdir()}
    # Simulate an unrecognised folder in the disposable installation.
    # Neither a conflict nor a failed rollback may clobber any contents.
    identity = runtime / 'VERSION'
    hidden = runtime / 'VERSION.saved-for-test'
    identity.rename(hidden)
    try:
        conflict = subprocess.run([str(installer), '/S'], timeout=90)
        assert conflict.returncode == 3 and {p.name for p in base.iterdir()} == names
        assert hidden.is_file() and not identity.exists() and user.is_file()
    finally:
        if hidden.is_file() and not identity.exists():
            hidden.rename(identity)
    assert fingerprints() == before
    print('[test] Unrecognised folder rejected with no changes')
    # A Windows file opened by the CRT without FILE_SHARE_DELETE must
    # keep the uninstaller in place. The launcher and runtime have already
    # moved at that point. A silent rollback must restore both and exit.
    with uninstaller.open('rb'):
        result = subprocess.run([str(installer), '/S'], timeout=180)
    assert result.returncode == 3, f'Expected setup failure with an open uninstaller, got {result.returncode}'
    assert fingerprints() == before and {p.name for p in base.iterdir()} == names
    assert all(p.read_bytes() == b'keep until successful replacement' for p in (user, *stale))
    print('[test] Silent rollback recovered both launcher and runtime')
    subprocess.run([str(installer), '/S'], timeout=180, check=True)
    assert fingerprints()[0] == before[0] and {p.name for p in base.iterdir()} == names
    assert all(not p.exists() for p in stale)
    assert user.read_bytes() == b'keep until successful replacement'
    user.unlink()
    print('[test] Manual replacement removed retired files and kept the user fixture')
