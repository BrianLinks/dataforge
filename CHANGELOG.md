# Changelog

## [0.3.0] - 2026-10-28
### Added
- Volume check (`volume`): absolute row-count bounds and change versus the previous or last healthy run.
- Aggregate checks (`aggregates`): count, nulls, distinct, min, max, mean and sum of a column inside a range.
- Differential tests for both against naive references, and the new config keys in the config fuzzer.
- The generated demo project uses both checks, so every smoke run covers them.

## [0.2.0] - 2026-10-20
### Added
- Differential tests: every check family compared against independent naive references on random data,
  plus CSV-on-disk runs with tiny chunks compared against in-memory runs.
- Weblogs example: a schema-less onboarding walkthrough, tested end to end.
- Per-group freshness (`freshness.group_by`) and an IoT example with exact planted defects.
- `profile` and `infer-schema` commands backed by a streaming column profiler, with tolerant
  type inference (`--strict-types` to disable).
- Categorical drift (PSI) for enum string columns, persisted alongside numeric baselines.
- `compare` command: key-based dataset diff with bounded, labelled column-level explanations.
- Referential-integrity checks against other datasets (`references` in config).
- `history` command with per-metric sparkline trends.
- `watch` and `export` commands.
- Notification hooks (JSONL file or local command) for opened/resolved issues and failed runs.
- Configuration reference, contributing guide and `py.typed` marker.
- `make check` / `scripts/release_check.py`: one-command release gate (tests, lint, types, coverage,
  version consistency, packaging, CLI smoke test, doc links) that reports skipped tools honestly.
- Seeded fuzz tests for parsers, rule evaluation, the engine and the pipeline runner.

### Changed
- Supported Python narrowed to 3.12+ (the versions actually exercised: 3.12 and 3.14); 3.10 is end-of-life.
- Core checks are ~1.8x faster (table-driven coercion, precompiled constraints); pipeline
  expression steps ~2.8x faster (type only referenced fields). See `docs/BENCHMARKS.md`.

### Fixed
- Any OS-level failure reading a user-supplied file (directory instead of file, a name Windows rejects,
  invalid UTF-8, missing permissions) is now a clean error with a message and exit code 2, not a traceback;
  found by the config fuzz test on Windows.
- Oversized CSV fields (`csv.Error`) and pathologically nested JSON (`RecursionError`) now give clean
  ingest errors or quarantined records instead of escaping as raw exceptions.
- Import blocks and a handful of lint findings brought in line with ruff/mypy strict (found by running them
  on Windows with Python 3.14); `RunOutcome.issues` is always set.
- The release gate writes a full diagnostic report, builds its packaging check from a temporary copy, and
  works in a fresh virtual environment without setuptools.
- `watch` could miss an edit on filesystems with coarse timestamps (found by running the tests on Windows);
  file fingerprints now include a content digest.
- A test leaked an open pipe handle (matters on Windows); the suite now passes with ResourceWarning as an error.
- Integer columns with few distinct values (HTTP status codes, ratings) are now drift-checked as categories;
  a jump from 1% to 18% 5xx responses scored below the alert threshold under numeric PSI.
- Dataset-level findings (such as a stale device) now name the offending value instead of "row 0".
- Hostile input found by new fuzz tests: wrong-typed values in schemas (`pattern`, `enum`),
  pipelines (`op`, `expr`), notifications (`on`) and config (`database`, `format`, `delimiter`)
  now give clear errors instead of `TypeError`; null bytes in paths are rejected; rule functions
  and unary minus applied to the wrong type are rule errors instead of crashes.
- `run --force` always records a new run, even for identical input at the same instant.
- Constant-valued baselines now detect drift to a new value.
- Dashboard charts use whole-number ticks for counts and no longer clip the last date label.
- The CLI exits cleanly when its output pipe is closed early.
- Benchmarks no longer report throughput measured under `tracemalloc`.

## [0.1.0] - 2026-10-18
### Added
- Versioned schema model, type coercion, constraints and evolution diffs.
- Streaming CSV/JSON/JSONL ingestion with quarantine and path hardening.
- Six check families, including PSI/KS drift and a safe rule expression language.
- SQLite run store with migrations, idempotent runs and issue lifecycle.
- Coverage, reliability and metric-health scoring; inline-SVG HTML dashboard.
- Declarative transformation pipelines with dry-run and crash-safe resume.
- CLI and a seeded synthetic data generator.
