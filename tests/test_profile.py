import json
import math
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from dataforge.checks import CompletenessCheck, UniquenessCheck, ValidityCheck, build_context
from dataforge.gen import GenSpec, write_csv_file
from dataforge.ingest import open_source
from dataforge.profile import (
    ColumnAccumulator, detect_type, infer_schema, merge_types, profile_source, safe_name,
)
from tests.props import forall


class TypeTests(unittest.TestCase):
    def test_detect_type(self):
        cases = {"42": "integer", "-3.5": "float", "true": "boolean", "No": "boolean",
                 "2026-01-02": "date", "2026-01-02T10:00:00": "datetime", "2026-01-02 10:00": "datetime",
                 "hello": "string", "1_000": "string", "0": "integer"}
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(detect_type(raw), want)
        self.assertEqual(detect_type(True), "boolean")
        self.assertEqual(detect_type(3), "integer")
        self.assertEqual(detect_type(2.5), "float")
        self.assertEqual(detect_type({"a": 1}), "string")

    def test_merge(self):
        self.assertEqual(merge_types(Counter({"integer": 3, "float": 1})), "float")
        self.assertEqual(merge_types(Counter({"date": 2, "datetime": 1})), "datetime")
        self.assertEqual(merge_types(Counter({"integer": 3, "string": 1})), "string")
        self.assertEqual(merge_types(Counter()), "string")


class AccumulatorTests(unittest.TestCase):
    def test_numeric_statistics_match_reference_property(self):
        def prop(values):
            acc = ColumnAccumulator("x")
            for v in values:
                acc.observe(v)
            p = acc.finish()
            mean = sum(values) / len(values)
            sd = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
            self.assertAlmostEqual(p.mean, mean, places=6)
            self.assertAlmostEqual(p.stdev, sd, places=6)
            self.assertEqual((p.minimum, p.maximum), (min(values), max(values)))

        forall(lambda r: [r.uniform(-1e4, 1e4) for _ in range(r.randint(1, 200))], prop)

    def test_nulls_lengths_and_top_values(self):
        acc = ColumnAccumulator("s")
        for v in ["a", "bb", "bb", "", None, "ccc", "bb"]:
            acc.observe(v)
        p = acc.finish()
        self.assertEqual((p.count, p.nulls, p.non_null), (7, 2, 5))
        self.assertEqual((p.min_length, p.max_length), (1, 3))
        self.assertEqual(p.top_values[0], ("bb", 3))
        self.assertEqual(p.inferred_type, "string")
        self.assertIsNone(p.mean)
        self.assertAlmostEqual(p.null_rate, 2 / 7)

    def test_distinct_cap(self):
        import dataforge.profile.stats as stats
        old = stats.DISTINCT_CAP
        stats.DISTINCT_CAP = 10
        self.addCleanup(setattr, stats, "DISTINCT_CAP", old)
        acc = ColumnAccumulator("s")
        for i in range(50):
            acc.observe(f"v{i}")
        self.assertTrue(acc.finish().distinct_capped)

    def test_mixed_int_float_column(self):
        acc = ColumnAccumulator("n")
        for v in ["1", "2.5", "3"]:
            acc.observe(v)
        p = acc.finish()
        self.assertEqual(p.inferred_type, "float")
        self.assertAlmostEqual(p.mean, 2.1666666, places=5)


class ProfileSourceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_profile_of_generated_orders(self):
        clean = GenSpec(rows=400, null_rate=0.0, invalid_rate=0.0, duplicate_rate=0.0)
        path = write_csv_file(self.dir / "o.csv", clean)
        prof = profile_source(str(path))
        by = {c.name: c for c in prof.columns}
        self.assertEqual(prof.rows, 400)
        self.assertEqual(by["order_id"].inferred_type, "integer")
        self.assertEqual(by["order_id"].distinct, 400)
        self.assertEqual(by["amount"].inferred_type, "float")
        self.assertEqual(by["created_at"].inferred_type, "datetime")
        self.assertEqual(by["status"].distinct, 4)
        self.assertEqual(by["shipped_at"].inferred_type, "datetime")
        self.assertGreater(by["shipped_at"].nulls, 0)
        json.dumps(prof.to_dict())  # serialisable

    def test_sample_limit(self):
        path = write_csv_file(self.dir / "o.csv", GenSpec(rows=300))
        self.assertEqual(profile_source(str(path), sample=50).rows, 50)

    def test_jsonl_with_late_columns(self):
        p = self.dir / "a.jsonl"
        p.write_text('{"a":1}\n{"a":2}\n{"a":3,"b":"x"}\n', encoding="utf-8")
        by = {c.name: c for c in profile_source(str(p)).columns}
        self.assertEqual((by["b"].count, by["b"].nulls), (3, 2))


class InferTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_inferred_schema_accepts_its_own_clean_source(self):
        clean = GenSpec(rows=500, null_rate=0.0, invalid_rate=0.0, duplicate_rate=0.0)
        path = write_csv_file(self.dir / "o.csv", clean)
        schema, renamed = infer_schema(profile_source(str(path)), "orders", bounds=True)
        self.assertEqual(renamed, {})
        f = {x.name: x for x in schema.fields}
        self.assertTrue(f["order_id"].unique)
        self.assertFalse(f["order_id"].nullable)
        self.assertEqual(f["status"].enum, ("new", "paid", "shipped", "void"))
        self.assertIsNotNone(f["amount"].min)
        checks = [CompletenessCheck("o", schema, max_null_rate=1.0), UniquenessCheck("o", schema),
                  ValidityCheck("o", schema)]
        for row in open_source(path).rows():
            ctx = build_context(schema, row.index, row.data)
            for c in checks:
                c.observe(ctx)
        unhealthy = [m.metric_id for c in checks for m in c.results() if not m.healthy]
        self.assertEqual(unhealthy, [])

    def test_no_bounds_by_default(self):
        path = write_csv_file(self.dir / "o.csv", GenSpec(rows=100))
        schema, _ = infer_schema(profile_source(str(path)), "orders")
        self.assertIsNone(schema.field("amount").min)

    def test_awkward_column_names(self):
        p = self.dir / "w.csv"
        p.write_text("First Name,2nd col,First Name!,ok\na,1,b,c\n", encoding="utf-8")
        schema, renamed = infer_schema(profile_source(str(p)), "my data")
        self.assertEqual(schema.field_names, ("First_Name", "c_2nd_col", "First_Name_2", "ok"))
        self.assertEqual(renamed["c_2nd_col"], "2nd col")
        self.assertEqual(schema.name, "my_data")

    def test_safe_name(self):
        self.assertEqual(safe_name("  ", set()), "col")
        self.assertEqual(safe_name("a", {"a"}), "a_2")


if __name__ == "__main__":
    unittest.main()


class ToleranceTests(unittest.TestCase):
    def test_dominant_type(self):
        from dataforge.profile import dominant_type
        votes = {"integer": 97, "float": 2, "string": 1}
        self.assertEqual(dominant_type(votes, 0.97), "float")
        self.assertEqual(dominant_type(votes, 1.0), "string")
        self.assertEqual(dominant_type({"integer": 90, "string": 10}, 0.97), "string")
        self.assertEqual(dominant_type({"date": 50, "datetime": 50}, 0.97), "datetime")
        self.assertEqual(dominant_type({}, 0.97), "string")

    def test_inference_tolerates_strays_and_strict_mode_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "d.csv"
            p.write_text("id,v\n" + "\n".join(f"{i},{i * 2}" for i in range(200)) + "\n201,oops\n", encoding="utf-8")
            prof = profile_source(str(p))
            loose, _ = infer_schema(prof, "d")
            strict, _ = infer_schema(prof, "d", min_share=1.0)
            self.assertEqual(loose.field("v").type, "integer")
            self.assertEqual(strict.field("v").type, "string")
