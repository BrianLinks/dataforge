"""Value coercion and per-field constraint validation.

``coerce`` converts a raw cell (str from CSV, native value from JSON) into the field's
Python type. ``check_constraints`` then reports constraint violations as stable codes.
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable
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


def _to_string(raw: Any) -> Any:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, (dict, list)):
        raise CoerceError("expected a scalar, got a container")
    return str(raw)


def _to_integer(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return int(raw.strip().replace("_", "x"))
        except ValueError as exc:
            raise CoerceError(f"not an integer: {raw!r}") from exc
    if isinstance(raw, bool):
        raise CoerceError("boolean is not an integer")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        if raw.is_integer():
            return int(raw)
        raise CoerceError(f"{raw!r} is not integral")
    raise CoerceError(f"cannot read {type(raw).__name__} as integer")


def _to_float(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            value = float(raw.strip().replace("_", "x"))
        except ValueError as exc:
            raise CoerceError(f"not a number: {raw!r}") from exc
    elif isinstance(raw, bool):
        raise CoerceError("boolean is not a float")
    elif isinstance(raw, (int, float)):
        value = float(raw)
    else:
        raise CoerceError(f"cannot read {type(raw).__name__} as float")
    if math.isinf(value) or math.isnan(value):
        raise CoerceError("non-finite number")
    return value


def _to_boolean(raw: Any) -> Any:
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


def _to_date(raw: Any) -> Any:
    if isinstance(raw, str):
        return parse_date(raw)
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    raise CoerceError(f"cannot read {type(raw).__name__} as date")


def _to_datetime(raw: Any) -> Any:
    if isinstance(raw, str):
        return parse_datetime(raw)
    if isinstance(raw, datetime):
        return raw
    raise CoerceError(f"cannot read {type(raw).__name__} as datetime")


COERCERS: dict[str, Callable[[Any], Any]] = {
    "string": _to_string, "integer": _to_integer, "float": _to_float,
    "boolean": _to_boolean, "date": _to_date, "datetime": _to_datetime,
}


def coerce(ftype: str, raw: Any) -> Any:
    """Convert ``raw`` to ``ftype``. Callers must handle nulls before calling."""
    try:
        fn = COERCERS[ftype]
    except KeyError:
        raise CoerceError(f"unknown type {ftype!r}") from None
    return fn(raw)


def check_constraints(fld: Field, value: Any) -> list[str]:
    """Return violation codes for an already-coerced, non-null ``value``."""
    checker = constraint_checker(fld)
    return checker(value) if checker else []


def constraint_checker(fld: Field) -> Callable[[Any], list[str]] | None:
    """Precompile a field's constraints into one closure, or ``None`` if it has none."""
    numeric = fld.type in ("integer", "float")
    lo, hi = (fld.min, fld.max) if numeric else (None, None)
    is_str = fld.type == "string"
    min_len, max_len = (fld.min_length, fld.max_length) if is_str else (None, None)
    pattern = re.compile(fld.pattern) if is_str and fld.pattern is not None else None
    enum_keys = {_enum_key(v) for v in fld.enum} if fld.enum is not None else None
    if lo is None and hi is None and min_len is None and max_len is None and pattern is None \
            and enum_keys is None:
        return None

    def check(value: Any) -> list[str]:
        codes: list[str] = []
        if lo is not None and value < lo:
            codes.append("below_min")
        if hi is not None and value > hi:
            codes.append("above_max")
        if min_len is not None and len(value) < min_len:
            codes.append("too_short")
        if max_len is not None and len(value) > max_len:
            codes.append("too_long")
        if pattern is not None and pattern.fullmatch(value) is None:
            codes.append("pattern_mismatch")
        if enum_keys is not None and _enum_key(value) not in enum_keys:
            codes.append("not_in_enum")
        return codes

    return check


def _enum_key(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value
