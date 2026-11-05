# Architecture

## Data flow

```
source file ──► ingest ──► build_context ──► checks ──► MetricResults ──► store (one transaction)
 (csv/json/jsonl)  │          (typed row)     (6 families)                      │
                   └─ quarantine (bad rows)                                      ├─► issues (dedupe/open/auto-resolve)
                                                                                 ├─► scoring ─► dashboard (HTML + SVG)
                                                                                 └─► quality_report.json + row_errors.csv
```

`engine.run_dataset` drives the flow. Records stream through in chunks, so memory does not
grow with file size except for state that is inherently proportional to distinct values
(uniqueness) or bounded by a cap (drift reservoir of 5,000 values per column).

## Identity and idempotency

`run_id = sha256(dataset, input_hash, config_hash)[:16]`. The config hash covers the schema,
thresholds and rules, so changing a threshold produces a new run while re-running identical
inputs does nothing. `--force` salts the id with the run time. Issue synchronisation is
idempotent per run: syncing the same run twice opens and refreshes nothing new.

## Checks

Each check implements `observe(RowContext)` and `results() -> list[MetricResult]`. A
`MetricResult` carries total, failures, an explicit `healthy` verdict, a human-readable detail,
a capped sample of row-level violations, and the schema columns it covers (used by the
coverage score).

- **Completeness**: required columns allow zero nulls; optional columns allow `max_null_rate`.
- **Uniqueness**: nulls are ignored (completeness owns them); composite primary keys supported.
- **Validity**: coercion failures and constraint violations are separate violation codes.
- **Distributions**: numeric columns use decile-bin PSI; string columns with an enum, and integer columns
  with at most 20 distinct values at baseline time (status codes, ratings, flags), are compared as
  categories, because discrete codes blur together under numeric binning. An existing numeric baseline is
  never silently converted. Numeric: decile-bin PSI (alert above 0.2) and a KS distance computed against a
  101-point quantile sketch stored as the baseline. Constant baselines are split around their
  single value so any change registers.
- **Freshness**: newest timestamp vs. `max_age_hours`; naive timestamps are treated as UTC.
- **Custom**: rules from the schema and from config.
- **Volume**: a synthetic `_rows` metric under pipeline reliability; absolute bounds plus change measured against the
  previous run or the last healthy run, so one incident raises one alarm.
- **Aggregates**: single-pass statistics (`count nulls distinct min max mean sum`) per column, each compared with a
  configured range; sums use Kahan compensation.

## Rule language

`checks/dsl.py` tokenises and parses expressions with a recursive-descent parser into a small
AST that a tree-walking interpreter evaluates. There is no `eval`. Grammar, loosest binding
first: `or`, `and`, `not`, comparison (`== != < <= > >=`), `+ -`, `* / %`, unary minus, calls
and literals. Functions: `len abs lower upper trim round min max contains startswith endswith
is_null coalesce date datetime days_between`. Source length (1,000 chars) and nesting depth
(40) are capped. Operations on a null raise `NullOperand`; `and`/`or` use three-valued logic so
`null_field > 1 or other == 2` is still decided by the right-hand side.

## Store

SQLite with numbered, atomic migrations (`store/db.py`). Tables: `datasets`, `runs`,
`metrics`, `baselines`, `issues`. A run and its metrics are written in one transaction. All SQL
uses bound parameters.

## Scoring

- **Tables monitored**: cumulative datasets with a successful run, by day.
- **Coverage**: per family, distinct covered columns over total schema columns across datasets
  (reliability: datasets with a freshness metric over datasets). Overall is the mean of the six.
- **Reliability**: a run is reliable if it succeeded and no freshness metric failed; the score
  is the share of reliable runs per day.
- **Metric health**: per family, metrics and unhealthy metrics from each dataset's latest
  successful run.

## Pipelines

Steps are small classes registered by name and validated strictly. The runner writes
`<out>.partial`, checkpoints `(position, rows_out, byte offset)` after each chunk, and promotes
with `os.replace`. On resume it replays already-consumed records through the steps to rebuild
stateful steps such as `dedupe`, truncates the partial file to the checkpoint and continues.
A manifest holding the input and pipeline fingerprint makes completed runs idempotent.

## Security

- Config paths resolve under the project directory; `..` and symlink escapes are rejected.
- The rule language cannot reach Python objects.
- No network access; no secrets are read or stored.
