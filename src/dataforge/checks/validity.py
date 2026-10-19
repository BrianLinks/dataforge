"""Validity: type coercion and constraint conformance, plus schema/column agreement."""
from __future__ import annotations

from dataforge.checks.base import MetricResult, RowContext, Violation, metric_id, show
from dataforge.schema import Schema, constraint_checker


class ValidityCheck:
    def __init__(self, dataset: str, schema: Schema, max_failure_rate: float = 0.0) -> None:
        self.dataset = dataset
        self.schema = schema
        self.max_failure_rate = max_failure_rate
        self.total = {f.name: 0 for f in schema.fields}
        self.bad = {f.name: 0 for f in schema.fields}
        self.samples: dict[str, list[Violation]] = {f.name: [] for f in schema.fields}
        self._checkers = {f.name: constraint_checker(f) for f in schema.fields}

    def observe(self, ctx: RowContext) -> None:
        nulls, errors = ctx.nulls, ctx.coerce_errors
        for name, checker in self._checkers.items():
            if name in nulls:
                continue  # completeness owns nulls
            self.total[name] += 1
            if name in errors:
                codes = [("type_mismatch", errors[name])]
            elif checker is None:
                continue
            else:
                found = checker(ctx.typed[name])
                if not found:
                    continue
                codes = [(c, c.replace("_", " ")) for c in found]
            if codes:
                self.bad[name] += 1
                for code, message in codes:
                    if len(self.samples[name]) < 50:
                        self.samples[name].append(
                            Violation(ctx.index, name, code, message, show(ctx.raw.get(name))))

    def results(self) -> list[MetricResult]:
        out = []
        for fld in self.schema.fields:
            n, bad = self.total[fld.name], self.bad[fld.name]
            rate = bad / n if n else 0.0
            out.append(MetricResult(
                metric_id=metric_id(self.dataset, "validity", fld.name), family="validity",
                column=fld.name, total=n, failures=bad, healthy=rate <= self.max_failure_rate,
                value=rate, detail=f"{bad}/{n} invalid", violations=self.samples[fld.name],
            ))
        return out


def schema_conformance(dataset: str, schema: Schema, columns: list[str]) -> MetricResult:
    """Compare the columns present in the source with those the schema declares."""
    declared, present = set(schema.field_names), set(columns)
    missing, extra = sorted(declared - present), sorted(present - declared)
    problems = len(missing) + len(extra)
    notes = []
    if missing:
        notes.append(f"missing {missing}")
    if extra:
        notes.append(f"unexpected {extra}")
    violations = [Violation(0, c, "missing_column", "declared column absent from source") for c in missing]
    violations += [Violation(0, c, "unexpected_column", "column not declared in schema") for c in extra]
    return MetricResult(
        metric_id=metric_id(dataset, "validity", "schema"), family="validity", column="schema",
        total=len(declared | present), failures=problems, healthy=problems == 0,
        value=float(problems), detail="; ".join(notes) or "columns match schema",
        violations=violations,
    )
