"""Referential integrity: every value in a column must exist in another dataset's key column."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from dataforge.checks.base import MetricResult, RowContext, Violation, metric_id, show
from dataforge.errors import IngestError
from dataforge.ingest import open_source
from dataforge.schema import CoerceError, Field, coerce, is_null


def load_reference_keys(path: Path, key: str, local: Field, fmt: str | None = None) -> frozenset[Any]:
    """Read ``key`` from the reference file, coerced to the local column's type."""
    src = open_source(path, fmt)
    values: set[Any] = set()
    seen_any = False
    for row in src.rows():
        if key not in row.data:
            raise IngestError(f"reference file {path.name} has no column {key!r}; columns: {list(row.data)}")
        seen_any = True
        raw = row.data[key]
        if is_null(raw):
            continue
        try:
            values.add(coerce(local.type, raw))
        except CoerceError:
            continue  # a reference value of the wrong type can never match
    if not seen_any and key not in src.columns:
        raise IngestError(f"reference file {path.name} has no column {key!r}")
    return frozenset(values)


class ReferenceCheck:
    def __init__(self, dataset: str, column: str, label: str, keys: frozenset[Any],
                 max_failure_rate: float = 0.0) -> None:
        self.dataset, self.column, self.label = dataset, column, label
        self.keys = keys
        self.max_failure_rate = max_failure_rate
        self.total = 0
        self.orphans = 0
        self.samples: list[Violation] = []

    def observe(self, ctx: RowContext) -> None:
        value = ctx.typed.get(self.column)
        if value is None:
            return  # nulls are completeness' concern; coercion errors are validity's
        self.total += 1
        if value in self.keys:
            return
        self.orphans += 1
        if len(self.samples) < 50:
            self.samples.append(Violation(ctx.index, self.column, "orphan_reference",
                                          f"no match in {self.label}", show(ctx.raw.get(self.column))))

    def results(self) -> list[MetricResult]:
        rate = self.orphans / self.total if self.total else 0.0
        return [MetricResult(
            metric_id(self.dataset, "validity", f"ref:{self.column}"), "validity", f"ref:{self.column}",
            self.total, self.orphans, rate <= self.max_failure_rate, rate,
            f"{self.orphans}/{self.total} values missing from {self.label} ({len(self.keys)} keys)",
            self.samples, covers=(self.column,))]
