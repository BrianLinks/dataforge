import contextlib
import csv
import io
import itertools
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from dataforge.cli import main
from dataforge.config import load_project
from dataforge.engine import run_dataset
from dataforge.gen import GenSpec, write_csv_file, write_project
from dataforge.report import export_json, export_metrics_csv, latest_metrics
from dataforge.store import Store
from dataforge.watch import signature, watch

NOW = datetime(2026, 10, 17, 9, tzinfo=timezone.utc)
TICK = 2_000_000_000  # 2 s: coarser than any common filesystem timestamp granularity (NTFS 100 ns, FAT 2 s)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.cfg_path = write_project(self.dir, GenSpec(rows=200, null_rate=0, invalid_rate=0, duplicate_rate=0))
        self.proj = load_project(self.cfg_path)
        self.cfg = self.proj.datasets[0]
        self.store = Store()
        self.addCleanup(self.store.close)


class WatchTests(Base):
    def test_signature(self):
        self.assertIsNotNone(signature(self.cfg.path))
        self.assertIsNone(signature(self.dir / "absent"))

    def test_same_size_edit_with_identical_mtime_is_detected(self):
        """Coarse filesystem timestamps must not hide an edit (this failed on Windows before)."""
        path = self.dir / "f.bin"
        path.write_bytes(b"aaaaaaaa")
        os.utime(path, ns=(10**18, 10**18))
        before = signature(path)
        path.write_bytes(b"bbbbbbbb")                 # same size, different content
        os.utime(path, ns=(10**18, 10**18))           # ...and the timestamp is restored exactly
        after = signature(path)
        self.assertEqual(before[:2], after[:2])       # mtime and size cannot tell them apart
        self.assertNotEqual(before, after)            # the content digest can

    def test_large_files_are_fingerprinted_by_head_and_tail(self):
        import dataforge.watch as w
        old_limit, old_edge = w.FULL_HASH_LIMIT, w.EDGE_BYTES
        w.FULL_HASH_LIMIT, w.EDGE_BYTES = 100, 10
        self.addCleanup(setattr, w, "FULL_HASH_LIMIT", old_limit)
        self.addCleanup(setattr, w, "EDGE_BYTES", old_edge)
        path = self.dir / "big.bin"
        body = bytearray(b"x" * 1000)
        path.write_bytes(bytes(body))
        os.utime(path, ns=(10**18, 10**18))
        base = signature(path)
        for label, index in (("head", 3), ("tail", 997)):
            edited = bytearray(body)
            edited[index] = ord("y")
            path.write_bytes(bytes(edited))
            os.utime(path, ns=(10**18, 10**18))
            self.assertNotEqual(signature(path), base, f"{label} edit was missed")

    def test_unreadable_file_still_gets_a_signature(self):
        sig = signature(self.dir)  # a directory: stat works, open fails
        self.assertEqual(sig[2], "unreadable")

    def test_runs_first_then_only_on_change(self):
        polls = itertools.count(1)

        def mutate_after_two_polls(seconds):
            n = next(polls)
            if n == 2:
                write_csv_file(self.cfg.path, GenSpec(rows=200, seed=9, null_rate=0, invalid_rate=0, duplicate_rate=0))
                os.utime(self.cfg.path, ns=(10**18, 10**18 + n * TICK))  # a distinct mtime on any filesystem

        events = watch(self.proj, self.store, interval=0, cycles=4, sleep=mutate_after_two_polls, clock=lambda: NOW)
        self.assertEqual([(e.cycle, e.outcome.status) for e in events], [(1, "success"), (3, "success")])
        self.assertEqual(len(self.store.runs()), 2)

    def test_touched_but_identical_file_is_skipped_by_run_id(self):
        ticks = itertools.count(1)

        def touch(seconds):
            n = next(ticks)
            os.utime(self.cfg.path, ns=(10**18 + n * TICK, 10**18 + n * TICK))

        events = watch(self.proj, self.store, interval=0, cycles=3, sleep=touch, clock=lambda: NOW)
        self.assertEqual([e.outcome.status for e in events], ["success", "skipped", "skipped"])
        self.assertEqual(len(self.store.runs()), 1)

    def test_run_first_false_waits_for_a_change(self):
        events = watch(self.proj, self.store, interval=0, cycles=2, sleep=lambda s: None,
                       clock=lambda: NOW, run_first=False)
        self.assertEqual(events, [])

    def test_deleted_file_surfaces_failure_then_recovers(self):
        original = self.cfg.path.read_bytes()

        steps = itertools.count(1)

        def flip(seconds):
            if next(steps) == 1:
                self.cfg.path.unlink()
            else:
                self.cfg.path.write_bytes(original)

        seen = []
        watch(self.proj, self.store, interval=0, cycles=3, sleep=flip, clock=lambda: NOW, on_event=seen.append)
        self.assertEqual([e.outcome.status for e in seen], ["success", "failed", "skipped"])


class ExportTests(Base):
    def populate(self):
        write_csv_file(self.cfg.path, GenSpec(rows=200, seed=3, invalid_rate=0.2))
        run_dataset(self.cfg, self.store, NOW, self.proj.output_dir)

    def test_latest_metrics_and_csv(self):
        self.populate()
        rows = latest_metrics(self.store)
        self.assertTrue(all(r["dataset"] == "orders" for r in rows))
        text = export_metrics_csv(self.store)
        parsed = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(len(parsed), len(rows))
        self.assertEqual(list(parsed[0]), ["dataset", "run_id", "started_at", "metric_id", "family", "column",
                                           "total", "failures", "healthy", "value", "detail"])
        self.assertIn("False", {p["healthy"] for p in parsed})

    def test_json_export_structure_and_determinism(self):
        self.populate()
        payload = json.loads(export_json(self.store))
        self.assertEqual(set(payload), {"summary", "metrics", "issues"})
        self.assertEqual(len(payload["summary"]["health"]), 6)
        self.assertEqual(export_json(self.store), export_json(self.store))

    def test_empty_store(self):
        with Store() as empty:
            self.assertEqual(json.loads(export_json(empty))["metrics"], [])
            header = export_metrics_csv(empty).strip()
        self.assertEqual(header, ",".join(
            ["dataset", "run_id", "started_at", "metric_id", "family", "column", "total", "failures",
             "healthy", "value", "detail"]))


class CliTests(Base):
    def cli(self, *a):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            return main(list(a)), out.getvalue()

    def test_export_and_watch_commands(self):
        code, out = self.cli("run", str(self.cfg_path), "--now", "2026-10-17T09:00:00")
        self.assertEqual(code, 0)
        code, out = self.cli("export", str(self.cfg_path), "--format", "csv")
        self.assertIn("orders:completeness:order_id", out)
        dest = self.dir / "e.json"
        code, out = self.cli("export", str(self.cfg_path), "--out", str(dest))
        self.assertEqual(code, 0)
        self.assertIn("summary", json.loads(dest.read_text(encoding="utf-8")))
        code, out = self.cli("watch", str(self.cfg_path), "--interval", "0", "--cycles", "2")
        self.assertEqual(code, 0)
        self.assertIn("watching 1 dataset", out)
        self.assertIn("content unchanged", out)  # same input as the earlier `run`


if __name__ == "__main__":
    unittest.main()
