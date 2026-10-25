import sqlite3
import unittest

from dataforge.checks.base import MetricResult
from dataforge.issues import IssueError, assign, comment, list_issues, resolve, response_stats, sync_issues
from dataforge.scoring import coverage, health_series, metric_health, reliability, tables_monitored_series
from dataforge.store import RunRecord, Store, make_run_id, stable_hash


def metric(ds, family, col, healthy=True, covers=None):
    return MetricResult(f"{ds}:{family}:{col}", family, col, 10, 0 if healthy else 3, healthy,
                        covers=tuple(covers if covers is not None else ([col] if col != "*" else [])))


def run(ds, day, status="success", salt="", cols=4):
    rid = make_run_id(ds, "in" + day + salt, "cfg")
    return RunRecord(rid, ds, "in" + day, "cfg", f"2026-10-{day}T10:00:00", status, 10, 1,
                     "" if status == "success" else "boom", 1, cols)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)

    def test_migrations_are_idempotent(self):
        v = self.store.version()
        self.assertEqual(self.store.migrate(), v)
        self.assertGreaterEqual(v, 2)

    def test_run_ids_are_deterministic_and_salted(self):
        self.assertEqual(make_run_id("a", "h", "c"), make_run_id("a", "h", "c"))
        self.assertNotEqual(make_run_id("a", "h", "c"), make_run_id("a", "h", "c", "x"))
        self.assertEqual(stable_hash({"b": 1, "a": 2}), stable_hash({"a": 2, "b": 1}))

    def test_record_run_is_idempotent(self):
        r = run("orders", "01")
        ms = [metric("orders", "validity", "id")]
        self.assertTrue(self.store.record_run(r, ms))
        self.assertFalse(self.store.record_run(r, ms))
        self.assertEqual(len(self.store.runs()), 1)
        self.assertEqual(len(self.store.metrics_for_run(r.run_id)), 1)

    def test_failed_inserts_roll_back(self):
        r = run("orders", "01")
        dup = [metric("orders", "validity", "id"), metric("orders", "validity", "id")]
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.record_run(r, dup)  # primary-key clash inside the transaction
        self.assertEqual(self.store.runs(), [])
        self.assertEqual(self.store.datasets(), [])


class IssueTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)

    def test_dedupe_auto_resolve_and_reopen(self):
        bad = [metric("o", "validity", "a", healthy=False)]
        s1 = sync_issues(self.store, "o", "r1", bad, "2026-10-01T10:00:00")
        s2 = sync_issues(self.store, "o", "r2", bad, "2026-10-02T10:00:00")
        self.assertEqual((s1.opened, s2.opened, s2.refreshed), (1, 0, 1))
        s3 = sync_issues(self.store, "o", "r3", [metric("o", "validity", "a")], "2026-10-03T10:00:00")
        self.assertEqual(s3.auto_resolved, 1)
        sync_issues(self.store, "o", "r4", bad, "2026-10-04T10:00:00")
        issues = list_issues(self.store)
        self.assertEqual([i["status"] for i in issues], ["resolved", "open"])

    def test_idempotent_sync_same_run(self):
        bad = [metric("o", "validity", "a", healthy=False)]
        sync_issues(self.store, "o", "r1", bad, "2026-10-01T10:00:00")
        again = sync_issues(self.store, "o", "r1", bad, "2026-10-01T10:00:00")
        self.assertEqual((again.opened, again.refreshed), (0, 0))
        self.assertEqual(len(list_issues(self.store)), 1)

    def test_lifecycle_and_stats(self):
        ms = [metric("o", "validity", c, healthy=False) for c in "abcd"]
        sync_issues(self.store, "o", "r1", ms, "2026-10-01T00:00:00")
        assign(self.store, 1, "ella")
        comment(self.store, 2)
        resolve(self.store, 1, "ella", "2026-10-01T04:00:00")
        resolve(self.store, 3, "miles", "2026-10-01T02:00:00")
        sync_issues(self.store, "o", "r2", [metric("o", "validity", "d")], "2026-10-01T06:00:00")
        stats = response_stats(self.store)
        self.assertEqual((stats["total"], stats["open"], stats["closed"]), (4, 1, 3))
        self.assertEqual(stats["closed_by_user"], {"ella": 1, "miles": 1})
        self.assertAlmostEqual(stats["avg_hours_to_resolve"], (4 + 2 + 6) / 3)
        self.assertAlmostEqual(stats["pct_interacted"], 3 / 4)  # 1,2,3 touched; 4 auto only

    def test_errors(self):
        with self.assertRaises(IssueError):
            assign(self.store, 99, "x")
        sync_issues(self.store, "o", "r1", [metric("o", "validity", "a", healthy=False)], "2026-10-01T00:00:00")
        resolve(self.store, 1, "x", "2026-10-01T01:00:00")
        with self.assertRaises(IssueError):
            resolve(self.store, 1, "x", "2026-10-01T02:00:00")
        with self.assertRaises(IssueError):
            assign(self.store, 1, "y")

    def test_empty_stats(self):
        stats = response_stats(self.store)
        self.assertIsNone(stats["avg_hours_to_resolve"])
        self.assertIsNone(stats["pct_interacted"])


class ScoringTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)
        s = self.store
        s.record_run(run("orders", "01"), [
            metric("orders", "validity", "id"), metric("orders", "completeness", "id"),
            metric("orders", "completeness", "name", healthy=False),
            metric("orders", "pipeline_reliability", "ts", covers=[])])
        s.record_run(run("orders", "02"), [
            metric("orders", "validity", "id"), metric("orders", "completeness", "id"),
            metric("orders", "completeness", "name"),
            metric("orders", "pipeline_reliability", "ts", healthy=False, covers=[])])
        s.record_run(run("users", "02"), [metric("users", "validity", "id")])
        s.record_run(run("users", "03", status="failed"), [])

    def test_tables_monitored(self):
        self.assertEqual(tables_monitored_series(self.store), [("2026-10-01", 1), ("2026-10-02", 2), ("2026-10-03", 2)])

    def test_coverage(self):
        cov = coverage(self.store)
        self.assertEqual(cov["tables"], 2)
        # columns_total: orders 4 + users 4 = 8; validity covers orders.id + users.id
        self.assertAlmostEqual(cov["by_family"]["validity"], 2 / 8)
        self.assertAlmostEqual(cov["by_family"]["completeness"], 2 / 8)
        self.assertAlmostEqual(cov["by_family"]["pipeline_reliability"], 1 / 2)
        self.assertEqual(cov["by_family"]["distribution"], 0.0)
        self.assertAlmostEqual(cov["overall"], (2 / 8 + 2 / 8 + 0.5) / 6)

    def test_reliability(self):
        rel = reliability(self.store)
        self.assertEqual(rel["series"], [("2026-10-01", 1.0), ("2026-10-02", 0.5), ("2026-10-03", 0.0)])
        self.assertEqual(rel["score"], 0.0)

    def test_metric_health_uses_latest_success_only(self):
        rows = {r["family"]: r for r in metric_health(self.store)}
        self.assertEqual((rows["validity"]["metrics"], rows["validity"]["issues"]), (2, 0))
        self.assertAlmostEqual(rows["pipeline_reliability"]["pct_healthy"], 0.0)
        self.assertIsNone(rows["distribution"]["pct_healthy"])

    def test_health_series(self):
        series = health_series(self.store)
        self.assertEqual(series["completeness"], [("2026-10-01", 2 / 4), ("2026-10-02", 1.0)])

    def test_empty_store(self):
        empty = Store()
        self.addCleanup(empty.close)
        self.assertEqual(coverage(empty)["overall"], 0.0)
        self.assertIsNone(reliability(empty)["score"])


if __name__ == "__main__":
    unittest.main()
