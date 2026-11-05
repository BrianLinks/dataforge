import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dataforge.cli import main
from dataforge.config import load_project, parse_project
from dataforge.engine import explain, run_dataset
from dataforge.errors import ConfigError
from dataforge.gen import GenSpec, write_csv_file, write_project
from dataforge.issues import list_issues
from dataforge.scoring import coverage
from dataforge.store import Store

NOW = datetime(2026, 10, 17, 9, tzinfo=timezone.utc)
CLEAN = {"null_rate": 0.0, "invalid_rate": 0.0, "duplicate_rate": 0.0}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        write_project(self.dir, GenSpec(rows=5))

    def raw(self, **dataset):
        cfg = json.loads((self.dir / "dataforge.json").read_text(encoding="utf-8"))
        cfg["datasets"][0].update(dataset)
        return cfg

    def parse(self, **dataset):
        return parse_project(self.raw(**dataset), self.dir).datasets[0]


class ConfigTests(Base):
    def test_valid_volume_and_aggregates(self):
        ds = self.parse(
            volume={"min_rows": 10, "max_rows": 1000, "max_change_pct": 40},
            aggregates=[
                {"column": "amount", "stat": "mean", "min": 50, "max": 150},
                {"column": "status", "stat": "distinct", "max": 6, "name": "status_kinds"},
                {"column": "created_at", "stat": "max", "min": "2026-01-01"},
            ])
        self.assertEqual(ds.volume, {"min_rows": 10.0, "max_rows": 1000.0, "max_change_pct": 40.0})
        self.assertEqual([a.label for a in ds.aggregates], ["mean_amount", "status_kinds", "max_created_at"])
        self.assertEqual(ds.aggregates[2].low, datetime(2026, 1, 1, tzinfo=timezone.utc))  # normalised to aware UTC

    def test_absent_keys_mean_no_volume_or_aggregate_checks(self):
        ds = self.parse(volume=None, aggregates=[])
        self.assertEqual((ds.volume, ds.aggregates), ({}, ()))

    def test_the_generated_demo_project_exercises_both(self):
        ds = self.parse()
        self.assertEqual(ds.volume, {"min_rows": 10.0, "max_change_pct": 50.0})
        self.assertEqual([a.label for a in ds.aggregates], ["mean_amount"])

    def test_volume_rejections(self):
        for bad, message in [
            ("x", "expected an object"), ({}, "expected an object"), ({"rows": 1}, "expected an object"),
            ({"min_rows": -1}, "must be a number"), ({"min_rows": True}, "must be a number"),
            ({"min_rows": "5"}, "must be a number"), ({"min_rows": 9, "max_rows": 3}, "greater than max_rows"),
            ({"max_change_pct": 2e6}, "must be a number"),
        ]:
            with self.subTest(bad=bad), self.assertRaisesRegex(ConfigError, message):
                self.parse(volume=bad)

    def test_aggregate_rejections(self):
        ok = {"column": "amount", "stat": "mean", "min": 1}
        cases = [
            ("x", "expected a list"), ([1], "allowed keys"), ([{**ok, "extra": 1}], "allowed keys"),
            ([{**ok, "column": "nope"}], "must name a schema field"),
            ([{**ok, "column": 5}], "must name a schema field"),
            ([{**ok, "stat": "median"}], "choose from"),
            ([{"column": "status", "stat": "mean", "min": 1}], "needs an integer or float column"),
            ([{"column": "status", "stat": "min", "min": "a"}], "needs a numeric, date or datetime column"),
            ([{"column": "amount", "stat": "mean"}], "at least one of min or max"),
            ([{**ok, "min": True}], "must be a number"), ([{**ok, "min": "5"}], "must be a number"),
            ([{"column": "status", "stat": "distinct", "min": -1}], "must not be negative"),
            ([{"column": "created_at", "stat": "max", "min": 5}], "ISO date or datetime string"),
            ([{"column": "created_at", "stat": "max", "min": "not a date"}], "not an ISO"),
            ([{**ok, "min": 9, "max": 3}], "min is greater than max"),
            ([{**ok, "name": "bad name"}], "must be an identifier"),
            ([ok, ok], "duplicate aggregate name"),
            ([{**ok, "name": "rule_1"}], "clashes with a rule name"),
        ]
        for bad, message in cases:
            with self.subTest(bad=bad), self.assertRaisesRegex(ConfigError, message):
                self.parse(aggregates=bad)

    def test_name_cannot_clash_with_a_configured_rule(self):
        with self.assertRaisesRegex(ConfigError, "clashes with a rule name"):
            self.parse(rules={"big": "amount > 1"},
                       aggregates=[{"column": "amount", "stat": "mean", "min": 1, "name": "big"}])

    def test_validate_command_accepts_the_new_keys(self):
        cfg = self.raw(volume={"min_rows": 1}, aggregates=[{"column": "amount", "stat": "mean", "min": 0}])
        (self.dir / "dataforge.json").write_text(json.dumps(cfg), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["validate", str(self.dir / "dataforge.json")])
        self.assertEqual(code, 0)


class EngineTests(Base):
    def setUp(self):
        super().setUp()
        self.store = Store()
        self.addCleanup(self.store.close)

    def project(self, **dataset):
        cfg = self.raw(**dataset)
        cfg["datasets"][0].pop("freshness", None)
        (self.dir / "dataforge.json").write_text(json.dumps(cfg), encoding="utf-8")
        proj = load_project(self.dir / "dataforge.json")
        return proj, proj.datasets[0]

    def write(self, cfg, rows, seed=1, **spec):
        write_csv_file(cfg.path, GenSpec(rows=rows, seed=seed, **{**CLEAN, **spec}))

    def metric(self, out, family, column):
        return next(m for m in out.metrics if m.family == family and m.column == column)

    def test_volume_drop_is_caught_then_recovers(self):
        proj, cfg = self.project(volume={"min_rows": 100, "max_change_pct": 30})
        self.write(cfg, 200)
        first = run_dataset(cfg, self.store, NOW, proj.output_dir)
        self.assertTrue(self.metric(first, "pipeline_reliability", "_rows").healthy, explain(first))
        self.write(cfg, 80, seed=2)
        drop = run_dataset(cfg, self.store, NOW + timedelta(hours=1), proj.output_dir)
        rows = self.metric(drop, "pipeline_reliability", "_rows")
        self.assertFalse(rows.healthy)
        self.assertIn("below the minimum of 100", rows.detail)
        self.assertIn("-60.0% vs the previous run (200 rows)", rows.detail)
        self.assertIn("changed by more than 30%", rows.detail)
        self.assertIn("_rows", "\n".join(explain(drop)))
        self.assertEqual([i["family"] for i in list_issues(self.store, status="open")], ["pipeline_reliability"])
        self.write(cfg, 210, seed=3)
        back = run_dataset(cfg, self.store, NOW + timedelta(hours=2), proj.output_dir)
        self.assertTrue(self.metric(back, "pipeline_reliability", "_rows").healthy, explain(back))
        self.assertEqual(back.issues.auto_resolved, 1)

    def test_volume_compares_with_the_last_successful_run_not_a_failed_one(self):
        proj, cfg = self.project(volume={"max_change_pct": 10})
        self.write(cfg, 100)
        run_dataset(cfg, self.store, NOW, proj.output_dir)
        cfg.path.unlink()
        self.assertEqual(run_dataset(cfg, self.store, NOW + timedelta(hours=1), proj.output_dir).status, "failed")
        self.write(cfg, 100, seed=2)
        again = run_dataset(cfg, self.store, NOW + timedelta(hours=2), proj.output_dir)
        detail = self.metric(again, "pipeline_reliability", "_rows").detail
        self.assertIn("+0.0% vs the previous run (100 rows)", detail)

    def test_aggregates_catch_drift_in_the_mean_and_a_growing_category_set(self):
        proj, cfg = self.project(aggregates=[
            {"column": "amount", "stat": "mean", "min": 100, "max": 140},
            {"column": "status", "stat": "distinct", "max": 4},
            {"column": "order_id", "stat": "count", "min": 150, "name": "ids_present"},
        ])
        self.write(cfg, 200)
        healthy = run_dataset(cfg, self.store, NOW, proj.output_dir)
        self.assertEqual(healthy.unhealthy, [], explain(healthy))
        self.write(cfg, 200, seed=2, amount_mean=220.0)
        drifted = run_dataset(cfg, self.store, NOW + timedelta(hours=1), proj.output_dir)
        mean = self.metric(drifted, "custom", "mean_amount")
        self.assertFalse(mean.healthy)
        self.assertRegex(mean.detail, r"mean\(amount\) = 2[0-3]\d\.\d+, expected 100\.\.140")
        self.assertTrue(self.metric(drifted, "custom", "ids_present").healthy)
        self.assertIn("custom", [i["family"] for i in list_issues(self.store, status="open")])

    def test_coverage_counts_aggregate_columns_but_not_the_volume_metric(self):
        proj, cfg = self.project(volume={"min_rows": 1},
                                 aggregates=[{"column": "amount", "stat": "mean", "min": 0}])
        self.write(cfg, 50)
        run_dataset(cfg, self.store, NOW, proj.output_dir)
        by_family = coverage(self.store)["by_family"]
        self.assertEqual(by_family["pipeline_reliability"], 0.0)   # volume alone is not freshness coverage
        self.assertGreater(by_family["custom"], 0.0)               # the aggregate protects the amount column

    def test_changing_the_thresholds_is_a_new_run_and_the_same_input_is_a_noop(self):
        proj, cfg = self.project(volume={"min_rows": 1})
        self.write(cfg, 60)
        first = run_dataset(cfg, self.store, NOW, proj.output_dir)
        self.assertEqual(run_dataset(cfg, self.store, NOW, proj.output_dir).status, "skipped")
        proj2, cfg2 = self.project(volume={"min_rows": 2})
        second = run_dataset(cfg2, self.store, NOW, proj2.output_dir)
        self.assertEqual(second.status, "success")
        self.assertNotEqual(first.run_id, second.run_id)


if __name__ == "__main__":
    unittest.main()
