# DataForge

A local-first data quality and observability platform for CSV, JSON and JSONL datasets.
It validates data against versioned schemas, runs six families of checks, records every run
in SQLite, opens and tracks issues, transforms data with declarative pipelines, and renders a
self-contained HTML dashboard. Standard library only: no network, no paid API, no runtime
dependencies.

## Quick start

Requires Python 3.12 or newer (verified on 3.12 and 3.14). Works on Linux, macOS and Windows; the examples below use bash, and the
Windows PowerShell equivalents follow.

```bash
git clone <this repo> && cd dataforge
export PYTHONPATH=src                       # or: pip install -e .

python -m dataforge init demo --rows 1000    # demo project with seeded, deliberately messy data
python -m dataforge validate demo/dataforge.json
python -m dataforge run demo/dataforge.json  # prints explainable findings, opens issues
python -m dataforge report demo/dataforge.json   # writes demo/out/dashboard.html
python -m dataforge issues demo/dataforge.json list
```

PowerShell (Windows):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1            # if blocked: Set-ExecutionPolicy -Scope Process Bypass
pip install -e .                           # then `dataforge ...` works without PYTHONPATH
dataforge init demo --rows 1000
dataforge run demo\dataforge.json
dataforge report demo\dataforge.json
```

Running `run` again on unchanged input is a no-op (the run id is derived from the input hash
and configuration); add `--force` to record another run.

## Worked example

Three projects with walkthroughs: `examples/retail/` (customers, orders, payments: references, rules,
uniqueness), `examples/iot/` (sensor readings: per-device freshness, composite keys, JSONL input) and
`examples/weblogs/` (start with no schema: profile, infer, then catch a bad second day).

## What it checks

| Family | What is measured |
|---|---|
| Completeness | null rate per column; required columns tolerate none |
| Uniqueness | duplicate values in `unique` fields and primary keys |
| Validity | type coercion, ranges, lengths, regex, enums, plus source-vs-schema column agreement |
| Distributions | PSI and KS drift for numeric columns, PSI for categorical (enum) columns, against a baseline stored from the first run |
| Pipeline reliability | freshness of a timestamp column against a maximum age (optionally per group, e.g. per device), row-count volume (bounds and jumps), plus run success |
| Referential | values missing from another dataset's key column (counted under validity) |
| Custom | column statistic ranges (`aggregates`) and cross-field rules written in a small safe expression language |

Rule example: `shipped_at >= created_at and amount > 0`. Rules touching a null value are
skipped rather than failed. See `docs/ARCHITECTURE.md` for the language.

## Profiling and schema inference

```bash
python -m dataforge profile data.csv                 # types, nulls, cardinality, stats per column
python -m dataforge infer-schema data.csv --name orders --out schemas/orders.json
```

Inference is deliberately conservative: it records types, required columns, unique keys and
small enums, and only adds numeric bounds with `--bounds`. A column that is at least 97%
numeric infers as numeric so a few dirty values show up as violations rather than silently
turning the column into text (`--strict-types` disables this tolerance). Review the draft
before using it.

## Run history

```bash
python -m dataforge history demo/dataforge.json                       # recent runs, healthy/total metrics
python -m dataforge history demo/dataforge.json --metric validity:amount   # sparkline trend per matching metric
```

## Watching and exporting

```bash
python -m dataforge watch demo/dataforge.json --interval 5     # rerun when a source or reference file changes
python -m dataforge export demo/dataforge.json --format csv --out metrics.csv
python -m dataforge export demo/dataforge.json                  # full JSON: summary, latest metrics, issues
```

`watch` fingerprints each file by modification time, size and a content digest (the whole file up to
8 MB, otherwise its first and last 64 KB), because timestamps alone can hide an edit on filesystems with
coarse granularity. The content-hash run id still prevents a duplicate run when a file is touched but
unchanged.

## Notifications

Add a top-level `notifications` list to the project config to be told about new problems:

```json
"notifications": [
  {"file": "out/events.jsonl"},
  {"on": ["issue_opened", "run_failed"], "command": ["python", "scripts/alert.py"]}
]
```

Events are `issue_opened`, `issue_resolved` and `run_failed`. A file sink appends one JSON object
per line; a command sink receives the same JSON on stdin. Commands are an argv list run **without
a shell**, with a 10 s timeout. A failing hook prints a warning and never fails the run. Skipped
(unchanged-input) runs emit nothing, so a repeated `run` does not re-alert.

## Volume and aggregate checks

```json
"volume": {"min_rows": 1000, "max_change_pct": 40},
"aggregates": [{"column": "amount", "stat": "mean", "min": 50, "max": 150}]
```

A feed that silently halves, or an average that drifts out of range, is flagged. `max_change_pct` accepts a row
count within the limit of the previous run or the last healthy run, so a recovery does not raise a second alarm. The
full semantics and the list of statistics are in `docs/CONFIG.md`.

## Comparing datasets

```bash
python -m dataforge compare yesterday.csv today.csv --key order_id --ignore updated_at
```

Reports added, removed, changed and unchanged rows by key, the columns that changed most, and
sample cell-level differences. Exits 1 when the files differ, so it works as a CI gate. Column
counts are exact up to 10,000 changed rows and labelled as partial beyond that.

## Referential integrity

Declare references in the dataset config and every value must exist in the other file's key
column (nulls are left to the completeness check):

```json
"references": [{"column": "customer_id", "path": "data/customers.csv", "key": "id"}]
```

The reference file's content is part of the run id, so a changed reference triggers a new run.

## Transformations

```bash
python -m dataforge transform --input data.csv --pipeline examples/pipelines/clean_orders.json --dry-run
python -m dataforge transform --input data.csv --pipeline examples/pipelines/clean_orders.json --output clean.csv
```

Steps: `trim lower upper rename select cast fill_null drop_null dedupe filter derive`. Output
is written atomically; an interrupted run resumes from its last checkpoint and produces
byte-identical output to an uninterrupted run (covered by tests).

## Schema evolution

```bash
python -m dataforge diff-schema examples/schemas/orders.json examples/schemas/orders_v2.json
```

Exits 1 when a change is breaking (removed field, narrowed type, tightened constraint, new
required field).

## Development

```bash
make test              # stdlib unittest, no installs needed
pip install -e ".[dev]"  # adds pytest, hypothesis, ruff, mypy, coverage
ruff check src tests && mypy src
coverage run -m pytest && coverage report
```

`tests/test_hypothesis.py` runs only when `hypothesis` is installed; the other property tests
use a small seeded helper (`tests/props.py`) so the suite is runnable offline.

## Layout

```
src/dataforge/
  profile/   column profiling and schema inference
  schema/    versioned schema model, coercion, constraints, evolution diffs
  ingest/    streaming CSV/JSON/JSONL readers, quarantine, path hardening
  checks/    check families and the rule DSL
  pipeline/  transformation steps and the resumable runner
  store/     SQLite run store with migrations
  scoring/   coverage, reliability and health scores
  issues/    issue lifecycle and response statistics
  compare/   key-based dataset diff
  report/    inline-SVG dashboard
  engine.py  run orchestration      cli.py  command line      gen.py  synthetic data
```

## Limits

- Throughput is roughly 70k rows/s for the three core checks in the development sandbox (measured,
  see `docs/BENCHMARKS.md`); this is a quality tool for datasets in the millions of rows, not
  a warehouse engine.
- Uniqueness keeps seen keys in memory, so very high-cardinality unique columns on very large
  files need memory proportional to the number of distinct keys.
- Drift checks cover numeric columns and string columns with an enum or an explicit entry in `distribution.columns`; free-text columns are not drift-checked by default.

Full option reference: `docs/CONFIG.md`. Design notes: `docs/ARCHITECTURE.md`. Contributing: `CONTRIBUTING.md`.

MIT licensed.
