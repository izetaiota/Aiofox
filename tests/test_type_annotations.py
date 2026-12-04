"""The package says what every function takes and returns, and type-checks.

The first checks read the source (they need nothing but the standard library);
the last one runs mypy when it is installed (extra ``dev``).
"""
import ast
import importlib.util
import pathlib
import subprocess
import sys
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACKAGE = ROOT / 'aiofox'
# copied verbatim into the projects `aiofox startproject` creates: not part of the API
TEMPLATES = PACKAGE / 'templates'

# these need no annotation: the convention is clear without one
SKIP = ('self', 'cls')


def modules():
    """(path, tree) for every module of the package."""
    for path in sorted(PACKAGE.rglob('*.py')):
        if TEMPLATES in path.parents:
            continue
        yield path, ast.parse(path.read_text(encoding='utf-8'))


def has_future_annotations(tree) -> bool:
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == '__future__' \
                and any(alias.name == 'annotations' for alias in node.names):
            return True
    return False


def parameters(node):
    args = node.args
    for arg in args.posonlyargs + args.args + args.kwonlyargs:
        yield arg.arg
    if args.vararg:
        yield '*' + args.vararg.arg
    if args.kwarg:
        yield '**' + args.kwarg.arg


def annotated(node):
    args = node.args
    return {arg.arg: arg for arg in args.posonlyargs + args.args + args.kwonlyargs
            + [arg for arg in (args.vararg, args.kwarg) if arg is not None]}


def missing_annotations(node) -> list[str]:
    """What *node* (a ``def``) leaves without a type: parameters, and the return."""
    found = annotated(node)
    gaps = [f'{name}:' for name in parameters(node)
            if name not in SKIP and found[name.lstrip('*')].annotation is None]
    if node.returns is None:
        gaps.append('return')
    return gaps


class TestTypeAnnotations(unittest.TestCase):

    def test_every_function_says_what_it_takes_and_returns(self):
        violations, counted = [], 0
        for path, tree in modules():
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    counted += 1
                    gaps = missing_annotations(node)
                    if gaps:
                        violations.append(f'{path.relative_to(ROOT).as_posix()}:{node.lineno}: '
                                          f'{node.name}() misses {", ".join(gaps)}')
        self.assertGreater(counted, 500)  # the walk does see the whole package
        self.assertEqual(violations, [])

    def test_annotations_are_not_evaluated_at_import_time(self):
        # the future import matters where there are annotations to evaluate
        without = [path.relative_to(ROOT).as_posix() for path, tree in modules()
                   if any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                          for node in ast.walk(tree))
                   and not has_future_annotations(tree)]
        self.assertEqual(without, [])

    def test_the_package_publishes_its_types(self):
        self.assertTrue((PACKAGE / 'py.typed').is_file())
        pyproject = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
        self.assertIn('py.typed', pyproject['tool']['setuptools']['package-data']['aiofox'])


@unittest.skipUnless(importlib.util.find_spec('mypy'), 'mypy is not installed (pip install aiofox[dev])')
class TestMypy(unittest.TestCase):

    def test_mypy_finds_nothing_to_complain_about(self):
        # what is checked, and how, is pyproject's [tool.mypy]
        result = subprocess.run([sys.executable, '-m', 'mypy'], cwd=ROOT, capture_output=True,
                                text=True, encoding='utf-8', errors='replace')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
