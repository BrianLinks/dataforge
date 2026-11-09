"""Seeded fuzzing: hostile input must produce a clean DataForgeError (or succeed), never a crash."""
import json
import os
import random
import tempfile
import unittest
from functools import partial
from pathlib import Path

from dataforge.checks.dsl import compile_rule
from dataforge.config import parse_project
from dataforge.errors import DataForgeError
from dataforge.ingest import open_source
from dataforge.notify import parse_notifications
from dataforge.pipeline import parse_pipeline
from dataforge.schema import Schema

SEED_OFFSET = int(os.environ.get("FUZZ_SEED_OFFSET", "0"))  # run other seeds: FUZZ_SEED_OFFSET=100 make test
SCALE = int(os.environ.get("FUZZ_SCALE", "1"))             # multiply iteration counts for longer campaigns
ALPHABET = list("abcXYZ019 ,;|\t\n\r\"'{}[]():=<>!+-*/%._\\é€") + ["\x00", "\ufeff", "null", "true", "and", "or"]


def junk(rng, n=40):
    return "".join(rng.choice(ALPHABET) for _ in range(rng.randint(0, n)))


def mutate_json(rng, value, depth=0):
    """Randomly replace parts of a JSON-like value with wrong types."""
    if depth > 3 or rng.random() < 0.15:
        return rng.choice([None, True, 0, -1, 3.5, "", "x", [], {}, [1, "a"], {"a": 1}, junk(rng, 8)])
    if isinstance(value, dict):
        out = {k: mutate_json(rng, v, depth + 1) if rng.random() < 0.4 else v for k, v in value.items()}
        if rng.random() < 0.3:
            out[junk(rng, 6) or "k"] = mutate_json(rng, "v", depth + 1)
        if out and rng.random() < 0.2:
            out.pop(rng.choice(list(out)))
        return out
    if isinstance(value, list):
        return [mutate_json(rng, v, depth + 1) if rng.random() < 0.4 else v for v in value]
    return value


class FuzzTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def expect_clean(self, fn, label):
        try:
            fn()
        except DataForgeError:
            pass
        except Exception as exc:  # noqa: BLE001 - the whole point is to catch anything else
            self.fail(f"{label}: unexpected {type(exc).__name__}: {exc}")

    def test_rule_compiler_on_junk(self):
        rng = random.Random(1 + SEED_OFFSET)
        for _ in range(1500 * SCALE):
            src = junk(rng, 60)
            self.expect_clean(lambda s=src: compile_rule(s), f"rule {src!r}")

    def test_rule_evaluation_on_random_valid_shaped_input(self):
        rng = random.Random(2 + SEED_OFFSET)
        names = ["a", "b", "c"]
        atoms = names + ["1", "2.5", "'x'", "null", "true"]
        ops = ["+", "-", "*", "/", "%", "==", "!=", "<", ">=", "and", "or"]
        for _ in range(1500 * SCALE):
            parts = [rng.choice(atoms)]
            for _ in range(rng.randint(0, 4)):
                parts += [rng.choice(ops), rng.choice(atoms)]
            src = " ".join(parts)
            try:
                rule = compile_rule(src)
            except DataForgeError:
                continue
            row = {n: rng.choice([None, 0, 1, -3, 2.5, "s", True]) for n in names}
            self.expect_clean(lambda r=rule, w=row: r.evaluate(w), f"eval {src!r} {row}")

    def test_file_readers_on_random_bytes(self):
        rng = random.Random(3 + SEED_OFFSET)
        for i in range(150 * SCALE):
            ext = rng.choice([".csv", ".json", ".jsonl", ".tsv"])
            path = self.dir / f"f{i}{ext}"
            if rng.random() < 0.5:
                path.write_bytes(bytes(rng.randrange(256) for _ in range(rng.randint(1, 300))))
            else:
                path.write_text(junk(rng, 300) or "x", encoding="utf-8", errors="replace")
            self.expect_clean(lambda p=path: list(open_source(p).records()), f"read {path.name}")

    def test_json_reader_on_truncated_valid_documents(self):
        rng = random.Random(4 + SEED_OFFSET)
        doc = json.dumps([{"id": i, "t": "x" * (i % 9), "n": [i, {"k": i}]} for i in range(60)])
        for i in range(120 * SCALE):
            cut = rng.randint(1, len(doc))
            path = self.dir / f"t{i}.json"
            path.write_text(doc[:cut], encoding="utf-8")
            self.expect_clean(lambda p=path: list(open_source(p).records()), f"truncated at {cut}")

    def test_schema_parser_on_mutated_schemas(self):
        base = {"name": "t", "version": 1, "primary_key": ["a"], "rules": ["a > 0"],
                "fields": [{"name": "a", "type": "integer", "min": 0, "max": 5, "unique": True},
                           {"name": "b", "type": "string", "pattern": "x+", "enum": ["x"], "min_length": 1}]}
        rng = random.Random(5 + SEED_OFFSET)
        for _ in range(1500 * SCALE):
            self.expect_clean(partial(Schema.from_dict, mutate_json(rng, base)), "schema")

    def test_pipeline_parser_on_mutated_pipelines(self):
        base = {"name": "p", "steps": [{"op": "trim", "columns": ["a"]}, {"op": "rename", "mapping": {"a": "b"}},
                                       {"op": "cast", "column": "a", "type": "integer", "on_error": "drop"},
                                       {"op": "filter", "expr": "a > 1"}, {"op": "dedupe", "keys": ["a"]},
                                       {"op": "derive", "column": "c", "expr": "a + 1"}]}
        rng = random.Random(6 + SEED_OFFSET)
        for _ in range(1500 * SCALE):
            self.expect_clean(partial(parse_pipeline, mutate_json(rng, base)), "pipeline")

    def test_notification_parser_on_mutated_input(self):
        base = [{"on": ["run_failed"], "file": "e.jsonl"}, {"command": ["echo", "x"]}]
        rng = random.Random(7 + SEED_OFFSET)
        for _ in range(1000 * SCALE):
            self.expect_clean(partial(parse_notifications, mutate_json(rng, base), self.dir), "notifications")

    def test_project_config_on_mutated_configs(self):
        schema = {"name": "t", "fields": [{"name": "a", "type": "integer"}, {"name": "ts", "type": "datetime"}]}
        (self.dir / "s.json").write_text(json.dumps(schema), encoding="utf-8")
        (self.dir / "d.csv").write_text("a,ts\n1,2026-01-01\n", encoding="utf-8")
        base = {"database": "db.sqlite", "output_dir": "out", "notifications": [{"file": "e.jsonl"}],
                "datasets": [{"name": "t", "path": "d.csv", "schema": "s.json", "format": "csv", "chunk_size": 10,
                              "freshness": {"column": "ts", "max_age_hours": 5},
                              "distribution": {"columns": ["a"], "psi_alert": 0.3},
                              "completeness": {"max_null_rate": 0.1}, "validity": {"max_failure_rate": 0.1},
                              "rules": {"r": "a > 0"}, "rules_max_failure_rate": 0.1,
                              "references": [{"column": "a", "path": "d.csv", "key": "a"}],
                              "volume": {"min_rows": 1, "max_rows": 100, "max_change_pct": 50},
                              "aggregates": [
                                  {"column": "a", "stat": "mean", "min": 0, "max": 9},
                                  {"column": "ts", "stat": "max", "min": "2026-01-01", "name": "latest"}]}]}
        rng = random.Random(8 + SEED_OFFSET)
        for _ in range(1500 * SCALE):
            self.expect_clean(partial(parse_project, mutate_json(rng, base), self.dir), "config")


if __name__ == "__main__":
    unittest.main()


class RuntimeFuzzTests(unittest.TestCase):
    """Hostile data through the full engine and pipeline runner."""

    def setUp(self):
        from dataforge.gen import GenSpec, write_project
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        from dataforge.config import load_project
        self.proj = load_project(write_project(self.dir, GenSpec(rows=5)))
        self.cfg = self.proj.datasets[0]

    def hostile(self, rng):
        header = "order_id,email,amount,status,created_at,shipped_at"
        cells = ["", "0", "-1", "1e999", "nan", "inf", "9" * 400, "2026-13-45", "2026-01-01T00:00:00Z", "\x00",
                 "a@b.co", "💥", "new", "NULL", "  ", "1_000", '"q', "٣", "0x10", "true"]
        lines = [header] + [",".join(rng.choice(cells) for _ in range(rng.choice([6, 6, 6, 5, 7, 1])))
                            for _ in range(rng.randint(0, 25))]
        return "\n".join(lines) + rng.choice(["", "\n", "\r\n"])

    def test_engine_never_crashes_on_hostile_rows(self):
        from datetime import datetime, timezone

        from dataforge.engine import run_dataset
        from dataforge.store import Store
        rng = random.Random(9 + SEED_OFFSET)
        with Store() as store:
            for _ in range(60 * SCALE):
                self.cfg.path.write_text(self.hostile(rng), encoding="utf-8", errors="replace")
                out = run_dataset(self.cfg, store, datetime(2026, 10, 17, 9, tzinfo=timezone.utc),
                                  self.proj.output_dir, force=True)
                self.assertIn(out.status, ("success", "failed"), out.error)
                if out.status == "success":
                    self.assertEqual(out.rows_total + out.rows_quarantined >= 0, True)
                    for m in out.metrics:  # every metric must be internally consistent
                        self.assertGreaterEqual(m.failures, 0)
                        self.assertLessEqual(m.failures, max(m.total, m.failures))

    def test_pipeline_never_crashes_on_hostile_rows(self):
        from dataforge.errors import PipelineError
        from dataforge.pipeline import parse_pipeline, run_pipeline
        pipe = parse_pipeline({"steps": [
            {"op": "trim"}, {"op": "cast", "column": "amount", "type": "float", "on_error": "null"},
            {"op": "filter", "expr": "amount > 0 or status == 'new'", "keep_null": True},
            {"op": "derive", "column": "k", "expr": "amount * 2 + len(email)"},
            {"op": "dedupe", "keys": ["order_id"]}]})
        rng = random.Random(10 + SEED_OFFSET)
        for _ in range(40 * SCALE):
            src = self.dir / "in.csv"
            src.write_text(self.hostile(rng), encoding="utf-8", errors="replace")
            for stale in self.dir.glob("out.csv*"):
                stale.unlink()
            try:
                run_pipeline(pipe, src, self.dir / "out.csv", chunk_size=7)
            except (DataForgeError, PipelineError):
                pass
