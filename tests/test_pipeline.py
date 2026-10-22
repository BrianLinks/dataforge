import csv
import json
import tempfile
import unittest
from pathlib import Path

from dataforge.errors import PipelineError
from dataforge.pipeline import build_step, dry_run, load_pipeline, parse_pipeline, run_pipeline


class Crash(Exception):
    pass


def spec(*steps):
    return parse_pipeline({"name": "t", "steps": list(steps)})


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def csv_in(self, rows, name="in.csv", header="id,name,amount,city"):
        p = self.dir / name
        p.write_text(header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
        return p

    def read(self, path):
        with open(path, newline="", encoding="utf-8") as h:
            return list(csv.DictReader(h))


class StepTests(Base):
    def apply(self, step_spec, row):
        return build_step(step_spec).run(dict(row))

    def test_string_steps(self):
        self.assertEqual(self.apply({"op": "trim"}, {"a": "  x ", "b": 1}), {"a": "x", "b": 1})
        self.assertEqual(self.apply({"op": "lower", "columns": ["a"]}, {"a": "AbC", "b": "Q"}), {"a": "abc", "b": "Q"})
        self.assertEqual(self.apply({"op": "upper", "columns": ["a"]}, {"a": "abc"}), {"a": "ABC"})

    def test_rename_select_fill_dropnull(self):
        self.assertEqual(self.apply({"op": "rename", "mapping": {"a": "z"}}, {"a": 1, "b": 2}), {"z": 1, "b": 2})
        self.assertEqual(self.apply({"op": "select", "columns": ["b", "c"]}, {"a": 1, "b": 2}), {"b": 2, "c": None})
        self.assertEqual(self.apply({"op": "fill_null", "column": "a", "value": 0}, {"a": ""}), {"a": 0})
        self.assertIsNone(self.apply({"op": "drop_null", "columns": ["a"]}, {"a": "n/a"}))

    def test_cast_modes(self):
        self.assertEqual(self.apply({"op": "cast", "column": "a", "type": "integer"}, {"a": "5"}), {"a": 5})
        self.assertEqual(self.apply({"op": "cast", "column": "a", "type": "integer"}, {"a": "x"}), {"a": None})
        self.assertIsNone(self.apply({"op": "cast", "column": "a", "type": "integer", "on_error": "drop"}, {"a": "x"}))
        with self.assertRaisesRegex(PipelineError, "cast 'a'"):
            self.apply({"op": "cast", "column": "a", "type": "integer", "on_error": "fail"}, {"a": "x"})

    def test_filter_and_derive_type_csv_strings(self):
        self.assertIsNotNone(self.apply({"op": "filter", "expr": "amount > 10"}, {"amount": "12.5"}))
        self.assertIsNone(self.apply({"op": "filter", "expr": "amount > 10"}, {"amount": "3"}))
        self.assertIsNone(self.apply({"op": "filter", "expr": "amount > 10"}, {"amount": ""}))
        self.assertIsNotNone(self.apply({"op": "filter", "expr": "amount > 10", "keep_null": True}, {"amount": ""}))
        out = self.apply({"op": "derive", "column": "total", "expr": "amount * 2 + 1"}, {"amount": "4"})
        self.assertEqual(out["total"], 9)
        self.assertIsNone(self.apply({"op": "derive", "column": "t", "expr": "amount / 0"}, {"amount": "4"})["t"])

    def test_dedupe_is_stateful(self):
        step = build_step({"op": "dedupe", "keys": ["id"]})
        self.assertIsNotNone(step.run({"id": 1}))
        self.assertIsNone(step.run({"id": 1}))
        self.assertEqual((step.stats.rows_in, step.stats.rows_out), (2, 1))

    def test_validation(self):
        bad = [
            ("x", "object with an 'op'"), ({"op": "nope"}, "unknown step"),
            ({"op": "rename"}, "missing"), ({"op": "trim", "bogus": 1}, "unknown keys"),
            ({"op": "cast", "column": "a", "type": "blob"}, "not in"),
            ({"op": "cast", "column": "a", "type": "integer", "on_error": "x"}, "on_error"),
            ({"op": "select", "columns": "a"}, "list of strings"),
            ({"op": "rename", "mapping": {"a": 1}}, "strings"),
            ({"op": "filter", "expr": "a >"}, "bad expression"),
        ]
        for step_spec, msg in bad:
            with self.subTest(step=step_spec), self.assertRaisesRegex(PipelineError, msg):
                build_step(step_spec)
        for raw, msg in [([], "expected an object"), ({"steps": []}, "non-empty"), ({"x": 1}, "unknown keys")]:
            with self.subTest(raw=raw), self.assertRaisesRegex(PipelineError, msg):
                parse_pipeline(raw)

    def test_load_pipeline_errors(self):
        with self.assertRaisesRegex(PipelineError, "not found"):
            load_pipeline(self.dir / "none.json")
        p = self.dir / "bad.json"
        p.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(PipelineError, "invalid JSON"):
            load_pipeline(p)


class RunTests(Base):
    ROWS = [f"{i},  Name{i % 7} ,{i * 1.5},{'NAIROBI' if i % 2 else 'mombasa'}" for i in range(1, 501)]
    PIPE = [{"op": "trim"}, {"op": "lower", "columns": ["city"]},
            {"op": "filter", "expr": "amount > 20"}, {"op": "dedupe", "keys": ["name"]},
            {"op": "derive", "column": "double", "expr": "amount * 2"},
            {"op": "rename", "mapping": {"name": "customer"}}]

    def test_dry_run_writes_nothing_and_reports_steps(self):
        src = self.csv_in(self.ROWS)
        res = dry_run(spec(*self.PIPE), src, sample=100, preview=3)
        self.assertEqual((res.status, res.rows_in), ("dry_run", 100))
        self.assertEqual(len(res.preview), 3)
        self.assertIn("customer", res.preview[0])
        self.assertEqual(res.steps[0].rows_in, 100)
        self.assertEqual(list(self.dir.iterdir()), [src])

    def test_full_run_output_and_idempotency(self):
        src, out = self.csv_in(self.ROWS), self.dir / "out.csv"
        first = run_pipeline(spec(*self.PIPE), src, out, chunk_size=64)
        self.assertEqual(first.status, "written")
        rows = self.read(out)
        self.assertEqual(len(rows), first.rows_out)
        self.assertEqual(list(rows[0]), ["id", "customer", "amount", "city", "double"])
        self.assertEqual(len({r["customer"] for r in rows}), len(rows))  # deduped
        self.assertTrue(all(r["city"] == r["city"].lower() for r in rows))
        before = out.read_bytes()
        again = run_pipeline(spec(*self.PIPE), src, out, chunk_size=64)
        self.assertEqual((again.status, again.rows_out), ("skipped", first.rows_out))
        self.assertEqual(out.read_bytes(), before)
        src.write_text(src.read_text(encoding="utf-8") + "999,Zed,500,x\n")
        self.assertEqual(run_pipeline(spec(*self.PIPE), src, out, chunk_size=64).status, "written")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()),
                         ["in.csv", "out.csv", "out.csv.manifest.json"])

    def test_crash_then_resume_equals_uninterrupted_run(self):
        src = self.csv_in(self.ROWS)
        reference = self.dir / "ref.csv"
        run_pipeline(spec(*self.PIPE), src, reference, chunk_size=50)
        for crash_after in (50, 150, 250, 450):
            with self.subTest(crash_after=crash_after):
                out = self.dir / f"out{crash_after}.csv"

                def boom(position, limit=crash_after):
                    if position >= limit:
                        raise Crash

                with self.assertRaises(Crash):
                    run_pipeline(spec(*self.PIPE), src, out, chunk_size=50, on_chunk=boom)
                self.assertFalse(out.exists())  # nothing visible until the run completes
                resumed = run_pipeline(spec(*self.PIPE), src, out, chunk_size=50)
                self.assertEqual(resumed.resumed_from, crash_after)
                self.assertEqual(out.read_bytes(), reference.read_bytes())

    def test_resume_survives_torn_write_after_checkpoint(self):
        src, out = self.csv_in(self.ROWS), self.dir / "o.csv"
        reference = self.dir / "r.csv"
        run_pipeline(spec(*self.PIPE), src, reference, chunk_size=100)

        def boom(position):
            if position >= 200:
                raise Crash

        with self.assertRaises(Crash):
            run_pipeline(spec(*self.PIPE), src, out, chunk_size=100, on_chunk=boom)
        with open(self.dir / "o.csv.partial", "ab") as h:
            h.write(b"garbage,half,written,row")  # bytes beyond the checkpoint
        run_pipeline(spec(*self.PIPE), src, out, chunk_size=100)
        self.assertEqual(out.read_bytes(), reference.read_bytes())

    def test_changed_pipeline_ignores_stale_checkpoint(self):
        src, out = self.csv_in(self.ROWS), self.dir / "o.csv"

        def boom(position):
            raise Crash

        with self.assertRaises(Crash):
            run_pipeline(spec({"op": "trim"}), src, out, chunk_size=50, on_chunk=boom)
        res = run_pipeline(spec({"op": "upper", "columns": ["city"]}), src, out, chunk_size=50)
        self.assertEqual(res.resumed_from, 0)
        self.assertTrue(all(r["city"].isupper() for r in self.read(out)))

    def test_failing_step_leaves_no_output(self):
        src, out = self.csv_in(["1,a,x,c"]), self.dir / "o.csv"
        with self.assertRaises(PipelineError):
            run_pipeline(spec({"op": "cast", "column": "amount", "type": "float", "on_error": "fail"}), src, out)
        self.assertFalse(out.exists())

    def test_everything_filtered_still_writes_header(self):
        src, out = self.csv_in(self.ROWS[:5]), self.dir / "o.csv"
        res = run_pipeline(spec({"op": "filter", "expr": "amount > 1000000"}), src, out)
        self.assertEqual(res.rows_out, 0)
        self.assertEqual(out.read_text(encoding="utf-8").strip(), "id,name,amount,city")

    def test_quarantined_rows_are_counted_and_skipped(self):
        src = self.csv_in(["1,a,5,c", "2,b", "3,c,7,d"])
        res = run_pipeline(spec({"op": "trim"}), src, self.dir / "o.csv")
        self.assertEqual((res.rows_in, res.rows_out, res.rows_quarantined), (2, 2, 1))

    def test_jsonl_in_jsonl_out(self):
        src = self.dir / "in.jsonl"
        src.write_text("\n".join(json.dumps({"id": i, "v": i % 3}) for i in range(10)) + "\n", encoding="utf-8")
        out = self.dir / "o.jsonl"
        pipeline = spec({"op": "filter", "expr": "v == 0"}, {"op": "derive", "column": "w", "expr": "id + 1"})
        res = run_pipeline(pipeline, src, out, chunk_size=3)
        got = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([g["id"] for g in got], [0, 3, 6, 9])
        self.assertEqual(got[1]["w"], 4)
        self.assertEqual(res.rows_out, 4)


if __name__ == "__main__":
    unittest.main()


class LooseTypingTests(unittest.TestCase):
    def test_loose_conversion_rules(self):
        from dataforge.pipeline.steps import _loose
        self.assertEqual(_loose(" 12 "), 12)
        self.assertIsInstance(_loose("12"), int)
        self.assertEqual(_loose("2.50"), 2.5)
        self.assertIsNone(_loose(""))
        self.assertIsNone(_loose("N/A"))
        self.assertIsNone(_loose(None))
        self.assertEqual(_loose("1_000"), "1_000")      # underscores are not digits here
        self.assertEqual(_loose("inf"), "inf")          # non-finite stays text
        self.assertIsNone(_loose("nan"))                 # "nan" is a null token everywhere in DataForge
        self.assertEqual(_loose("abc"), "abc")
        self.assertEqual(_loose(5), 5)
        self.assertIsNone(_loose(float("nan")))

    def test_only_referenced_fields_are_typed(self):
        step = build_step({"op": "filter", "expr": "a > 1"})
        self.assertEqual(step._typed({"a": "5", "b": "7", "c": "x"}), {"a": 5})

    def test_missing_referenced_field_counts_as_error_not_crash(self):
        step = build_step({"op": "filter", "expr": "ghost > 1"})
        self.assertIsNone(step.run({"a": "1"}))
        self.assertEqual(step.stats.errors, 1)
