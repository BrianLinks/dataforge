"""Streaming column profiler: types, nulls, cardinality, numeric and string statistics."""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from dataforge.ingest import open_source
from dataforge.schema import CoerceError, coerce, is_null

DISTINCT_CAP = 50_000
TOP_CAP = 1_000
_BOOL_WORDS = frozenset({"true", "false", "yes", "no", "t", "f", "y", "n"})
_TYPE_ORDER = ("boolean", "integer", "float", "datetime", "date")


def detect_type(value: Any) -> str:
    """Narrowest declared type that represents a single non-null value."""
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "float"
    if isinstance(value, (dict, list)):
        return "string"
    text = str(value).strip()
    if text.lower() in _BOOL_WORDS:
        return "boolean"
    for ftype in ("integer", "float", "datetime", "date"):
        try:
            coerce(ftype, text)
        except CoerceError:
            continue
        if ftype == "datetime" and "T" not in text and ":" not in text and " " not in text:
            continue  # a bare date is also a valid datetime; keep the narrower reading
        return ftype
    return "string"


def merge_types(votes: Counter[str]) -> str:
    """Widest type needed to hold every vote (integer+float -> float, date+datetime -> datetime)."""
    kinds = set(votes)
    if not kinds:
        return "string"
    if len(kinds) == 1:
        return next(iter(kinds))
    if kinds <= {"integer", "float"}:
        return "float"
    if kinds <= {"date", "datetime"}:
        return "datetime"
    return "string"


def dominant_type(votes: Counter[str] | dict[str, int], min_share: float = 1.0) -> str:
    """Like ``merge_types`` but tolerates a minority of stray values.

    With ``min_share=0.97`` a column that is 98% numeric is reported as numeric; the stray
    values then surface as validity violations instead of silently widening the type.
    """
    total = sum(votes.values())
    if total == 0:
        return "string"
    for group in ({"integer", "float"}, {"date", "datetime"}, {"boolean"}):
        hit = {k: v for k, v in votes.items() if k in group}
        if hit and sum(hit.values()) / total >= min_share:
            return merge_types(Counter(hit))
    return merge_types(Counter(votes))


@dataclass
class ColumnProfile:
    name: str
    count: int = 0
    nulls: int = 0
    inferred_type: str = "string"
    distinct: int = 0
    distinct_capped: bool = False
    minimum: float | None = None
    maximum: float | None = None
    mean: float | None = None
    stdev: float | None = None
    min_length: int | None = None
    max_length: int | None = None
    top_values: list[tuple[str, int]] = field(default_factory=list)
    type_votes: dict[str, int] = field(default_factory=dict)

    @property
    def non_null(self) -> int:
        return self.count - self.nulls

    @property
    def null_rate(self) -> float:
        return self.nulls / self.count if self.count else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "count": self.count, "nulls": self.nulls,
            "null_rate": round(self.null_rate, 6), "type": self.inferred_type,
            "distinct": self.distinct, "distinct_capped": self.distinct_capped,
            "min": self.minimum, "max": self.maximum, "mean": self.mean, "stdev": self.stdev,
            "min_length": self.min_length, "max_length": self.max_length,
            "top_values": [list(t) for t in self.top_values], "type_votes": dict(sorted(self.type_votes.items())),
        }


class ColumnAccumulator:
    def __init__(self, name: str) -> None:
        self.name = name
        self.count = 0
        self.nulls = 0
        self.votes: Counter[str] = Counter()
        self.distinct: set[str] = set()
        self.capped = False
        self.freq: Counter[str] = Counter()
        self._n = 0
        self._mean = 0.0
        self._m2 = 0.0
        self.lo: float | None = None
        self.hi: float | None = None
        self.min_len: int | None = None
        self.max_len: int | None = None

    def observe(self, raw: Any) -> None:
        self.count += 1
        if is_null(raw):
            self.nulls += 1
            return
        kind = detect_type(raw)
        self.votes[kind] += 1
        text = raw if isinstance(raw, str) else str(raw)
        n = len(text)
        self.min_len = n if self.min_len is None else min(self.min_len, n)
        self.max_len = n if self.max_len is None else max(self.max_len, n)
        if not self.capped:
            self.distinct.add(text)
            if len(self.distinct) > DISTINCT_CAP:
                self.capped = True
        if text in self.freq or len(self.freq) < TOP_CAP:
            self.freq[text] += 1
        if kind in ("integer", "float"):
            value = float(coerce("float", raw))
            self._n += 1
            delta = value - self._mean
            self._mean += delta / self._n  # Welford: numerically stable single pass
            self._m2 += delta * (value - self._mean)
            self.lo = value if self.lo is None else min(self.lo, value)
            self.hi = value if self.hi is None else max(self.hi, value)

    def finish(self, top: int = 10) -> ColumnProfile:
        numeric = self._n > 0 and set(self.votes) <= {"integer", "float"}
        return ColumnProfile(
            name=self.name, count=self.count, nulls=self.nulls,
            inferred_type=merge_types(self.votes), distinct=len(self.distinct),
            distinct_capped=self.capped,
            minimum=self.lo if numeric else None, maximum=self.hi if numeric else None,
            mean=self._mean if numeric else None,
            stdev=math.sqrt(self._m2 / self._n) if numeric else None,
            min_length=self.min_len, max_length=self.max_len,
            top_values=sorted(self.freq.items(), key=lambda kv: (-kv[1], kv[0]))[:top],
            type_votes=dict(self.votes),
        )


@dataclass
class DatasetProfile:
    rows: int
    quarantined: int
    columns: list[ColumnProfile]

    def to_dict(self) -> dict[str, Any]:
        return {"rows": self.rows, "quarantined": self.quarantined,
                "columns": [c.to_dict() for c in self.columns]}


def profile_source(path: str, fmt: str | None = None, delimiter: str | None = None,
                   sample: int | None = None) -> DatasetProfile:
    src = open_source(path, fmt, delimiter)
    accs: dict[str, ColumnAccumulator] = {}
    rows = 0
    for row in src.rows():
        if sample is not None and rows >= sample:
            break
        rows += 1
        for key in row.data:
            if key not in accs:
                accs[key] = ColumnAccumulator(key)
                accs[key].count = rows - 1  # earlier rows lacked this key: they were null
                accs[key].nulls = rows - 1
        for key, acc in accs.items():
            acc.observe(row.data.get(key))
    return DatasetProfile(rows, src.rows_quarantined, [a.finish() for a in accs.values()])
