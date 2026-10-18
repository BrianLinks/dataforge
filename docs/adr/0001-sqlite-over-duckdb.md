# ADR 0001: SQLite instead of DuckDB for the run store

**Status:** accepted

**Context.** The store holds small metadata (runs, metrics, issues), written transactionally
and read for dashboards. It does not scan the datasets being checked.

**Decision.** Use the standard library `sqlite3`.

**Consequences.** Zero dependencies and a single portable file. We give up DuckDB's columnar
analytics, which would only matter if metrics were scanned at warehouse scale. Aggregations
here are over at most thousands of rows and are done in Python.
