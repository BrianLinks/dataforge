"""Pipeline reliability: is the newest record recent enough?"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from dataforge.checks.base import MetricResult, RowContext, metric_id
from dataforge.schema import Schema


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class FreshnessCheck:
    def __init__(self, dataset: str, schema: Schema, column: str, max_age_hours: float,
                 now: datetime) -> None:
        field = schema.field(column)
        if field.type not in ("date", "datetime"):
            raise ValueError(f"freshness column {column!r} must be a date or datetime")
        self.dataset, self.column = dataset, column
        self.max_age = timedelta(hours=max_age_hours)
        self.now = _aware(now)
        self.newest: datetime | None = None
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

    def results(self) -> list[MetricResult]:
        mid = metric_id(self.dataset, "pipeline_reliability", self.column)
        if self.newest is None:
            return [MetricResult(mid, "pipeline_reliability", self.column, 1, 1, False, None,
                                 "no timestamps found")]
        age = self.now - self.newest
        hours = age.total_seconds() / 3600
        stale = age > self.max_age
        return [MetricResult(
            mid, "pipeline_reliability", self.column, 1, 1 if stale else 0, not stale, hours,
            f"newest {self.newest.isoformat()} is {hours:.1f}h old (limit {self.max_age.total_seconds() / 3600:g}h)")]
