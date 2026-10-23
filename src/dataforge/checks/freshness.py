"""Pipeline reliability: is the newest record recent enough?

With ``group_by`` the check is applied per group (for example per device): a single silent
sensor among many healthy ones is invisible to a dataset-level "newest record" test.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from dataforge.checks.base import MetricResult, RowContext, Violation, metric_id, show
from dataforge.schema import Schema

MAX_REPORTED_GROUPS = 20


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class FreshnessCheck:
    def __init__(self, dataset: str, schema: Schema, column: str, max_age_hours: float,
                 now: datetime, group_by: str | None = None, max_stale_rate: float = 0.0) -> None:
        field = schema.field(column)
        if field.type not in ("date", "datetime"):
            raise ValueError(f"freshness column {column!r} must be a date or datetime")
        if group_by is not None:
            schema.field(group_by)  # raises SchemaError for an unknown column
        self.dataset, self.column, self.group_by = dataset, column, group_by
        self.max_age = timedelta(hours=max_age_hours)
        self.max_stale_rate = max_stale_rate
        self.now = _aware(now)
        self.newest: datetime | None = None
        self.newest_by_group: dict[Any, datetime] = {}
        self.rows = 0

    def observe(self, ctx: RowContext) -> None:
        value = ctx.typed.get(self.column)
        if value is None:
            return
        if not isinstance(value, datetime):
            assert isinstance(value, date)
            value = datetime(value.year, value.month, value.day)
        value = _aware(value)
        self.rows += 1
        if self.newest is None or value > self.newest:
            self.newest = value
        if self.group_by is not None:
            group = ctx.typed.get(self.group_by)
            if group is not None:
                known = self.newest_by_group.get(group)
                if known is None or value > known:
                    self.newest_by_group[group] = value

    def results(self) -> list[MetricResult]:
        mid = metric_id(self.dataset, "pipeline_reliability", self.column)
        if self.newest is None:
            return [MetricResult(mid, "pipeline_reliability", self.column, 1, 1, False, None,
                                 "no timestamps found", covers=(self.column,))]
        limit_hours = self.max_age.total_seconds() / 3600
        if self.group_by is not None:
            return [self._grouped(mid, limit_hours)]
        age = self.now - self.newest
        hours = age.total_seconds() / 3600
        stale = age > self.max_age
        return [MetricResult(
            mid, "pipeline_reliability", self.column, 1, 1 if stale else 0, not stale, hours,
            f"newest {self.newest.isoformat()} is {hours:.1f}h old (limit {limit_hours:g}h)")]

    def _grouped(self, mid: str, limit_hours: float) -> MetricResult:
        ages = {g: (self.now - t).total_seconds() / 3600 for g, t in self.newest_by_group.items()}
        stale = sorted(((g, h) for g, h in ages.items() if h > limit_hours), key=lambda kv: (-kv[1], str(kv[0])))
        total = len(ages)
        rate = len(stale) / total if total else 0.0
        violations = [
            Violation(0, str(self.group_by), "stale_group", f"newest record is {h:.1f}h old", show(g))
            for g, h in stale[:MAX_REPORTED_GROUPS]
        ]
        worst = ", ".join(f"{show(g, 24)} ({h:.0f}h)" for g, h in stale[:3])
        detail = f"{len(stale)}/{total} {self.group_by} groups stale (limit {limit_hours:g}h)"
        if worst:
            detail += f"; oldest: {worst}"
        return MetricResult(mid, "pipeline_reliability", self.column, max(total, 1), len(stale),
                            rate <= self.max_stale_rate, rate, detail, violations)
