"""Onboarding walkthrough as a test: infer a schema from day 1, then catch day 2's problems."""
import importlib.util
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dataforge.compare import compare_sources
from dataforge.config import load_project
from dataforge.engine import explain, run_dataset
from dataforge.issues import list_issues
from dataforge.profile import infer_schema, profile_source
from dataforge.store import Store

ROOT = Path(__file__).resolve().parents[1] / "examples" / "weblogs"
DAY1_NOW = datetime(2026, 10, 17, 6, tzinfo=timezone.utc)


def load_generator():
    spec = importlib.util.spec_from_file_location("weblogs_generate", ROOT / "generate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WeblogsWalkthroughTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        load_generator().generate(self.dir / "data", seed=3)
        self.day1, self.day2 = self.dir / "data" / "access_day1.csv", self.dir / "data" / "access_day2.csv"
        # Step 1-2 of the walkthrough: profile day 1 and infer the schema from it.
        schema, renamed = infer_schema(profile_source(str(self.day1)), "access")
        self.assertEqual(renamed, {})
        (self.dir / "access.json").write_text(schema.to_json(), encoding="utf-8")
        live = self.dir / "data" / "access.csv"
        shutil.copy(self.day1, live)
        (self.dir / "dataforge.json").write_text(json.dumps({"datasets": [{
            "name": "access", "path": "data/access.csv", "schema": "access.json",
            "freshness": {"column": "ts", "max_age_hours": 24},
            "distribution": {"columns": ["latency_ms", "status", "bytes", "method"]},
        }]}), encoding="utf-8")
        self.proj = load_project(self.dir / "dataforge.json")
        self.cfg = self.proj.datasets[0]
        self.live = live
        self.store = Store()
        self.addCleanup(self.store.close)
        self.schema = schema

    @staticmethod
    def metric(outcome, family, column):
        return next(m for m in outcome.metrics if m.family == family and m.column == column)

    def test_inferred_schema_shape(self):
        s = self.schema
        self.assertTrue(s.field("request_id").unique)
        self.assertEqual(s.field("method").enum, ("DELETE", "GET", "POST", "PUT"))
        self.assertIsNone(s.field("path").enum)                     # 12 values: too many for an enum
        self.assertEqual((s.field("status").type, s.field("latency_ms").type, s.field("ts").type),
                         ("integer", "float", "datetime"))
        self.assertTrue(all(not f.nullable for f in s.fields))

    def test_day1_is_healthy_and_establishes_baselines(self):
        out = run_dataset(self.cfg, self.store, DAY1_NOW, self.proj.output_dir)
        self.assertEqual(out.status, "success")
        self.assertEqual(out.unhealthy, [], explain(out))
        self.assertEqual(sorted(self.store.get_baselines("access")), ["bytes", "latency_ms", "method", "status"])
        self.assertIn("baseline established", self.metric(out, "distribution", "latency_ms").detail)

    def test_day2_regression_error_burst_and_new_column_are_all_caught(self):
        run_dataset(self.cfg, self.store, DAY1_NOW, self.proj.output_dir)
        shutil.copy(self.day2, self.live)
        out = run_dataset(self.cfg, self.store, DAY1_NOW + timedelta(days=1), self.proj.output_dir)
        self.assertEqual(out.status, "success")
        latency = self.metric(out, "distribution", "latency_ms")
        status = self.metric(out, "distribution", "status")
        self.assertFalse(latency.healthy, latency.detail)
        self.assertFalse(status.healthy, status.detail)
        self.assertGreater(latency.value, 1.0)                      # latency roughly doubled: a big shift
        conformance = self.metric(out, "validity", "schema")
        self.assertFalse(conformance.healthy)
        self.assertIn("unexpected ['region']", conformance.detail)
        # Things that did NOT change must stay healthy: no false alarms.
        self.assertTrue(self.metric(out, "distribution", "method").healthy)
        self.assertTrue(self.metric(out, "distribution", "bytes").healthy)
        self.assertTrue(self.metric(out, "pipeline_reliability", "ts").healthy)
        self.assertEqual({m.metric_id.split(":")[-1] for m in out.unhealthy}, {"latency_ms", "status", "schema"})
        self.assertEqual(len([i for i in list_issues(self.store, status="open")]), 3)

    def test_compare_shows_the_day_over_day_difference(self):
        diff = compare_sources(str(self.day1), str(self.day2), ["request_id"])
        self.assertEqual((diff.added, diff.removed, diff.unchanged), (1200, 1200, 0))
        self.assertEqual(diff.columns_added, ["region"])
        same = compare_sources(str(self.day1), str(self.day1), ["request_id"])
        self.assertTrue(same.identical)

    def test_generator_is_deterministic(self):
        gen = load_generator()
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            gen.generate(a, seed=8, rows=100)
            gen.generate(b, seed=8, rows=100)
            for name in ("access_day1.csv", "access_day2.csv"):
                self.assertEqual((Path(a) / name).read_bytes(), (Path(b) / name).read_bytes())


if __name__ == "__main__":
    unittest.main()
