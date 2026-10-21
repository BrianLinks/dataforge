"""End-to-end test of examples/retail: planted defects must be found, exactly and repeatably."""
import csv
import importlib.util
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dataforge.config import load_project
from dataforge.engine import run_dataset
from dataforge.issues import list_issues
from dataforge.notify import Notifier
from dataforge.store import Store

ROOT = Path(__file__).resolve().parents[1] / "examples" / "retail"
NOW = datetime(2026, 10, 17, 9, tzinfo=timezone.utc)


def load_generator():
    spec = importlib.util.spec_from_file_location("retail_generate", ROOT / "generate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RetailExampleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name) / "retail"
        shutil.copytree(ROOT, self.dir, ignore=shutil.ignore_patterns("__pycache__", "data", "out", ".dataforge"))
        self.planted = load_generator().generate(self.dir / "data", seed=11)
        self.proj = load_project(self.dir / "dataforge.json")
        self.store = Store()
        self.notifier = Notifier(self.proj.notifications)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.store.close)

    def run_all(self, when=NOW):
        return {c.name: run_dataset(c, self.store, when, self.proj.output_dir, notifier=self.notifier)
                for c in self.proj.datasets}

    @staticmethod
    def metric(outcome, family, column):
        return next(m for m in outcome.metrics if m.family == family and m.column == column)

    def test_planted_defects_are_found(self):
        runs = self.run_all()
        c, o, p = runs["customers"], runs["orders"], runs["payments"]
        self.assertEqual([r.status for r in runs.values()], ["success"] * 3)
        self.assertEqual((c.rows_total, o.rows_total, p.rows_total), (200, 600, self.planted["payments"]))
        # customers
        self.assertEqual(self.metric(c, "completeness", "country").failures, self.planted["null_country"])
        self.assertEqual(self.metric(c, "validity", "email").failures, self.planted["invalid_emails"])
        # Pinned for seed 11: three planted duplicates produce four repeats because one copied
        # email was itself later overwritten by another corruption.
        self.assertEqual(self.metric(c, "uniqueness", "email").failures, 4)
        # orders
        self.assertEqual(self.metric(o, "validity", "total").failures, self.planted["negative_totals"])
        self.assertEqual(self.metric(o, "validity", "ref:customer_id").failures, self.planted["orphan_customer_ids"])
        # payments
        self.assertEqual(self.metric(p, "validity", "ref:order_id").failures, self.planted["orphan_order_ids"])
        self.assertEqual(self.metric(p, "custom", "rule_1").failures, self.planted["non_positive_payments"])
        # healthy where nothing was planted
        for outcome, col in ((o, "order_id"), (p, "amount")):
            self.assertTrue(self.metric(outcome, "completeness", col).healthy)
        self.assertTrue(self.metric(o, "pipeline_reliability", "order_date").healthy)
        self.assertTrue(self.metric(p, "pipeline_reliability", "paid_at").healthy)

    def test_events_issues_and_idempotent_rerun(self):
        runs = self.run_all()
        opened = sum(r.issues.opened for r in runs.values())
        self.assertEqual(opened, len(list_issues(self.store, status="open")))
        events = [json.loads(x) for x in (self.dir / "out" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len([e for e in events if e["type"] == "issue_opened"]), opened)
        again = self.run_all()
        self.assertEqual({r.status for r in again.values()}, {"skipped"})
        self.assertEqual(len((self.dir / "out" / "events.jsonl").read_text(encoding="utf-8").splitlines()), len(events))

    def test_fixing_the_reference_data_resolves_the_orders_issue(self):
        self.run_all()
        orders_issue = next(i for i in list_issues(self.store, status="open")
                            if i["dataset"] == "orders" and "ref:customer_id" in i["metric_id"])
        # Add the missing customers (ids 201-250) to the customers file.
        path = self.dir / "data" / "customers.csv"
        with open(path, "a", encoding="utf-8", newline="") as h:
            w = csv.writer(h, lineterminator="\n")
            for i in range(201, 251):
                w.writerow([i, f"late{i}@shop.example", "KE", "basic", "2026-01-01"])
        later = NOW + timedelta(hours=1)
        runs = self.run_all(later)
        self.assertEqual(runs["orders"].status, "success")          # reference changed -> new run
        self.assertTrue(self.metric(runs["orders"], "validity", "ref:customer_id").healthy)
        status = {i["id"]: i["status"] for i in list_issues(self.store)}
        self.assertEqual(status[orders_issue["id"]], "resolved")
        self.assertEqual(runs["payments"].status, "skipped")        # its inputs did not change

    def test_generator_is_deterministic(self):
        gen = load_generator()
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            gen.generate(a, seed=3)
            gen.generate(b, seed=3)
            for name in ("customers.csv", "orders.csv", "payments.csv"):
                self.assertEqual((Path(a) / name).read_bytes(), (Path(b) / name).read_bytes())


if __name__ == "__main__":
    unittest.main()
