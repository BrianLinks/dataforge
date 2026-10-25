import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release_check.py"


def load():
    spec = importlib.util.spec_from_file_location("release_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GateTests(unittest.TestCase):
    def setUp(self):
        self.rc = load()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        (self.root / "src" / "dataforge").mkdir(parents=True)
        (self.root / "docs").mkdir()

    def tree(self, pyproject="0.2.0", init="0.2.0", changelog="## [0.2.0] - x\n"):
        (self.root / "pyproject.toml").write_text(f'[project]\nversion = "{pyproject}"\n', encoding="utf-8")
        (self.root / "src" / "dataforge" / "__init__.py").write_text(f'__version__ = "{init}"\n', encoding="utf-8")
        (self.root / "CHANGELOG.md").write_text(changelog, encoding="utf-8")

    def patched(self):
        return mock.patch.multiple(self.rc, ROOT=self.root, SRC=self.root / "src")

    def test_version_check_passes_when_consistent(self):
        self.tree()
        with self.patched():
            self.assertEqual(self.rc.check_version()[0], "PASS")

    def test_version_check_fails_on_mismatch_and_missing_changelog(self):
        self.tree(pyproject="0.3.0")
        with self.patched():
            status, detail = self.rc.check_version()
        self.assertEqual(status, "FAIL")
        self.assertIn("0.3.0", detail)
        self.tree(changelog="## [0.1.0]\n")
        with self.patched():
            self.assertIn("no [0.2.0] section", self.rc.check_version()[1])

    def test_link_check_finds_broken_relative_links_only(self):
        self.tree()
        (self.root / "docs" / "real.md").write_text("x", encoding="utf-8")
        (self.root / "README.md").write_text(
            "[ok](docs/real.md) [web](https://example.com) [anchor](#top)", encoding="utf-8")
        (self.root / "CONTRIBUTING.md").write_text("[bad](docs/missing.md)", encoding="utf-8")
        with self.patched():
            status, detail = self.rc.check_links()
        self.assertEqual(status, "FAIL")
        self.assertIn("docs/missing.md", detail)
        self.assertNotIn("real.md", detail)
        (self.root / "CONTRIBUTING.md").write_text("fine", encoding="utf-8")
        with self.patched():
            self.assertEqual(self.rc.check_links()[0], "PASS")

    def quiet(self):
        """Run main() against a throwaway report file with its console output discarded."""
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(self.rc, "REPORT_PATH", self.root / "report.txt"))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.addCleanup(stack.close)

    def test_main_exit_codes(self):
        self.quiet()
        fake = {"a": lambda: ("PASS", "ok"), "b": lambda: ("SKIP", "tool missing")}
        with mock.patch.dict(self.rc.CHECKS, fake, clear=True):
            self.assertEqual(self.rc.main([]), 0)                  # a skip alone does not fail...
            self.assertEqual(self.rc.main(["--strict"]), 1)         # ...unless --strict
        with mock.patch.dict(self.rc.CHECKS, {"a": lambda: ("FAIL", "broken")}, clear=True):
            self.assertEqual(self.rc.main([]), 1)

    def test_only_runs_selected_checks(self):
        self.quiet()
        calls = []
        fake = {"a": lambda: calls.append("a") or ("PASS", ""), "b": lambda: calls.append("b") or ("PASS", "")}
        with mock.patch.dict(self.rc.CHECKS, fake, clear=True):
            self.rc.main(["--only", "b"])
        self.assertEqual(calls, ["b"])


if __name__ == "__main__":
    unittest.main()
