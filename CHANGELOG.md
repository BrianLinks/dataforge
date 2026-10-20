# Changelog

## [Unreleased]
### Added
- Notification hooks (JSONL file or local command) for opened/resolved issues and failed runs.
- `watch` and `export` commands.
- Pipeline benchmark; expression steps now type only referenced fields (~2.8x faster).

## [0.2.0] - 2026-10-19
### Added
- `profile` and `infer-schema` commands backed by a streaming column profiler.
- Categorical drift (PSI) for enum string columns, persisted alongside numeric baselines.
- `history` command with per-metric sparkline trends.
- ~1.8x faster core checks (table-driven coercion, precompiled constraints).
- `compare` command: key-based dataset diff with bounded column-level explanations.
- Referential-integrity checks against other datasets (`references` in config).
- Type-inference tolerance for columns with a small share of stray values.

## [0.1.0] - 2026-10-18
### Added
- Versioned schema model, type coercion, constraints and evolution diffs.
- Streaming CSV/JSON/JSONL ingestion with quarantine and path hardening.
- Six check families, including PSI/KS drift and a safe rule expression language.
- SQLite run store with migrations, idempotent runs and issue lifecycle.
- Coverage, reliability and metric-health scoring; inline-SVG HTML dashboard.
- Declarative transformation pipelines with dry-run and crash-safe resume.
- CLI (`init validate run report issues diff-schema transform`), seeded data generator.
