"""Schema evolution: structural diffs and backward-compatibility classification."""
from __future__ import annotations

from dataclasses import dataclass

from dataforge.schema.model import Field, Schema

_WIDENING = {("integer", "float"), ("date", "datetime")}


@dataclass(frozen=True)
class Change:
    kind: str  # field_added | field_removed | type_changed | constraint_changed | rules_changed
    field: str
    detail: str
    breaking: bool

    def __str__(self) -> str:
        flag = "BREAKING" if self.breaking else "compatible"
        return f"[{flag}] {self.kind} {self.field}: {self.detail}"


def diff_schemas(old: Schema, new: Schema) -> list[Change]:
    changes: list[Change] = []
    old_names, new_names = set(old.field_names), set(new.field_names)
    for name in sorted(new_names - old_names):
        fld = new.field(name)
        # A new required column breaks writers who do not yet supply it.
        changes.append(Change("field_added", name, f"type={fld.type}", not fld.nullable))
    for name in sorted(old_names - new_names):
        changes.append(Change("field_removed", name, "dropped", True))
    for name in new.field_names:
        if name in old_names:
            changes.extend(_diff_field(old.field(name), new.field(name)))
    if old.rules != new.rules:
        added = len(set(new.rules) - set(old.rules))
        removed = len(set(old.rules) - set(new.rules))
        changes.append(
            Change("rules_changed", "*", f"+{added} -{removed} rules", added > 0)
        )
    return changes


def _diff_field(old: Field, new: Field) -> list[Change]:
    out: list[Change] = []
    if old.type != new.type:
        widening = (old.type, new.type) in _WIDENING
        out.append(Change("type_changed", old.name, f"{old.type} -> {new.type}", not widening))
    if old.nullable and not new.nullable:
        out.append(Change("constraint_changed", old.name, "nullable -> required", True))
    elif not old.nullable and new.nullable:
        out.append(Change("constraint_changed", old.name, "required -> nullable", False))
    if not old.unique and new.unique:
        out.append(Change("constraint_changed", old.name, "now unique", True))
    for key in ("min", "max", "pattern", "min_length", "max_length", "enum"):
        a, b = getattr(old, key), getattr(new, key)
        if a != b:
            out.append(
                Change("constraint_changed", old.name, f"{key}: {a!r} -> {b!r}", _tightened(key, a, b))
            )
    return out


def _tightened(key: str, a: object, b: object) -> bool:
    if a is None:
        return b is not None
    if b is None:
        return False
    try:
        if key in ("min", "min_length"):
            return b > a  # type: ignore[operator]
        if key in ("max", "max_length"):
            return b < a  # type: ignore[operator]
        if key == "enum":
            return not set(a) <= set(b)  # type: ignore[call-overload]
    except TypeError:
        return True
    return True  # a changed pattern is conservatively breaking


def is_backward_compatible(old: Schema, new: Schema) -> bool:
    return not any(c.breaking for c in diff_schemas(old, new))
