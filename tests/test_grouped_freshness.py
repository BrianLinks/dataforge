import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from dataforge.checks import FreshnessCheck, build_context
from dataforge.config import parse_project
from dataforge.engine import run_dataset
from dataforge.errors import ConfigError, SchemaError
from dataforge.schema import Schema
from dataforge.store import Store

NOW = datetime(2026, 10, 17, 12, 0, tzinfo=timezone.utc)
SCHEMA = Schema.from_dict({"name": "t", "fields": [
    {"name": "device", "type": "string"}, {"name": "ts", "type": "datetime"}, {"name": "v", "type": "float"}]})


def feed(check, rows):
    for i, raw in enumerate(rows, 1):
        check.observe(build_context(SCHEMA, i, raw))
    (metric,) = check.results()
    return metric


class GroupedFreshnessTests(unittest.TestCase):
    def test_one_silent_device_is_caught_though_dataset_looks_fresh(self):
        rows = [{"device": f"d{i}", "ts": "2026-10-17T11:00:00Z"} for i in range(9)]
        rows.append({"device": "dead", "ts": "2026-10-10T00:00:00Z"})
        plain = feed(FreshnessCheck("t", SCHEMA, "ts", 24, NOW), rows)
        grouped = feed(FreshnessCheck("t", SCHEMA, "ts", 24, NOW, group_by="device"), rows)
        self.assertTrue(plain.healthy)               # the dataset-level test cannot see it
        self.assertFalse(grouped.healthy)
        self.assertEqual((grouped.total, grouped.failures), (10, 1))
        self.assertIn("1/10 device groups stale", grouped.detail)
        self.assertIn("dead", grouped.detail)
        self.assertEqual(grouped.violations[0].code, "stale_group")
        self.assertEqual(grouped.violations[0].value, "dead")

    def test_uses_each_groups_newest_record_not_its_oldest(self):
        rows = [{"device": "a", "ts": "2026-10-01T00:00:00Z"}, {"device": "a", "ts": "2026-10-17T11:30:00Z"}]
        self.assertTrue(feed(FreshnessCheck("t", SCHEMA, "ts", 24, NOW, group_by="device"), rows).healthy)

    def test_tolerance(self):
        rows = [{"device": f"d{i}", "ts": "2026-10-17T11:00:00Z"} for i in range(9)]
        rows.append({"device": "old", "ts": "2026-01-01T00:00:00Z"})
        strict = feed(FreshnessCheck("t", SCHEMA, "ts", 24, NOW, group_by="device"), rows)
        lenient = feed(FreshnessCheck("t", SCHEMA, "ts", 24, NOW, group_by="device", max_stale_rate=0.1), rows)
        self.assertEqual((strict.healthy, lenient.healthy), (False, True))

    def test_null_group_and_null_timestamp_rows_are_ignored(self):
        rows = [{"device": "", "ts": "2020-01-01T00:00:00Z"}, {"device": "a", "ts": ""},
                {"device": "a", "ts": "2026-10-17T11:00:00Z"}]
        metric = feed(FreshnessCheck("t", SCHEMA, "ts", 24, NOW, group_by="device"), rows)
        self.assertEqual((metric.total, metric.healthy), (1, True))

    def test_reported_violations_are_capped_and_worst_first(self):
        rows = [{"device": f"d{i:03d}", "ts": f"2026-09-{(i % 27) + 1:02d}T00:00:00Z"} for i in range(60)]
        metric = feed(FreshnessCheck("t", SCHEMA, "ts", 24, NOW, group_by="device"), rows)
        self.assertEqual(metric.failures, 60)
        self.assertEqual(len(metric.violations), 20)
        ages = [float(v.message.split()[3].rstrip("h")) for v in metric.violations]
        self.assertEqual(ages, sorted(ages, reverse=True))

    def test_no_timestamps_still_unhealthy_and_unknown_group_column_rejected(self):
        metric = feed(FreshnessCheck("t", SCHEMA, "ts", 24, NOW, group_by="device"), [{"device": "a"}])
        self.assertFalse(metric.healthy)
        with self.assertRaises(SchemaError):
            FreshnessCheck("t", SCHEMA, "ts", 24, NOW, group_by="nope")

    def test_covers_the_timestamp_column(self):
        self.assertEqual(feed(FreshnessCheck("t", SCHEMA, "ts", 24, NOW), [{"device": "a"}]).covers, ("ts",))


class ConfigAndEngineTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        (self.dir / "s.json").write_text(json.dumps(SCHEMA.to_dict()), encoding="utf-8")
        (self.dir / "d.csv").write_text(
            "device,ts,v\na,2026-10-17T11:00:00Z,1\nb,2026-10-01T00:00:00Z,2\n", encoding="utf-8")

    def project(self, freshness):
        return parse_project({"datasets": [{"name": "t", "path": "d.csv", "schema": "s.json",
                                            "freshness": freshness}]}, self.dir)

    def test_config_validation(self):
        base = {"column": "ts", "max_age_hours": 24}
        self.assertIsNotNone(self.project({**base, "group_by": "device", "max_stale_rate": 0.5}))
        for bad, msg in [({**base, "group_by": "nope"}, "unknown field"), ({**base, "max_stale_rate": 2}, "number"),
                         ({**base, "extra": 1}, "expected"), ({"column": "ts"}, "expected")]:
            with self.subTest(bad=bad), self.assertRaisesRegex(ConfigError, msg):
                self.project(bad)

    def test_engine_flags_the_stale_device(self):
        proj = self.project({"column": "ts", "max_age_hours": 24, "group_by": "device"})
        with Store() as store:
            out = run_dataset(proj.datasets[0], store, NOW, proj.output_dir)
        metric = next(m for m in out.metrics if m.family == "pipeline_reliability" and m.column == "ts")
        self.assertFalse(metric.healthy)
        self.assertIn("1/2 device groups stale", metric.detail)
        self.assertIn("stale_group", (out.report_dir / "row_errors.csv").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
