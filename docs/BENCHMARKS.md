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

## Pipeline runner

Command: `PYTHONPATH=src python benchmarks/bench_pipeline.py 100000`

Workload: 100,000 seeded rows through six steps (`trim`, `lower`, `cast`, `filter`, `dedupe`,
`derive`), chunk size 5,000, development sandbox, 2026-10-19.

| Run | Time | Throughput |
|---|---|---|
| Before optimisation | 6.78 s | ~14,700 rows/s |
| After restricting expression typing to referenced fields | 2.41 s | ~41,600 rows/s |

The profile showed `filter`/`derive` converting every column of every row to a number; they now
convert only the fields their expression references. Output is byte-identical and the test
suite is unchanged.

Crash at 50% then resume: the interrupted run took 1.10 s and the resume 2.44 s (3.53 s total
versus 2.41 s uninterrupted), and the final file is byte-identical to the uninterrupted one.
Resume is **not free**: it replays the already-processed prefix through the steps to rebuild
stateful steps such as `dedupe`, then truncates the partial file to the checkpoint. What it saves
is output I/O and the risk of a half-written result, not the CPU time of the replayed prefix.

## End-to-end run

Command: `PYTHONPATH=src python benchmarks/bench_engine.py 100000`

A full `run` on 100,000 seeded rows with every check family active (completeness, uniqueness,
validity, numeric and categorical drift, freshness, a custom rule), SQLite writes and report
files: **1.58 s, ~63,000 rows/s, 18 metrics** (development sandbox, 2026-10-19). A profile of
the run shows cost spread across row typing and the individual checks with no single dominant
hotspot, so further gains would need structural changes rather than tuning.
