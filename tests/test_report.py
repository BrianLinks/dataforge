import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

from dataforge.engine import run_dataset
from dataforge.gen import GenSpec, write_csv_file, write_project
from dataforge.config import load_project
from dataforge.issues import assign, resolve
from dataforge.report import dashboard_summary, hbar_chart, line_chart, nice_max, render_dashboard
from dataforge.store import Store

NOW = datetime(2026, 10, 17, 9, 0, tzinfo=timezone.utc)
VOID = {"meta", "br", "hr", "img", "input", "link", "circle", "line", "rect", "path"}


class Balance(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack, self.errors = [], []

    def handle_starttag(self, tag, attrs):
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if not self.stack or self.stack.pop() != tag:
            self.errors.append(tag)


class SvgTests(unittest.TestCase):
    def test_line_chart_basic_and_empty(self):
        svg = line_chart({"a": [("2026-10-01", 1.0), ("2026-10-02", 3.0), ("2026-10-03", 2.0)]})
        self.assertIn("<path", svg)
        self.assertEqual(svg.count("<circle"), 3)
        self.assertIn("No data yet", line_chart({}))

    def test_single_point_renders_without_path(self):
        svg = line_chart({"a": [("2026-10-01", 0.5)]}, percent=True)
        self.assertNotIn("<path", svg)
        self.assertIn("50%", svg)

    def test_escaping(self):
        svg = line_chart({"<b>x</b>": [("2026-10-01", 1.0), ("2026-10-02", 2.0)]}, title='"><script>')
        self.assertNotIn("<script>", svg)
        self.assertNotIn("<b>", svg)

    def test_hbar(self):
        svg = hbar_chart([("ann", 70), ("bo", 10)])
        self.assertIn("70", svg)
        self.assertIn("No data yet", hbar_chart([]))
        self.assertIn("85%", hbar_chart([("x", 0.85)], percent=True))

    def test_nice_max(self):
        self.assertEqual(nice_max(0), 1.0)
        self.assertEqual(nice_max(1600), 2000)
        self.assertEqual(nice_max(7), 10)
        self.assertEqual(nice_max(0.4), 1)

    def test_deterministic(self):
        data = {"a": [("2026-10-01", 1.0), ("2026-10-02", 2.0)]}
        self.assertEqual(line_chart(data), line_chart(data))


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.store = Store()
        self.addCleanup(self.store.close)

    def populated(self):
        proj = load_project(write_project(self.dir, GenSpec(rows=400, invalid_rate=0.15, seed=3)))
        cfg = proj.datasets[0]
        for day in range(3):
            write_csv_file(cfg.path, GenSpec(rows=400, invalid_rate=0.15, seed=10 + day,
                                             end=datetime(2026, 10, 15 + day, 8, 0)))
            run_dataset(cfg, self.store, NOW + timedelta(days=day - 2), proj.output_dir)
        return cfg

    def test_empty_store_renders(self):
        html = render_dashboard(self.store, "never")
        self.assertIn("No data yet", html)
        self.assertIn("n/a", html)

    def test_populated_dashboard_is_self_contained_and_well_formed(self):
        self.populated()
        html = render_dashboard(self.store, "2026-10-17 09:00")
        p = Balance()
        p.feed(html)
        self.assertEqual(p.errors, [])
        self.assertEqual(p.stack, [])
        self.assertNotIn("<script", html)
        self.assertIsNone(re.search(r"(?:src|href)=[\"']https?:", html))
        for needle in ("Monitoring coverage", "Pipeline reliability", "Data quality", "Issue response",
                       "Uniqueness", "Distributions", "Custom"):
            self.assertIn(needle, html)
        self.assertGreater(html.count("<svg"), 4)

    def test_dashboard_is_deterministic(self):
        self.populated()
        a = render_dashboard(self.store, "t")
        self.assertEqual(a, render_dashboard(self.store, "t"))

    def test_issue_response_panel_reflects_actions(self):
        self.populated()
        assign(self.store, 1, "ella")
        resolve(self.store, 1, "ella", "2026-10-18T09:00:00")
        html = render_dashboard(self.store, "t")
        self.assertIn("ella", html)
        summary = dashboard_summary(self.store)
        self.assertEqual(summary["issues"]["closed_by_user"], {"ella": 1})
        self.assertEqual(len(summary["health"]), 6)


if __name__ == "__main__":
    unittest.main()


class AxisTests(unittest.TestCase):
    def test_count_series_gets_whole_number_ticks(self):
        svg = line_chart({"t": [("2026-10-01", 1.0), ("2026-10-02", 1.0)]})
        ticks = re.findall(r'class="tick">([^<]+)</text>', svg)
        y_ticks = [t for t in ticks if not t.startswith("10-")]
        self.assertEqual(y_ticks, ["0", "1", "2", "3", "4"])

    def test_end_labels_are_anchored_inward(self):
        svg = line_chart({"t": [("2026-10-01", 1.0), ("2026-10-05", 2.0), ("2026-10-17", 3.0)]})
        self.assertRegex(svg, r'text-anchor="start" class="tick">10-01<')
        self.assertRegex(svg, r'text-anchor="end" class="tick">10-17<')
        self.assertRegex(svg, r'text-anchor="middle" class="tick">10-05<')

    def test_single_point_label_stays_centred(self):
        svg = line_chart({"t": [("2026-10-01", 1.0)]})
        self.assertRegex(svg, r'text-anchor="middle" class="tick">10-01<')

    def test_fractional_data_keeps_nice_scale(self):
        svg = line_chart({"t": [("2026-10-01", 0.5), ("2026-10-02", 2.5)]})
        self.assertIn(">2.5<", svg)
