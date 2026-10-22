import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dataforge.config import load_project, parse_project
from dataforge.engine import explain, run_dataset
from dataforge.errors import ConfigError, PathSecurityError
from dataforge.gen import GenSpec, generate, write_csv_file, write_project
from dataforge.issues import list_issues
from dataforge.scoring import metric_health
from dataforge.store import Store

NOW = datetime(2026, 10, 17, 9, 0, tzinfo=timezone.utc)


class EngineBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.addCleanup(self.store.close)

    def project(self, **spec):
        cfg = write_project(self.dir, GenSpec(**{"rows": 600, **spec}))
        proj = load_project(cfg)
        return proj, proj.datasets[0]


class GeneratorTests(unittest.TestCase):
    def test_deterministic_and_seed_sensitive(self):
        a, b = generate(GenSpec(rows=50, seed=1)), generate(GenSpec(rows=50, seed=1))
        self.assertEqual(a, b)
        self.assertNotEqual(a, generate(GenSpec(rows=50, seed=2)))

    def test_files_are_byte_identical(self):
        with tempfile.TemporaryDirectory() as t:
            p1 = write_csv_file(Path(t) / "a.csv", GenSpec(rows=100, ragged_rate=0.05))
            p2 = write_csv_file(Path(t) / "b.csv", GenSpec(rows=100, ragged_rate=0.05))
            self.assertEqual(p1.read_bytes(), p2.read_bytes())


class RunTests(EngineBase):
    def test_clean_data_is_healthy(self):
        proj, cfg = self.project(null_rate=0.0, invalid_rate=0.0, duplicate_rate=0.0)
        out = run_dataset(cfg, self.store, NOW, proj.output_dir)
        self.assertEqual(out.status, "success")
        self.assertEqual(out.rows_total, 600)
        self.assertEqual(out.unhealthy, [], explain(out))
        self.assertEqual(out.issues.opened, 0)

    def test_dirty_data_raises_explainable_findings_and_issues(self):
        proj, cfg = self.project(null_rate=0.0, invalid_rate=0.2, duplicate_rate=0.05, seed=5)
        out = run_dataset(cfg, self.store, NOW, proj.output_dir)
        families = {m.family for m in out.unhealthy}
        self.assertIn("uniqueness", families)
        self.assertIn("validity", families)
        self.assertGreater(out.issues.opened, 0)
        findings = "\n".join(explain(out))
        self.assertIn("duplicate", findings)
        report = json.loads((out.report_dir / "quality_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["summary"]["unhealthy"], len(report["findings"]))
        rows = (out.report_dir / "row_errors.csv").read_text(encoding="utf-8").splitlines()
        self.assertGreater(len(rows), 5)
        self.assertEqual(rows[0], "row,column,code,message,value,metric_id")

    def test_rerun_same_input_is_a_noop(self):
        proj, cfg = self.project(invalid_rate=0.2, seed=6)
        first = run_dataset(cfg, self.store, NOW, proj.output_dir)
        issues_before = list_issues(self.store)
        again = run_dataset(cfg, self.store, NOW + timedelta(hours=1), proj.output_dir)
        self.assertEqual((again.status, again.run_id), ("skipped", first.run_id))
        self.assertEqual(list_issues(self.store), issues_before)
        self.assertEqual(len(self.store.runs()), 1)
        forced = run_dataset(cfg, self.store, NOW + timedelta(hours=1), proj.output_dir, force=True)
        self.assertEqual(forced.status, "success")
        self.assertEqual(len(self.store.runs()), 2)
        self.assertEqual(len([i for i in list_issues(self.store) if i["status"] == "open"]),
                         len(first.unhealthy))  # no duplicate issues after a forced re-run

    def test_force_always_records_a_run_even_at_the_same_instant(self):
        proj, cfg = self.project(invalid_rate=0.1, seed=12)
        a = run_dataset(cfg, self.store, NOW, proj.output_dir, force=True)
        b = run_dataset(cfg, self.store, NOW, proj.output_dir, force=True)
        c = run_dataset(cfg, self.store, NOW, proj.output_dir, force=True)
        self.assertEqual([a.status, b.status, c.status], ["success"] * 3)
        self.assertEqual(len({a.run_id, b.run_id, c.run_id}), 3)
        self.assertEqual(len(self.store.runs()), 3)
        again = run_dataset(cfg, self.store, NOW, proj.output_dir)  # plain rerun is still a no-op
        self.assertEqual(again.status, "success")  # first non-forced run of this input is new...
        self.assertEqual(run_dataset(cfg, self.store, NOW, proj.output_dir).status, "skipped")

    def test_reports_are_deterministic(self):
        proj, cfg = self.project(invalid_rate=0.1, seed=8)
        out1 = run_dataset(cfg, self.store, NOW, proj.output_dir)
        a = (out1.report_dir / "quality_report.json").read_bytes()
        other = Store()
        self.addCleanup(other.close)
        out2 = run_dataset(cfg, other, NOW, self.dir / "out2")
        self.assertEqual(a, (out2.report_dir / "quality_report.json").read_bytes())
        self.assertEqual((out1.report_dir / "row_errors.csv").read_bytes(),
                         (out2.report_dir / "row_errors.csv").read_bytes())

    def test_drift_detected_on_second_dataset_version(self):
        proj, cfg = self.project(null_rate=0.0, invalid_rate=0.0, duplicate_rate=0.0)
        run_dataset(cfg, self.store, NOW, proj.output_dir)  # establishes baseline
        write_csv_file(cfg.path, GenSpec(rows=600, seed=43, null_rate=0.0, invalid_rate=0.0,
                                         duplicate_rate=0.0, amount_mean=200.0))
        out = run_dataset(cfg, self.store, NOW + timedelta(hours=1), proj.output_dir)
        drift = [m for m in out.metrics if m.family == "distribution"][0]
        self.assertFalse(drift.healthy)
        self.assertIn("PSI", drift.detail)

    def test_stale_data_flags_pipeline_reliability_and_recovers(self):
        proj, cfg = self.project(null_rate=0.0, invalid_rate=0.0, duplicate_rate=0.0)
        late = NOW + timedelta(days=3)
        stale = run_dataset(cfg, self.store, late, proj.output_dir)
        self.assertEqual([m.family for m in stale.unhealthy], ["pipeline_reliability"])
        write_csv_file(cfg.path, GenSpec(rows=600, seed=44, null_rate=0.0, invalid_rate=0.0,
                                         duplicate_rate=0.0, end=late - timedelta(hours=1)))
        fixed = run_dataset(cfg, self.store, late + timedelta(hours=1), proj.output_dir)
        self.assertEqual(fixed.issues.auto_resolved, 1)
        self.assertEqual([i["status"] for i in list_issues(self.store)], ["resolved"])

    def test_ragged_rows_are_quarantined_and_reported(self):
        proj, cfg = self.project(ragged_rate=0.1, null_rate=0.0, invalid_rate=0.0, duplicate_rate=0.0)
        out = run_dataset(cfg, self.store, NOW, proj.output_dir)
        self.assertGreater(out.rows_quarantined, 20)
        self.assertEqual(out.rows_total + out.rows_quarantined, 600)
        self.assertIn("quarantined", (out.report_dir / "row_errors.csv").read_text(encoding="utf-8"))

    def test_missing_file_records_failed_run_and_opens_issue(self):
        proj, cfg = self.project()
        cfg.path.unlink()
        out = run_dataset(cfg, self.store, NOW, proj.output_dir)
        self.assertEqual(out.status, "failed")
        self.assertIn("not found", out.error)
        (issue,) = list_issues(self.store)
        self.assertEqual(issue["family"], "pipeline_reliability")
        self.assertEqual(self.store.runs()[0]["status"], "failed")

    def test_schema_drift_in_source_columns(self):
        proj, cfg = self.project(null_rate=0.0, invalid_rate=0.0, duplicate_rate=0.0)
        text = cfg.path.read_text(encoding="utf-8").replace("status", "state", 1)
        cfg.path.write_text(text, encoding="utf-8")
        out = run_dataset(cfg, self.store, NOW, proj.output_dir)
        conformance = [m for m in out.metrics if m.column == "schema"][0]
        self.assertFalse(conformance.healthy)
        self.assertIn("missing ['status']", conformance.detail)

    def test_metric_health_after_run(self):
        proj, cfg = self.project(null_rate=0.0, invalid_rate=0.0, duplicate_rate=0.0)
        run_dataset(cfg, self.store, NOW, proj.output_dir)
        rows = {r["family"]: r for r in metric_health(self.store)}
        self.assertEqual(rows["validity"]["pct_healthy"], 1.0)
        self.assertGreater(rows["completeness"]["metrics"], 0)

    def test_jsonl_source(self):
        from dataforge.gen import write_jsonl_file
        proj, cfg = self.project(null_rate=0.0, invalid_rate=0.0, duplicate_rate=0.0)
        spec = GenSpec(rows=300, null_rate=0.0, invalid_rate=0.0, duplicate_rate=0.0)
        path = write_jsonl_file(self.dir / "data" / "orders.jsonl", spec)
        out = run_dataset(replace(cfg, path=path, format=None), self.store, NOW, proj.output_dir)
        self.assertEqual((out.status, out.rows_total), ("success", 300))
        self.assertEqual(out.unhealthy, [], explain(out))


class ConfigTests(EngineBase):
    def raw(self, **overrides):
        write_project(self.dir, GenSpec(rows=5))
        cfg = json.loads((self.dir / "dataforge.json").read_text(encoding="utf-8"))
        cfg["datasets"][0].update(overrides)
        return cfg

    def test_valid(self):
        proj = parse_project(self.raw(), self.dir)
        self.assertEqual(proj.dataset("orders").freshness["column"], "created_at")
        with self.assertRaises(ConfigError):
            proj.dataset("nope")

    def test_rejections(self):
        cases = [
            ({"bogus": 1}, "unknown keys"),
            ({"freshness": {"column": "nope", "max_age_hours": 1}}, "unknown field"),
            ({"freshness": {"column": "created_at"}}, "expected"),
            ({"completeness": {"max_null_rate": 2}}, "must be a number"),
            ({"chunk_size": 0}, "positive integer"),
            ({"rules": {"a": 3}}, "expression"),
            ({"schema": "schemas/missing.json"}, "file not found"),
        ]
        for override, msg in cases:
            with self.subTest(override=override), self.assertRaisesRegex(ConfigError, msg):
                parse_project(self.raw(**override), self.dir)

    def test_path_traversal_rejected(self):
        with self.assertRaises(PathSecurityError):
            parse_project(self.raw(path="../../etc/passwd"), self.dir)

    def test_top_level_problems(self):
        for raw, msg in [([], "expected an object"), ({"datasets": []}, "non-empty"),
                         ({"datasets": [1]}, "expected an object"), ({"x": 1}, "unknown keys")]:
            with self.subTest(raw=raw), self.assertRaisesRegex(ConfigError, msg):
                parse_project(raw, self.dir)
        with self.assertRaisesRegex(ConfigError, "not found"):
            load_project(self.dir / "absent.json")
        bad = self.dir / "bad.json"
        bad.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(ConfigError, "invalid JSON"):
            load_project(bad)

    def test_duplicate_dataset_names(self):
        raw = self.raw()
        raw["datasets"].append(dict(raw["datasets"][0]))
        with self.assertRaisesRegex(ConfigError, "duplicate"):
            parse_project(raw, self.dir)


if __name__ == "__main__":
    unittest.main()
