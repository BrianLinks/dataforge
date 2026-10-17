"""Shared types for the check engine."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from dataforge.schema import CoerceError, Schema, coerce, is_null

FAMILIES = (
    "pipeline_reliability", "uniqueness", "completeness", "distribution", "validity", "custom",
)
MAX_VIOLATIONS_PER_METRIC = 200


@dataclass(frozen=True)
class Violation:
    row: int
    column: str
    code: str
    message: str
    value: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"row": self.row, "column": self.column, "code": self.code,
                "message": self.message, "value": self.value}


@dataclass
class MetricResult:
    metric_id: str
    family: str
    column: str | None
    total: int
    failures: int
    healthy: bool
    value: float | None = None
    detail: str = ""
    violations: list[Violation] = field(default_factory=list)
    covers: tuple[str, ...] = ()  # schema columns this metric protects (drives coverage score)

    @property
    def healthy_ratio(self) -> float:
        return 1.0 if self.total == 0 else 1.0 - self.failures / self.total

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric_id": self.metric_id, "family": self.family, "column": self.column,
            "total": self.total, "failures": self.failures, "healthy": self.healthy,
            "value": self.value, "detail": self.detail, "covers": list(self.covers),
        }


@dataclass
class RowContext:
    index: int
    raw: dict[str, Any]
    typed: dict[str, Any]  # coerced values; ``None`` when null or not coercible
    nulls: frozenset[str]
    coerce_errors: dict[str, str]


class Check(Protocol):
    def observe(self, ctx: RowContext) -> None: ...

    def results(self) -> list[MetricResult]: ...


def build_context(schema: Schema, index: int, raw: dict[str, Any]) -> RowContext:
    typed: dict[str, Any] = {}
    nulls: set[str] = set()
    errors: dict[str, str] = {}
    for fld in schema.fields:
        value = raw.get(fld.name)
        if is_null(value):
            typed[fld.name] = None
            nulls.add(fld.name)
            continue
        try:
            typed[fld.name] = coerce(fld.type, value)
        except CoerceError as exc:
            typed[fld.name] = None
            errors[fld.name] = str(exc)
    return RowContext(index, raw, typed, frozenset(nulls), errors)


def show(value: Any, limit: int = 80) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def metric_id(dataset: str, family: str, column: str | None) -> str:
    return f"{dataset}:{family}:{column or '*'}"
