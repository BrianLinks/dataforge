"""Completeness: how many values are present per column."""
from __future__ import annotations

from dataforge.checks.base import MetricResult, RowContext, Violation, metric_id
from dataforge.schema import Schema


class CompletenessCheck:
    """Required columns tolerate no nulls; optional ones tolerate ``max_null_rate``."""

    def __init__(self, dataset: str, schema: Schema, max_null_rate: float = 0.2) -> None:
        self.dataset = dataset
        self.schema = schema
        self.max_null_rate = max_null_rate
        self.total = 0
        self.nulls = {f.name: 0 for f in schema.fields}
        self.samples: dict[str, list[Violation]] = {f.name: [] for f in schema.fields}

    def observe(self, ctx: RowContext) -> None:
        self.total += 1
        for name in ctx.nulls:
            self.nulls[name] += 1
            if not self.schema.field(name).nullable and len(self.samples[name]) < 50:
                self.samples[name].append(Violation(ctx.index, name, "missing_required", "required value is empty"))

    def results(self) -> list[MetricResult]:
        out = []
        for fld in self.schema.fields:
            n = self.nulls[fld.name]
            limit = 0.0 if not fld.nullable else self.max_null_rate
            rate = n / self.total if self.total else 0.0
            out.append(MetricResult(
                metric_id=metric_id(self.dataset, "completeness", fld.name),
                family="completeness", column=fld.name, total=self.total, failures=n,
                healthy=rate <= limit, value=rate,
                detail=f"{n}/{self.total} null (limit {limit:.0%})",
                violations=self.samples[fld.name],
            ))
        return out
