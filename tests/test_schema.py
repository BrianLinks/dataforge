import json
import random
import unittest
from datetime import date, datetime

from dataforge.errors import SchemaError
from dataforge.schema import (
    CoerceError,
    Field,
    Schema,
    check_constraints,
    coerce,
    diff_schemas,
    is_backward_compatible,
    is_null,
)
from tests.props import forall


def make(fields, **kw):
    return Schema.from_dict({"name": "t", "version": 1, "fields": fields, **kw})


class SchemaParsingTests(unittest.TestCase):
    def test_minimal_schema(self):
        s = make([{"name": "id", "type": "integer", "nullable": False}])
        self.assertEqual(s.field("id").type, "integer")
        self.assertFalse(s.field("id").nullable)

    def test_rejects_unknown_keys_and_types(self):
        with self.assertRaisesRegex(SchemaError, "unknown keys"):
            make([{"name": "a", "colour": "red"}])
        with self.assertRaisesRegex(SchemaError, "not in"):
            make([{"name": "a", "type": "blob"}])

    def test_rejects_duplicates_bad_names_and_bad_pk(self):
        with self.assertRaisesRegex(SchemaError, "duplicate"):
            make([{"name": "a"}, {"name": "a"}])
        with self.assertRaisesRegex(SchemaError, "identifier"):
            make([{"name": "1bad"}])
        with self.assertRaisesRegex(SchemaError, "primary_key"):
            make([{"name": "a"}], primary_key=["zzz"])

    def test_rejects_bad_ranges_and_regex(self):
        with self.assertRaisesRegex(SchemaError, "greater than max"):
            make([{"name": "a", "type": "integer", "min": 5, "max": 1}])
        with self.assertRaisesRegex(SchemaError, "invalid regex"):
            make([{"name": "a", "pattern": "("}])
        with self.assertRaisesRegex(SchemaError, "only valid on string"):
            make([{"name": "a", "type": "integer", "pattern": "x"}])

    def test_invalid_json(self):
        with self.assertRaisesRegex(SchemaError, "not valid JSON"):
            Schema.from_json("{nope")

    def test_round_trip_is_stable(self):
        s = make(
            [
                {"name": "id", "type": "integer", "nullable": False, "unique": True, "min": 1},
                {"name": "email", "pattern": r"[^@]+@[^@]+", "max_length": 50},
                {"name": "kind", "enum": ["a", "b"]},
            ],
            rules=["id > 0"], primary_key=["id"],
        )
        again = Schema.from_json(s.to_json())
        self.assertEqual(s.to_dict(), again.to_dict())
        self.assertEqual(s.to_json(), again.to_json())


class CoerceTests(unittest.TestCase):
    def test_scalar_types(self):
        self.assertEqual(coerce("integer", " 42 "), 42)
        self.assertEqual(coerce("integer", 3.0), 3)
        self.assertEqual(coerce("float", "2.5"), 2.5)
        self.assertIs(coerce("boolean", "Yes"), True)
        self.assertEqual(coerce("date", "2026-01-31"), date(2026, 1, 31))
        self.assertIsInstance(coerce("datetime", "2026-01-31T10:00:00Z"), datetime)

    def test_failures(self):
        for ftype, raw in [("integer", "4.2"), ("integer", True), ("integer", "1_0"),
                           ("float", "inf"), ("float", "abc"), ("boolean", "maybe"),
                           ("date", "31/01/2026"), ("datetime", "yesterday")]:
            with self.subTest(ftype=ftype, raw=raw), self.assertRaises(CoerceError):
                coerce(ftype, raw)

    def test_is_null(self):
        for raw in (None, "", "  ", "NULL", "n/a", float("nan")):
            self.assertTrue(is_null(raw), raw)
        for raw in (0, "0", "x", False):
            self.assertFalse(is_null(raw), raw)

    def test_integer_text_round_trip_property(self):
        forall(lambda r: r.randint(-10**12, 10**12), lambda n: self.assertEqual(coerce("integer", str(n)), n))

    def test_float_text_round_trip_property(self):
        forall(lambda r: r.uniform(-1e9, 1e9), lambda x: self.assertEqual(coerce("float", repr(x)), x))


class ConstraintTests(unittest.TestCase):
    def test_numeric_bounds(self):
        f = Field("n", "integer", min=1, max=10)
        self.assertEqual(check_constraints(f, 0), ["below_min"])
        self.assertEqual(check_constraints(f, 11), ["above_max"])
        self.assertEqual(check_constraints(f, 5), [])

    def test_string_constraints(self):
        f = Field("s", "string", pattern=r"[A-Z]{2}\d+", min_length=3, max_length=5)
        self.assertEqual(check_constraints(f, "AB1"), [])
        self.assertIn("pattern_mismatch", check_constraints(f, "abc"))
        self.assertIn("too_short", check_constraints(f, "A1"))
        self.assertIn("too_long", check_constraints(f, "AB12345"))

    def test_enum(self):
        f = Field("k", "string", enum=("a", "b"))
        self.assertEqual(check_constraints(f, "c"), ["not_in_enum"])

    def test_bounds_property(self):
        f = Field("n", "integer", min=-50, max=50)

        def prop(n):
            codes = check_constraints(f, n)
            self.assertEqual(bool(codes), not (-50 <= n <= 50))

        forall(lambda r: r.randint(-200, 200), prop)


class EvolutionTests(unittest.TestCase):
    def test_compatible_changes(self):
        old = make([{"name": "a", "type": "integer"}])
        new = make([{"name": "a", "type": "float"}, {"name": "b"}])
        self.assertTrue(is_backward_compatible(old, new))

    def test_breaking_changes(self):
        old = make([{"name": "a", "type": "string"}, {"name": "b", "min_length": 1}])
        new = make([{"name": "a", "type": "integer"}, {"name": "b", "min_length": 4},
                    {"name": "c", "nullable": False}])
        kinds = {(c.kind, c.field): c.breaking for c in diff_schemas(old, new)}
        self.assertTrue(kinds[("type_changed", "a")])
        self.assertTrue(kinds[("constraint_changed", "b")])
        self.assertTrue(kinds[("field_added", "c")])

    def test_removed_field_and_identity(self):
        old = make([{"name": "a"}, {"name": "b"}])
        self.assertEqual(diff_schemas(old, old), [])
        new = make([{"name": "a"}])
        (change,) = diff_schemas(old, new)
        self.assertEqual((change.kind, change.breaking), ("field_removed", True))
        self.assertIn("BREAKING", str(change))

    def test_diff_with_self_is_empty_property(self):
        def gen(r: random.Random):
            n = r.randint(1, 6)
            return make([{"name": f"f{i}", "type": r.choice(["string", "integer", "float"])} for i in range(n)])

        forall(gen, lambda s: self.assertEqual(diff_schemas(s, s), []), runs=50)

    def test_serialised_schema_is_json(self):
        json.loads(make([{"name": "a"}]).to_json())


if __name__ == "__main__":
    unittest.main()
