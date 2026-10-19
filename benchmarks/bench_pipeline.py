"""Benchmark the transformation pipeline runner, including crash-and-resume overhead.

Usage: PYTHONPATH=src python benchmarks/bench_pipeline.py [rows]
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

from dataforge.gen import GenSpec, write_csv_file
from dataforge.pipeline import parse_pipeline, run_pipeline

STEPS = [
    {"op": "trim"}, {"op": "lower", "columns": ["email", "status"]},
    {"op": "cast", "column": "amount", "type": "float", "on_error": "drop"},
    {"op": "filter", "expr": "amount >= 0"}, {"op": "dedupe", "keys": ["order_id"]},
    {"op": "derive", "column": "amount_cents", "expr": "round(amount * 100)"},
]


class Crash(Exception):
    pass


def main() -> None:
    rows = int(sys.argv[1]) if len(sys.argv) > 1 else 100_000
    with tempfile.TemporaryDirectory() as tmp:
        src = write_csv_file(Path(tmp) / "in.csv", GenSpec(rows=rows))
        out = Path(tmp) / "out.csv"
        started = time.perf_counter()
        res = run_pipeline(parse_pipeline({"steps": STEPS}), src, out, chunk_size=5000)
        full = time.perf_counter() - started
        print(f"{rows:,} rows -> {res.rows_out:,} out, 6 steps: {full:.2f}s ({rows / full:,.0f} rows/s)")

        crash_out = Path(tmp) / "crash.csv"

        def boom(position: int) -> None:
            if position >= rows // 2:
                raise Crash

        started = time.perf_counter()
        try:
            run_pipeline(parse_pipeline({"steps": STEPS}), src, crash_out, chunk_size=5000, on_chunk=boom)
        except Crash:
            pass
        first = time.perf_counter() - started
        started = time.perf_counter()
        resumed = run_pipeline(parse_pipeline({"steps": STEPS}), src, crash_out, chunk_size=5000)
        second = time.perf_counter() - started
        identical = crash_out.read_bytes() == out.read_bytes()
        print(f"crash at 50%: {first:.2f}s, resume: {second:.2f}s (resumed from record {resumed.resumed_from:,}), "
              f"total {first + second:.2f}s vs {full:.2f}s uninterrupted; output identical: {identical}")


if __name__ == "__main__":
    main()
