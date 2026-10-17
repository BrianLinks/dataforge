"""Value coercion and per-field constraint validation.

``coerce`` converts a raw cell (str from CSV, native value from JSON) into the field's
Python type. ``check_constraints`` then reports constraint violations as stable codes.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import Any

from dataforge.schema.model import Field

NULL_TOKENS = frozenset({"", "null", "none", "na", "n/a", "nan"})
_TRUE = frozenset({"true", "t", "yes", "y", "1"})
_FALSE = frozenset({"false", "f", "no", "n", "0"})


class CoerceError(ValueError):
    """Raised when a raw value cannot be represented as the declared type."""


def is_null(raw: Any) -> bool:
    if raw is None:
        return True
    if isinstance(raw, str):
        return raw.strip().lower() in NULL_TOKENS
    if isinstance(raw, float):
        return math.isnan(raw)
    return False


def parse_datetime(text: str) -> datetime:
    value = text.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise CoerceError(f"not an ISO datetime: {text!r}") from exc


def parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError as exc:
        raise CoerceError(f"not an ISO date: {text!r}") from exc


def coerce(ftype: str, raw: Any) -> Any:
    """Convert ``raw`` to ``ftype``. Callers must handle nulls before calling."""
    if ftype == "string":
        if isinstance(raw, (dict, list)):
            raise CoerceError("expected a scalar, got a container")
        return raw if isinstance(raw, str) else str(raw)
    if ftype == "integer":
        if isinstance(raw, bool):
            raise CoerceError("boolean is not an integer")
        if isinstance(raw, int):
            return raw
        if isinstance(raw, float):
            if raw.is_integer():
                return int(raw)
            raise CoerceError(f"{raw!r} is not integral")
        if isinstance(raw, str):
            try:
                return int(raw.strip().replace("_", "x"))
            except ValueError as exc:
                raise CoerceError(f"not an integer: {raw!r}") from exc
        raise CoerceError(f"cannot read {type(raw).__name__} as integer")
    if ftype == "float":
        if isinstance(raw, bool):
            raise CoerceError("boolean is not a float")
        if isinstance(raw, (int, float)):
            value = float(raw)
        elif isinstance(raw, str):
            try:
                value = float(raw.strip().replace("_", "x"))
            except ValueError as exc:
                raise CoerceError(f"not a number: {raw!r}") from exc
        else:
            raise CoerceError(f"cannot read {type(raw).__name__} as float")
        if math.isinf(value) or math.isnan(value):
            raise CoerceError("non-finite number")
        return value
    if ftype == "boolean":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, int) and raw in (0, 1):
            return bool(raw)
        if isinstance(raw, str):
            token = raw.strip().lower()
            if token in _TRUE:
                return True
            if token in _FALSE:
                return False
        raise CoerceError(f"not a boolean: {raw!r}")
    if ftype == "date":
        if isinstance(raw, datetime):
            return raw.date()
        if isinstance(raw, date):
            return raw
        if isinstance(raw, str):
            return parse_date(raw)
        raise CoerceError(f"cannot read {type(raw).__name__} as date")
    if ftype == "datetime":
        if isinstance(raw, datetime):
            return raw
        if isinstance(raw, str):
            return parse_datetime(raw)
        raise CoerceError(f"cannot read {type(raw).__name__} as datetime")
    raise CoerceError(f"unknown type {ftype!r}")


def check_constraints(fld: Field, value: Any) -> list[str]:
    """Return violation codes for an already-coerced, non-null ``value``."""
    codes: list[str] = []
    if fld.type in ("integer", "float"):
        if fld.min is not None and value < fld.min:
            codes.append("below_min")
        if fld.max is not None and value > fld.max:
            codes.append("above_max")
    if fld.type == "string":
        if fld.min_length is not None and len(value) < fld.min_length:
            codes.append("too_short")
        if fld.max_length is not None and len(value) > fld.max_length:
            codes.append("too_long")
        if fld.pattern is not None and re.fullmatch(fld.pattern, value) is None:
            codes.append("pattern_mismatch")
    if fld.enum is not None and _enum_key(value) not in {_enum_key(v) for v in fld.enum}:
        codes.append("not_in_enum")
    return codes


def _enum_key(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value
