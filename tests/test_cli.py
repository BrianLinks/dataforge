import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from dataforge.cli import main

NOW = "2026-10-17T09:00:00"


def cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = main(list(args))
        except SystemExit as exc:  # argparse errors
            code = int(exc.code)
    return code, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.cfg = str(self.dir / "p" / "dataforge.json")

    def init(self, rows=300):
        code, out, _ = cli("init", str(self.dir / "p"), "--rows", str(rows))
        self.assertEqual(code, 0)
        self.assertIn("created demo project", out)

    def test_end_to_end_flow(self):
        self.init()
        code, out, _ = cli("validate", self.cfg)
        self.assertEqual((code, "ok  orders" in out), (0, True))
        code, out, _ = cli("run", self.cfg, "--now", NOW)
        self.assertEqual(code, 0)
        self.assertIn("orders: 300 rows", out)
        code, out, _ = cli("run", self.cfg, "--now", NOW)
        self.assertIn("unchanged input", out)
        code, out, _ = cli("run", self.cfg, "--now", NOW, "--force", "--fail-on-issues")
        self.assertEqual(code, 1)  # the demo data is intentionally dirty
        code, out, _ = cli("issues", self.cfg, "list", "--status", "open")
        self.assertEqual(code, 0)
        self.assertIn("open", out)
        self.assertEqual(cli("issues", self.cfg, "assign", "1", "ella")[0], 0)
        self.assertEqual(cli("issues", self.cfg, "comment", "1")[0], 0)
        self.assertEqual(cli("issues", self.cfg, "resolve", "1", "ella", "--now", NOW)[0], 0)
        code, _, err = cli("issues", self.cfg, "resolve", "1", "ella")
        self.assertEqual((code, "already resolved" in err), (2, True))
        dash = self.dir / "dash.html"
        code, out, _ = cli("report", self.cfg, "--out", str(dash), "--now", NOW)
        self.assertEqual(code, 0)
        self.assertIn("ella", dash.read_text(encoding="utf-8"))

    def test_run_single_dataset_and_unknown(self):
        self.init()
        self.assertEqual(cli("run", self.cfg, "--dataset", "orders", "--now", NOW)[0], 0)
        code, _, err = cli("run", self.cfg, "--dataset", "nope")
        self.assertEqual((code, "no dataset named" in err), (2, True))

    def test_failed_run_exit_code(self):
        self.init()
        (self.dir / "p" / "data" / "orders.csv").unlink()
        code, out, _ = cli("run", self.cfg, "--now", NOW)
        self.assertEqual(code, 2)
        self.assertIn("FAILED", out)

    def test_errors_are_clean(self):
        code, _, err = cli("validate", str(self.dir / "missing.json"))
        self.assertEqual((code, err.startswith("error:")), (2, True))
        self.init()
        self.assertEqual(cli("run", self.cfg, "--now", "garbage")[0], 2)
        self.assertEqual(cli("issues", self.cfg, "assign")[0], 2)
        self.assertEqual(cli("issues", self.cfg, "assign", "1")[0], 2)

    def test_diff_schema_exit_codes(self):
        a, b = self.dir / "a.json", self.dir / "b.json"
        base = {"name": "t", "fields": [{"name": "x", "type": "integer"}]}
        a.write_text(json.dumps(base), encoding="utf-8")
        b.write_text(json.dumps(base), encoding="utf-8")
        code, out, _ = cli("diff-schema", str(a), str(b))
        self.assertEqual((code, "identical" in out), (0, True))
        b.write_text(json.dumps({"name": "t", "fields": [{"name": "x", "type": "string"}]}), encoding="utf-8")
        code, out, _ = cli("diff-schema", str(a), str(b))
        self.assertEqual((code, "BREAKING" in out), (1, True))

    def test_transform(self):
        src = self.dir / "in.csv"
        src.write_text("id,name\n1, A \n2,B\n", encoding="utf-8")
        pipe = self.dir / "p.json"
        pipe.write_text(json.dumps({"steps": [{"op": "trim"}, {"op": "lower", "columns": ["name"]}]}), encoding="utf-8")
        code, out, _ = cli("transform", "--input", str(src), "--pipeline", str(pipe), "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("would be written", out)
        self.assertEqual(cli("transform", "--input", str(src), "--pipeline", str(pipe))[0], 2)
        dst = self.dir / "out.csv"
        code, out, _ = cli("transform", "--input", str(src), "--pipeline", str(pipe), "--output", str(dst))
        self.assertEqual(code, 0)
        self.assertEqual(dst.read_text(encoding="utf-8").splitlines(), ["id,name", "1,a", "2,b"])

    def test_version(self):
        code, out, _ = cli("--version")
        self.assertEqual(code, 0)
        self.assertIn("dataforge 0.3.0", out)


if __name__ == "__main__":
    unittest.main()


class ProfileCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        from dataforge.gen import GenSpec, write_csv_file
        self.src = write_csv_file(self.dir / "o.csv", GenSpec(rows=200, null_rate=0, invalid_rate=0, duplicate_rate=0))

    def test_profile_table_and_json(self):
        code, out, _ = cli("profile", str(self.src))
        self.assertEqual(code, 0)
        self.assertIn("200 rows", out)
        self.assertIn("order_id", out)
        self.assertIn("integer", out)
        code, out, _ = cli("profile", str(self.src), "--json", "--sample", "50")
        data = json.loads(out)
        self.assertEqual(data["rows"], 50)
        self.assertEqual(len(data["columns"]), 6)

    def test_infer_schema_to_file_then_validate_flow(self):
        dest = self.dir / "s.json"
        code, out, _ = cli("infer-schema", str(self.src), "--name", "orders", "--out", str(dest), "--bounds")
        self.assertEqual(code, 0)
        schema = json.loads(dest.read_text(encoding="utf-8"))
        self.assertEqual(schema["name"], "orders")
        self.assertTrue(any(f.get("unique") for f in schema["fields"]))
        code, out, _ = cli("infer-schema", str(self.src))
        self.assertEqual(json.loads(out)["name"], "dataset")

    def test_errors(self):
        self.assertEqual(cli("profile", str(self.dir / "none.csv"))[0], 2)


class CompareCliTests(unittest.TestCase):
    def test_compare_exit_codes_and_json(self):
        with tempfile.TemporaryDirectory() as t:
            a, b = Path(t) / "a.csv", Path(t) / "b.csv"
            a.write_text("id,v\n1,x\n2,y\n", encoding="utf-8")
            b.write_text("id,v\n1,x\n2,y\n", encoding="utf-8")
            code, out, _ = cli("compare", str(a), str(b), "--key", "id")
            self.assertEqual(code, 0)
            b.write_text("id,v\n1,x\n2,z\n3,w\n", encoding="utf-8")
            code, out, _ = cli("compare", str(a), str(b), "--key", "id")
            self.assertEqual(code, 1)
            self.assertIn("added 1", out)
            code, out, _ = cli("compare", str(a), str(b), "--key", "id", "--json")
            self.assertEqual(json.loads(out)["changes_by_column"], {"v": 1})
            self.assertEqual(cli("compare", str(a), str(b), "--key", "nope")[0], 2)


class PipeTests(unittest.TestCase):
    def test_closed_pipe_exits_cleanly(self):
        """Best-effort: whether EPIPE actually occurs depends on pipe timing, so this guards
        against regressions rather than proving the handler ran."""
        import subprocess
        import sys

        from dataforge.gen import GenSpec, write_csv_file
        with tempfile.TemporaryDirectory() as t:
            src = write_csv_file(Path(t) / "o.csv", GenSpec(rows=50))
            import os
            env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
            proc = subprocess.Popen([sys.executable, "-m", "dataforge", "profile", str(src)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            proc.stdout.readline()
            proc.stdout.close()  # reader goes away mid-output
            err = proc.stderr.read().decode()
            proc.stderr.close()
            self.assertEqual(proc.wait(), 0)
            self.assertNotIn("Traceback", err)
