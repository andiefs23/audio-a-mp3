from pathlib import Path
import hashlib
import runpy
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
CHECKS = runpy.run_path(str(SCRIPTS / 'mac_release_checks.py'))
check = CHECKS['check_load_commands']


def header(name='qjs', target='13.0', platform='MACOS'):
    return (f'{name}:\nLoad command 1\n    cmd LC_BUILD_VERSION\n   platform {platform}\n'
            f'      minos {target}\n        sdk 26.0\n')


class ReleaseCompatibility(unittest.TestCase):
    def test_sdk_is_not_the_deployment_target(self):
        check(header() + header('ffmpeg', '12.0', '1'), {'qjs', 'ffmpeg'}, '13.0')

    def test_catches_the_macos_26_quickjs_regression(self):
        with self.assertRaisesRegex(ValueError, 'qjs.*26.0'):
            check(header('ffmpeg') + header('qjs', '26.0'), {'qjs', 'ffmpeg'}, '13.0')

    def test_accepts_legacy_target_and_universal_slice(self):
        check('qjs (architecture arm64):\n   cmd LC_VERSION_MIN_MACOSX\n    version 11.0\n',
              {'qjs'}, '13.0')

    def test_rejects_missing_multiple_or_malformed_targets(self):
        for text in ('', 'qjs:\n', header() * 2, header(target='13.0.1'), header(target='?'),
                     header(platform='IOS'), header('other')):
            with self.subTest(report=text), self.assertRaises(ValueError):
                check(text, {'qjs'}, '13.0')

    def test_rejects_links_to_build_machine(self):
        for path in ('/opt/homebrew/lib/a.dylib', '/tmp/b.dylib'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'outside bundle'):
                check(header() + f'   cmd LC_LOAD_DYLIB\n  name {path} (offset 24)\n', {'qjs'}, '13.0')

    def test_external_or_escaping_rpath_is_rejected(self):
        for bad in ('/opt/homebrew/lib', '/usr/local/lib', 'lib', '@loader_path/../..',
                    '@rpath/lib', '@executable_path//tmp'):
            with self.subTest(path=bad), self.assertRaisesRegex(ValueError, 'outside bundle'):
                check(header() + f'   cmd LC_RPATH\n  path {bad} (offset 12)\n'
                      '   cmd LC_LOAD_DYLIB\n  name @rpath/a.dylib (offset 24)\n', {'qjs'}, '13.0')

    def test_runpath_must_resolve_to_a_bundled_arm64_library(self):
        load = '   cmd LC_LOAD_DYLIB\n  name @rpath/a.dylib (offset 24)\n'
        rpath = '   cmd LC_RPATH\n  path @executable_path/../lib (offset 12)\n'
        python = 'Resources/runtime/bin/python3.13'
        module = 'Resources/runtime/lib/dynload/demo.so'
        library = 'Resources/runtime/lib/a.dylib'
        images = {python, library, module}
        check(header(module) + load + header(library) + header(python) + rpath, images, '13.0')
        check(header(module) + load + rpath.replace('@executable_path/../lib', '@loader_path/..')
              + header(library) + header(python), images, '13.0')
        with self.assertRaisesRegex(ValueError, 'Unresolved'):
            check(header(module) + load + header(python) + rpath, images - {library}, '13.0')
        with self.assertRaisesRegex(ValueError, 'Unresolved'):
            check(header(module) + load + header(library) + rpath + header(python), images, '13.0')

    def test_no_hidden_external_dependencies(self):
        for kind in ('LC_LOAD_WEAK_DYLIB', 'LC_REEXPORT_DYLIB', 'LC_LAZY_LOAD_DYLIB', 'LC_LOAD_UPWARD_DYLIB'):
            for bad in ('/usr/lib/../../tmp/b.dylib', '/tmp/b.dylib', '@rpath/../b', '@loader_path/../../a'):
                with self.subTest(kind=kind, path=bad), self.assertRaisesRegex(ValueError, 'outside bundle'):
                    check(header() + f'   cmd {kind}\n  name {bad} (offset 24)\n', {'qjs'}, '13.0')
        check(header() + '   cmd LC_LOAD_DYLIB\n   name /usr/lib/libSystem.B.dylib (offset 24)\n',
              {'qjs'}, '13.0')

    def test_untrusted_or_linked_tool_is_rejected_without_running_it(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 'qjs'
            other = src.with_suffix('.link')
            src.write_bytes(b'known fixture')
            digest = hashlib.sha256(src.read_bytes()).hexdigest()
            CHECKS['verify_download'](src, digest)
            try:
                other.symlink_to(src)
            except OSError:
                other = None  # symbolic links may require extra Windows privileges
            if other is not None:
                with self.assertRaises(ValueError):
                    CHECKS['verify_download'](other, digest)
            src.write_bytes(b'other fixture')
            with self.assertRaises(ValueError):
                CHECKS['verify_download'](src, digest)


if __name__ == '__main__':
    unittest.main()
