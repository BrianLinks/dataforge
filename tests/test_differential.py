"""Differential tests: the real checks versus deliberately naive reference implementations.

Each reference is written independently (plain loops and Counters, no shared helpers) and must agree
with the engine on thousands of random datasets, including nulls, junk and boundary values.
"""
import math
import os
import random
import re
import unittest
from collections import Counter
from datetime import datetime, timezone

from dataforge.checks import (
    AggregateCheck,
    AggregateSpec,
    CompletenessCheck,
    FreshnessCheck,
    RuleCheck,
    UniquenessCheck,
    ValidityCheck,
    VolumeCheck,
    build_category_profile,
    build_context,
    category_psi,
)
from dataforge.schema import Schema

SCALE = int(os.environ.get("FUZZ_SCALE", "1"))
SEED = int(os.environ.get("FUZZ_SEED_OFFSET", "0"))
NOW = datetime(2026, 10, 17, 12, 0, tzinfo=timezone.utc)

SCHEMA = Schema.from_dict({
    "name": "d", "primary_key": ["k1", "k2"],
    "fields": [
        {"name": "id", "type": "integer", "nullable": False, "unique": True, "min": 0, "max": 50},
        {"name": "k1", "type": "string"}, {"name": "k2", "type": "integer"},
        {"name": "amount", "type": "float", "min": -10, "max": 10},
        {"name": "code", "type": "string", "pattern": "[A-C][0-9]", "min_length": 2, "max_length": 2},
        {"name": "kind", "type": "string", "enum": ["x", "y", "z"]},
        {"name": "lo", "type": "integer"}, {"name": "hi", "type": "integer"},
        {"name": "ts", "type": "datetime"}, {"name": "dev", "type": "string"},
    ],
})
NULLS = {"", "null", "none", "na", "n/a", "nan"}


def random_row(rng):
    def maybe(value, junk):
        r = rng.random()
        if r < 0.10:
            return rng.choice(["", " ", "NULL", "n/a", None])
        if r < 0.20:
            return junk
        return value

    return {
        "id": maybe(rng.randint(-3, 55), rng.choice(["x", "1.5", "1_0", "9" * 30, True])),
        "k1": maybe(rng.choice("ab"), 7),
        "k2": maybe(rng.randint(0, 2), "two"),
        "amount": maybe(round(rng.uniform(-12, 12), 1), rng.choice(["abc", "inf", "1e999"])),
        "code": maybe(rng.choice(["A1", "B2", "C9", "D1", "A", "AA", "A12"]), 5),
        "kind": maybe(rng.choice(["x", "y", "z", "w"]), 3.5),
        "lo": maybe(rng.randint(0, 9), "lo"),
        "hi": maybe(rng.randint(0, 9), "hi"),
        "ts": maybe(f"2026-10-{rng.randint(1, 17):02d}T{rng.randint(0, 23):02d}:00:00Z", "yesterday"),
        "dev": maybe(rng.choice(["d1", "d2", "d3"]), 4),
    }


def is_null(v):
    return v is None or (isinstance(v, str) and v.strip().lower() in NULLS)


# ---- naive typed readers (independent of dataforge.schema.coerce) -------------------------------
def as_int(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v == int(v) else None
    if isinstance(v, str):
        t = v.strip()
        return int(t) if re.fullmatch(r"[+-]?\d+", t) else None
    return None


def as_float(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        x = float(v)
    elif isinstance(v, str):
        t = v.strip()
        if not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", t):
            return None
        x = float(t)
    else:
        return None
    return x if math.isfinite(x) else None


def as_str(v):
    return v if isinstance(v, str) else str(v)


def as_dt(v):
    if not isinstance(v, str):
        return None
    try:
        return datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def typed(row, name):
    """None for null or unreadable; otherwise the typed value."""
    v = row.get(name)
    if is_null(v):
        return None
    return {"id": as_int, "k1": as_str, "k2": as_int, "amount": as_float, "code": as_str, "kind": as_str,
            "lo": as_int, "hi": as_int, "ts": as_dt, "dev": as_str}[name](v)


class DifferentialTests(unittest.TestCase):
    def datasets(self, seed, count, rows):
        rng = random.Random(seed + SEED)
        for _ in range(count * SCALE):
            yield [random_row(rng) for _ in range(rng.randint(0, rows))]

    def run_checks(self, rows, *checks):
        for i, raw in enumerate(rows, 1):
            ctx = build_context(SCHEMA, i, raw)
            for c in checks:
                c.observe(ctx)
        return {m.metric_id.split(":", 1)[1]: m for c in checks for m in c.results()}

    def test_completeness_matches_naive_counts(self):
        for rows in self.datasets(1, 300, 40):
            got = self.run_checks(rows, CompletenessCheck("d", SCHEMA, max_null_rate=0.3))
            for f in SCHEMA.fields:
                nulls = sum(1 for r in rows if is_null(r.get(f.name)))
                m = got[f"completeness:{f.name}"]
                self.assertEqual((m.total, m.failures), (len(rows), nulls), f.name)
                limit = 0.0 if not f.nullable else 0.3
                self.assertEqual(m.healthy, (nulls / len(rows) if rows else 0.0) <= limit, f.name)

    def test_uniqueness_matches_naive_counts(self):
        for rows in self.datasets(2, 300, 60):
            got = self.run_checks(rows, UniquenessCheck("d", SCHEMA))
            ids = [typed(r, "id") for r in rows]
            ids = [i for i in ids if i is not None]
            self.assertEqual(got["uniqueness:id"].failures, len(ids) - len(set(ids)))
            self.assertEqual(got["uniqueness:id"].total, len(ids))
            pairs = [(typed(r, "k1"), typed(r, "k2")) for r in rows]
            pairs = [p for p in pairs if p[0] is not None and p[1] is not None]
            self.assertEqual(got["uniqueness:k1+k2"].failures, len(pairs) - len(set(pairs)))
            self.assertEqual(got["uniqueness:k1+k2"].total, len(pairs))

    def test_validity_matches_naive_counts(self):
        def naive_bad(name, v):
            if name == "id":
                x = as_int(v)
                return x is None or x < 0 or x > 50
            if name == "amount":
                x = as_float(v)
                return x is None or x < -10 or x > 10
            if name == "code":
                s = as_str(v)
                return re.fullmatch("[A-C][0-9]", s) is None or not 2 <= len(s) <= 2
            if name == "kind":
                return as_str(v) not in ("x", "y", "z")
            if name in ("k2", "lo", "hi"):
                return as_int(v) is None
            if name == "ts":
                return as_dt(v) is None
            return False  # k1, dev: any scalar is a valid string

        for rows in self.datasets(3, 300, 40):
            got = self.run_checks(rows, ValidityCheck("d", SCHEMA))
            for f in SCHEMA.fields:
                present = [r.get(f.name) for r in rows if not is_null(r.get(f.name))]
                bad = sum(1 for v in present if naive_bad(f.name, v))
                m = got[f"validity:{f.name}"]
                self.assertEqual((m.total, m.failures), (len(present), bad), f.name)

    def test_custom_rule_matches_naive_evaluation_with_null_skipping(self):
        for rows in self.datasets(4, 300, 50):
            got = self.run_checks(rows, RuleCheck("d", {"order": "lo <= hi", "mix": "lo + 1 > hi or kind == 'x'"}))
            evaluated = failed = 0
            for r in rows:
                lo, hi = typed(r, "lo"), typed(r, "hi")
                if lo is None or hi is None:
                    continue
                evaluated += 1
                failed += 0 if lo <= hi else 1
            m = got["custom:order"]
            self.assertEqual((m.total, m.failures), (evaluated, failed))

    def test_three_valued_or_matches_truth_table(self):
        for rows in self.datasets(5, 200, 50):
            got = self.run_checks(rows, RuleCheck("d", {"mix": "lo + 1 > hi or kind == 'x'"}))["custom:mix"]
            evaluated = failed = 0
            for r in rows:
                lo, hi, kind = typed(r, "lo"), typed(r, "hi"), typed(r, "kind")
                left = None if lo is None or hi is None else lo + 1 > hi
                right = None if kind is None else kind == "x"
                if left is True or right is True:
                    verdict = True
                elif left is None or right is None:
                    verdict = None
                else:
                    verdict = False
                if verdict is None:
                    continue
                evaluated += 1
                failed += 0 if verdict else 1
            self.assertEqual((got.total, got.failures), (evaluated, failed))

    def test_grouped_freshness_matches_naive_ages(self):
        for rows in self.datasets(6, 300, 40):
            check = FreshnessCheck("d", SCHEMA, "ts", 48, NOW, group_by="dev")
            (m,) = [x for x in self.run_checks(rows, check).values()]
            newest = {}
            for r in rows:
                t, g = typed(r, "ts"), typed(r, "dev")
                if t is None or g is None:
                    continue
                t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
                newest[g] = max(newest.get(g, t), t)
            if not any(typed(r, "ts") is not None for r in rows):
                self.assertFalse(m.healthy)
                continue
            stale = sum(1 for t in newest.values() if (NOW - t).total_seconds() / 3600 > 48)
            self.assertEqual((m.total, m.failures), (max(len(newest), 1), stale))

    def test_category_psi_matches_textbook_formula(self):
        rng = random.Random(7 + SEED)
        for _ in range(400 * SCALE):
            cats = "abcdef"
            base = {c: rng.randint(0, 40) for c in cats}
            now = {c: rng.randint(0, 40) for c in cats}
            if sum(base.values()) == 0 or sum(now.values()) == 0:
                continue
            profile = build_category_profile({c: n for c, n in base.items() if n})
            got = category_psi(profile, {c: n for c, n in now.items() if n})
            eps = 1e-4
            want = 0.0
            tb, tn = sum(base.values()), sum(now.values())
            unseen = sum(now[c] for c in cats if base[c] == 0)   # documented rule: unseen categories are pooled
            for c in cats:
                if base[c] == 0:
                    continue
                e, a = base[c] / tb, max(now[c] / tn, eps)
                want += (a - e) * math.log(a / e)
            if unseen:
                e, a = eps, max(unseen / tn, eps)
                want += (a - e) * math.log(a / e)
            self.assertAlmostEqual(got, want, places=9)
            self.assertGreaterEqual(got, -1e-12)

    def test_volume_counts_every_observed_row(self):
        for rows in self.datasets(10, 100, 60):
            (m,) = self.run_checks(rows, VolumeCheck("d", min_rows=5)).values()
            self.assertEqual(m.value, float(len(rows)))
            self.assertEqual(m.healthy, len(rows) >= 5)

    def test_aggregates_match_naive_statistics(self):
        plan = [("amount", ("count", "nulls", "distinct", "min", "max", "mean", "sum")),
                ("lo", ("count", "nulls", "distinct", "min", "max", "mean", "sum")),
                ("kind", ("count", "nulls", "distinct")),
                ("ts", ("count", "nulls", "distinct", "min", "max"))]
        specs = [AggregateSpec(column, stat) for column, stats in plan for stat in stats]
        for rows in self.datasets(11, 300, 60):
            got = self.run_checks(rows, AggregateCheck("d", SCHEMA, specs))
            for column, stats in plan:
                present = [v for v in (typed(r, column) for r in rows) if v is not None]
                if column == "ts":  # the check treats naive timestamps as UTC
                    present = [v if v.tzinfo else v.replace(tzinfo=timezone.utc) for v in present]
                for stat in stats:
                    m = got[f"custom:{stat}_{column}"]
                    label = f"{stat}({column}) over {len(rows)} rows"
                    if stat == "count":
                        self.assertEqual(m.value, len(present), label)
                    elif stat == "nulls":
                        self.assertEqual(m.value, len(rows) - len(present), label)
                    elif stat == "distinct":
                        self.assertEqual(m.value, len(set(present)), label)
                    elif not present:
                        self.assertIsNone(m.value, label)
                        self.assertIn("no values to aggregate", m.detail)
                    elif stat in ("min", "max"):
                        want = (min if stat == "min" else max)(present)
                        if column == "ts":
                            self.assertIn(f"{stat}({column}) = {want}", m.detail, label)
                        else:
                            self.assertEqual(m.value, float(want), label)
                    else:
                        total = math.fsum(float(v) for v in present)
                        want = total if stat == "sum" else total / len(present)
                        self.assertAlmostEqual(m.value, want, places=6, msg=label)

    def test_counter_sanity_of_violation_samples(self):
        # Samples are capped but never invent rows: every sampled row index exists and is unique per code.
        for rows in self.datasets(8, 100, 120):
            m = self.run_checks(rows, ValidityCheck("d", SCHEMA))["validity:amount"]
            seen = Counter((v.row, v.code) for v in m.violations)
            self.assertTrue(all(1 <= r <= len(rows) for r, _ in seen))
            self.assertTrue(all(n == 1 for n in seen.values()))
            self.assertLessEqual(len(m.violations), 50)


if __name__ == "__main__":
    unittest.main()


class FilePathDifferentialTests(unittest.TestCase):
    """CSV on disk -> engine (tiny chunks) must give the same numbers as feeding the rows directly."""

    def test_engine_over_csv_equals_in_memory_checks(self):
        import csv
        import json
        import tempfile
        from pathlib import Path

        from dataforge.config import parse_project
        from dataforge.engine import run_dataset
        from dataforge.store import Store

        rng = random.Random(9 + SEED)
        cols = [f.name for f in SCHEMA.fields]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "s.json").write_text(json.dumps(SCHEMA.to_dict()), encoding="utf-8")
            for case in range(25 * SCALE):
                rows = [{k: ("" if v is None else str(v)) for k, v in random_row(rng).items()}
                        for _ in range(rng.randint(1, 80))]
                with open(base / "d.csv", "w", encoding="utf-8", newline="") as h:
                    w = csv.DictWriter(h, cols, lineterminator="\n")
                    w.writeheader()
                    w.writerows(rows)
                cfg = parse_project({"datasets": [{
                    "name": "d", "path": "d.csv", "schema": "s.json", "chunk_size": rng.choice([1, 3, 7, 1000]),
                    "freshness": {"column": "ts", "max_age_hours": 48, "group_by": "dev"},
                    "completeness": {"max_null_rate": 0.3}}]}, base)
                with Store() as store:
                    out = run_dataset(cfg.datasets[0], store, NOW, base / "out")
                self.assertEqual(out.status, "success", out.error)
                self.assertEqual(out.rows_total + out.rows_quarantined, len(rows))
                direct = {}
                checks = [CompletenessCheck("d", SCHEMA, max_null_rate=0.3), UniquenessCheck("d", SCHEMA),
                          ValidityCheck("d", SCHEMA), FreshnessCheck("d", SCHEMA, "ts", 48, NOW, group_by="dev")]
                for i, raw in enumerate(rows, 1):
                    ctx = build_context(SCHEMA, i, raw)
                    for c in checks:
                        c.observe(ctx)
                for c in checks:
                    for m in c.results():
                        direct[m.metric_id] = (m.total, m.failures, m.healthy)
                got = {m.metric_id: (m.total, m.failures, m.healthy) for m in out.metrics}
                for metric_id, want in direct.items():
                    self.assertEqual(got[metric_id], want, f"case {case}: {metric_id}")
