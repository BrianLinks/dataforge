# Configuration reference

All paths in a project config are resolved relative to the config file's directory and must
stay inside it (`..` and symlink escapes are rejected). Unknown keys are errors, reported with
their path, e.g. `config.datasets[0].freshness: expected {column, max_age_hours}`.

## Project file (`dataforge.json`)

| Key | Default | Meaning |
|---|---|---|
| `database` | `.dataforge/dataforge.db` | SQLite run store |
| `output_dir` | `out` | per-dataset `quality_report.json` and `row_errors.csv`, plus `dashboard.html` |
| `datasets` | required | non-empty list, unique names |
| `notifications` | `[]` | see [Notifications](#notifications) |

## Dataset

| Key | Default | Meaning |
|---|---|---|
| `name` | required | identifier used in metric ids and reports |
| `path` | required | source file (`.csv`, `.tsv`, `.json`, `.jsonl`, `.ndjson`) |
| `schema` | required | path to a schema file (below) |
| `format` | from extension | `csv`, `json` or `jsonl` |
| `delimiter` | auto-detected | CSV delimiter (`,` `;` tab `\|` are detected) |
| `chunk_size` | `5000` | records per processing batch |
| `completeness.max_null_rate` | `0.2` | tolerated null share for **nullable** columns; required columns tolerate none |
| `validity.max_failure_rate` | `0.0` | tolerated share of invalid values per column |
| `freshness` | none | `{"column": "created_at", "max_age_hours": 24}`; column must be a date or datetime. Optional `group_by` (a column, e.g. a device id) tests each group's newest record separately, and `max_stale_rate` (default 0) tolerates that share of stale groups |
| `distribution.columns` | numeric columns + enum string columns (integer columns with <= 20 distinct values are compared as categories) | columns to drift-check; may name any numeric or string column |
| `distribution.psi_alert` | `0.2` | PSI above this is drift |
| `rules` | `{}` | extra `{name: expression}` rules (see below), added to the schema's own rules |
| `rules_max_failure_rate` | `0.0` | tolerated failing share per rule |
| `volume` | none | row-count expectations, see [Volume and aggregate checks](#volume-and-aggregate-checks) |
| `aggregates` | `[]` | column statistic ranges, same section |
| `references` | `[]` | `{"column", "path", "key", "format"?, "max_failure_rate"?}`: values must exist in the other file's `key` column |

## Schema file

```json
{
  "name": "orders", "version": 1, "primary_key": ["order_id"],
  "fields": [
    {"name": "order_id", "type": "integer", "nullable": false, "unique": true, "min": 1},
    {"name": "email", "type": "string", "pattern": "[^@\\s]+@[^@\\s]+\\.\\w+", "max_length": 120},
    {"name": "status", "type": "string", "enum": ["new", "paid", "void"]}
  ],
  "rules": ["shipped_at >= created_at"]
}
```

Field types: `string integer float boolean date datetime`. Field keys: `name`, `type`,
`nullable` (default true), `unique`, `min`/`max` (numeric types), `pattern` (string, full match),
`min_length`/`max_length`, `enum`, `description`. Null tokens (case-insensitive, trimmed):
empty, `null`, `none`, `na`, `n/a`, `nan`. Booleans accept `true/false/yes/no/t/f/y/n/1/0`.
Dates are ISO 8601 (`2026-10-17`, `2026-10-17T09:00:00Z`); naive datetimes are treated as UTC.

## Volume and aggregate checks

```json
{
  "volume": {"min_rows": 1000, "max_rows": 5000000, "max_change_pct": 40},
  "aggregates": [
    {"column": "order_id", "stat": "count", "min": 1000},
    {"column": "status", "stat": "distinct", "max": 6, "name": "status_kinds"},
    {"column": "order_id", "stat": "max", "max": 99999999, "name": "id_ceiling"}
  ]
}
```

**Volume** adds one metric, `pipeline_reliability:_rows` (a synthetic column, so it never counts toward freshness
coverage). `min_rows`/`max_rows` guard the level. `max_change_pct` guards jumps: the row count is accepted when it is
within the limit of **either** the previous successful run **or** the last run whose volume was healthy. The effect is
one alert when a feed halves, none when it recovers, and none repeated while it stays at the new level, so a sustained
shift alerts once; use the absolute bounds when the level itself matters. Rows that were quarantined while reading are
not counted (they are reported separately). With no earlier run there is nothing to compare, and only the absolute
bounds apply.

**Aggregates** assert that a statistic of one column lies in a range. Each one adds a `custom:<name>` metric and counts
toward the custom coverage of that column. `stat` is one of `count` (values present), `nulls` (blank, missing or
unparseable), `distinct`, `min`, `max`, `mean`, `sum`. `mean` and `sum` need an integer or float column; `min` and `max`
need a numeric, date or datetime column (give date bounds as ISO strings; naive datetimes are treated as UTC). At least
one of `min`/`max` is required, bounds are inclusive, and an empty column makes `min`, `max`, `mean` and `sum` unhealthy
("no values to aggregate"). `name` defaults to `<stat>_<column>`; names must be unique and must not clash with a rule
name or `rule_<n>`. Sums use compensated (Kahan) addition, and `distinct` stops tracking after 100,000 values (the
detail says so).

## Rule expressions

Operators, loosest first: `or`, `and`, `not`, `== != < <= > >=`, `+ -`, `* / %`, unary `-`.
Literals: numbers, `'single'` or `"double"` quoted strings, `true`, `false`, `null`. Field names
refer to the row's typed values.

Functions: `len abs lower upper trim round(x[, n]) min max contains(s, sub) startswith endswith
is_null coalesce(a, b, ...) date('YYYY-MM-DD') datetime('...') days_between(a, b)`.

An operation touching a null skips the row for that rule (counted as "skipped", not failed).
`and`/`or` use three-valued logic: `a > 1 or b == 2` is true when `b == 2` even if `a` is null.
A runtime error (division by zero, comparing text to a number) counts as a failure with code
`rule_error`. Limits: 1,000 characters and 40 levels of nesting.

## Pipelines

```json
{"name": "clean", "steps": [
  {"op": "trim"}, {"op": "lower", "columns": ["email"]},
  {"op": "cast", "column": "amount", "type": "float", "on_error": "drop"},
  {"op": "filter", "expr": "amount >= 0", "keep_null": false},
  {"op": "dedupe", "keys": ["order_id"]},
  {"op": "derive", "column": "amount_cents", "expr": "round(amount * 100)"}
]}
```

| Step | Keys |
|---|---|
| `trim`, `lower`, `upper` | `columns?` (default: all) |
| `rename` | `mapping` `{old: new}` |
| `select` | `columns` |
| `cast` | `column`, `type`, `on_error?` = `null` (default) / `drop` / `fail` |
| `fill_null` | `column`, `value` |
| `drop_null` | `columns` |
| `dedupe` | `keys`; keeps the first occurrence |
| `filter` | `expr`, `keep_null?` (default false) |
| `derive` | `column`, `expr` |

CSV input produces CSV output (header derived from the steps); JSON/JSONL input produces JSONL.

## Notifications

`{"on": [...], "file": "path"}` or `{"on": [...], "command": ["argv", "..."]}`; exactly one of
`file` / `command`. `on` defaults to all of `issue_opened`, `issue_resolved`, `run_failed`. Event
JSON: `{"type", "dataset", "run_id", "at", "data"}`.

## Exit codes

| Command | 0 | 1 | 2 |
|---|---|---|---|
| `run` | all runs completed | `--fail-on-issues` and a metric is unhealthy | a run failed, or bad config/usage |
| `compare` | files identical | files differ | error |
| `diff-schema` | no breaking change | breaking change | error |
| everything else | success | n/a | error |
