"""Aggregate expectations: a column-level statistic must fall inside a stated range.

Example: ``mean(amount)`` between 50 and 150, ``distinct(status)`` at most 6, ``max(created_at)`` not
before a given date. Statistics are computed in a single streaming pass.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from dataforge.checks.base import MetricResult, RowContext, metric_id
from dataforge.schema import Schema

STATS = ("count", "nulls", "distinct", "min", "max", "mean", "sum")
NUMERIC_ONLY = ("mean", "sum")
DISTINCT_CAP = 100_000


def normalise(value: Any) -> Any:
    """Make naive datetimes comparable with aware ones (naive values are treated as UTC)."""
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@dataclass(frozen=True)
class AggregateSpec:
    column: str
    stat: str
    low: Any = None
    high: Any = None
    name: str = ""

    def __post_init__(self) -> None:
        # Bounds are compared with normalised data values, so they must be normalised too.
        object.__setattr__(self, "low", normalise(self.low))
        object.__setattr__(self, "high", normalise(self.high))

    @property
    def label(self) -> str:
        return self.name or f"{self.stat}_{self.column}"


class _Accumulator:
    def __init__(self, spec: AggregateSpec) -> None:
        self.spec = spec
        self.count = 0
        self.nulls = 0
        self.distinct: set[Any] = set()
        self.capped = False
        self.smallest: Any = None
        self.largest: Any = None
        self.total = 0.0
        self._compensation = 0.0  # Kahan summation keeps long sums accurate

    def add(self, value: Any, is_null: bool) -> None:
        if is_null:
            self.nulls += 1
            return
        self.count += 1
        stat = self.spec.stat
        if stat == "distinct":
            if not self.capped:
                self.distinct.add(value)
                self.capped = len(self.distinct) > DISTINCT_CAP
        elif stat in ("min", "max"):
            value = normalise(value)
            if self.smallest is None or value < self.smallest:
                self.smallest = value
            if self.largest is None or value > self.largest:
                self.largest = value
        elif stat in NUMERIC_ONLY:
            y = float(value) - self._compensation
            t = self.total + y
            self._compensation = (t - self.total) - y
            self.total = t

    def value(self) -> Any:
        stat = self.spec.stat
        if stat == "count":
            return self.count
        if stat == "nulls":
            return self.nulls
        if stat == "distinct":
            return len(self.distinct)
        if stat == "min":
            return self.smallest
        if stat == "max":
            return self.largest
        if self.count == 0:
            return None
        return self.total if stat == "sum" else self.total / self.count


def _fmt(value: Any) -> str:
    return f"{value:.6g}" if isinstance(value, float) else str(value)


def _bounds(spec: AggregateSpec) -> str:
    low = "-inf" if spec.low is None else _fmt(spec.low)
    high = "inf" if spec.high is None else _fmt(spec.high)
    return f"{low}..{high}"


class AggregateCheck:
    def __init__(self, dataset: str, schema: Schema, specs: list[AggregateSpec]) -> None:
        self.dataset = dataset
        for spec in specs:
            schema.field(spec.column)  # an unknown column raises SchemaError
        self.accumulators = [_Accumulator(s) for s in specs]

    def observe(self, ctx: RowContext) -> None:
        for acc in self.accumulators:
            column = acc.spec.column
            # An unparseable value is a validity problem; for aggregates it simply is not a value.
            acc.add(ctx.typed.get(column), column in ctx.nulls or column in ctx.coerce_errors)

    def results(self) -> list[MetricResult]:
        out = []
        for acc in self.accumulators:
            spec, value = acc.spec, acc.value()
            if value is None:
                healthy, shown = False, "no values to aggregate"
            else:
                above_low = spec.low is None or value >= spec.low
                below_high = spec.high is None or value <= spec.high
                healthy = above_low and below_high
                shown = _fmt(value) + (" (distinct count capped)" if spec.stat == "distinct" and acc.capped else "")
            numeric = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
            if numeric is not None and math.isnan(numeric):
                numeric = None
            out.append(MetricResult(
                metric_id(self.dataset, "custom", spec.label), "custom", spec.label, 1, 0 if healthy else 1,
                healthy, numeric, f"{spec.stat}({spec.column}) = {shown}, expected {_bounds(spec)}",
                covers=(spec.column,)))
        return out
