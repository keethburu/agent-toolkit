"""Exercise the CI discovery and failure gates in disposable fixtures."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


RUNNER = Path(__file__).resolve().parents[1] / ".github/ci/offline-tests.py"
PASSING_SUITE = """\
import unittest

class Example(unittest.TestCase):
    def test_example(self):
        self.assertTrue(True)
"""


class OfflineCITest(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name)
        self.tests = self.root / "tests"
        self.tests.mkdir()
        (self.tests / "test_example.py").write_text(PASSING_SUITE)

    def run_ci(self):
        return subprocess.run(
            [sys.executable, "-B", str(RUNNER)],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_bootstrap_discovery_and_empty_suite(self):
        result = self.run_ci()
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.tests / "test_example.py").unlink()
        result = self.run_ci()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No unittest cases discovered in tests/", result.stderr)

    def test_each_feature_requires_real_discovered_cases(self):
        for source, filename in (
            ("hetzner_attended", "test_hetzner_attended.py"),
            ("hetzner_overflow", "test_overflow.py"),
            ("agent-delegate", "test_agent_delegate.py"),
        ):
            with self.subTest(source=source):
                marker = self.root / source
                suite = self.tests / filename
                marker.touch()
                missing = self.run_ci()
                self.assertNotEqual(missing.returncode, 0)
                self.assertIn(f"{source} requires tests/{filename}", missing.stderr)
                suite.touch()
                empty = self.run_ci()
                self.assertNotEqual(empty.returncode, 0)
                self.assertIn(
                    f"No unittest cases discovered in tests/{filename}", empty.stderr
                )
                suite.write_text(PASSING_SUITE)
                recovered = self.run_ci()
                self.assertEqual(recovered.returncode, 0, recovered.stderr)
                self.assertIn("Ran 2 tests", recovered.stderr)
                marker.unlink()
                orphan = self.run_ci()
                self.assertNotEqual(orphan.returncode, 0)
                self.assertIn(f"tests/{filename} requires {source}", orphan.stderr)
                suite.unlink()

    def test_discovery_errors_test_failures_and_skips_fail_ci(self):
        suite = self.tests / "test_example.py"
        for text, expected in (
            ("import nonexistent_ci_fixture_module\n", "ModuleNotFoundError"),
            (PASSING_SUITE.replace("True)", "False)"), "AssertionError"),
            (
                PASSING_SUITE.replace(
                    "self.assertTrue(True)", "self.skipTest('not offline')"
                ),
                "must run without skips",
            ),
        ):
            with self.subTest(expected=expected):
                suite.write_text(text)
                result = self.run_ci()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)
