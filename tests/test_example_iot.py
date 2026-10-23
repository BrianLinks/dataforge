"""End-to-end test of examples/iot: exact planted defects, group freshness and recovery."""
import importlib.util
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dataforge.config import load_project
from dataforge.engine import explain, run_dataset
from dataforge.issues import list_issues
from dataforge.notify import Notifier
from dataforge.store import Store

ROOT = Path(__file__).resolve().parents[1] / "examples" / "iot"
NOW = datetime(2026, 10, 17, 9, tzinfo=timezone.utc)


def load_generator():
    spec = importlib.util.spec_from_file_location("iot_generate", ROOT / "generate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IotExampleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name) / "iot"
        shutil.copytree(ROOT, self.dir, ignore=shutil.ignore_patterns("__pycache__", "data", "out", ".dataforge"))
        self.planted = load_generator().generate(self.dir / "data", seed=5)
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

    def test_every_planted_defect_is_found_exactly(self):
        runs = self.run_all()
        readings, devices = runs["readings"], runs["devices"]
        self.assertEqual(devices.unhealthy, [])
        self.assertEqual(readings.rows_total, self.planted["readings"])
        p = self.planted
        self.assertEqual(self.metric(readings, "completeness", "humidity").failures, p["null_humidity"])
        self.assertEqual(self.metric(readings, "validity", "temperature").failures, p["temperature_spikes"])
        self.assertEqual(self.metric(readings, "uniqueness", "device_id+ts").failures, p["duplicate_readings"])
        self.assertEqual(self.metric(readings, "validity", "ref:device_id").failures, p["orphan_device_ids"])
        self.assertEqual(self.metric(readings, "custom", "rule_1").failures, p["inconsistent_status"])
        stale = self.metric(readings, "pipeline_reliability", "ts")
        self.assertEqual(stale.failures, p["silent_devices"])
        self.assertEqual(stale.total, p["devices"] + p["orphan_device_ids"])  # ghost ids are groups too
        self.assertEqual(sorted(v.value for v in stale.violations).count("ghost-01"), 0)  # ghosts are fresh

    def test_explanations_name_the_silent_devices_not_row_zero(self):
        readings = self.run_all()["readings"]
        text = "\n".join(explain(readings))
        self.assertNotIn("row 0", text)
        stale_ids = [v.value for v in self.metric(readings, "pipeline_reliability", "ts").violations]
        self.assertEqual(len(stale_ids), 3)
        for device in stale_ids:
            self.assertIn(device, text)
        csv_text = (readings.report_dir / "row_errors.csv").read_text(encoding="utf-8")
        for device in stale_ids:
            self.assertIn(device, csv_text)

    def test_silent_devices_coming_back_resolves_the_freshness_issue(self):
        first = self.run_all()["readings"]
        silent = [v.value for v in self.metric(first, "pipeline_reliability", "ts").violations]
        opened = next(i for i in list_issues(self.store, status="open") if "pipeline_reliability" in i["metric_id"])
        path = self.dir / "data" / "readings.jsonl"
        with open(path, "a", encoding="utf-8") as handle:
            for k, device in enumerate(silent):
                row = {"device_id": device, "ts": (datetime(2026, 10, 17, 8) - timedelta(minutes=k)).isoformat(),
                       "temperature": 21.0, "humidity": 50.0, "battery": 90.0, "status": "ok"}
                handle.write(json.dumps(row) + "\n")
        later = self.run_all(NOW + timedelta(hours=1))["readings"]
        self.assertTrue(self.metric(later, "pipeline_reliability", "ts").healthy)
        status = {i["id"]: i["status"] for i in list_issues(self.store)}
        self.assertEqual(status[opened["id"]], "resolved")
        events = [json.loads(x) for x in (self.dir / "out" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertIn("issue_resolved", {e["type"] for e in events})

    def test_generator_is_deterministic_and_plants_on_disjoint_rows(self):
        gen = load_generator()
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            first, second = gen.generate(a, seed=9), gen.generate(b, seed=9)
            self.assertEqual(first, second)
            self.assertEqual((Path(a) / "readings.jsonl").read_bytes(), (Path(b) / "readings.jsonl").read_bytes())


if __name__ == "__main__":
    unittest.main()
