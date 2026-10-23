import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from dataforge.checks import (
    CategoryProfile, DistributionCheck, build_category_profile, build_context, category_psi,
)
from dataforge.checks.distribution import MAX_CATEGORIES, OTHER
from dataforge.config import load_project
from dataforge.engine import run_dataset
from dataforge.gen import GenSpec, write_project
from dataforge.schema import Schema
from dataforge.store import RunRecord, Store, make_run_id
from tests.props import forall

SCHEMA = Schema.from_dict({"name": "t", "fields": [
    {"name": "tier", "type": "string", "enum": ["a", "b", "c"]},
    {"name": "free", "type": "string"},
    {"name": "n", "type": "integer"}]})


def feed(check, rows):
    for i, raw in enumerate(rows, 1):
        check.observe(build_context(SCHEMA, i, raw))
    return {r.column: r for r in check.results()}


class CategoryProfileTests(unittest.TestCase):
    def test_build_and_round_trip(self):
        p = build_category_profile({"a": 50, "b": 30, "c": 20})
        self.assertAlmostEqual(dict(p.categories)["a"], 0.5)
        self.assertEqual(CategoryProfile.from_dict(p.to_dict()), p)
        with self.assertRaises(ValueError):
            build_category_profile({})

    def test_long_tail_is_pooled(self):
        counts = {f"c{i}": 100 - i for i in range(80)}
        p = build_category_profile(counts)
        self.assertEqual(len(p.categories), MAX_CATEGORIES + 1)
        self.assertIn(OTHER, dict(p.categories))
        self.assertAlmostEqual(sum(v for _, v in p.categories), 1.0)

    def test_psi_zero_for_same_and_large_for_shift(self):
        p = build_category_profile({"a": 50, "b": 30, "c": 20})
        self.assertAlmostEqual(category_psi(p, {"a": 500, "b": 300, "c": 200}), 0.0, places=9)
        self.assertGreater(category_psi(p, {"a": 10, "b": 10, "c": 80}), 0.2)
        self.assertGreater(category_psi(p, {"zzz": 100}), 0.2)  # entirely unseen category
        self.assertEqual(category_psi(p, {}), 0.0)

    def test_psi_nonnegative_property(self):
        p = build_category_profile({"a": 5, "b": 3, "c": 2})

        def prop(counts):
            self.assertGreaterEqual(category_psi(p, counts), -1e-12)

        forall(lambda r: {k: r.randint(1, 100) for k in r.sample("abcdexyz", r.randint(1, 6))}, prop)


class CategoricalCheckTests(unittest.TestCase):
    def rows(self, weights, n=2000, seed=1):
        r = random.Random(seed)
        return [{"tier": r.choices("abc", weights)[0], "free": "x", "n": 1} for _ in range(n)]

    def test_enum_columns_are_auto_included_free_text_is_not(self):
        c = DistributionCheck("t", SCHEMA, {})
        self.assertEqual(sorted(c.columns), ["n", "tier"])
        explicit = DistributionCheck("t", SCHEMA, {}, columns=["free"])
        self.assertEqual(explicit.columns, ["free"])

    def test_baseline_then_stable_then_drift(self):
        first = DistributionCheck("t", SCHEMA, {}, columns=["tier"])
        feed(first, self.rows([5, 3, 2]))
        baseline = first.new_profiles["tier"]
        self.assertIsInstance(baseline, CategoryProfile)
        check = DistributionCheck("t", SCHEMA, {"tier": baseline}, columns=["tier"])
        stable = feed(check, self.rows([5, 3, 2], seed=2))
        self.assertTrue(stable["tier"].healthy, stable["tier"].detail)
        drift = feed(DistributionCheck("t", SCHEMA, {"tier": baseline}, columns=["tier"]), self.rows([1, 1, 8], seed=3))
        self.assertFalse(drift["tier"].healthy)
        self.assertIn("categories", drift["tier"].detail)

    def test_kind_change_rebaselines_instead_of_crashing(self):
        numeric_baseline = DistributionCheck("t", SCHEMA, {}, columns=["n"])
        feed(numeric_baseline, [{"n": i} for i in range(100)])
        old = numeric_baseline.new_profiles["n"]
        check = DistributionCheck("t", SCHEMA, {"tier": old}, columns=["tier"])
        res = feed(check, self.rows([1, 1, 1], n=50))
        self.assertIn("baseline established", res["tier"].detail)


class StoreRoundTripTests(unittest.TestCase):
    def test_mixed_baselines_persist(self):
        store = Store()
        self.addCleanup(store.close)
        cat = build_category_profile({"a": 1, "b": 1})
        num = DistributionCheck("t", SCHEMA, {}, columns=["n"])
        feed(num, [{"n": i} for i in range(50)])
        run = RunRecord(make_run_id("t", "h", "c"), "t", "h", "c", "2026-10-01T00:00:00", "success")
        store.record_run(run, [], {"tier": cat, "n": num.new_profiles["n"]})
        got = store.get_baselines("t")
        self.assertEqual(got["tier"], cat)
        self.assertEqual(got["n"], num.new_profiles["n"])


class EngineIntegrationTests(unittest.TestCase):
    def test_status_mix_shift_flagged_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = load_project(write_project(tmp, GenSpec(rows=800, null_rate=0, invalid_rate=0, duplicate_rate=0)))
            cfg = proj.datasets[0]
            cfg = type(cfg)(**{**cfg.__dict__, "distribution": {"columns": ["amount", "status"]}})
            store = Store()
            self.addCleanup(store.close)
            now = datetime(2026, 10, 17, 9, tzinfo=timezone.utc)
            run_dataset(cfg, store, now, proj.output_dir)
            text = cfg.path.read_text(encoding="utf-8").splitlines()
            shifted = [text[0]] + [ln.rsplit(",", 2)[0].rsplit(",", 1)[0] + ",void," + ",".join(ln.rsplit(",", 2)[1:])
                                   if i % 4 else ln for i, ln in enumerate(text[1:])]
            cfg.path.write_text("\n".join(shifted) + "\n", encoding="utf-8")
            out = run_dataset(cfg, store, now + timedelta(hours=1), proj.output_dir)
            status = [m for m in out.metrics if m.family == "distribution" and m.column == "status"][0]
            self.assertFalse(status.healthy, status.detail)


if __name__ == "__main__":
    unittest.main()


class IntegerCodeTests(unittest.TestCase):
    """Integer columns with few distinct values (status codes, ratings) behave as categories."""

    INT = Schema.from_dict({"name": "c", "fields": [{"name": "code", "type": "integer"}]})

    def run_check(self, values, baselines=None):
        check = DistributionCheck("c", self.INT, baselines or {})
        for i, v in enumerate(values, 1):
            check.observe(build_context(self.INT, i, {"code": v}))
        (metric,) = check.results()
        return check, metric

    @staticmethod
    def codes(error_share, n=2000, seed=1):
        r = random.Random(seed)
        return [
            r.choice((500, 502, 503)) if r.random() < error_share
            else r.choices((200, 201, 304, 404), (80, 6, 8, 6))[0]
            for _ in range(n)
        ]

    def test_status_code_error_burst_is_detected_as_categorical_drift(self):
        first, _ = self.run_check(self.codes(0.01))
        baseline = first.new_profiles["code"]
        self.assertIsInstance(baseline, CategoryProfile)
        _, calm = self.run_check(self.codes(0.01, seed=2), {"code": baseline})
        _, burst = self.run_check(self.codes(0.18, seed=3), {"code": baseline})
        self.assertTrue(calm.healthy, calm.detail)
        self.assertFalse(burst.healthy, burst.detail)
        self.assertIn("categories", burst.detail)
        self.assertGreater(burst.value, 0.2)

    def test_numeric_psi_alone_would_have_missed_the_burst(self):
        from dataforge.checks import build_profile, psi
        base, burst = [float(v) for v in self.codes(0.01)], [float(v) for v in self.codes(0.18, seed=3)]
        self.assertLess(psi(build_profile(base), burst), 0.2)  # why integer codes need category treatment

    def test_cardinality_boundary(self):
        at_limit, _ = self.run_check([i % 20 for i in range(400)])
        over, _ = self.run_check([i % 21 for i in range(420)])
        self.assertIsInstance(at_limit.new_profiles["code"], CategoryProfile)
        self.assertNotIsInstance(over.new_profiles["code"], CategoryProfile)

    def test_high_cardinality_integers_stay_numeric(self):
        check, _ = self.run_check(list(range(5000)))
        self.assertIn(OTHER, check.counts["code"])          # overflowed the category tracker...
        self.assertNotIsInstance(check.new_profiles["code"], CategoryProfile)

    def test_existing_numeric_baseline_keeps_numeric_behaviour(self):
        from dataforge.checks import build_profile
        old = build_profile([float(v) for v in self.codes(0.01)])
        check, metric = self.run_check(self.codes(0.01, seed=5), {"code": old})
        self.assertEqual(check.new_profiles, {})          # no silent re-baselining of existing data
        self.assertIn("KS=", metric.detail)               # still compared numerically

    def test_floats_and_strings_are_unaffected(self):
        schema = Schema.from_dict({"name": "c", "fields": [{"name": "x", "type": "float"}]})
        check = DistributionCheck("c", schema, {})
        for i in range(50):
            check.observe(build_context(schema, i, {"x": float(i % 3)}))
        check.results()
        self.assertNotIsInstance(check.new_profiles["x"], CategoryProfile)  # few values, but a float: numeric
