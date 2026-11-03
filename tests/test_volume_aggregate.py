import math
import unittest
from datetime import date, datetime, timezone

from dataforge.checks import AggregateCheck, AggregateSpec, VolumeCheck, build_context
from dataforge.errors import SchemaError
from dataforge.schema import Schema

SCHEMA = Schema.from_dict({"name": "t", "fields": [
    {"name": "n", "type": "integer"}, {"name": "x", "type": "float"}, {"name": "s", "type": "string"},
    {"name": "d", "type": "date"}, {"name": "ts", "type": "datetime"}]})


def feed(check, rows):
    for i, raw in enumerate(rows, 1):
        check.observe(build_context(SCHEMA, i, raw))
    return check.results()


def agg(stat, column, rows, low=None, high=None, name=""):
    (m,) = feed(AggregateCheck("t", SCHEMA, [AggregateSpec(column, stat, low, high, name)]), rows)
    return m


class VolumeTests(unittest.TestCase):
    def run_volume(self, rows, **kw):
        (m,) = feed(VolumeCheck("t", **kw), [{"n": i} for i in range(rows)])
        return m

    def test_absolute_bounds(self):
        self.assertTrue(self.run_volume(50, min_rows=10, max_rows=100).healthy)
        low, high = self.run_volume(5, min_rows=10), self.run_volume(500, max_rows=100)
        self.assertFalse(low.healthy)
        self.assertIn("below the minimum of 10", low.detail)
        self.assertFalse(high.healthy)
        self.assertIn("above the maximum of 100", high.detail)
        self.assertEqual((low.value, low.failures, low.total), (5.0, 1, 1))

    def test_bounds_are_inclusive(self):
        self.assertTrue(self.run_volume(10, min_rows=10, max_rows=10).healthy)

    def test_change_versus_previous_run(self):
        drop = self.run_volume(40, max_change_pct=25, previous_rows=100)
        self.assertFalse(drop.healthy)
        self.assertIn("-60.0% vs the previous run (100 rows)", drop.detail)
        self.assertIn("changed by more than 25%", drop.detail)
        self.assertTrue(self.run_volume(80, max_change_pct=25, previous_rows=100).healthy)
        self.assertTrue(self.run_volume(125, max_change_pct=25, previous_rows=100).healthy)   # exactly at the limit
        # a growth spike counts as well as a drop
        self.assertFalse(self.run_volume(126, max_change_pct=25, previous_rows=100).healthy)

    def test_no_comparison_without_a_usable_previous_run(self):
        for previous in (None, 0):
            m = self.run_volume(10, max_change_pct=1, previous_rows=previous)
            self.assertTrue(m.healthy)
            self.assertNotIn("vs the previous run", m.detail)

    def test_change_is_reported_even_without_a_limit(self):
        m = self.run_volume(150, previous_rows=100)
        self.assertTrue(m.healthy)
        self.assertIn("+50.0%", m.detail)

    def test_empty_dataset(self):
        self.assertFalse(self.run_volume(0, min_rows=1).healthy)
        self.assertTrue(self.run_volume(0, max_rows=5).healthy)

    def test_metric_identity(self):
        m = self.run_volume(3)
        self.assertEqual(
            (m.metric_id, m.family, m.column),
            ("t:pipeline_reliability:_rows", "pipeline_reliability", "_rows"))


class AggregateTests(unittest.TestCase):
    def test_count_nulls_distinct(self):
        rows = [{"n": 1}, {"n": 1}, {"n": ""}, {"n": "bad"}, {"n": 3}, {}]
        self.assertEqual(agg("count", "n", rows).value, 3)      # three real values
        self.assertEqual(agg("nulls", "n", rows).value, 3)      # blank, unparseable and missing are all "no value"
        self.assertEqual(agg("distinct", "n", rows).value, 2)

    def test_numeric_statistics(self):
        rows = [{"x": "2.5"}, {"x": 4}, {"x": ""}, {"x": "oops"}, {"x": "-1"}]
        self.assertEqual(agg("min", "x", rows).value, -1.0)
        self.assertEqual(agg("max", "x", rows).value, 4.0)
        self.assertAlmostEqual(agg("sum", "x", rows).value, 5.5)
        self.assertAlmostEqual(agg("mean", "x", rows).value, 5.5 / 3)

    def test_bounds_decide_health_and_are_inclusive(self):
        rows = [{"x": 10}, {"x": 20}]
        self.assertTrue(agg("mean", "x", rows, low=15, high=15).healthy)
        below, above = agg("mean", "x", rows, low=16), agg("mean", "x", rows, high=14)
        self.assertEqual((below.healthy, above.healthy), (False, False))
        self.assertIn("expected 16..inf", below.detail)
        self.assertIn("expected -inf..14", above.detail)
        self.assertEqual((below.failures, below.total), (1, 1))

    def test_no_values_is_unhealthy_for_value_statistics_but_fine_for_counts(self):
        rows = [{"x": ""}, {"x": "abc"}]
        for stat in ("min", "max", "mean", "sum"):
            m = agg(stat, "x", rows, low=0)
            self.assertFalse(m.healthy, stat)
            self.assertIn("no values to aggregate", m.detail)
            self.assertIsNone(m.value)
        self.assertTrue(agg("count", "x", rows, high=0).healthy)
        self.assertTrue(agg("distinct", "x", rows, high=0).healthy)

    def test_dates_and_datetimes(self):
        rows = [{"d": "2026-03-01"}, {"d": "2026-01-15"}, {"d": ""}]
        earliest = agg("min", "d", rows)
        self.assertIsNone(earliest.value)                      # only numeric results fill the numeric value field
        self.assertIn("min(d) = 2026-01-15", earliest.detail)
        self.assertTrue(agg("max", "d", rows, low=date(2026, 3, 1)).healthy)
        # naive and timezone-aware datetimes mix without a TypeError (naive means UTC)
        ts_rows = [{"ts": "2026-01-01T00:00:00"}, {"ts": "2026-01-02T00:00:00Z"},
                   {"ts": "2026-01-01T12:00:00+02:00"}]
        newest = agg("max", "ts", ts_rows, low=datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertIsNone(newest.value)  # datetimes have no numeric value, but the verdict is still computed
        self.assertTrue(newest.healthy)
        self.assertIn("2026-01-02 00:00:00+00:00", newest.detail)
        naive_bound = agg("min", "ts", ts_rows, low=datetime(2026, 1, 1))
        self.assertTrue(naive_bound.healthy)

    def test_running_sum_stays_accurate(self):
        rows = [{"x": 1e16}] + [{"x": 1.0}] * 10
        # a naive running sum would lose every 1.0 once the total reaches 1e16
        self.assertEqual(agg("sum", "x", rows).value, math.fsum([1e16] + [1.0] * 10))

    def test_distinct_cap_is_flagged(self):
        import dataforge.checks.aggregate as module
        old = module.DISTINCT_CAP
        module.DISTINCT_CAP = 5
        self.addCleanup(setattr, module, "DISTINCT_CAP", old)
        m = agg("distinct", "n", [{"n": i} for i in range(50)], high=1000)
        self.assertIn("(distinct count capped)", m.detail)

    def test_labels_identity_and_coverage(self):
        default = agg("mean", "x", [{"x": 1}])
        named = agg("mean", "x", [{"x": 1}], name="avg_price")
        self.assertEqual((default.metric_id, default.column), ("t:custom:mean_x", "mean_x"))
        self.assertEqual((named.metric_id, named.family, named.covers), ("t:custom:avg_price", "custom", ("x",)))

    def test_unknown_column_is_rejected(self):
        with self.assertRaises(SchemaError):
            AggregateCheck("t", SCHEMA, [AggregateSpec("nope", "count")])

    def test_several_aggregates_in_one_pass(self):
        check = AggregateCheck("t", SCHEMA, [AggregateSpec("n", "count"), AggregateSpec("n", "nulls"),
                                            AggregateSpec("x", "sum")])
        results = feed(check, [{"n": 1, "x": 2}, {"n": "", "x": 3}])
        self.assertEqual([m.value for m in results], [1, 1, 5.0])


class VolumeBaselineTests(unittest.TestCase):
    """max_change_pct accepts a count within the limit of the previous run OR the last healthy run."""

    def check(self, rows, previous, baseline, limit=30):
        (m,) = feed(VolumeCheck("t", max_change_pct=limit, previous_rows=previous, baseline_rows=baseline),
                    [{"n": i} for i in range(rows)])
        return m

    def test_recovery_after_an_outage_is_not_a_second_alarm(self):
        m = self.check(rows=210, previous=80, baseline=200)    # +162% vs previous, +5% vs last healthy
        self.assertTrue(m.healthy, m.detail)
        self.assertIn("+162.5% vs the previous run (80 rows)", m.detail)
        self.assertIn("+5.0% vs the last healthy run (200 rows)", m.detail)

    def test_a_fresh_drop_is_flagged_against_both_references(self):
        m = self.check(rows=80, previous=200, baseline=200)    # both references are the same run
        self.assertFalse(m.healthy)
        self.assertEqual(m.detail.count("vs the"), 1)          # shown once, not twice
        self.assertIn("changed by more than 30%", m.detail)

    def test_a_sustained_new_level_alerts_once_not_forever(self):
        first = self.check(rows=80, previous=200, baseline=200)
        second = self.check(rows=80, previous=80, baseline=200)   # now steady versus the previous run
        self.assertEqual((first.healthy, second.healthy), (False, True))

    def test_exceeding_the_limit_against_both_distinct_references_is_flagged(self):
        self.assertFalse(self.check(rows=500, previous=100, baseline=150).healthy)

    def test_each_reference_alone_is_enough_data(self):
        self.assertTrue(self.check(rows=105, previous=None, baseline=100).healthy)
        self.assertFalse(self.check(rows=300, previous=None, baseline=100).healthy)
        self.assertTrue(self.check(rows=105, previous=100, baseline=None).healthy)
        self.assertTrue(self.check(rows=5, previous=None, baseline=None).healthy)  # nothing to compare with

    def test_absolute_bounds_still_apply_even_when_the_change_is_small(self):
        (m,) = feed(VolumeCheck("t", min_rows=100, max_change_pct=50, previous_rows=60, baseline_rows=60),
                    [{"n": i} for i in range(50)])
        self.assertFalse(m.healthy)
        self.assertIn("below the minimum of 100", m.detail)


class StoreVolumeQueryTests(unittest.TestCase):
    def test_last_healthy_volume_rows_ignores_unhealthy_and_failed_runs(self):
        from dataforge.checks.base import MetricResult
        from dataforge.store import RunRecord, Store, make_run_id

        def record(store, day, rows, status, healthy):
            rid = make_run_id("d", f"in{day}", "cfg")
            metrics = [MetricResult("d:pipeline_reliability:_rows", "pipeline_reliability", "_rows", 1,
                                    0 if healthy else 1, healthy)] if status == "success" else []
            store.record_run(RunRecord(rid, "d", f"in{day}", "cfg", f"2026-10-{day}T10:00:00", status, rows), metrics)

        with Store() as store:
            self.assertIsNone(store.last_healthy_volume_rows("d"))
            record(store, "01", 200, "success", True)
            record(store, "02", 80, "success", False)    # volume alarm: not a baseline
            record(store, "03", 0, "failed", False)      # failed run: not a baseline
            self.assertEqual(store.last_healthy_volume_rows("d"), 200)
            self.assertEqual(store.last_success_rows("d"), 80)
            record(store, "04", 190, "success", True)
            self.assertEqual(store.last_healthy_volume_rows("d"), 190)
            self.assertIsNone(store.last_healthy_volume_rows("other"))


if __name__ == "__main__":
    unittest.main()
