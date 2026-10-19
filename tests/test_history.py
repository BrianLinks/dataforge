import contextlib
import io
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dataforge.cli import main
from dataforge.config import load_project
from dataforge.engine import run_dataset
from dataforge.gen import GenSpec, write_csv_file, write_project
from dataforge.scoring import known_metric_ids, metric_trend, run_history, sparkline
from dataforge.store import Store

NOW = datetime(2026, 10, 10, 9, tzinfo=timezone.utc)


class SparklineTests(unittest.TestCase):
    def test_shapes(self):
        self.assertEqual(sparkline([]), "")
        self.assertEqual(sparkline([None, None]), "")
        self.assertEqual(sparkline([0, 1]), "▁█")
        self.assertEqual(sparkline([5, 5, 5]), "▄▄▄")
        self.assertEqual(sparkline([0, None, 1]), "▁ █")
        self.assertEqual(len(sparkline([float(i) for i in range(30)])), 30)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        proj = load_project(write_project(self.dir, GenSpec(rows=300)))
        self.cfg_path = str(self.dir / "dataforge.json")
        cfg = proj.datasets[0]
        with Store(proj.database) as store:
            for d in range(4):
                write_csv_file(cfg.path, GenSpec(rows=300, seed=50 + d, invalid_rate=0.01 * (d + 1),
                                                 end=(NOW + timedelta(days=d)).replace(tzinfo=None)))
                run_dataset(cfg, store, NOW + timedelta(days=d, hours=1), proj.output_dir)
            cfg.path.unlink()
            run_dataset(cfg, store, NOW + timedelta(days=4), proj.output_dir)  # a failed run
        self.store = Store(proj.database)
        self.addCleanup(self.store.close)

    def test_run_history_order_counts_and_failed_run(self):
        rows = run_history(self.store)
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["status"], "failed")
        self.assertEqual(rows[0]["metrics"], 0)
        self.assertEqual([r["status"] for r in rows[1:]], ["success"] * 4)
        self.assertGreater(rows[1]["metrics"], 10)
        self.assertLessEqual(rows[1]["healthy"], rows[1]["metrics"])
        self.assertEqual(len(run_history(self.store, limit=2)), 2)
        self.assertEqual(run_history(self.store, dataset="nope"), [])

    def test_metric_trend_and_ids(self):
        ids = known_metric_ids(self.store, "orders")
        self.assertIn("orders:validity:amount", ids)
        trend = metric_trend(self.store, "orders:validity:amount")
        self.assertEqual(len(trend), 4)
        self.assertEqual([t["started_at"] for t in trend], sorted(t["started_at"] for t in trend))
        self.assertEqual(known_metric_ids(self.store, "other"), [])

    def test_cli(self):
        def cli(*a):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                return main(list(a)), out.getvalue()

        code, out = cli("history", self.cfg_path)
        self.assertEqual(code, 0)
        self.assertIn("failed", out)
        self.assertEqual(len(out.strip().splitlines()), 6)  # header + 5 runs
        code, out = cli("history", self.cfg_path, "--metric", "validity:amount")
        self.assertEqual(code, 0)
        self.assertIn("orders:validity:amount", out)
        self.assertIn("runs healthy", out)
        self.assertEqual(cli("history", self.cfg_path, "--metric", "zzz")[0], 2)


if __name__ == "__main__":
    unittest.main()
