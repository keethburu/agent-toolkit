"""Run the repository's full credential-free unittest suite from its root."""

import sys
import unittest
from pathlib import Path


# Once a feature is in the tree, discovery must find its suite, not just
# succeed with the other tests.
FEATURE_SUITES = {
    "hetzner_attended": "test_hetzner_attended.py",
    "hetzner_overflow": "test_overflow.py",
    "agent-delegate": "test_agent_delegate.py",
}


def cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


def main():
    root = Path.cwd()
    test_dir = root / "tests"
    for feature, filename in FEATURE_SUITES.items():
        source = root / feature
        suite_path = test_dir / filename
        if source.exists() and not suite_path.is_file():
            sys.exit(f"{feature} requires tests/{filename}")
        if suite_path.exists() and not source.exists():
            sys.exit(f"tests/{filename} requires {feature}")

    if not test_dir.is_dir():
        sys.exit("Missing tests/ directory")
    sys.path.insert(0, str(root))
    loader = unittest.TestLoader()
    suite = loader.discover(str(test_dir))
    if loader.errors:
        sys.exit("\n".join(loader.errors))
    discovered = {type(test).__module__ for test in cases(suite)}
    if not discovered:
        sys.exit("No unittest cases discovered in tests/")
    for path in sorted(test_dir.glob("test*.py")):
        if path.stem not in discovered:
            sys.exit(f"No unittest cases discovered in tests/{path.name}")

    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.skipped:
        sys.exit("The offline suite must run without skips")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
