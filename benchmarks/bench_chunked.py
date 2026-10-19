"""Benchmark: chunked streaming run vs. loading every record into memory first.

Usage: PYTHONPATH=src python benchmarks/bench_chunked.py [rows]
Prints untraced wall time and, from a second traced pass, peak memory for each strategy on seeded synthetic data.
"""
from __future__ import annotations

import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

from dataforge.checks import CompletenessCheck, UniquenessCheck, ValidityCheck, build_context
from dataforge.gen import GenSpec, write_csv_file
from dataforge.ingest import open_source
from dataforge.schema import Schema
from dataforge.gen import ORDERS_SCHEMA


def run(path: Path, schema: Schema, materialise: bool, trace: bool) -> tuple[float, float]:
    """Run once; ``trace`` toggles tracemalloc, which slows execution several-fold, so time and
    memory are measured in separate passes."""
    if trace:
        tracemalloc.start()
    started = time.perf_counter()
    checks = [CompletenessCheck("o", schema), UniquenessCheck("o", schema), ValidityCheck("o", schema)]
    source = open_source(path)
    rows = list(source.rows()) if materialise else source.rows()
    for row in rows:
        ctx = build_context(schema, row.index, row.data)
        for check in checks:
            check.observe(ctx)
    for check in checks:
        check.results()
    elapsed = time.perf_counter() - started
    peak = 0
    if trace:
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    return elapsed, peak / 1e6


def main() -> None:
    rows = int(sys.argv[1]) if len(sys.argv) > 1 else 200_000
    schema = Schema.from_dict(ORDERS_SCHEMA)
    with tempfile.TemporaryDirectory() as tmp:
        path = write_csv_file(Path(tmp) / "bench.csv", GenSpec(rows=rows))
        print(f"{rows:,} rows, {path.stat().st_size / 1e6:.1f} MB, {datetime.now(timezone.utc):%Y-%m-%d}")
        for label, mat in (("streaming", False), ("in-memory", True)):
            secs, _ = run(path, schema, mat, trace=False)
            _, peak = run(path, schema, mat, trace=True)
            print(f"{label:<10} {secs:7.2f}s  {rows / secs:10,.0f} rows/s   peak {peak:8.1f} MB (traced run)")


if __name__ == "__main__":
    main()
