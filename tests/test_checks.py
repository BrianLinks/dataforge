import random
import unittest
from datetime import datetime, timezone

from dataforge.checks import (
    CompletenessCheck,
    DistributionCheck,
    FreshnessCheck,
    RuleCheck,
    UniquenessCheck,
    ValidityCheck,
    build_context,
    build_profile,
    ks_statistic,
    psi,
    schema_conformance,
)
from dataforge.schema import Schema
from tests.props import forall

SCHEMA = Schema.from_dict({
    "name": "orders", "version": 1, "primary_key": ["id"],
    "fields": [
        {"name": "id", "type": "integer", "nullable": False},
        {"name": "email", "type": "string", "pattern": r"[^@\s]+@[^@\s]+\.\w+"},
        {"name": "amount", "type": "float", "min": 0, "max": 1000},
        {"name": "status", "type": "string", "enum": ["new", "paid", "void"]},
        {"name": "created", "type": "datetime"},
        {"name": "shipped", "type": "datetime"},
    ],
})


def feed(check, rows, schema=SCHEMA):
    for i, raw in enumerate(rows, 1):
        check.observe(build_context(schema, i, raw))
    return {r.column: r for r in check.results()}


class ContextTests(unittest.TestCase):
    def test_nulls_and_coercion_errors(self):
        ctx = build_context(SCHEMA, 1, {"id": "7", "email": "", "amount": "abc", "status": None})
        self.assertEqual(ctx.typed["id"], 7)
        self.assertIn("email", ctx.nulls)
        self.assertIn("created", ctx.nulls)  # absent keys count as null
        self.assertIn("amount", ctx.coerce_errors)
        self.assertIsNone(ctx.typed["amount"])


class CompletenessTests(unittest.TestCase):
    def test_required_vs_optional_thresholds(self):
        rows = [{"id": 1, "email": "a@b.co"}, {"id": "", "email": ""}, {"id": 3, "email": "c@d.io"}]
        res = feed(CompletenessCheck("orders", SCHEMA, max_null_rate=0.5), rows)
        self.assertFalse(res["id"].healthy)           # required: any null fails
        self.assertEqual(res["id"].violations[0].code, "missing_required")
        self.assertTrue(res["email"].healthy)         # 1/3 <= 0.5
        self.assertFalse(res["amount"].healthy)       # 3/3 null
        self.assertAlmostEqual(res["email"].healthy_ratio, 2 / 3)


class UniquenessTests(unittest.TestCase):
    def test_duplicates_and_null_keys(self):
        rows = [{"id": 1}, {"id": 2}, {"id": 1}, {"id": ""}, {"id": ""}, {"id": 1}]
        res = feed(UniquenessCheck("orders", SCHEMA), rows)["id"]
        self.assertEqual((res.total, res.failures), (4, 2))
        self.assertFalse(res.healthy)
        self.assertIn("duplicate of row 1", res.violations[0].message)

    def test_composite_key(self):
        s = Schema.from_dict({"name": "x", "fields": [{"name": "a", "type": "integer"},
                              {"name": "b", "type": "integer"}], "primary_key": ["a", "b"]})
        res = feed(UniquenessCheck("x", s), [{"a": 1, "b": 1}, {"a": 1, "b": 2}, {"a": 1, "b": 1}], s)
        self.assertEqual(res["a+b"].failures, 1)

    def test_unique_count_property(self):
        def prop(ids):
            res = feed(UniquenessCheck("orders", SCHEMA), [{"id": i} for i in ids])["id"]
            self.assertEqual(res.failures, len(ids) - len(set(ids)))

        forall(lambda r: [r.randint(1, 30) for _ in range(r.randint(0, 60))], prop)


class ValidityTests(unittest.TestCase):
    def test_reports_each_failure_kind(self):
        rows = [
            {"id": 1, "email": "bad", "amount": "-5", "status": "new"},
            {"id": 2, "email": "ok@x.com", "amount": "10", "status": "weird"},
            {"id": 3, "email": "ok@x.com", "amount": "nope", "status": "paid"},
        ]
        res = feed(ValidityCheck("orders", SCHEMA), rows)
        self.assertEqual(res["email"].violations[0].code, "pattern_mismatch")
        self.assertEqual(res["amount"].failures, 2)
        self.assertEqual({v.code for v in res["amount"].violations}, {"below_min", "type_mismatch"})
        self.assertEqual(res["status"].violations[0].code, "not_in_enum")
        self.assertTrue(res["id"].healthy)

    def test_tolerance(self):
        rows = [{"id": i, "amount": "5"} for i in range(9)] + [{"id": 9, "amount": "-1"}]
        self.assertTrue(feed(ValidityCheck("orders", SCHEMA, max_failure_rate=0.1), rows)["amount"].healthy)

    def test_schema_conformance(self):
        ok = schema_conformance("orders", SCHEMA, list(SCHEMA.field_names))
        self.assertTrue(ok.healthy)
        bad = schema_conformance("orders", SCHEMA, ["id", "email", "surprise"])
        self.assertFalse(bad.healthy)
        self.assertIn("unexpected ['surprise']", bad.detail)
        self.assertEqual(bad.failures, 5)  # 4 missing + 1 extra


class DistributionTests(unittest.TestCase):
    def gauss(self, mu, sd, n, seed):
        r = random.Random(seed)
        return [r.gauss(mu, sd) for _ in range(n)]

    def test_same_distribution_is_stable_and_shift_is_detected(self):
        base = build_profile(self.gauss(100, 10, 5000, 1))
        self.assertLess(psi(base, self.gauss(100, 10, 5000, 2)), 0.05)
        self.assertGreater(psi(base, self.gauss(130, 10, 5000, 3)), 0.2)
        self.assertLess(ks_statistic(base, self.gauss(100, 10, 5000, 4)), 0.05)
        self.assertGreater(ks_statistic(base, self.gauss(130, 10, 5000, 5)), 0.5)

    def test_profile_round_trip(self):
        from dataforge.checks import Profile
        p = build_profile(self.gauss(0, 1, 500, 9))
        self.assertEqual(Profile.from_dict(p.to_dict()), p)

    def test_constant_column_does_not_break(self):
        p = build_profile([5.0] * 100)
        self.assertEqual(psi(p, [5.0] * 10), 0.0)
        self.assertGreater(psi(p, [9.0] * 10), 0.2)

    def test_check_establishes_then_compares_baseline(self):
        s = Schema.from_dict({"name": "m", "fields": [{"name": "v", "type": "float"}]})
        first = DistributionCheck("m", s, {})
        for i, v in enumerate(self.gauss(50, 5, 2000, 1), 1):
            first.observe(build_context(s, i, {"v": v}))
        (res,) = first.results()
        self.assertIn("baseline established", res.detail)
        baseline = first.new_profiles["v"]
        second = DistributionCheck("m", s, {"v": baseline})
        for i, v in enumerate(self.gauss(80, 5, 2000, 2), 1):
            second.observe(build_context(s, i, {"v": v}))
        (res2,) = second.results()
        self.assertFalse(res2.healthy)
        self.assertGreater(res2.value, 0.2)

    def test_reservoir_is_seeded_and_bounded(self):
        s = Schema.from_dict({"name": "m", "fields": [{"name": "v", "type": "integer"}]})

        def run():
            c = DistributionCheck("m", s, {}, seed=3)
            for i in range(12000):
                c.observe(build_context(s, i, {"v": i}))
            return c.reservoirs["v"]

        a, b = run(), run()
        self.assertEqual(a, b)
        self.assertEqual(len(a), 5000)


class FreshnessTests(unittest.TestCase):
    NOW = datetime(2026, 10, 17, 12, 0, tzinfo=timezone.utc)

    def test_fresh_and_stale(self):
        fresh = feed(FreshnessCheck("orders", SCHEMA, "created", 24, self.NOW),
                     [{"id": 1, "created": "2026-10-17T06:00:00Z"}])
        self.assertTrue(fresh["created"].healthy)
        stale = feed(FreshnessCheck("orders", SCHEMA, "created", 24, self.NOW),
                     [{"id": 1, "created": "2026-10-10T06:00:00"}])
        self.assertFalse(stale["created"].healthy)
        self.assertGreater(stale["created"].value, 24)

    def test_no_timestamps_is_unhealthy(self):
        res = feed(FreshnessCheck("orders", SCHEMA, "created", 24, self.NOW), [{"id": 1}])
        self.assertFalse(res["created"].healthy)

    def test_rejects_non_time_column(self):
        with self.assertRaises(ValueError):
            FreshnessCheck("orders", SCHEMA, "amount", 24, self.NOW)


class RuleCheckTests(unittest.TestCase):
    def test_rules_skip_nulls_and_report_failures(self):
        check = RuleCheck("orders", {"ship_after_create": "shipped >= created", "positive": "amount > 0"})
        rows = [
            {"id": 1, "created": "2026-01-02T00:00:00", "shipped": "2026-01-03T00:00:00", "amount": 5},
            {"id": 2, "created": "2026-01-02T00:00:00", "shipped": "2026-01-01T00:00:00", "amount": 0},
            {"id": 3, "created": "2026-01-02T00:00:00", "amount": 3},
        ]
        res = feed(check, rows)
        ship = res["ship_after_create"]
        self.assertEqual((ship.total, ship.failures), (2, 1))
        self.assertIn("1 skipped", ship.detail)
        self.assertEqual(res["positive"].failures, 1)
        self.assertFalse(ship.healthy)

    def test_runtime_error_counts_as_failure(self):
        res = feed(RuleCheck("orders", {"ratio": "amount / id > 1"}), [{"id": 0, "amount": 5}])
        self.assertEqual(res["ratio"].violations[0].code, "rule_error")


if __name__ == "__main__":
    unittest.main()
