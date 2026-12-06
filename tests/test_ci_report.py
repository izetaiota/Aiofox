"""The script that tells a run page what failed in a test run: what it reads out of the
test log, and what it says about it."""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / '.github' / 'scripts' / 'ci_report.py'

spec = importlib.util.spec_from_file_location('ci_report', SCRIPT)
ci_report = importlib.util.module_from_spec(spec)
assert spec is not None and spec.loader is not None
spec.loader.exec_module(ci_report)

LOG = """test_a (test_x.TestA.test_a) ... ok
test_b (test_x.TestA.test_b) ... FAIL
test_c (test_x.TestA.test_c) ... ERROR
test_d (test_x.TestA.test_d) ... ok

======================================================================
ERROR: setUpClass (test_x.TestB)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/w/tests/test_x.py", line 12, in setUpClass
    raise RuntimeError('no server')
RuntimeError: no server

======================================================================
FAIL: test_b (test_x.TestA.test_b)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/w/aiofox/x.py", line 5, in f
    return g()
  File "/w/aiofox/x.py", line 9, in g
    return 1
  File "/w/tests/test_x.py", line 20, in test_b
    self.assertEqual(f(), 2)
AssertionError: 1 != 2

======================================================================
FAIL: test_d (test_x.TestA.test_d) (handler='aiohttp')
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/w/tests/test_x.py", line 30, in test_d
    self.assertIsNone(x)
AssertionError: 100% not None

----------------------------------------------------------------------
Ran 4 tests in 1.000s

FAILED (failures=2, errors=1)
"""

CRASH = """Traceback (most recent call last):
  File "/w/tests/run_tests.py", line 33, in <module>
    from test_fingerprints import TestImpersonate
  File "/w/aiofox/core/downloader/handlers/curl_cffi.py", line 7, in <module>
    from curl_cffi.requests import AsyncSession
ModuleNotFoundError: No module named 'curl_cffi'
"""


class TestCiReport(unittest.TestCase):
    """The log is read the way unittest writes it, whatever the platform it ran on."""

    def workspace(self):
        return patch.dict(os.environ, {'GITHUB_WORKSPACE': '/w'})

    def test_every_failure_and_error_is_found_with_its_test(self):
        found = ci_report.failures(LOG.splitlines())
        self.assertEqual([test for test, _ in found], [
            'ERROR: test_x.TestB', 'FAIL: test_x.TestA.test_b', "FAIL: test_x.TestA.test_d (handler='aiohttp')"])
        # the traceback runs from the line under the title to the next rule
        self.assertEqual(found[1][1][-1], 'AssertionError: 1 != 2')
        self.assertTrue(found[1][1][0].startswith('Traceback'))

    def test_the_traceback_ends_where_the_next_one_begins(self):
        log = '\n'.join(['=' * 70, 'FAIL: test_a (test_x.TestA.test_a)', '-' * 70,
                         'Traceback (most recent call last):', 'AssertionError: a',
                         '=' * 70, 'ERROR: test_b (test_x.TestA.test_b)', '-' * 70,
                         'RuntimeError: b', '-' * 70, '', 'Ran 2 tests in 0.001s', '', 'FAILED (failures=1, errors=1)'])
        self.assertEqual([(test, trace[-1]) for test, trace in ci_report.failures(log.splitlines())],
                         [('FAIL: test_x.TestA.test_a', 'AssertionError: a'),
                          ('ERROR: test_x.TestA.test_b', 'RuntimeError: b')])

    def test_each_annotation_names_the_test_and_shows_the_whole_exception(self):
        with self.workspace():
            summary, annotations = ci_report.report(LOG.splitlines())
        self.assertEqual(annotations[0], '::error file=tests/test_x.py,line=12,title=ERROR: test_x.TestB::'
                                          'RuntimeError: no server')
        # the frame that raised: the last one of the traceback, inside the checkout
        self.assertEqual(annotations[1], '::error file=tests/test_x.py,line=20,'
                                          'title=FAIL: test_x.TestA.test_b::AssertionError: 1 != 2')
        # a subtest keeps what tells it from the others, and a percent is escaped
        self.assertEqual(annotations[2], "::error file=tests/test_x.py,line=30,"
                                          "title=FAIL: test_x.TestA.test_d (handler='aiohttp')::"
                                          "AssertionError: 100%25 not None")

    def test_an_exception_raised_outside_the_checkout_names_no_file(self):
        log = '\n'.join(['FAIL: test_a (test_x.TestA.test_a)', '-' * 70,
                         'Traceback (most recent call last):',
                         '  File "/w/tests/test_x.py", line 3, in test_a',
                         '    self.f()',
                         '  File "/usr/lib/python3.12/site-packages/lib.py", line 7, in f',
                         '    raise ValueError("x, y")',
                         'ValueError: x, y', '-' * 70, '', 'Ran 1 test in 0.001s', '', 'FAILED (failures=1)'])
        with self.workspace():
            _, annotations = ci_report.report(log.splitlines())
        self.assertEqual(annotations, ['::error title=FAIL: test_x.TestA.test_a::ValueError: x, y'])

    def test_a_long_exception_keeps_its_beginning_and_its_end(self):
        trace = ['Traceback (most recent call last):', '  File "/w/tests/test_x.py", line 1, in test_a',
                 'AssertionError: the beginning', *[f'line {number}' for number in range(1000)], 'the end']
        with self.workspace():
            command = ci_report.annotation('\n'.join(trace[2:]), 'FAIL: test_x.TestA.test_a', '/w/tests/test_x.py:1')
        self.assertIn('the beginning%0A', command)
        self.assertTrue(command.endswith('the end'))
        self.assertIn('%0A...%0A', command)
        self.assertLess(len(command), ci_report.LIMIT + 200)

    def test_the_summary_says_how_it_went_and_what_failed(self):
        with self.workspace():
            summary, annotations = ci_report.report(LOG.splitlines())
        self.assertEqual(len(annotations), 3)
        lines = summary.splitlines()
        self.assertTrue(lines[0].startswith('### Tests: FAILED (failures=2, errors=1) (Python '))
        self.assertEqual(lines[1], 'Ran 4 tests in 1.000 s.')
        self.assertEqual(lines[2:], ['- `ERROR: test_x.TestB`: `RuntimeError: no server`',
                                     '- `FAIL: test_x.TestA.test_b`: `AssertionError: 1 != 2`',
                                     '- `FAIL: test_x.TestA.test_d (handler=\'aiohttp\')`: `AssertionError: 100% not None`'])

    def test_a_log_that_came_to_no_summary_shows_its_end(self):
        with self.workspace():
            summary, annotations = ci_report.report(CRASH.splitlines())
        self.assertEqual(summary, 'The test suite came to no summary: it did not start, or stopped on the way.')
        self.assertEqual(len(annotations), 1)
        self.assertTrue(annotations[0].startswith('::error title=The suite came to no summary::Traceback'))
        self.assertTrue(annotations[0].endswith("ModuleNotFoundError: No module named 'curl_cffi'"))

    def test_a_log_that_went_well_makes_no_annotation(self):
        log = ['test_a (test_x.TestA.test_a) ... ok', 'test_b (test_x.TestA.test_b) ... skipped \'why\'', '',
               '-' * 70, 'Ran 2 tests in 0.500s', '', 'OK (skipped=1)']
        with self.workspace():
            summary, annotations = ci_report.report(log)
        self.assertEqual(annotations, [])
        lines = summary.splitlines()
        self.assertTrue(lines[0].startswith('### Tests: OK (skipped=1) (Python '))
        self.assertEqual(lines[1:], ['Ran 2 tests in 0.500 s.'])


class TestCiReportOnTheCommandLine(unittest.TestCase):
    """The script as the workflow runs it."""

    def run_script(self, log, summary_file=None):
        environment = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
        environment.pop('GITHUB_STEP_SUMMARY', None)
        if summary_file:
            environment['GITHUB_STEP_SUMMARY'] = str(summary_file)
        return subprocess.run([sys.executable, str(SCRIPT), str(log)], capture_output=True, text=True,
                              encoding='utf-8', env=environment, cwd=os.path.dirname(ROOT))

    def test_it_prints_the_annotations_and_writes_the_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, page = Path(tmp) / 'test-output.log', Path(tmp) / 'summary.md'
            # the log as a Windows run would write it: with CR LF line ends
            log.write_bytes(LOG.replace('\n', '\r\n').encode('utf-8'))
            run = self.run_script(log, page)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stderr, '')
            commands = [line for line in run.stdout.splitlines() if line.startswith('::error')]
            self.assertEqual(len(commands), 3)
            self.assertIn('title=FAIL: test_x.TestA.test_b::AssertionError: 1 != 2', run.stdout)
            # no checkout on this machine: the annotations name no file
            self.assertNotIn('file=', run.stdout)
            written = page.read_text(encoding='utf-8')
            self.assertIn('### Tests: FAILED (failures=2, errors=1)', written)
            self.assertIn(written.strip(), run.stdout)

    def test_without_a_log_it_says_so_and_still_ends_well(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self.run_script(Path(tmp) / 'nowhere.log')
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('::error title=No test log::', run.stdout)


if __name__ == '__main__':
    unittest.main()
