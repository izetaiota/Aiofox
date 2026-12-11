"""The script that says whether a wheel carries the files of the repository it has to, built for
the wheel's version."""
import contextlib
import importlib.util
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / '.github' / 'scripts' / 'check_wheel.py'

spec = importlib.util.spec_from_file_location('check_wheel', SCRIPT)
check_wheel = importlib.util.module_from_spec(spec)
assert spec is not None and spec.loader is not None
spec.loader.exec_module(check_wheel)

PAGE = 'aiofox/libs/webui/static/index.html'
SCRIPT_FILE = 'aiofox/libs/webui/static/assets/index-9f2a.js'
TEMPLATE = 'aiofox/templates/plugin/pyproject.toml.tmpl'
PROJECT_TEMPLATE = 'aiofox/templates/project/settings.py.tmpl'
# the shape the front end's build gives the version it reads from aiofox/VERSION
BUILT_FOR = b'const wb = {}; d(wb, "CURRENT_VERSION", "0.0.0");\nexport default 1\n'
CARRIED = (0, 'the wheel carries all 2 files of the built front end, built for version 0.0.0, '
             'and all 2 template files\n')


class TestCheckWheel(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.built = self.root / 'static'
        self.templates = self.root / 'templates'
        (self.built / 'assets').mkdir(parents=True)
        (self.built / 'index.html').write_bytes(b'<html>the app</html>')
        (self.built / 'assets' / 'index-9f2a.js').write_bytes(BUILT_FOR)
        (self.templates / 'plugin').mkdir(parents=True)
        (self.templates / 'project').mkdir()
        (self.templates / 'plugin' / 'pyproject.toml.tmpl').write_bytes(b'[project]\nname = "aiofox-$name"\n')
        (self.templates / 'project' / 'settings.py.tmpl').write_bytes(b'PLUGINS = {}\n')

    def wheel(self, *members: tuple[str, bytes], version: str | None = '0.0.0') -> Path:
        path = self.root / 'aiofox-0.0.0-py3-none-any.whl'
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('aiofox/__init__.py', '')
            if version is not None:
                archive.writestr('aiofox/VERSION', version + '\n')
            for name, content in members:
                archive.writestr(name, content)
        return path

    def check(self, wheel: Path | str) -> tuple[int, str]:
        said = io.StringIO()
        with patch.object(check_wheel, 'BUILT', self.built), patch.object(check_wheel, 'TEMPLATES', self.templates), \
                contextlib.redirect_stdout(said):
            code = check_wheel.main(['check_wheel.py', str(wheel)])
        return code, said.getvalue()

    def templates_differing(self, wheel: Path) -> list[str]:
        return check_wheel.differing(wheel, self.templates, check_wheel.TEMPLATE_PREFIX)

    def test_a_wheel_with_the_files_as_they_are_carries_them(self):
        wheel = self.wheel((PAGE, b'<html>the app</html>'), (SCRIPT_FILE, BUILT_FOR),
                           (TEMPLATE, b'[project]\nname = "aiofox-$name"\n'), (PROJECT_TEMPLATE, b'PLUGINS = {}\n'))
        self.assertEqual(check_wheel.differing(wheel, self.built), [])
        self.assertEqual(self.templates_differing(wheel), [])
        self.assertEqual(self.check(wheel), CARRIED)

    def test_what_is_missing_or_not_as_in_the_repository_is_said(self):
        wheel = self.wheel((PAGE, b'<html>an older build</html>'), (TEMPLATE, b'[project]\nname = "aiofox-$name"\n'))
        self.assertEqual(check_wheel.differing(wheel, self.built),
                         [f'{SCRIPT_FILE} is not in the wheel', f'{PAGE} is not what the repository has'])
        # a template the packaging dropped: `aiofox newplugin` would fail on it, and nothing else would say so
        self.assertEqual(self.templates_differing(wheel), [f'{PROJECT_TEMPLATE} is not in the wheel'])
        code, said = self.check(wheel)
        self.assertEqual(code, 1)
        self.assertEqual(said.splitlines(), [
            f'::error::{SCRIPT_FILE} is not in the wheel',
            f'::error::{PAGE} is not what the repository has',
            f'::error::{PROJECT_TEMPLATE} is not in the wheel',
            '::error::no script of the built front end names the version it was built with: it is not the '
            'built front end, or its build no longer writes CURRENT_VERSION into the scripts',
            f'4 problem(s) with the files of the repository in {wheel}, see above',
        ])

    def test_pages_built_for_another_version_are_said(self):
        # a release that changes aiofox/VERSION without `pnpm build` in web/: the files are all there,
        # and nothing but this (and CI's web job, which rebuilds) sees that they are out of date
        wheel = self.wheel((PAGE, b'<html>the app</html>'), (SCRIPT_FILE, BUILT_FOR),
                           (TEMPLATE, b'[project]\nname = "aiofox-$name"\n'), (PROJECT_TEMPLATE, b'PLUGINS = {}\n'),
                           version='1.0.0')
        self.assertEqual(check_wheel.differing(wheel, self.built), [])
        code, said = self.check(wheel)
        self.assertEqual(code, 1)
        self.assertEqual(said.splitlines()[:2], [
            '::error::the built front end was built for version 0.0.0 (assets/index-9f2a.js), the package is '
            '1.0.0: run pnpm build in web/ and commit aiofox/libs/webui/static',
            f'1 problem(s) with the files of the repository in {wheel}, see above',
        ])

    def test_a_script_that_names_no_version_is_not_vouched_for(self):
        # the shape of the build changed, or it is not the built front end: not a pass
        wheel = self.wheel((PAGE, b'<html>the app</html>'), (SCRIPT_FILE, b'export default 1\n'),
                           (TEMPLATE, b'[project]\nname = "aiofox-$name"\n'), (PROJECT_TEMPLATE, b'PLUGINS = {}\n'))
        (self.built / 'assets' / 'index-9f2a.js').write_bytes(b'export default 1\n')
        self.assertEqual(check_wheel.differing(wheel, self.built), [])
        code, said = self.check(wheel)
        self.assertEqual(code, 1)
        self.assertEqual(said.splitlines()[:2], [
            '::error::no script of the built front end names the version it was built with: it is not the '
            'built front end, or its build no longer writes CURRENT_VERSION into the scripts',
            f'1 problem(s) with the files of the repository in {wheel}, see above',
        ])

    def test_a_wheel_without_its_version_file_is_said(self):
        wheel = self.wheel((PAGE, b'<html>the app</html>'), (SCRIPT_FILE, BUILT_FOR),
                           (TEMPLATE, b'[project]\nname = "aiofox-$name"\n'), (PROJECT_TEMPLATE, b'PLUGINS = {}\n'),
                           version=None)
        code, said = self.check(wheel)
        self.assertEqual(code, 1)
        self.assertIn('::error::aiofox/VERSION is not in the wheel', said)

    def test_nothing_vouches_for_a_wheel_when_nothing_is_there(self):
        empty = self.root / 'empty'
        empty.mkdir()
        # it does not even open the wheel
        for name, prefix in (('BUILT', check_wheel.PREFIX), ('TEMPLATES', check_wheel.TEMPLATE_PREFIX)):
            said = io.StringIO()
            with self.subTest(prefix=prefix), patch.object(check_wheel, name, empty), \
                    contextlib.redirect_stdout(said):
                self.assertEqual(check_wheel.main(['check_wheel.py', str(self.root / 'no-such-wheel.whl')]), 1)
            self.assertIn(f'there are no files under {prefix}', said.getvalue())

    def test_a_bytecode_cache_is_not_a_file_of_the_repository(self):
        cache = self.templates / 'project' / '__pycache__'
        cache.mkdir()
        (cache / 'settings.cpython-312.pyc').write_bytes(b'cache')
        wheel = self.wheel((PAGE, b'<html>the app</html>'), (SCRIPT_FILE, BUILT_FOR),
                           (TEMPLATE, b'[project]\nname = "aiofox-$name"\n'), (PROJECT_TEMPLATE, b'PLUGINS = {}\n'))
        self.assertEqual(self.templates_differing(wheel), [])
        self.assertEqual(self.check(wheel), CARRIED)

    def test_what_cannot_be_read_or_is_not_asked_for(self):
        code, said = self.check(self.root / 'no-such-wheel.whl')
        self.assertEqual(code, 1)
        self.assertIn('cannot be read', said)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(check_wheel.main(['check_wheel.py']), 2)
        self.assertIn('python .github/scripts/check_wheel.py', said.getvalue())


class TestTheBuiltFrontEndOfTheRepository(unittest.TestCase):
    """What the script looks at in this checkout: the pages and the templates have to be there for
    it to vouch for them, and the pages have to be built for the version of the package."""

    def names(self, built: Path, prefix: str) -> list[str]:
        return [prefix + path.relative_to(built).as_posix() for path in check_wheel.files_of(built)]

    def test_what_is_committed_is_what_the_script_looks_at(self):
        pages = self.names(check_wheel.BUILT, check_wheel.PREFIX)
        self.assertIn(check_wheel.PREFIX + 'index.html', pages)
        self.assertIn(check_wheel.PREFIX + 'NOTICE.txt', pages)
        self.assertTrue(any('/assets/' in name for name in pages))
        templates = self.names(check_wheel.TEMPLATES, check_wheel.TEMPLATE_PREFIX)
        self.assertIn('aiofox/templates/project/settings.py.tmpl', templates)
        self.assertIn('aiofox/templates/spiders/basic.tmpl', templates)
        self.assertIn('aiofox/templates/plugin/pyproject.toml.tmpl', templates)
        self.assertIn('aiofox/templates/plugin/.gitignore', templates)

    def test_the_pages_are_built_for_the_version_of_the_package(self):
        # a new version number makes the committed pages out of date: they are built with it.
        # So this fails on a release that changes aiofox/VERSION without `pnpm build` in web/
        # (done once, on the first commit of the 1.0.0 release)
        version = (ROOT / 'aiofox' / 'VERSION').read_text(encoding='utf-8').strip()
        named = {}
        for path in check_wheel.files_of(check_wheel.BUILT):
            if path.suffix == '.js':
                match = check_wheel.VERSION_IN_SCRIPT.search(path.read_text(encoding='utf-8'))
                if match:
                    named[path.relative_to(check_wheel.BUILT).as_posix()] = match.group(1)
        self.assertTrue(named, 'no script of the committed pages names the version it was built with')
        self.assertEqual(set(named.values()), {version},
                         'the committed pages were not built for the version of aiofox/VERSION')
        self.assertEqual(check_wheel.stale(version, named), [])


if __name__ == '__main__':
    unittest.main()
