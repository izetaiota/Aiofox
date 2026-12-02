import os
import sys
import unittest

# Ensure project root and tests directory are importable regardless of cwd or invocation mode
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.abspath(os.path.join(TESTS_DIR, '..'))
for path in (ROOT_DIR, TESTS_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

from test_engine_memory_management import TestEngineMemoryManagement
from test_engine_task_beat import TestEngineTaskBeat
from test_httpx_handler import TestHttpxHandler
from test_adaptive_concurrency import TestAdaptiveConcurrencyMiddleware
from test_py312_upgrade import TestPy312Upgrade


def run_tests():
    """Run all the tests."""
    loader = unittest.TestLoader()
    test_suite = unittest.TestSuite()

    test_suite.addTests(loader.loadTestsFromTestCase(TestEngineMemoryManagement))
    test_suite.addTests(loader.loadTestsFromTestCase(TestEngineTaskBeat))
    test_suite.addTests(loader.loadTestsFromTestCase(TestHttpxHandler))
    test_suite.addTests(loader.loadTestsFromTestCase(TestAdaptiveConcurrencyMiddleware))
    test_suite.addTests(loader.loadTestsFromTestCase(TestPy312Upgrade))

    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(test_suite)

    return result.wasSuccessful()


if __name__ == '__main__':
    success = run_tests()
    sys.exit(0 if success else 1)
