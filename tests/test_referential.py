import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from dataforge.checks import build_context
from dataforge.checks.referential import ReferenceCheck, load_reference_keys
from dataforge.config import parse_project
from dataforge.engine import build_checks, run_dataset
from dataforge.errors import ConfigError, IngestError
from dataforge.gen import GenSpec, write_project
from dataforge.schema import Field, Schema
from dataforge.store import Store

NOW = datetime(2026, 10, 17, 9, tzinfo=timezone.utc)
ORDERS = Schema.from_dict({"name": "o", "fields": [{"name": "customer_id", "type": "integer"}]})


class LoadTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_keys_are_coerced_to_local_type_and_junk_skipped(self):
        p = self.dir / "c.csv"
        p.write_text("id,name\n1,a\n02,b\n x ,c\n,d\n3.0,e\n", encoding="utf-8")
        keys = load_reference_keys(p, "id", Field("customer_id", "integer"))
        self.assertEqual(keys, frozenset({1, 2}))  # "02" -> 2; "x", "" and "3.0" (string) are skipped

    def test_missing_key_column(self):
        p = self.dir / "c.csv"
        p.write_text("id,name\n1,a\n", encoding="utf-8")
        with self.assertRaisesRegex(IngestError, "no column 'nope'"):
            load_reference_keys(p, "nope", Field("x", "integer"))

    def test_check_counts_orphans_and_ignores_nulls(self):
        check = ReferenceCheck("o", "customer_id", "c.csv.id", frozenset({1, 2, 3}))
        for i, raw in enumerate([{"customer_id": 1}, {"customer_id": 9}, {"customer_id": ""}, {"customer_id": "x"},
                                 {"customer_id": 3}, {"customer_id": 8}], 1):
            check.observe(build_context(ORDERS, i, raw))
        (m,) = check.results()
        self.assertEqual((m.total, m.failures, m.healthy), (4, 2, False))
        self.assertEqual(m.violations[0].code, "orphan_reference")
        self.assertEqual(m.covers, ("customer_id",))
        self.assertIn("2/4 values missing from c.csv.id", m.detail)

    def test_tolerance(self):
        check = ReferenceCheck("o", "customer_id", "c", frozenset({1}), max_failure_rate=0.5)
        for i, v in enumerate([1, 1, 2], 1):
            check.observe(build_context(ORDERS, i, {"customer_id": v}))
        self.assertTrue(check.results()[0].healthy)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.addCleanup(self.store.close)
        write_project(self.dir, GenSpec(rows=200, null_rate=0, invalid_rate=0, duplicate_rate=0))
        ids = "\n".join(str(i) for i in range(1, 201))
        (self.dir / "data" / "ids.csv").write_text("id\n" + ids + "\n", encoding="utf-8")

    def config(self, **ref):
        raw = json.loads((self.dir / "dataforge.json").read_text(encoding="utf-8"))
        raw["datasets"][0]["references"] = [{"column": "order_id", "path": "data/ids.csv", "key": "id", **ref}]
        return parse_project(raw, self.dir)

    def test_full_reference_passes_and_is_wired_into_metrics(self):
        proj = self.config()
        out = run_dataset(proj.datasets[0], self.store, NOW, proj.output_dir)
        ref = [m for m in out.metrics if m.column == "ref:order_id"][0]
        self.assertTrue(ref.healthy, ref.detail)
        self.assertEqual(out.unhealthy, [])

    def test_missing_ids_flagged_and_reference_change_creates_new_run(self):
        proj = self.config()
        cfg = proj.datasets[0]
        first = run_dataset(cfg, self.store, NOW, proj.output_dir)
        ids = "\n".join(str(i) for i in range(1, 150))
        (self.dir / "data" / "ids.csv").write_text("id\n" + ids + "\n", encoding="utf-8")
        second = run_dataset(cfg, self.store, NOW, proj.output_dir)
        self.assertEqual(second.status, "success")  # not skipped: reference content is part of the run id
        self.assertNotEqual(first.run_id, second.run_id)
        ref = [m for m in second.metrics if m.column == "ref:order_id"][0]
        self.assertEqual(ref.failures, 51)
        self.assertIn("orphan_reference", (second.report_dir / "row_errors.csv").read_text(encoding="utf-8"))

    def test_missing_reference_file_fails_the_run(self):
        proj = self.config()
        (self.dir / "data" / "ids.csv").unlink()
        out = run_dataset(proj.datasets[0], self.store, NOW, proj.output_dir)
        self.assertEqual(out.status, "failed")

    def test_validate_catches_broken_reference(self):
        proj = self.config()
        (self.dir / "data" / "ids.csv").write_text("other\n1\n", encoding="utf-8")
        with self.assertRaises(IngestError):
            build_checks(proj.datasets[0], self.store, NOW)


class ConfigTests(unittest.TestCase):
    def test_rejections(self):
        with tempfile.TemporaryDirectory() as t:
            write_project(t, GenSpec(rows=5))
            base = json.loads((Path(t) / "dataforge.json").read_text(encoding="utf-8"))
            for refs, msg in [("x", "expected a list"), ([1], "allowed keys"),
                              ([{"column": "order_id", "path": "p.csv"}], "key: required"),
                              ([{"column": "nope", "path": "p.csv", "key": "k"}], "unknown field"),
                              ([{"column": "order_id", "path": "p.csv", "key": "k", "x": 1}], "allowed keys"),
                              ([{"column": "order_id", "path": "p.csv", "key": "k", "max_failure_rate": 3}], "number")]:
                with self.subTest(refs=refs):
                    raw = json.loads(json.dumps(base))
                    raw["datasets"][0]["references"] = refs
                    with self.assertRaisesRegex(ConfigError, msg):
                        parse_project(raw, Path(t))


if __name__ == "__main__":
    unittest.main()
