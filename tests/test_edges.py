import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from dataforge.errors import SchemaError
from dataforge.fsutil import atomic_write_text
from dataforge.schema import CoerceError, Schema, coerce, diff_schemas, is_backward_compatible


def make(fields, **kw):
    return Schema.from_dict({"name": "t", "version": 1, "fields": fields, **kw})


def changes(old, new):
    return {(c.kind, c.field, c.detail): c.breaking for c in diff_schemas(old, new)}


class EvolutionEdgeTests(unittest.TestCase):
    def test_nullability_both_directions(self):
        req, opt = make([{"name": "a", "nullable": False}]), make([{"name": "a"}])
        self.assertEqual(changes(opt, req), {("constraint_changed", "a", "nullable -> required"): True})
        self.assertEqual(changes(req, opt), {("constraint_changed", "a", "required -> nullable"): False})

    def test_unique_added_is_breaking_removed_is_not(self):
        plain, uniq = make([{"name": "a"}]), make([{"name": "a", "unique": True}])
        self.assertTrue(changes(plain, uniq)[("constraint_changed", "a", "now unique")])
        self.assertEqual(changes(uniq, plain), {})

    def test_bound_tightening_vs_loosening(self):
        wide = make([{"name": "n", "type": "integer", "min": 0, "max": 100}])
        narrow = make([{"name": "n", "type": "integer", "min": 10, "max": 50}])
        self.assertTrue(all(changes(wide, narrow).values()))
        self.assertFalse(any(changes(narrow, wide).values()))

    def test_adding_and_removing_a_constraint(self):
        free, capped = make([{"name": "n", "type": "integer"}]), make([{"name": "n", "type": "integer", "max": 5}])
        self.assertTrue(all(changes(free, capped).values()))     # None -> bound: tighter
        self.assertFalse(any(changes(capped, free).values()))    # bound -> None: looser

    def test_enum_growth_is_compatible_shrink_is_breaking(self):
        small, big = make([{"name": "k", "enum": ["a", "b"]}]), make([{"name": "k", "enum": ["a", "b", "c"]}])
        self.assertFalse(any(changes(small, big).values()))
        self.assertTrue(all(changes(big, small).values()))

    def test_pattern_change_is_conservatively_breaking(self):
        a, b = make([{"name": "s", "pattern": "a+"}]), make([{"name": "s", "pattern": "b+"}])
        self.assertTrue(all(changes(a, b).values()))

    def test_rules_added_breaking_removed_not(self):
        base = make([{"name": "a", "type": "integer"}])
        ruled = make([{"name": "a", "type": "integer"}], rules=["a > 0"])
        self.assertTrue(changes(base, ruled)[("rules_changed", "*", "+1 -0 rules")])
        self.assertFalse(changes(ruled, base)[("rules_changed", "*", "+0 -1 rules")])

    def test_optional_new_field_is_compatible_required_is_not(self):
        old = make([{"name": "a"}])
        self.assertTrue(is_backward_compatible(old, make([{"name": "a"}, {"name": "b"}])))
        self.assertFalse(is_backward_compatible(old, make([{"name": "a"}, {"name": "b", "nullable": False}])))

    def test_incomparable_bounds_are_breaking(self):
        a = make([{"name": "d", "type": "date", "min": "2020-01-01"}])
        b = make([{"name": "d", "type": "date", "min": "2021-01-01"}])
        self.assertIn(("constraint_changed", "d", "min: '2020-01-01' -> '2021-01-01'"), changes(a, b))


class CoerceEdgeTests(unittest.TestCase):
    def test_native_values(self):
        self.assertEqual(coerce("date", datetime(2026, 1, 2, 3)), date(2026, 1, 2))
        self.assertEqual(coerce("date", date(2026, 1, 2)), date(2026, 1, 2))
        self.assertEqual(coerce("datetime", datetime(2026, 1, 2)), datetime(2026, 1, 2))
        self.assertEqual(coerce("integer", 7), 7)
        self.assertEqual(coerce("float", 7), 7.0)
        self.assertIs(coerce("boolean", 1), True)
        self.assertIs(coerce("boolean", 0), False)
        self.assertEqual(coerce("string", 12), "12")

    def test_rejections(self):
        for ftype, raw in [("integer", 2.5), ("integer", [1]), ("float", True), ("float", {}), ("float", float("nan")),
                           ("boolean", 2), ("date", 5), ("datetime", 5), ("datetime", date(2026, 1, 1)),
                           ("string", {"a": 1}), ("string", [1])]:
            with self.subTest(ftype=ftype, raw=raw), self.assertRaises(CoerceError):
                coerce(ftype, raw)
        with self.assertRaisesRegex(CoerceError, "unknown type"):
            coerce("blob", "x")

    def test_integral_float_becomes_int(self):
        self.assertEqual(coerce("integer", 4.0), 4)
        self.assertIsInstance(coerce("integer", 4.0), int)


class ModelEdgeTests(unittest.TestCase):
    def test_definition_errors(self):
        bad = [
            ("not-a-dict", "expected an object"),
            ({"name": "t", "fields": [{"name": "a"}], "version": 0}, "version"),
            ({"name": "t", "fields": [{"name": "a"}], "version": True}, "version"),
            ({"name": "t", "fields": "x"}, "non-empty list"),
            ({"name": "t", "fields": ["x"]}, "expected an object"),
            ({"name": "t", "fields": [{"name": "a"}], "rules": [1]}, "list of strings"),
            ({"name": "t", "fields": [{"name": "a"}], "primary_key": "a"}, "list of field names"),
            ({"name": "t", "fields": [{"name": "a", "enum": []}]}, "non-empty"),
            ({"name": "t", "fields": [{"name": "a", "min_length": -1}]}, "non-negative"),
            ({"name": "t", "fields": [{"name": "a", "type": "integer", "min": "x"}]}, "numeric"),
            ({"name": "bad name", "fields": [{"name": "a"}]}, "identifier"),
            ({"name": "t", "fields": [{"name": "a"}], "extra": 1}, "unknown keys"),
        ]
        for raw, msg in bad:
            with self.subTest(raw=raw), self.assertRaisesRegex(SchemaError, msg):
                Schema.from_dict(raw)

    def test_unknown_field_lookup(self):
        with self.assertRaisesRegex(SchemaError, "unknown field 'zz'"):
            make([{"name": "a"}]).field("zz")

    def test_description_round_trips(self):
        s = Schema.from_dict({"name": "t", "description": "d", "fields": [{"name": "a", "description": "col"}]})
        again = Schema.from_json(s.to_json())
        self.assertEqual((again.description, again.field("a").description), ("d", "col"))


class AtomicWriteTests(unittest.TestCase):
    def test_writes_and_replaces(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "sub" / "f.txt"
            atomic_write_text(p, "one")
            atomic_write_text(p, "two")
            self.assertEqual(p.read_text(encoding="utf-8"), "two")
            self.assertEqual([x.name for x in p.parent.iterdir()], ["f.txt"])

    def test_failure_leaves_original_and_no_temp_files(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "f.txt"
            atomic_write_text(p, "original")
            with mock.patch("dataforge.fsutil.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    atomic_write_text(p, "new")
            self.assertEqual(p.read_text(encoding="utf-8"), "original")
            self.assertEqual([x.name for x in Path(t).iterdir()], ["f.txt"])


if __name__ == "__main__":
    unittest.main()
