import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dataforge.cli import main
from dataforge.config import load_project, parse_project
from dataforge.engine import run_dataset
from dataforge.errors import ConfigError, PathSecurityError
from dataforge.gen import GenSpec, write_csv_file, write_project
from dataforge.notify import Event, Notifier, Sink, parse_notifications
from dataforge.store import Store

NOW = datetime(2026, 10, 17, 9, tzinfo=timezone.utc)
EV = Event("issue_opened", "orders", "r1", "2026-10-17T09:00:00", {"metric_id": "m"})


class ParseTests(unittest.TestCase):
    def test_valid_and_defaults(self):
        base = Path("/tmp/proj")
        sinks = parse_notifications([{"file": "events.jsonl"}, {"on": ["run_failed"], "command": ["echo", "x"]}], base)
        self.assertEqual(sinks[0].on, frozenset({"issue_opened", "issue_resolved", "run_failed"}))
        self.assertEqual(sinks[0].file, (base / "events.jsonl").resolve())
        self.assertEqual(sinks[1].command, ("echo", "x"))

    def test_rejections(self):
        base = Path("/tmp/proj")
        bad = [("x", "expected a list"), ([1], "allowed keys"), ([{"file": "a", "x": 1}], "allowed keys"),
               ([{}], "exactly one"), ([{"file": "a", "command": ["x"]}], "exactly one"),
               ([{"file": "a", "on": ["bogus"]}], "choose from"), ([{"file": "a", "on": []}], "choose from"),
               ([{"file": 3}], "path string"), ([{"command": "rm -rf /"}], "argv list"),
               ([{"command": []}], "argv list"), ([{"command": ["ok", ""]}], "argv list")]
        for raw, msg in bad:
            with self.subTest(raw=raw), self.assertRaisesRegex(ConfigError, msg):
                parse_notifications(raw, base)
        with self.assertRaises(PathSecurityError):
            parse_notifications([{"file": "../../etc/x"}], base)


class SinkTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_file_sink_appends_json_lines_and_filters(self):
        out = self.dir / "sub" / "e.jsonl"
        n = Notifier((Sink(frozenset({"issue_opened"}), file=out),))
        other = Event("run_failed", "orders", "r2", "t", {})
        self.assertEqual(n.emit([EV, other, EV]), [])
        lines = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([x["type"] for x in lines], ["issue_opened", "issue_opened"])
        self.assertEqual(lines[0]["data"], {"metric_id": "m"})

    def test_command_sink_receives_json_on_stdin(self):
        sink = self.dir / "got.txt"
        script = self.dir / "hook.py"
        script.write_text(f"import sys\nopen({str(sink)!r}, 'a').write(sys.stdin.read() + '\\n')\n", encoding="utf-8")
        n = Notifier((Sink(frozenset({"issue_opened"}), command=(sys.executable, str(script))),))
        self.assertEqual(n.emit([EV]), [])
        self.assertEqual(json.loads(sink.read_text(encoding="utf-8"))["dataset"], "orders")

    def test_failures_are_reported_not_raised(self):
        fail = self.dir / "fail.py"
        fail.write_text("import sys\nsys.stderr.write('nope')\nsys.exit(3)\n", encoding="utf-8")
        n = Notifier((Sink(frozenset({"issue_opened"}), command=(sys.executable, str(fail))),
                      Sink(frozenset({"issue_opened"}), command=("definitely-not-a-command-xyz",)),
                      Sink(frozenset({"issue_opened"}), file=self.dir / "ok.jsonl")))
        problems = n.emit([EV])
        self.assertEqual(len(problems), 2)
        self.assertIn("exit 3: nope", problems[0])
        self.assertTrue((self.dir / "ok.jsonl").exists())  # later sinks still run
        self.assertEqual(n.errors, problems)

    def test_timeout(self):
        slow = self.dir / "slow.py"
        slow.write_text("import time\ntime.sleep(5)\n", encoding="utf-8")
        n = Notifier((Sink(frozenset({"issue_opened"}), command=(sys.executable, str(slow))),), timeout=0.3)
        (problem,) = n.emit([EV])
        self.assertIn("timed out", problem)

    def test_no_shell_interpretation(self):
        marker = self.dir / "pwned"
        n = Notifier((Sink(frozenset({"issue_opened"}), command=(sys.executable, "-c", "pass", f"; touch {marker}")),))
        self.assertEqual(n.emit([EV]), [])
        self.assertFalse(marker.exists())


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        spec = GenSpec(rows=300, null_rate=0, invalid_rate=0.2, duplicate_rate=0.03, seed=7)
        self.cfg_path = write_project(self.dir, spec)
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        raw["notifications"] = [{"file": "out/events.jsonl"}]
        self.cfg_path.write_text(json.dumps(raw), encoding="utf-8")
        self.proj = load_project(self.cfg_path)
        self.cfg = self.proj.datasets[0]
        self.store = Store()
        self.addCleanup(self.store.close)
        self.notifier = Notifier(self.proj.notifications)
        self.events = self.dir / "out" / "events.jsonl"

    def read(self):
        if not self.events.exists():
            return []
        return [json.loads(x) for x in self.events.read_text(encoding="utf-8").splitlines()]

    def test_opened_then_resolved_then_failed(self):
        out = run_dataset(self.cfg, self.store, NOW, self.proj.output_dir, notifier=self.notifier)
        opened = [e for e in self.read() if e["type"] == "issue_opened"]
        self.assertEqual(len(opened), out.issues.opened)
        self.assertGreater(len(opened), 0)
        self.assertIn("family", opened[0]["data"])
        # rerun with identical input is skipped and must not re-notify
        run_dataset(self.cfg, self.store, NOW, self.proj.output_dir, notifier=self.notifier)
        self.assertEqual(len([e for e in self.read() if e["type"] == "issue_opened"]), len(opened))
        # clean data auto-resolves the issues and says so
        write_csv_file(self.cfg.path, GenSpec(rows=300, seed=1, null_rate=0, invalid_rate=0, duplicate_rate=0,
                                              end=datetime(2026, 10, 17, 8)))
        later = NOW + timedelta(hours=1)
        fixed = run_dataset(self.cfg, self.store, later, self.proj.output_dir, notifier=self.notifier)
        resolved = [e for e in self.read() if e["type"] == "issue_resolved"]
        self.assertEqual(len(resolved), fixed.issues.auto_resolved)
        # a missing file emits run_failed
        self.cfg.path.unlink()
        run_dataset(self.cfg, self.store, NOW + timedelta(hours=2), self.proj.output_dir, notifier=self.notifier)
        failed = [e for e in self.read() if e["type"] == "run_failed"]
        self.assertEqual(len(failed), 1)
        self.assertIn("not found", failed[0]["data"]["error"])

    def test_cli_warns_on_hook_failure_but_run_succeeds(self):
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        raw["notifications"] = [{"command": ["definitely-not-a-command-xyz"]}]
        self.cfg_path.write_text(json.dumps(raw), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["run", str(self.cfg_path), "--now", "2026-10-17T09:00:00"])
        self.assertEqual(code, 0)
        self.assertIn("warning: notification failed", err.getvalue())

    def test_project_config_validates_notifications(self):
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        raw["notifications"] = [{"command": "echo hi"}]
        with self.assertRaisesRegex(ConfigError, "argv list"):
            parse_project(raw, self.dir)


if __name__ == "__main__":
    unittest.main()
