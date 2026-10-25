"""Infer a starter schema from a profile. Conservative: it never invents numeric bounds."""
from __future__ import annotations

import re
from typing import Any

from dataforge.profile.stats import ColumnProfile, DatasetProfile, dominant_type
from dataforge.schema import Schema

MIN_ROWS_FOR_UNIQUE = 20
MAX_ENUM_VALUES = 10
MIN_ROWS_FOR_ENUM = 50
_IDENT = re.compile(r"[^A-Za-z0-9_]+")


def safe_name(name: str, taken: set[str]) -> str:
    base = _IDENT.sub("_", name.strip()).strip("_") or "col"
    if base[0].isdigit():
        base = f"c_{base}"
    candidate, i = base, 2
    while candidate in taken:
        candidate, i = f"{base}_{i}", i + 1
    return candidate


def infer_schema(profile: DatasetProfile, name: str, bounds: bool = False,
                 min_share: float = 0.97) -> tuple[Schema, dict[str, str]]:
    """Return the schema plus a ``{schema_field: source_column}`` map for renamed columns."""
    fields: list[dict[str, Any]] = []
    renamed: dict[str, str] = {}
    taken: set[str] = set()
    for col in profile.columns:
        fname = safe_name(col.name, taken)
        taken.add(fname)
        if fname != col.name:
            renamed[fname] = col.name
        fields.append(_infer_field(fname, col, bounds, min_share))
    return Schema.from_dict({"name": safe_name(name, set()), "version": 1, "fields": fields}), renamed


def _infer_field(fname: str, col: ColumnProfile, bounds: bool, min_share: float) -> dict[str, Any]:
    ftype = dominant_type(col.type_votes, min_share)
    spec: dict[str, Any] = {"name": fname, "type": ftype}
    if col.nulls == 0 and col.count > 0:
        spec["nullable"] = False
    non_null = col.non_null
    if (non_null >= MIN_ROWS_FOR_UNIQUE and not col.distinct_capped and col.distinct == non_null
            and ftype in ("integer", "string")):
        spec["unique"] = True
    if ftype == "string":
        if (MIN_ROWS_FOR_ENUM <= non_null and 0 < col.distinct <= MAX_ENUM_VALUES
                and not col.distinct_capped and col.distinct / non_null <= 0.05):
            spec["enum"] = sorted(v for v, _ in _all_values(col))
        if col.max_length is not None and bounds:
            spec["max_length"] = col.max_length
    if bounds and ftype in ("integer", "float") and col.minimum is not None and col.maximum is not None:
        low, high = col.minimum, col.maximum
        spec["min"], spec["max"] = (int(low), int(high)) if ftype == "integer" else (low, high)
    return spec


def _all_values(col: ColumnProfile) -> list[tuple[str, int]]:
    # Enum candidates are only trusted when every value fits in the retained top list.
    values = col.top_values
    if len(values) < col.distinct:
        raise ValueError(f"profile for {col.name!r} retained too few values to infer an enum")
    return values
