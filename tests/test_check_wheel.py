"""The script that says whether a wheel carries the built Web UI."""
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


class TestCheckWheel(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.built = self.root / 'static'
        (self.built / 'assets').mkdir(parents=True)
        (self.built / 'index.html').write_bytes(b'<html>the app</html>')
        (self.built / 'assets' / 'index-9f2a.js').write_bytes(b'export default 1\n')

    def wheel(self, *members: tuple[str, bytes]) -> Path:
        path = self.root / 'aiofox-0.0.0-py3-none-any.whl'
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('aiofox/__init__.py', '')
            for name, content in members:
                archive.writestr(name, content)
        return path

    def check(self, wheel: Path) -> tuple[int, str]:
        said = io.StringIO()
        with patch.object(check_wheel, 'BUILT', self.built), contextlib.redirect_stdout(said):
            code = check_wheel.main(['check_wheel.py', str(wheel)])
        return code, said.getvalue()

    def test_a_wheel_with_the_pages_as_they_are_carries_them(self):
        wheel = self.wheel((PAGE, b'<html>the app</html>'), (SCRIPT_FILE, b'export default 1\n'))
        self.assertEqual(check_wheel.differing(wheel, self.built), [])
        code, said = self.check(wheel)
        self.assertEqual((code, said), (0, 'the wheel carries all 2 files of the built front end\n'))

    def test_what_is_missing_or_not_as_in_the_repository_is_said(self):
        wheel = self.wheel((PAGE, b'<html>an older build</html>'))
        self.assertEqual(check_wheel.differing(wheel, self.built),
                         [f'{SCRIPT_FILE} is not in the wheel', f'{PAGE} is not what the repository has'])
        code, said = self.check(wheel)
        self.assertEqual(code, 1)
        self.assertEqual(said.splitlines()[:2],
                         [f'::error::{SCRIPT_FILE} is not in the wheel', f'::error::{PAGE} is not what the repository has'])

    def test_nothing_vouches_for_a_wheel_when_nothing_is_built(self):
        empty = self.root / 'empty'
        empty.mkdir()
        with patch.object(check_wheel, 'BUILT', empty), contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(check_wheel.main(['check_wheel.py', str(self.wheel((PAGE, b'x')))]), 1)
        self.assertIn('there is no built front end', said.getvalue())

    def test_what_cannot_be_read_or_is_not_asked_for(self):
        code, said = self.check(self.root / 'no-such-wheel.whl')
        self.assertEqual(code, 1)
        self.assertIn('cannot be read', said)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(check_wheel.main(['check_wheel.py']), 2)
        self.assertIn('python .github/scripts/check_wheel.py', said.getvalue())


class TestTheBuiltFrontEndOfTheRepository(unittest.TestCase):
    """What the script looks at in this checkout: the pages have to be there for it to vouch for."""

    def test_what_is_committed_is_what_the_script_looks_at(self):
        names = [check_wheel.PREFIX + path.relative_to(check_wheel.BUILT).as_posix()
                 for path in check_wheel.built_files()]
        self.assertIn(check_wheel.PREFIX + 'index.html', names)
        self.assertIn(check_wheel.PREFIX + 'NOTICE.txt', names)
        self.assertTrue(any('/assets/' in name for name in names))
