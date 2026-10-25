"""OS-level failures (directory instead of file, bad encoding, rejected names) must become clean errors."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dataforge.cli import main
from dataforge.config import load_project, parse_project
from dataforge.errors import ConfigError, PipelineError, SchemaError
from dataforge.fsutil import read_text_strict
from dataforge.pipeline import load_pipeline
from dataforge.watch import signature

SCHEMA = {"name": "t", "fields": [{"name": "a", "type": "integer"}]}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return main(list(args)), out.getvalue(), err.getvalue()


class ReadTextStrictTests(Base):
    def test_each_failure_kind_maps_to_the_callers_error(self):
        (self.dir / "bad.bin").write_bytes(b"\xff\xfe\x00bad")
        (self.dir / "adir").mkdir()
        cases = [("missing.json", "not found"), ("bad.bin", "not valid UTF-8"), ("adir", "cannot read")]
        for name, message in cases:
            with self.subTest(name=name), self.assertRaisesRegex(ConfigError, message):
                read_text_strict(self.dir / name, ConfigError, "config file")

    def test_returns_text_and_uses_the_given_display_name(self):
        (self.dir / "ok.json").write_text('{"a": 1}', encoding="utf-8")
        self.assertEqual(read_text_strict(self.dir / "ok.json", ConfigError, "config file"), '{"a": 1}')
        with self.assertRaisesRegex(SchemaError, "schema file not found: shown.json"):
            read_text_strict(self.dir / "x.json", SchemaError, "schema file", shown="shown.json")


class LoaderTests(Base):
    def project(self, schema_name="s.json"):
        (self.dir / "s.json").write_text(json.dumps(SCHEMA), encoding="utf-8")
        (self.dir / "d.csv").write_text("a\n1\n", encoding="utf-8")
        return {"datasets": [{"name": "t", "path": "d.csv", "schema": schema_name}]}

    def test_schema_path_that_is_a_directory(self):
        (self.dir / "adir").mkdir()
        with self.assertRaisesRegex(ConfigError, "schema: file"):
            parse_project(self.project("adir"), self.dir)

    def test_schema_file_with_invalid_utf8(self):
        (self.dir / "bad.json").write_bytes(b"\xff\xfe{")
        with self.assertRaisesRegex(ConfigError, "not valid UTF-8"):
            parse_project(self.project("bad.json"), self.dir)

    def test_config_file_that_is_a_directory_or_not_utf8(self):
        (self.dir / "cfgdir").mkdir()
        with self.assertRaisesRegex(ConfigError, "cannot read config file"):
            load_project(self.dir / "cfgdir")
        (self.dir / "bad.json").write_bytes(b"\xff\xfe")
        with self.assertRaisesRegex(ConfigError, "not valid UTF-8"):
            load_project(self.dir / "bad.json")

    def test_pipeline_file_problems(self):
        (self.dir / "pdir").mkdir()
        with self.assertRaisesRegex(PipelineError, "cannot read pipeline file"):
            load_pipeline(self.dir / "pdir")
        with self.assertRaisesRegex(PipelineError, "pipeline file not found"):
            load_pipeline(self.dir / "none.json")


class CliTests(Base):
    def test_diff_schema_with_missing_or_unreadable_files_is_a_clean_error(self):
        good = self.dir / "g.json"
        good.write_text(json.dumps(SCHEMA), encoding="utf-8")
        (self.dir / "adir").mkdir()
        for bad in (self.dir / "nope.json", self.dir / "adir"):
            with self.subTest(bad=bad.name):
                code, _, err = self.cli("diff-schema", str(good), str(bad))
                self.assertEqual(code, 2)
                self.assertTrue(err.startswith("error:"), err)
                self.assertNotIn("Traceback", err)

    def test_unexpected_os_error_becomes_a_clean_exit(self):
        (self.dir / "x.csv").write_text("a\n1\n", encoding="utf-8")
        with mock.patch("dataforge.cli.profile_source", side_effect=PermissionError(13, "Permission denied")):
            code, _, err = self.cli("profile", str(self.dir / "x.csv"))
        self.assertEqual(code, 2)
        self.assertIn("Permission denied", err)


class WatchTests(Base):
    def test_a_name_the_os_rejects_counts_as_missing_not_a_crash(self):
        with mock.patch.object(Path, "stat", side_effect=OSError(22, "Invalid argument")):
            self.assertIsNone(signature(self.dir / "anything"))


if __name__ == "__main__":
    unittest.main()
