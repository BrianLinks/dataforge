"""End-to-end benchmark: a full `run` (all check families, store writes, reports).

Usage: PYTHONPATH=src python benchmarks/bench_engine.py [rows]
"""
from __future__ import annotations

import sys
import tempfile
import time
from datetime import datetime, timezone

from dataforge.config import load_project
from dataforge.engine import run_dataset
from dataforge.gen import GenSpec, write_project
from dataforge.store import Store


def main() -> None:
    rows = int(sys.argv[1]) if len(sys.argv) > 1 else 100_000
    with tempfile.TemporaryDirectory() as tmp:
        proj = load_project(write_project(tmp, GenSpec(rows=rows)))
        cfg = proj.datasets[0]
        with Store(":memory:") as store:
            started = time.perf_counter()
            out = run_dataset(cfg, store, datetime(2026, 10, 17, 9, tzinfo=timezone.utc), proj.output_dir)
            elapsed = time.perf_counter() - started
        print(f"{rows:,} rows, {len(out.metrics)} metrics: {elapsed:.2f}s ({rows / elapsed:,.0f} rows/s)")


if __name__ == "__main__":
    main()
