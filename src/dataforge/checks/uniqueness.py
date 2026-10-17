"""Uniqueness: duplicate values in unique columns and duplicate primary keys."""
from __future__ import annotations

from typing import Any

from dataforge.checks.base import MetricResult, RowContext, Violation, metric_id, show
from dataforge.schema import Schema


class UniquenessCheck:
    def __init__(self, dataset: str, schema: Schema) -> None:
        self.dataset = dataset
        self.schema = schema
        self.keys: dict[str, tuple[str, ...]] = {f.name: (f.name,) for f in schema.fields if f.unique}
        if schema.primary_key and len(schema.primary_key) > 1:
            self.keys["+".join(schema.primary_key)] = schema.primary_key
        elif schema.primary_key and schema.primary_key[0] not in self.keys:
            self.keys[schema.primary_key[0]] = schema.primary_key
        self.seen: dict[str, dict[Any, int]] = {k: {} for k in self.keys}
        self.dupes = {k: 0 for k in self.keys}
        self.considered = {k: 0 for k in self.keys}
        self.samples: dict[str, list[Violation]] = {k: [] for k in self.keys}

    def observe(self, ctx: RowContext) -> None:
        for label, cols in self.keys.items():
            values = tuple(ctx.typed[c] for c in cols)
            if any(v is None for v in values):
                continue  # nulls are a completeness problem, not a duplicate
            self.considered[label] += 1
            key = values if len(values) > 1 else values[0]
            first = self.seen[label].get(key)
            if first is None:
                self.seen[label][key] = ctx.index
                continue
            self.dupes[label] += 1
            if len(self.samples[label]) < 50:
                self.samples[label].append(Violation(
                    ctx.index, label, "duplicate",
                    f"duplicate of row {first}", show(key)))

    def results(self) -> list[MetricResult]:
        return [
            MetricResult(
                metric_id=metric_id(self.dataset, "uniqueness", label), family="uniqueness",
                column=label, total=self.considered[label], failures=self.dupes[label],
                healthy=self.dupes[label] == 0,
                value=(self.dupes[label] / self.considered[label]) if self.considered[label] else 0.0,
                detail=f"{self.dupes[label]} duplicate of {self.considered[label]} non-null keys",
                violations=self.samples[label],
            )
            for label in self.keys
        ]
