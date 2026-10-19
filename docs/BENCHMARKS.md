# Benchmarks

Command: `PYTHONPATH=src python benchmarks/bench_chunked.py 200000`

Workload: 200,000 seeded synthetic rows (14.4 MB CSV), completeness + uniqueness + validity
checks. Time is measured in an untraced pass; peak memory comes from a second pass with
`tracemalloc` enabled (tracing slows execution several-fold, so the two are never mixed).
Measured in the development sandbox on 2026-10-19; your hardware will differ.

| Strategy | Time | Throughput | Peak traced memory |
|---|---|---|---|
| Streaming (chunked) | 2.83 s | ~70,600 rows/s | 26.3 MB |
| Materialise all rows first | 3.10 s | ~64,400 rows/s | 158.3 MB |

Streaming uses about one sixth of the memory and is slightly faster. Peak memory for
streaming is dominated by the uniqueness key set.

## History

An earlier version of this file reported ~8k rows/s. That figure came from a run with
`tracemalloc` active and was not representative of real throughput; the untraced baseline
at that time was ~40k rows/s. A profiling pass then replaced per-call type dispatch with a
lookup table, precompiled each field's constraints (regex, enum set, bounds) into one
closure, built the per-schema coercion plan once, and short-circuited null detection for
string cells, which raised throughput to ~70k rows/s on the same data (100k-row profile run:
40,139 → 71,040 rows/s). The test suite is unchanged by the refactor and still passes.
